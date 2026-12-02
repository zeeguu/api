from typing import NamedTuple

import flask

import zeeguu.core
from zeeguu.api.utils.abort_handling import make_error
from zeeguu.api.utils.json_result import json_result
from zeeguu.api.utils.route_wrappers import cross_domain, requires_session
from zeeguu.core.audio_lessons.lesson_tuning import LESSON_MINUTES_CHOICES
from . import api
from ...core.constants import EVENT_PREFERENCE_CHANGED
from ...core.exercises.practice_grid import PracticeGrid
from ...core.model import UserPreference, User, UserLanguage, UserActivityData

db_session = zeeguu.core.model.db.session


class _ParsedPreference(NamedTuple):
    key: str
    parser: object
    error_message: str
    allow_empty: bool = True


# Validated choice preferences saved via find_or_create.
_CHOICE_PREFERENCES = (
    (UserPreference.AUDIO_LESSON_CHARACTER, UserPreference.AUDIO_LESSON_CHARACTERS),
    (UserPreference.WORD_SCHEDULING_STRATEGY, UserPreference.WORD_SCHEDULING_STRATEGIES),
    (UserPreference.AUDIO_LESSON_WORDS, UserPreference.AUDIO_LESSON_WORDS_CHOICES),
    (UserPreference.AUDIO_LESSON_WORD_PRIORITY, UserPreference.AUDIO_LESSON_WORD_PRIORITIES),
)

# Validated "true"/"false" preferences saved with duplicate cleanup.
_BOOL_PREFERENCES = (
    UserPreference.VARY_EXERCISE_CONTEXTS,
    UserPreference.FLASHCARD_SELF_GRADE,
    UserPreference.SHOW_STREAK_COUNT,
)

# Preferences parsed and validated via UserPreference.parse_* helpers.
_PARSED_PREFERENCES = (
    _ParsedPreference(
        UserPreference.EXERCISE_FAMILIES,
        UserPreference.parse_exercise_families,
        f"{UserPreference.EXERCISE_FAMILIES} must be a non-empty comma-separated subset of "
        + ", ".join(UserPreference.EXERCISE_FAMILY_CHOICES),
        allow_empty=False,
    ),
    _ParsedPreference(
        UserPreference.PRACTICE_GRID,
        UserPreference.parse_practice_grid,
        f"{UserPreference.PRACTICE_GRID} must be a comma-separated subset of "
        "sentences, words, understand, produce, tap, type with at least one of "
        "sentences/words, understand/produce and tap/type",
        allow_empty=False,
    ),
    _ParsedPreference(
        UserPreference.AUDIO_LESSON_MINUTES,
        UserPreference.parse_audio_lesson_minutes,
        f"{UserPreference.AUDIO_LESSON_MINUTES} must be one of "
        + ", ".join(str(each) for each in LESSON_MINUTES_CHOICES),
    ),
    _ParsedPreference(
        UserPreference.AUDIO_LESSON_ANSWER_TIME,
        UserPreference.parse_audio_lesson_answer_time,
        f"{UserPreference.AUDIO_LESSON_ANSWER_TIME} must be one of -2, -1, 0, 1, 2",
    ),
    _ParsedPreference(
        UserPreference.AUDIO_LESSON_REPETITION,
        UserPreference.parse_audio_lesson_repetition,
        f"{UserPreference.AUDIO_LESSON_REPETITION} must be one of -2, -1, 0, 1, 2",
    ),
    _ParsedPreference(
        UserPreference.DAILY_GOAL_MINUTES,
        UserPreference.parse_daily_goal_minutes,
        f"{UserPreference.DAILY_GOAL_MINUTES} must be one of "
        + ", ".join(str(each) for each in UserPreference.DAILY_GOAL_CHOICES),
    ),
)

# Pass-through preferences stored as-is when non-empty.
_NON_EMPTY_PREFERENCES = (
    UserPreference.AUDIO_EXERCISES,
    UserPreference.PRODUCTIVE_EXERCISES,
    UserPreference.TRANSLATE_IN_READER,
    UserPreference.PRONOUNCE_IN_READER,
    UserPreference.FILTER_DISTURBING_CONTENT,
    UserPreference.SHOW_MWE_HINTS,
)

