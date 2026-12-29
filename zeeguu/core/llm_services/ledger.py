"""
Records LLM calls and failures in the ledger (docs ADR 054).

- `provider_call(model, timeouts=..., provider_errors=...)`: wraps one provider request in
  claude_client.claude_chat and deepseek_client.deepseek_chat. Counts it in
  llm_daily_call_stats, and writes an llm_failure row when it timed out or
  the provider failed.
- `llm_task(task, prompt_version=..., ...)`: callers label the calls made
  inside it. A call outside any block is counted as `unlabeled`.
- `prompt_version(...)`: inside a task, the version of the calls in the block,
  for a task whose fallback generator has a prompt of its own.
- `record_llm_failure(...)`: a check that rejected an answer.

A record never changes the request's outcome. Rows are written in a session
of their own, committed at once, so the caller's rollback cannot erase them;
if writing fails, the error goes to the log and Sentry, and the request goes
on. Tests turn recording off (root conftest.py); RECORDING is that switch.
"""

import os
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Optional

from zeeguu.core.llm_services.ledger_labels import (
    CallOutcome,
    FailureKind,
    LLMCheck,
    LLMTask,
)
from zeeguu.logging import log

RECORDING = True

# A rejected answer is kept whole up to here: a lesson script is a few KB
MAX_OUTPUT_CHARS = 64_000
MAX_DETAIL_CHARS = 2_000


@dataclass(frozen=True)
class _Labels:
    task: LLMTask
    prompt_version: Optional[str]
    task_run_id: Optional[str]
    user_id: Optional[int]
    subject_id: Optional[int]


_UNLABELED = _Labels(LLMTask.UNLABELED, None, None, None, None)
_labels: ContextVar[_Labels] = ContextVar("llm_task", default=_UNLABELED)


@contextmanager
def llm_task(
    task: LLMTask,
    *,
    prompt_version: Optional[str] = None,
    user_id: Optional[int] = None,
    subject_id: Optional[int] = None,
):
    """
    Label the LLM calls made inside the block. One block is one run of the
    task: all its attempts share a task_run_id, so wrap the whole retry loop,
    not each attempt. A nested block is a run of its own. Also works as a
    decorator, when the task is a whole function: each call is a run.
    """
    token = _labels.set(_Labels(task, prompt_version, uuid.uuid4().hex, user_id, subject_id))
    try:
        yield
    finally:
        _labels.reset(token)


@contextmanager
def prompt_version(version: Optional[str]):
    """
    Set the prompt version of the calls made inside the block, keeping the
    task and its run: a failover to a generator with another prompt is still
    the same run.
    """
    token = _labels.set(replace(_labels.get(), prompt_version=version or None))
    try:
        yield
    finally:
        _labels.reset(token)


class _Call:
    """What the provider reported for an answered call."""

    input_tokens = 0
    output_tokens = 0

    def answered(self, input_tokens, output_tokens):
        self.input_tokens = _count(input_tokens)
        self.output_tokens = _count(output_tokens)


@contextmanager
def provider_call(model: str, *, timeouts: tuple, provider_errors: tuple):
    """
    Wrap one provider request. Inside, call `call.answered(input, output)`
    with the tokens the provider reported. An exception is re-raised, and
    counted if it is one of `timeouts` or `provider_errors`, the exception
    types of the provider's client; any other (a bug of ours) is not.
    """
    call = _Call()
    try:
        yield call
    except Exception as e:
        outcome = _outcome_of(e, timeouts, provider_errors)
        if outcome is not None:
            record_call(model, outcome, detail=_describe(e))
        raise
    record_call(model, CallOutcome.ANSWERED, call.input_tokens, call.output_tokens)


def _outcome_of(e, timeouts, provider_errors) -> Optional[CallOutcome]:
    # Timeouts first: a client's timeout is often a subclass of its
    # connection error (anthropic.APITimeoutError is)
    if isinstance(e, timeouts):
        return CallOutcome.TIMED_OUT
    if isinstance(e, provider_errors):
        return CallOutcome.PROVIDER_ERROR
    return None


def record_call(
    model: str,
    outcome: CallOutcome,
    input_tokens: int = 0,
    output_tokens: int = 0,
    detail: Optional[str] = None,
):
    """Count one call; a timeout or provider error is also an llm_failure row."""
    labels = _labels.get()

    def write(session):
        generator_id = _generator_id(session, model, labels.prompt_version)
        _add_to_daily_stats(session, labels.task, generator_id, outcome, input_tokens, output_tokens)
        if outcome is not CallOutcome.ANSWERED:
            session.add(_failure(labels, generator_id, FailureKind(outcome.value), detail=detail))
        return generator_id

    _write(write, model, labels.prompt_version)


def record_llm_failure(
    model: str,
    check: LLMCheck,
    *,
    detail: str,
    output: Optional[str],
    attempt: int,
    max_attempts: int,
    we_stopped_asking: bool,
):
    """
    One of our checks rejected an answer of `model`. Each rejected attempt is
    one call: attempt 2 of 3 is the second rejection of this check in this
    run. `we_stopped_asking`: no further attempt follows, because the check
    is out of attempts or gave up early (the correctness check does, when the
    word pair itself is confirmed wrong).
    """
    labels = _labels.get()

    def write(session):
        generator_id = _generator_id(session, model, labels.prompt_version)
        session.add(
            _failure(
                labels,
                generator_id,
                FailureKind.REJECTED_BY_US,
                detail=detail,
                check=check,
                attempt=attempt,
                max_attempts=max_attempts,
                we_stopped_asking=we_stopped_asking,
                output=output,
            )
        )
        return generator_id

    _write(write, model, labels.prompt_version)


