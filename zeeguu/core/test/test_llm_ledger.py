"""The LLM ledger (docs ADR 054): every provider call is counted per day, task
and AI generator; timeouts, provider errors and rejections are kept in full;
and a ledger that cannot write never breaks the call."""
import re
from types import SimpleNamespace

import anthropic
import httpx2
import pytest
import requests
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from zeeguu.core.llm_services import claude_client, deepseek_client, ledger
from zeeguu.core.llm_services.ledger import llm_task, record_llm_failure
from zeeguu.core.llm_services.ledger_labels import CallOutcome, FailureKind, LLMCheck, LLMTask
from zeeguu.core.model.ai_generator import AIGenerator
from zeeguu.core.model.llm_ledger import LLMDailyCallStats, LLMFailure

DEEPSEEK = "https://deepseek.test/v1"


@pytest.fixture
def ledger_db(monkeypatch):
    """The ledger on, writing to a database of its own (see the root
    conftest's _no_llm_ledger for why not the tests' one)."""
    engine = create_engine("sqlite://")
    for model in (AIGenerator, LLMFailure, LLMDailyCallStats):
        model.__table__.create(engine)
    monkeypatch.setattr(ledger, "RECORDING", True)
    monkeypatch.setattr(ledger, "_ledger_engine", lambda: engine)
    monkeypatch.setattr(ledger, "_generator_ids", {})
    yield engine
    engine.dispose()


def _rows(engine, model):
    with Session(engine) as session:
        return session.scalars(select(model)).all()


def _generator(engine, generator_id):
    with Session(engine) as session:
        generator = session.get(AIGenerator, generator_id)
        return generator.model_name, generator.prompt_version


def _claude_answers(monkeypatch, usage=None, error=None):
    def create(**request):
        if error:
            raise error
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text="hej")],
            stop_reason="end_turn",
            stop_sequence=None,
            usage=usage,
        )

    monkeypatch.setattr(
        claude_client, "_client", lambda *args: SimpleNamespace(messages=SimpleNamespace(create=create))
    )


def _ask_claude():
    return claude_client.claude_chat(
        [{"role": "user", "content": "p"}], model="claude-sonnet-5-5", max_tokens=30, timeout=6
    )


def _ask_deepseek():
    return deepseek_client.deepseek_chat(
        [{"role": "user", "content": "p"}],
        api_key="test",
        max_tokens=30,
        temperature=0,
        timeout=5,
        base_url=DEEPSEEK,
    )


def _deepseek_answers(**response):
    from zeeguu.core.test.conftest import get_mock

    get_mock().register_uri("POST", re.compile(rf"^{re.escape(DEEPSEEK)}/"), **response)


_REQUEST = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


def test_an_answered_call_is_counted_with_its_tokens_under_its_task(ledger_db, monkeypatch):
    usage = SimpleNamespace(input_tokens=100, cache_read_input_tokens=20, output_tokens=7)
    _claude_answers(monkeypatch, usage=usage)

    with llm_task(LLMTask.DIALOGUE_LESSON, prompt_version="dialogue_lesson-v3"):
        _ask_claude()
        _ask_claude()

    [stats] = _rows(ledger_db, LLMDailyCallStats)
    assert (stats.task, stats.outcome, stats.calls) == (LLMTask.DIALOGUE_LESSON, CallOutcome.ANSWERED, 2)
    assert (stats.input_tokens, stats.output_tokens) == (240, 14)
    assert _generator(ledger_db, stats.ai_generator_id) == ("claude-sonnet-5-5", "dialogue_lesson-v3")
    assert _rows(ledger_db, LLMFailure) == []


def test_a_call_outside_any_task_is_counted_as_unlabeled(ledger_db, monkeypatch):
    _claude_answers(monkeypatch)

    _ask_claude()

    [stats] = _rows(ledger_db, LLMDailyCallStats)
    assert stats.task == LLMTask.UNLABELED
    assert _generator(ledger_db, stats.ai_generator_id) == ("claude-sonnet-5-5", None)


def test_a_timeout_is_counted_and_kept_and_still_raised(ledger_db, monkeypatch):
    _claude_answers(monkeypatch, error=anthropic.APITimeoutError(_REQUEST))

    with llm_task(LLMTask.MEANING_LESSON, user_id=7, subject_id=42):
        with pytest.raises(anthropic.APITimeoutError):
            _ask_claude()

    [stats] = _rows(ledger_db, LLMDailyCallStats)
    assert (stats.outcome, stats.calls) == (CallOutcome.TIMED_OUT, 1)
    [failure] = _rows(ledger_db, LLMFailure)
    assert (failure.kind, failure.task, failure.user_id, failure.subject_id) == (
        FailureKind.TIMED_OUT, LLMTask.MEANING_LESSON, 7, 42,
    )