# Pass-through preferences stored as-is whenever the key is present (including "").
_PRESENT_PREFERENCES = (
    UserPreference.SHOW_READING_TIMER,
    UserPreference.EMAIL_ON_ARTICLE_SHARED,
)

# Settings whose changes are logged as PREFERENCE_CHANGED events: the study
# reminder, the notification permission, the daily goal, the lesson length, time
# to answer and repetition, the words per Vocabulary lesson and which come first,
# varying exercise contexts, exercise families,
# flashcard self-grading, the practice grid, and showing the streak count.
LOGGED_PREFERENCES = UserPreference.STUDY_REMINDER_KEYS + (
    UserPreference.DAILY_GOAL_MINUTES,
    UserPreference.AUDIO_LESSON_MINUTES,
    UserPreference.AUDIO_LESSON_ANSWER_TIME,
    UserPreference.AUDIO_LESSON_REPETITION,
    UserPreference.AUDIO_LESSON_WORDS,
    UserPreference.AUDIO_LESSON_WORD_PRIORITY,
    UserPreference.VARY_EXERCISE_CONTEXTS,
    UserPreference.EXERCISE_FAMILIES,
    UserPreference.FLASHCARD_SELF_GRADE,
    UserPreference.PRACTICE_GRID,
    UserPreference.SHOW_STREAK_COUNT,
)


@api.route("/user_preferences", methods=["GET"])
@cross_domain
@requires_session
def user_preferences():
    user = User.find_by_id(flask.g.user_id)
    return json_result(UserPreference.all_for_user(user))


@api.route("/save_user_preferences", methods=["POST"])
@cross_domain
@requires_session
def save_user_preferences():
    data = flask.request.form
    user = User.find_by_id(flask.g.user_id)

    # Refused before anything is written: a choice the learner made that is not
    # saved must not come back as OK.
    validated, error = _parse_validated_preferences(data)
    if error is not None:
        return error

    # The settings the study asks about keep their history: the rows below
    # only hold the latest value.
    before = UserPreference.stored_values(user, LOGGED_PREFERENCES)

    derived = _apply_validated_preferences(user, validated)
    _apply_passthrough_preferences(user, data)

    _log_preference_changes(user, before, skip=derived)

    db_session.add(user)
    db_session.commit()
    return "OK"


def _parse_optional(data, spec):
    """Read, parse, and validate one preference from form data.

    Returns (parsed_value, error_response). Absent keys — and empty strings
    when spec.allow_empty is True — yield (None, None).
    """
    raw = (data.get(spec.key) or None) if spec.allow_empty else data.get(spec.key, None)
    if raw is None:
        return None, None
    parsed = spec.parser(raw)
    if parsed is None:
        return None, make_error(400, spec.error_message)
    return parsed, None


def _parse_validated_preferences(data):
    """Validate all constrained preferences upfront before any DB writes."""
    parsed = {}

    for key, choices in _CHOICE_PREFERENCES:
        value = data.get(key, None)
        if value is not None:
            if value not in choices:
                choices_text = ", ".join(choices)
                return None, make_error(400, f"{key} must be one of {choices_text}")
            parsed[key] = value

    for key in _BOOL_PREFERENCES:
        value = data.get(key, None)
        if value is not None:
            if value not in ("true", "false"):
                return None, make_error(400, f"{key} must be true or false")
            parsed[key] = value

    for spec in _PARSED_PREFERENCES:
        value, error = _parse_optional(data, spec)
        if error is not None:
            return None, error
        if value is not None:
            parsed[spec.key] = value

    for key in UserPreference.STUDY_REMINDER_KEYS:
        value = data.get(key)
        if value is not None:
            error_message = UserPreference.study_reminder_error(key, value)
            if error_message:
                return None, make_error(400, error_message)
            parsed[key] = value

    return parsed, None


def _save_preference(user, key, value):
    pref = UserPreference.find_or_create(db_session, user, key)
    pref.value = value
    db_session.add(pref)


