"""
The closed sets of the LLM failure ledger (docs ADR 054), each a MySQL ENUM
written as the members' values (`timed_out`, not `TIMED_OUT`).

A new member needs a migration that appends its value to the column's ENUM,
in both tables where it appears; tools/check_schema.py stops a deploy whose
models can write a value the database lacks.

No imports, so the provider clients can use these without pulling in the
models (zeeguu.core.model imports modules that import the clients).
"""

import enum


class LLMTask(enum.Enum):
    """What a call was for. `unlabeled` counts the calls made outside any
    `llm_task(...)` block: what the ledger does not cover yet."""

    UNLABELED = "unlabeled"
    MEANING_LESSON = "meaning_lesson"
    DIALOGUE_LESSON = "dialogue_lesson"
    A0_DIALOGUE_LESSON = "a0_dialogue_lesson"
    LESSON_CORRECTNESS = "lesson_correctness"
    ARTICLE_ASSESSMENT = "article_assessment"  # the crawl's assess + summarize
    ARTICLE_SIMPLIFICATION = "article_simplification"
    UPLOAD_CLEANUP = "upload_cleanup"


class LLMCheck(enum.Enum):
    """Which of our checks rejected an answer."""

    ANSWER_MARKERS = "answer_markers"
    LANGUAGE = "language"
    SPEAKER_LABELS = "speaker_labels"
    LESSON_CORRECTNESS = "lesson_correctness"
    NOT_A_SCRIPT = "not_a_script"


class CallOutcome(enum.Enum):
    """How a provider call ended, in llm_daily_call_stats. Whether we kept an
    answer is not here: a rejection is a `rejected_by_us` row in llm_failure."""

    ANSWERED = "answered"
    TIMED_OUT = "timed_out"  # our deadline passed before a reply came
    PROVIDER_ERROR = "provider_error"  # an error status, or no usable reply


class FailureKind(enum.Enum):
    """Who failed, in llm_failure."""

    TIMED_OUT = "timed_out"
    PROVIDER_ERROR = "provider_error"
    REJECTED_BY_US = "rejected_by_us"


def enum_values(enum_class):
    """For SQLAlchemy's values_callable: store each member's value."""
    return [member.value for member in enum_class]
