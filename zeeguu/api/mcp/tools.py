"""
MCP tool definitions and handlers wrapping Zeeguu core operations directly.

Tools exposed:
  - `add_word`        (scope: write) -> `add_word_to_study()`
  - `get_due_words`   (scope: read)  -> `BasicSRSchedule.user_words_to_study()`
  - `report_practice` (scope: write) -> `UserWord.report_exercise_outcome()`
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable

from zeeguu.api.oauth.token_auth import OAuthPrincipal
from zeeguu.api.utils.input_limits import MAX_PHRASE_CHARS
from zeeguu.core.bookmark_operations.add_word_to_study import (
    WordNotInContext,
    add_word_to_study,
)
from zeeguu.core.constants import PLATFORM_MCP
from zeeguu.core.model import (
    ExerciseOutcome,
    ExerciseSource,
    Language,
    User,
    UserExerciseSession,
    UserWord,
)
from zeeguu.core.model.db import db
from zeeguu.core.word_scheduling import BasicSRSchedule

DEFAULT_DUE_WORDS_LIMIT = 10
MAX_DUE_WORDS_LIMIT = 30
MAX_CONTEXT_CHARS = 2000
MAX_PRACTICE_RESULTS = 50

# External MCP clients don't share a stopwatch, so each practiced word credits
# a flat 20 seconds to the learner's MCP exercise session (grouped into the
# same session when reports arrive within 15 minutes). `exercise.solving_speed`
# stays 0 so synthetic durations don't pollute reaction-time analytics.
MCP_SECONDS_PER_WORD = 20
MCP_MS_PER_WORD = MCP_SECONDS_PER_WORD * 1000
MCP_SESSION_IDLE_MINUTES = 15

# Map MCP outcome names to (exercise_outcome, other_feedback) for
# UserWord.report_exercise_outcome. "too_easy" uses Zeeguu's "i_know_this"
# feedback path so the word is removed from practice and marked known.
_OUTCOME_MAP: dict[str, tuple[str, str | None]] = {
    "correct": (ExerciseOutcome.CORRECT, None),
    "correct_with_hint": (ExerciseOutcome.CORRECT_AFTER_HINT, None),
    "wrong": ("W", None),
    "too_easy": (ExerciseOutcome.OTHER_FEEDBACK, "i_know_this"),
}

_MODE_SOURCE_MAP: dict[str, str] = {
    "production": ExerciseSource.MCP_PRODUCTION,
    "recognition": ExerciseSource.MCP_RECOGNITION,
}


class ToolInputError(ValueError):
    """Raised when a tool call has invalid or missing arguments."""


@dataclass(frozen=True)
class MCPTool:
    """Declarative MCP tool entry."""

    name: str  # tool name exposed in tools/list and tools/call
    title: str  # human-readable title displayed by MCP clients/directories
    description: str  # factual description of the tool
    required_scope: str  # OAuth scope needed ("read" or "write")
    input_schema: dict[str, Any]  # JSON Schema for arguments
    annotations: dict[str, Any]  # MCP safety/behavior hints
    handler: Callable[[User, OAuthPrincipal, dict[str, Any]], dict[str, Any]]


def _handle_add_word(
    user: User,
    principal: OAuthPrincipal,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    word = str(arguments.get("word") or "").strip()
    translation = str(arguments.get("translation") or "").strip()
    context = str(arguments.get("context") or "").strip()

    if not word:
        raise ToolInputError("'word' is required and must be non-empty.")
    if not translation:
        raise ToolInputError("'translation' is required and must be non-empty.")
    if len(word) > MAX_PHRASE_CHARS:
        raise ToolInputError(f"'word' must be at most {MAX_PHRASE_CHARS} characters.")
    if len(translation) > MAX_PHRASE_CHARS:
        raise ToolInputError(
            f"'translation' must be at most {MAX_PHRASE_CHARS} characters."
        )
    if len(context) > MAX_CONTEXT_CHARS:
        raise ToolInputError(
            f"'context' must be at most {MAX_CONTEXT_CHARS} characters."
        )

    from_lang_code = str(arguments.get("from_lang") or "").strip().lower()
    to_lang_code = str(arguments.get("to_lang") or "").strip().lower()

    if not from_lang_code:
        if not user.learned_language:
            raise ToolInputError(
                "'from_lang' was omitted and the user has no learned language configured."
            )
        from_lang_code = user.learned_language.code
    if not to_lang_code:
        if not user.native_language:
            raise ToolInputError(
                "'to_lang' was omitted and the user has no native language configured."
            )
        to_lang_code = user.native_language.code

    if not Language.find(from_lang_code):
        raise ToolInputError(f"Unsupported 'from_lang' language code: {from_lang_code!r}.")
    if not Language.find(to_lang_code):
        raise ToolInputError(f"Unsupported 'to_lang' language code: {to_lang_code!r}.")

    service_label = f"MCP ({principal.client_name})"[:50]

    # Try the supplied context first; if `word` does not occur literally once
    # inside it (e.g. inflected form or repeated word), fall back to `word`
    # itself so adding still succeeds, matching /add_word_to_learning.
    candidates = list(dict.fromkeys([c for c in (context, word) if c]))
    bookmark = user_word = schedule = None
    last_error = None
    for candidate_context in candidates:
        try:
            bookmark, user_word, schedule = add_word_to_study(
                db.session,
                user,
                word,
                translation,
                from_lang_code,
                to_lang_code,
                candidate_context,
                translation_service=service_label,
            )
            break
        except WordNotInContext as exc:
            last_error = exc
    else:
        raise ToolInputError(
            f"Could not place '{word}' in context: {last_error.message if last_error else 'unknown error'}"
        )

    db.session.commit()

    return {
        "user_word_id": user_word.id,
        "word": user_word.meaning.origin.content,
        "translation": user_word.meaning.translation.content,
        "context": bookmark.get_context() if bookmark else word,
        "from_lang": user_word.meaning.origin.language.code,
        "to_lang": user_word.meaning.translation.language.code,
        "scheduled": schedule is not None,
        "level": user_word.level or 1,
    }


def _handle_get_due_words(
    user: User,
    principal: OAuthPrincipal,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    raw_limit = arguments.get("limit", DEFAULT_DUE_WORDS_LIMIT)
    try:
        limit = int(raw_limit)
    except (TypeError, ValueError) as exc:
        raise ToolInputError("'limit' must be an integer.") from exc

    if limit < 1:
        raise ToolInputError("'limit' must be at least 1.")
    limit = min(limit, MAX_DUE_WORDS_LIMIT)

    due_user_words = BasicSRSchedule.user_words_to_study(user)
    words = []
    for uw in due_user_words[:limit]:
        bm = uw.preferred_bookmark
        words.append(
            {
                "user_word_id": uw.id,
                "word": uw.meaning.origin.content,
                "translation": uw.meaning.translation.content,
                "context": bm.get_context() if bm else "",
                "from_lang": uw.meaning.origin.language.code,
                "to_lang": uw.meaning.translation.language.code,
                "level": uw.level or 0,
            }
        )

    return {
        "learned_language": user.learned_language.code if user.learned_language else None,
        "native_language": user.native_language.code if user.native_language else None,
        "total_due": len(due_user_words),
        "words": words,
    }


def _get_or_create_mcp_exercise_session(
    user_id: int,
    language_id: int | None,
    now: datetime,
    client_name: str | None = None,
) -> UserExerciseSession:
    cutoff = now - timedelta(minutes=MCP_SESSION_IDLE_MINUTES)
    existing = (
        UserExerciseSession.query.filter(
            UserExerciseSession.user_id == user_id,
            UserExerciseSession.platform == PLATFORM_MCP,
            UserExerciseSession.language_id == language_id,
            UserExerciseSession.client_name == client_name,
            UserExerciseSession.last_action_time >= cutoff,
        )
        .order_by(UserExerciseSession.last_action_time.desc())
        .first()
    )
    if existing is not None:
        return existing

    session = UserExerciseSession(
        user_id,
        start_time=now,
        current_time=now,
        platform=PLATFORM_MCP,
        language_id=language_id,
        client_name=client_name,
    )
    session.duration = 0
    db.session.add(session)
    db.session.flush()
    return session


def _handle_report_practice(
    user: User,
    principal: OAuthPrincipal,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    raw_results = arguments.get("results")
    if not isinstance(raw_results, list) or not raw_results:
        raise ToolInputError(
            "'results' must be a non-empty list of practice outcomes."
        )
    if len(raw_results) > MAX_PRACTICE_RESULTS:
        raise ToolInputError(
            f"'results' may contain at most {MAX_PRACTICE_RESULTS} items per call."
        )

    parsed: list[tuple[int, str, str | None, str]] = []
    for idx, item in enumerate(raw_results):
        if not isinstance(item, dict):
            raise ToolInputError(f"results[{idx}] must be an object.")

        raw_id = item.get("user_word_id")
        if isinstance(raw_id, bool) or not isinstance(raw_id, int) or raw_id <= 0:
            raise ToolInputError(
                f"results[{idx}].user_word_id must be a positive integer."
            )

        outcome_key = item.get("outcome")
        if outcome_key not in _OUTCOME_MAP:
            allowed = ", ".join(sorted(_OUTCOME_MAP))
            raise ToolInputError(
                f"results[{idx}].outcome must be one of: {allowed}."
            )

        mode_key = item.get("mode", "production")
        if mode_key not in _MODE_SOURCE_MAP:
            allowed_modes = ", ".join(sorted(_MODE_SOURCE_MAP))
            raise ToolInputError(
                f"results[{idx}].mode must be one of: {allowed_modes}."
            )

        outcome_code, other_feedback = _OUTCOME_MAP[outcome_key]
        source_name = _MODE_SOURCE_MAP[mode_key]
        parsed.append((raw_id, outcome_code, other_feedback, source_name))

    now = datetime.now()
    client_name = (principal.client_name or "").strip()[:64] or None
    sessions_by_lang: dict[int | None, UserExerciseSession] = {}
    outcomes = []
    recorded_count = 0
    for user_word_id, outcome_code, other_feedback, source_name in parsed:
        user_word = UserWord.query.get(user_word_id)
        # Foreign words answer identically to missing ones (no ownership leak).
        if not user_word or user_word.user_id != user.id:
            outcomes.append(
                {
                    "user_word_id": user_word_id,
                    "recorded": False,
                    "error": "Word not found",
                }
            )
            continue

        language_id = (
            user_word.meaning.origin.language_id
            if user_word.meaning and user_word.meaning.origin
            else user.learned_language_id
        )
        exercise_session = sessions_by_lang.get(language_id)
        if exercise_session is None:
            exercise_session = _get_or_create_mcp_exercise_session(
                user.id, language_id, now, client_name=client_name
            )
            sessions_by_lang[language_id] = exercise_session

        exercise_session.duration = int(exercise_session.duration or 0) + MCP_MS_PER_WORD
        exercise_session.last_action_time = now
        db.session.add(exercise_session)

        bookmark = user_word.preferred_bookmark
        user_word.report_exercise_outcome(
            db.session,
            source_name,
            outcome_code,
            solving_speed=0,
            session_id=exercise_session.id,
            other_feedback=other_feedback,
        )
        practiced = user_word._survivor_of_validation(bookmark)
        recorded_count += 1
        outcomes.append(
            {
                "user_word_id": practiced.id,
                "recorded": True,
                "level": practiced.level or 0,
                "learned": practiced.learned_time is not None,
                "fit_for_study": bool(practiced.fit_for_study),
            }
        )

    return {
        "recorded_count": recorded_count,
        "results": outcomes,
    }


TOOLS: tuple[MCPTool, ...] = (
    MCPTool(
        name="add_word",
        title="Add word to study",
        description=(
            "Save a word or multi-word expression to the learner's Zeeguu study list "
            "and schedule it for spaced-repetition practice. Defaults from_lang and "
            "to_lang to the learner's active Zeeguu languages when omitted."
        ),
        required_scope="write",
        input_schema={
            "type": "object",
            "properties": {
                "word": {
                    "type": "string",
                    "description": "The word or expression to learn (e.g. 'Man skal ikke skue hunden på hårene').",
                },
                "translation": {
                    "type": "string",
                    "description": "Translation in the learner's native language.",
                },
                "context": {
                    "type": "string",
                    "description": "Optional example sentence containing the exact word or expression.",
                },
                "from_lang": {
                    "type": "string",
                    "description": "Optional ISO 639-1 code of the language being learned (e.g. 'da', 'de', 'fr'). Defaults to the learner's current Zeeguu language.",
                },
                "to_lang": {
                    "type": "string",
                    "description": "Optional ISO 639-1 code of the translation language (e.g. 'en'). Defaults to the learner's native language.",
                },
            },
            "required": ["word", "translation"],
        },
        annotations={
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
        handler=_handle_add_word,
    ),
    MCPTool(
        name="get_due_words",
        title="Get due words",
        description=(
            "Fetch the learner's Zeeguu words and expressions currently due for "
            "spaced-repetition practice, ordered by priority, including each "
            "word's user_word_id, translation, example context, and current "
            "learning level."
        ),
        required_scope="read",
        input_schema={
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_DUE_WORDS_LIMIT,
                    "default": DEFAULT_DUE_WORDS_LIMIT,
                    "description": "Maximum number of due words to return (default 10, max 30).",
                },
            },
        },
        annotations={
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        handler=_handle_get_due_words,
    ),
    MCPTool(
        name="report_practice",
        title="Report practice results",
        description=(
            "Record practice outcomes for one or more Zeeguu words (by "
            "user_word_id) to update the learner's spaced-repetition schedule. "
            "Accepts a single word or a batch of words from a practice session."
        ),
        required_scope="write",
        input_schema={
            "type": "object",
            "properties": {
                "results": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": MAX_PRACTICE_RESULTS,
                    "description": "List of practice outcomes to record.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "user_word_id": {
                                "type": "integer",
                                "description": "The Zeeguu user_word_id of the practiced word.",
                            },
                            "outcome": {
                                "type": "string",
                                "enum": [
                                    "correct",
                                    "correct_with_hint",
                                    "wrong",
                                    "too_easy",
                                ],
                                "description": (
                                    "'correct': answered right without help; "
                                    "'correct_with_hint': answered right after a hint or nudge; "
                                    "'wrong': missed or gave up; "
                                    "'too_easy': learner already knows this word well and wants it removed from study."
                                ),
                            },
                            "mode": {
                                "type": "string",
                                "enum": ["production", "recognition"],
                                "default": "production",
                                "description": (
                                    "'production' (default): learner produced or recalled the foreign word "
                                    "(e.g. spoke or typed it in a drill); "
                                    "'recognition': learner translated or recognized the foreign word into their native language."
                                ),
                            },
                        },
                        "required": ["user_word_id", "outcome"],
                    },
                },
            },
            "required": ["results"],
        },
        annotations={
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
        handler=_handle_report_practice,
    ),
)

TOOLS_BY_NAME: dict[str, MCPTool] = {tool.name: tool for tool in TOOLS}


def tool_descriptors() -> list[dict[str, Any]]:
    return [
        {
            "name": tool.name,
            "title": tool.title,
            "description": tool.description,
            "inputSchema": tool.input_schema,
            "annotations": {"title": tool.title, **tool.annotations},
        }
        for tool in TOOLS
    ]