def _apply_validated_preferences(user, validated):
    daily_goal = validated.get(UserPreference.DAILY_GOAL_MINUTES)
    if daily_goal is not None:
        UserPreference.set_daily_goal_minutes(db_session, user, daily_goal)
        _credit_today_if_new_goal_is_met(user)

    lesson_minutes = validated.get(UserPreference.AUDIO_LESSON_MINUTES)
    if lesson_minutes is not None:
        UserPreference.set_audio_lesson_minutes(db_session, user, lesson_minutes)

    answer_time = validated.get(UserPreference.AUDIO_LESSON_ANSWER_TIME)
    if answer_time is not None:
        UserPreference.set_audio_lesson_answer_time(db_session, user, answer_time)

    repetition = validated.get(UserPreference.AUDIO_LESSON_REPETITION)
    if repetition is not None:
        # Within the learner's steps: above A0 only once, twice, three times
        from zeeguu.core.audio_lessons.lesson_tuning import learner_is_a0, _within

        within = _within(repetition, learner_is_a0(user)) if user.learned_language else repetition
        UserPreference.set_audio_lesson_repetition(db_session, user, within)

    for key, _ in _CHOICE_PREFERENCES:
        if key in validated:
            _save_preference(user, key, validated[key])

    derived = _keep_practice_grid_and_families_in_step(user, validated)

    dedup_keys = (
        _BOOL_PREFERENCES
        + (UserPreference.EXERCISE_FAMILIES, UserPreference.PRACTICE_GRID)
        + UserPreference.STUDY_REMINDER_KEYS
    )
    for key in dedup_keys:
        if key in validated:
            UserPreference.set_dropping_duplicates(db_session, user, key, validated[key])

    return derived


def _keep_practice_grid_and_families_in_step(user, validated):
    """A grid also saves its translation into the families, for app builds
    that only read those (core/exercises/practice_grid.py). Families saved
    without a grid come from such a build: the grid goes, and is read from
    the families until a client that knows it saves one again.

    Returns the keys written as a translation, which are not logged as the
    learner's changes.

    Transition scaffolding: see core/exercises/practice_grid.py."""
    grid = PracticeGrid.parse(validated.get(UserPreference.PRACTICE_GRID))
    if grid is not None:
        families, self_grade = grid.to_families()
        validated[UserPreference.EXERCISE_FAMILIES] = families
        validated[UserPreference.FLASHCARD_SELF_GRADE] = "true" if self_grade else "false"
        return (UserPreference.EXERCISE_FAMILIES, UserPreference.FLASHCARD_SELF_GRADE)
    if (
        UserPreference.EXERCISE_FAMILIES in validated
        or UserPreference.FLASHCARD_SELF_GRADE in validated
    ):
        UserPreference.drop_practice_grid(db_session, user)
    return ()


def _apply_passthrough_preferences(user, data):
    max_words = data.get(UserPreference.MAX_WORDS_TO_SCHEDULE, None)
    if max_words:
        # Validate and cap the value to prevent SQL errors
        validated_value = UserPreference.validate_max_words_to_schedule(max_words)
        _save_preference(user, UserPreference.MAX_WORDS_TO_SCHEDULE, str(validated_value))

    for key in _NON_EMPTY_PREFERENCES:
        value = data.get(key, None)
        if value:
            _save_preference(user, key, value)

    for key in _PRESENT_PREFERENCES:
        value = data.get(key, None)
        if value is not None:
            _save_preference(user, key, value)


def _log_preference_changes(user, before, skip=()):
    """skip: keys the server wrote on the learner's behalf, not their choice."""
    after = UserPreference.stored_values(user, LOGGED_PREFERENCES)
    for key in LOGGED_PREFERENCES:
        if key not in skip and after[key] != before[key]:
            UserActivityData.log_server_event(
                db_session,
                user,
                EVENT_PREFERENCE_CHANGED,
                key,
                {"from": before[key], "to": after[key]},
            )


def _credit_today_if_new_goal_is_met(user):
    """A learner who lowers the goal below what they already studied today
    would otherwise wait for their next session update to get the day; with
    none that day, the streak breaks although the countdown showed 0 left.
    Every language the learner has a row for: streaks are per language. Saving
    the goal is rare, so one sum per language is fine here."""
    # The new goal is already in the session; this query autoflushes it.
    goal_ms = UserPreference.get_daily_goal_ms(user)
    for ul in UserLanguage.query.filter_by(user_id=user.id).all():
        if ul.language_id == user.native_language_id or ul.practiced_today:
            continue
        if UserLanguage.study_ms_today_for(user, ul.language_id) >= goal_ms:
            ul.update_streak_if_needed(user, db_session)