def test_a_provider_error_keeps_its_status(ledger_db, monkeypatch):
    overloaded = anthropic.APIStatusError(
        "Overloaded", response=httpx2.Response(529, request=_REQUEST), body=None
    )
    _claude_answers(monkeypatch, error=overloaded)

    with pytest.raises(anthropic.APIStatusError):
        _ask_claude()

    [failure] = _rows(ledger_db, LLMFailure)
    assert failure.kind == FailureKind.PROVIDER_ERROR
    assert failure.detail.startswith("HTTP 529")


def test_an_error_that_is_not_the_providers_is_not_counted(ledger_db, monkeypatch):
    _claude_answers(monkeypatch, error=TypeError("our bug"))

    with pytest.raises(TypeError):
        _ask_claude()

    assert _rows(ledger_db, LLMDailyCallStats) == []


def test_deepseek_calls_are_counted_with_their_tokens(ledger_db):
    _deepseek_answers(json={
        "choices": [{"message": {"content": "hej"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 50, "completion_tokens": 5},
    })

    assert _ask_deepseek().text == "hej"

    [stats] = _rows(ledger_db, LLMDailyCallStats)
    assert (stats.outcome, stats.input_tokens, stats.output_tokens) == (CallOutcome.ANSWERED, 50, 5)
    assert _generator(ledger_db, stats.ai_generator_id) == ("deepseek-chat", None)


def test_deepseek_timeouts_and_errors_are_told_apart(ledger_db):
    _deepseek_answers(exc=requests.exceptions.ConnectTimeout)
    with pytest.raises(requests.exceptions.Timeout):
        _ask_deepseek()

    _deepseek_answers(status_code=429, text="rate limited")
    with pytest.raises(deepseek_client.DeepSeekAPIError):
        _ask_deepseek()

    _deepseek_answers(json={"choices": []})
    with pytest.raises(deepseek_client.DeepSeekEmptyReply):
        _ask_deepseek()

    outcomes = {stats.outcome: stats.calls for stats in _rows(ledger_db, LLMDailyCallStats)}
    assert outcomes == {CallOutcome.TIMED_OUT: 1, CallOutcome.PROVIDER_ERROR: 2}
    failures = _rows(ledger_db, LLMFailure)
    assert [f.kind for f in failures] == [
        FailureKind.TIMED_OUT, FailureKind.PROVIDER_ERROR, FailureKind.PROVIDER_ERROR,
    ]
    assert failures[1].detail.startswith("HTTP 429")
    assert failures[2].detail.startswith("DeepSeekEmptyReply")


def test_a_rejection_is_kept_with_its_attempt_and_run(ledger_db):
    with llm_task(LLMTask.DIALOGUE_LESSON, prompt_version="dialogue_lesson-v3"):
        for attempt in (1, 2):
            record_llm_failure(
                "deepseek-chat",
                LLMCheck.ANSWER_MARKERS,
                detail="0 of 8 answers marked",
                output="A: Hej\nB: Hej",
                attempt=attempt,
                max_attempts=2,
                we_stopped_asking=attempt == 2,
            )

    first, second = _rows(ledger_db, LLMFailure)
    assert (first.kind, first.failed_check, first.attempt, first.max_attempts) == (
        FailureKind.REJECTED_BY_US, LLMCheck.ANSWER_MARKERS, 1, 2,
    )
    assert (first.we_stopped_asking, second.we_stopped_asking) == (False, True)
    assert first.task_run_id == second.task_run_id is not None
    assert first.output == "A: Hej\nB: Hej"
    # a rejection is not a call: its call was counted as answered
    assert _rows(ledger_db, LLMDailyCallStats) == []


def test_each_task_block_is_a_run_of_its_own(ledger_db):
    def reject():
        record_llm_failure("deepseek-chat", LLMCheck.LANGUAGE, detail="d", output=None,
                           attempt=1, max_attempts=3, we_stopped_asking=False)

    with llm_task(LLMTask.DIALOGUE_LESSON):
        reject()
    with llm_task(LLMTask.DIALOGUE_LESSON):
        reject()

    first, second = _rows(ledger_db, LLMFailure)
    assert first.task_run_id != second.task_run_id


def test_a_ledger_that_cannot_write_does_not_break_the_call(ledger_db, monkeypatch):
    def broken():
        raise RuntimeError("database gone")

    monkeypatch.setattr(ledger, "_ledger_engine", broken)
    _claude_answers(monkeypatch)

    assert _ask_claude().text == "hej"


def test_the_generator_is_looked_up_once_per_process(ledger_db, monkeypatch):
    _claude_answers(monkeypatch)
    _ask_claude()
    lookups = []
    monkeypatch.setattr(AIGenerator, "find_or_create", classmethod(lambda *a: lookups.append(a)))

    _ask_claude()

    assert lookups == []
    [stats] = _rows(ledger_db, LLMDailyCallStats)
    assert stats.calls == 2


def test_a_call_in_a_worker_thread_is_recorded_through_the_ledgers_own_engine(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    uri = f"sqlite:///{tmp_path / 'ledger.db'}"
    engine = create_engine(uri)
    for model in (AIGenerator, LLMFailure, LLMDailyCallStats):
        model.__table__.create(engine)
    monkeypatch.setattr(ledger, "RECORDING", True)
    monkeypatch.setattr(ledger, "_generator_ids", {})
    monkeypatch.setattr(ledger, "_own_engine", None)
    monkeypatch.setattr(ledger, "_database_uri", None)
    ledger.use_database(uri)
    _claude_answers(monkeypatch)

    # a plain thread: no Flask app context, as in process_in_parallel
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: _ask_claude(), range(3)))

    [stats] = _rows(engine, LLMDailyCallStats)
    assert stats.calls == 3
    ledger._own_engine[1].dispose()
    engine.dispose()


def test_a_generator_without_prompt_version_is_unique_too(ledger_db):
    from sqlalchemy.exc import IntegrityError

    with Session(ledger_db) as session:
        session.add(AIGenerator("deepseek-chat"))
        session.commit()
        session.add(AIGenerator("deepseek-chat"))
        with pytest.raises(IntegrityError):
            session.commit()


def _calls_by_label(engine):
    return {
        (stats.task, *_generator(engine, stats.ai_generator_id), stats.outcome): stats.calls
        for stats in _rows(engine, LLMDailyCallStats)
    }


def _deepseek_down_claude_up(monkeypatch, claude_reply):
    """DeepSeek answers 500, as on Dec 29 2026, and Claude answers."""
    from zeeguu.core.test.conftest import get_mock

    get_mock().register_uri(
        "POST", f"{deepseek_client.DEEPSEEK_BASE_URL}/chat/completions", status_code=500, text="Internal Server Error"
    )
    reply = SimpleNamespace(
        content=[SimpleNamespace(type="text", text=claude_reply)],
        stop_reason="end_turn", stop_sequence=None, usage=None,
    )
    monkeypatch.setattr(
        claude_client, "_client",
        lambda *args: SimpleNamespace(messages=SimpleNamespace(create=lambda **request: reply)),
    )
    monkeypatch.setenv("DEEPSEEK_API_SIMPLIFICATIONS", "test")
    monkeypatch.setenv("ANTHROPIC_TEXT_SIMPLIFICATION_KEY", "test")


def test_a_failed_over_assessment_is_labeled_on_both_providers(ledger_db, monkeypatch):
    from zeeguu.core.llm_services import simplification_and_classification as sac

    monkeypatch.setattr(sac, "_notify_failover_once", lambda *args: None)
    _deepseek_down_claude_up(monkeypatch, "ORIGINAL_LEVEL: B1\nORIGINAL_SUMMARY: Kort.")

    sac.assess_and_summarize("Titel", "Indhold", "da")

    task = LLMTask.ARTICLE_ASSESSMENT
    assert _calls_by_label(ledger_db) == {
        (task, "deepseek-chat", "assess_summary_v2", CallOutcome.PROVIDER_ERROR): 1,
        (task, "claude-haiku-5-5", "assess_summary_v2", CallOutcome.ANSWERED): 1,
    }
    [failure] = _rows(ledger_db, LLMFailure)
    assert (failure.task, failure.kind) == (task, FailureKind.PROVIDER_ERROR)


def test_each_simplification_generator_is_counted_under_its_own_prompt(ledger_db, monkeypatch):
    from zeeguu.core.llm_services.simplification_service import SimplificationService

    _deepseek_down_claude_up(monkeypatch, "TITLE: Titel\nSUMMARY: Kort.\nCONTENT:\n[1] Tekst.")

    assert SimplificationService().simplify_text("Titel", "Indhold.", "A2", "da")

    task = LLMTask.ARTICLE_SIMPLIFICATION
    assert _calls_by_label(ledger_db) == {
        (task, "deepseek-chat", "level_strict_v1", CallOutcome.PROVIDER_ERROR): 1,
        (task, "claude-haiku-5-5", "level_plain_v1", CallOutcome.ANSWERED): 1,
    }


def test_a_prompt_version_block_stays_in_the_run_and_ends_with_it():
    with llm_task(LLMTask.ARTICLE_SIMPLIFICATION, prompt_version="outer", user_id=7):
        outer = ledger._labels.get()
        with ledger.prompt_version("inner"):
            inner = ledger._labels.get()
        assert ledger._labels.get() == outer
    assert (inner.prompt_version, inner.task_run_id, inner.user_id) == ("inner", outer.task_run_id, 7)


def test_a_decorated_task_is_a_new_run_on_every_call():
    @llm_task(LLMTask.ARTICLE_ASSESSMENT)
    def run_id():
        return ledger._labels.get().task_run_id

    assert run_id() != run_id()