def _failure(labels, generator_id, kind, *, detail, check=None, attempt=None, max_attempts=None,
             we_stopped_asking=None, output=None):
    from zeeguu.core.model.llm_ledger import LLMFailure

    return LLMFailure(
        created_at=datetime.now(timezone.utc).replace(tzinfo=None),
        task=labels.task,
        ai_generator_id=generator_id,
        kind=kind,
        failed_check=check,
        attempt=attempt,
        max_attempts=max_attempts,
        we_stopped_asking=we_stopped_asking,
        task_run_id=labels.task_run_id,
        detail=detail[:MAX_DETAIL_CHARS] if detail else detail,
        output=output[:MAX_OUTPUT_CHARS] if output else output,
        user_id=labels.user_id,
        subject_id=labels.subject_id,
    )


def _add_to_daily_stats(session, task, generator_id, outcome, input_tokens, output_tokens):
    """
    Add one call to its row, creating the row with the day's first call, in a
    single statement: workers counting the same row at once each add theirs
    (INSERT ... ON DUPLICATE KEY UPDATE x = x + new), none overwrites another.
    """
    from zeeguu.core.model.llm_ledger import LLMDailyCallStats

    table = LLMDailyCallStats.__table__
    values = dict(
        day=datetime.now(timezone.utc).date(),
        task=task,
        ai_generator_id=generator_id,
        outcome=outcome,
        calls=1,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    )
    if session.get_bind().dialect.name == "mysql":
        from sqlalchemy.dialects.mysql import insert

        statement = insert(table).values(**values)
        new = statement.inserted
        statement = statement.on_duplicate_key_update(
            calls=table.c.calls + 1,
            input_tokens=table.c.input_tokens + new.input_tokens,
            output_tokens=table.c.output_tokens + new.output_tokens,
        )
    else:  # SQLite, in tests
        from sqlalchemy.dialects.sqlite import insert

        statement = insert(table).values(**values)
        new = statement.excluded
        statement = statement.on_conflict_do_update(
            index_elements=["day", "task", "ai_generator_id", "outcome"],
            set_=dict(
                calls=table.c.calls + 1,
                input_tokens=table.c.input_tokens + new.input_tokens,
                output_tokens=table.c.output_tokens + new.output_tokens,
            ),
        )
    session.execute(statement)


# (model, prompt_version) -> ai_generator.id, once committed: a per-process
# cache, so a generator is looked up once, not on every call
_generator_ids = {}


def _generator_id(session, model, prompt_version):
    key = (model, prompt_version)
    if key in _generator_ids:
        return _generator_ids[key]
    from zeeguu.core.model.ai_generator import AIGenerator

    return AIGenerator.find_or_create(session, model, prompt_version).id


def _write(write, model, prompt_version):
    """Run `write(session)` in a session of its own and commit. Never raises."""
    if not RECORDING:
        return
    try:
        engine = _ledger_engine()
        if engine is None:
            return
        from zeeguu.core.database.side_session import side_session

        with side_session(engine) as session:
            generator_id = write(session)
        # Only now: an id from a rolled-back insert would not exist
        _generator_ids[(model, prompt_version)] = generator_id
    except Exception as e:
        log(f"[llm ledger] could not record a call of {model}: {e}")
        from sentry_sdk import capture_exception

        capture_exception(e)


# The ledger's own engine: set by the app factories (use_database), built
# lazily in each process (a forked worker must not share its parent's
# connections). Its own small pool, not the app's: a request holds one of the
# app's connections while it waits for the LLM, so writing through that pool
# could wait for a connection the request itself is keeping busy. And no app
# context needed, so calls made in worker threads (process_in_parallel) are
# recorded too.
_database_uri = None
_own_engine = None  # (pid, engine)

# A write waits at most this long for a connection, and on MySQL for a row
# lock: a lock held by the caller's own uncommitted transaction (a generator
# it has just inserted) would otherwise hold the LLM call for 50 s
WAIT_SECONDS = 1


def use_database(uri):
    """Record into this database. Called by the app factories."""
    global _database_uri, _own_engine
    _database_uri = uri
    _own_engine = None


def _ledger_engine():
    """The ledger's engine in this process; None before use_database (tests,
    scripts that do not build the app)."""
    global _own_engine
    if _database_uri is None:
        return None
    if _own_engine is None or _own_engine[0] != os.getpid():
        from sqlalchemy import create_engine, event

        engine = create_engine(
            _database_uri,
            pool_size=1,
            max_overflow=4,
            pool_timeout=WAIT_SECONDS,
            pool_recycle=300,
            pool_pre_ping=True,
        )
        if engine.dialect.name == "mysql":
            @event.listens_for(engine, "connect")
            def _short_lock_waits(connection, _record):
                cursor = connection.cursor()
                cursor.execute(f"SET SESSION innodb_lock_wait_timeout = {WAIT_SECONDS}")
                cursor.close()

        _own_engine = (os.getpid(), engine)
    return _own_engine[1]


def _count(tokens) -> int:
    return tokens if isinstance(tokens, int) else 0


def _describe(e: Exception) -> str:
    status = getattr(e, "status_code", None)
    text = f"{type(e).__name__}: {e}"
    return f"HTTP {status}: {text}" if status else text
