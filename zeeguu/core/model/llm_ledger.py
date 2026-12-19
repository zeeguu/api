"""
The LLM failure ledger (docs ADR 054): every failure in full (LLMFailure),
every call in daily totals (LLMDailyCallStats). Written only by
zeeguu.core.llm_services.ledger, in a session of its own.
"""

from sqlalchemy import (
    BigInteger,
    Boolean,
    CHAR,
    Column,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.mysql import MEDIUMTEXT

from zeeguu.core.llm_services.ledger_labels import (
    CallOutcome,
    FailureKind,
    LLMCheck,
    LLMTask,
    enum_values,
)
from zeeguu.core.model.db import db


def _enum(enum_class, name):
    return Enum(enum_class, values_callable=enum_values, name=name)


class LLMFailure(db.Model):
    """
    One row per failure: a call that timed out, a provider error, or an answer
    one of our checks rejected. Never pruned.

    subject_id has no type column: `task` fixes it (a dialogue_lesson row
    points to a lesson, a meaning_lesson row to a meaning).
    """

    __tablename__ = "llm_failure"
    __table_args__ = (
        Index("ix_llm_failure_task_created_at", "task", "created_at"),
        {"mysql_collate": "utf8mb4_unicode_ci"},
    )

    id = Column(Integer, primary_key=True)
    created_at = Column(DateTime, nullable=False)
    task = Column(_enum(LLMTask, "llm_task"), nullable=False)
    ai_generator_id = Column(Integer, ForeignKey("ai_generator.id"), nullable=False)
    kind = Column(_enum(FailureKind, "llm_failure_kind"), nullable=False)
    failed_check = Column(_enum(LLMCheck, "llm_check"), nullable=True)
    attempt = Column(Integer, nullable=True)
    max_attempts = Column(Integer, nullable=True)
    we_stopped_asking = Column(Boolean, nullable=True)
    task_run_id = Column(CHAR(32), nullable=True, index=True)
    detail = Column(Text, nullable=True)
    output = Column(Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=True)
    user_id = Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    subject_id = Column(Integer, nullable=True)


class LLMDailyCallStats(db.Model):
    """
    One row per day (UTC), task, AI generator and outcome, holding running
    totals. Each call adds to its row in a single upsert, which the unique
    key makes possible.
    """

    __tablename__ = "llm_daily_call_stats"
    __table_args__ = (
        UniqueConstraint("day", "task", "ai_generator_id", "outcome", name="uq_llm_daily_call_stats"),
        {"mysql_collate": "utf8mb4_unicode_ci"},
    )

    id = Column(Integer, primary_key=True)
    day = Column(Date, nullable=False)
    task = Column(_enum(LLMTask, "llm_task"), nullable=False)
    ai_generator_id = Column(Integer, ForeignKey("ai_generator.id"), nullable=False)
    outcome = Column(_enum(CallOutcome, "llm_call_outcome"), nullable=False)
    calls = Column(Integer, nullable=False, default=0)
    input_tokens = Column(BigInteger, nullable=False, default=0)
    output_tokens = Column(BigInteger, nullable=False, default=0)
