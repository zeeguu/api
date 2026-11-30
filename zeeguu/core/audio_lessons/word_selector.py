"""
Shared word selection logic for audio lessons.
This module provides the core algorithm for selecting words for audio lessons,
used by both the main audio lesson generator and analysis tools.
"""

from datetime import datetime, timedelta

from zeeguu.core.model import UserWord, Phrase
from zeeguu.core.model import (
    db,
    User,
    Meaning,
    AudioLessonMeaning,
    DailyAudioLesson,
    DailyAudioLessonSegment,
)
from zeeguu.core.word_scheduling.basicSR.basicSR import BasicSRSchedule
from zeeguu.core.word_scheduling.basicSR.basicSR import _get_end_of_today
from zeeguu.logging import log

# A meaning lesson is generated once per meaning and then served to everyone,
# so it inherits whatever is wrong with the pair. On 2026-10-18 352 live lessons
# sat on meanings the translation validator had marked INVALID: the mark is per
# meaning, while fit_for_study is per user_word, so other learners' words on the
# same meaning stayed selectable, and recently learned words are not filtered by
# fit_for_study at all.
NOT_INVALID = Meaning.validated != Meaning.INVALID

_FALLBACK_WORD_RANK = 999999

# A Vocabulary lesson is made once this many words can be selected for it. One
# is enough: a one-word lesson is better than none. The lesson can still end up
# with fewer words than selected when the lesson check refuses some (spares
# stand in for them, generate_daily_lesson), and with none it is not made.
MIN_LESSON_WORDS = 1


def _teachable():
    """Not INVALID, and no meaning lesson refused for it under the current
    prompt (AudioLessonRefusal): generating it again would only be refused
    again, every night, by the precompute. In any teacher language: the
    precompute records the meaning's translation language and the daily
    lesson the learner's native one, which can differ, and what got a lesson
    refused is the word in the learned language either way."""
    from sqlalchemy import and_, exists

    from zeeguu.core.audio_lessons.script_generator import MEANING_LESSON_PROMPT_VERSION
    from zeeguu.core.model.audio_lesson_refusal import AudioLessonRefusal

    refused = exists().where(
        and_(
            AudioLessonRefusal.meaning_id == UserWord.meaning_id,
            AudioLessonRefusal.prompt_version == MEANING_LESSON_PROMPT_VERSION,
        )
    )
    return and_(NOT_INVALID, ~refused)


def get_meanings_already_in_audio_lessons(user: User, days: int = 14) -> set:
    """
    Get the set of meaning IDs that have already been used in recent audio lessons for a user.

    Args:
        user: The user to check
        days: Number of days to look back (default 14)

    Returns:
        Set of meaning IDs
    """
    cutoff_date = datetime.now() - timedelta(days=days)

    meanings_already_in_lessons = (
        db.session.query(Meaning.id)
        .join(AudioLessonMeaning, AudioLessonMeaning.meaning_id == Meaning.id)
        .join(
            DailyAudioLessonSegment,
            DailyAudioLessonSegment.audio_lesson_meaning_id == AudioLessonMeaning.id,
        )
        .join(
            DailyAudioLesson,
            DailyAudioLesson.id == DailyAudioLessonSegment.daily_audio_lesson_id,
        )
        .filter(DailyAudioLesson.user_id == user.id)
        .filter(DailyAudioLesson.created_at >= cutoff_date)
        .distinct()
        .all()
    )

    return {m[0] for m in meanings_already_in_lessons}


def _exclude_already_used(query, existing_words, recent_meaning_ids):
    existing_ids = [w.id for w in existing_words]
    if existing_ids:
        query = query.filter(~UserWord.id.in_(existing_ids))
    if recent_meaning_ids:
        query = query.filter(~UserWord.meaning_id.in_(recent_meaning_ids))
    return query


def _user_words_in_language_query(user, language, teachable):
    return (
        UserWord.query.filter(UserWord.user_id == user.id)
        .join(Meaning, UserWord.meaning_id == Meaning.id)
        .join(Phrase, Meaning.origin_id == Phrase.id)
        .filter(Phrase.language_id == language.id)
        .filter(teachable)
    )


def _due_scheduled_words(
    user, language, teachable, existing_words, recent_meaning_ids, limit
):
    """Step 1: scheduled words due today."""
    query = BasicSRSchedule._scheduled_user_words_query(user, language).filter(
        BasicSRSchedule.next_practice_time < _get_end_of_today(), teachable
    )
    query = _exclude_already_used(query, existing_words, recent_meaning_ids)
    return (
        query.order_by(-Phrase.rank.desc(), BasicSRSchedule.cooling_interval.desc())
        .limit(limit)
        .all()
    )


def _other_scheduled_words(
    user, language, teachable, existing_words, recent_meaning_ids, limit
):
    """Step 2: scheduled words not yet due (accelerate learning)."""
    query = BasicSRSchedule._scheduled_user_words_query(user, language).filter(teachable)
    query = _exclude_already_used(query, existing_words, recent_meaning_ids)
    return query.order_by(-Phrase.rank.desc()).limit(limit).all()


def _unscheduled_words_if_room(
    user, language, teachable, existing_words, recent_meaning_ids, limit, log_enabled
):
    """Step 3: unscheduled words, capped by remaining schedule capacity."""
    from zeeguu.core.model.user_preference import UserPreference

    max_words = UserPreference.get_max_words_to_schedule(user)
    current_count = BasicSRSchedule.scheduled_user_words_count(user)
    room_available = max_words - current_count

    if room_available <= 0:
        if log_enabled:
            log(
                f"[select_words_for_audio_lesson] Schedule full ({current_count}/{max_words}), not adding unscheduled words"
            )
        return []

    from zeeguu.core.vocabulary_estimation import apply_reading_gate

    query = (
        _user_words_in_language_query(user, language, teachable)
        .filter(UserWord.learned_time == None)
        .filter(UserWord.fit_for_study == 1)
        .outerjoin(BasicSRSchedule, BasicSRSchedule.user_word_id == UserWord.id)
        .filter(BasicSRSchedule.id == None)
    )
    query = apply_reading_gate(query, user)
    query = _exclude_already_used(query, existing_words, recent_meaning_ids)
    # Negative desc for ascending order with NULLs last (lower rank = more common)
    words = query.order_by(-Phrase.rank.desc()).limit(min(room_available, limit)).all()

    if log_enabled and words:
        log(
            f"[select_words_for_audio_lesson] Added {len(words)} unscheduled words (schedule has room: {current_count}/{max_words})"
        )
    return words


def _recently_learned_words(
    user, language, teachable, existing_words, recent_meaning_ids, limit
):
    """Step 4: recently learned words (keep reinforcing)."""
    query = _user_words_in_language_query(user, language, teachable).filter(
        UserWord.learned_time != None
    )
    query = _exclude_already_used(query, existing_words, recent_meaning_ids)
    return query.order_by(UserWord.learned_time.desc()).limit(limit).all()


# How far back a wrong or helped answer marks a word as one the learner
# struggles with.
STRUGGLING_DAYS = 30


def is_struggle(outcome: str) -> bool:
    """Whether an exercise outcome shows the learner struggling with the word:
    wrong, the solution shown, or right only after a wrong try, a hint or the
    translation ("WC", "HC", "TC"). Not "C", nor an alternative word given
    unaided ("A"), nor too easy, Listened (an audio lesson, not an answer) or
    free-text feedback."""
    from zeeguu.core.model.exercise_outcome import ExerciseOutcome

    if outcome in ExerciseOutcome.wrong_outcomes:
        return True
    if outcome in ExerciseOutcome.correct_outcomes or outcome == ExerciseOutcome.ALTERNATIVE:
        return False
    return ExerciseOutcome.is_valid_attempt(outcome)


def _struggling_words(user, language, teachable, recent_meaning_ids, limit):
    """Step 0 under the "struggling" priority: scheduled words not yet learned
    with wrong or helped answers in the last STRUGGLING_DAYS days, the most
    such answers first, then the most recent."""
    from zeeguu.core.model.exercise import Exercise
    from zeeguu.core.model.exercise_outcome import ExerciseOutcome

    since = datetime.now() - timedelta(days=STRUGGLING_DAYS)
    rows = (
        db.session.query(Exercise.user_word_id, ExerciseOutcome.outcome, Exercise.time)
        .join(ExerciseOutcome, Exercise.outcome_id == ExerciseOutcome.id)
        .join(UserWord, Exercise.user_word_id == UserWord.id)
        .filter(UserWord.user_id == user.id)
        .filter(Exercise.time >= since)
        .all()
    )
    struggles = {}  # user_word_id -> (count, latest)
    for user_word_id, outcome, time in rows:
        if is_struggle(outcome):
            count, latest = struggles.get(user_word_id, (0, time))
            struggles[user_word_id] = (count + 1, max(latest, time))
    if not struggles:
        return []

    # Scheduled words only: a word off the schedule was parked there, e.g.
    # by give_slots_to_more_frequent_words for a more frequent one, and a
    # lesson would not schedule it again while the schedule is full.
    query = (
        BasicSRSchedule._scheduled_user_words_query(user, language)
        .filter(teachable)
        .filter(UserWord.id.in_(list(struggles)))
        .filter(UserWord.learned_time == None)
    )
    query = _exclude_already_used(query, (), recent_meaning_ids)
    words = query.all()
    words.sort(key=lambda w: struggles[w.id], reverse=True)
    return words[:limit]


def _word_frequency_rank(user_word):
    from wordstats import Word

    origin = user_word.meaning.origin
    try:
        word_stats = Word.stats(origin.content, origin.language.code)
        return word_stats.rank if word_stats else _FALLBACK_WORD_RANK
    except Exception:
        return _FALLBACK_WORD_RANK


def _rank_by_frequency(words, limit):
    ranked = sorted(words, key=_word_frequency_rank)
    return ranked[:limit]


def select_words_for_audio_lesson(
    user: User,
    num_words: int = 3,
    language=None,
    log_enabled: bool = True,
    include_recently_learned: bool = True,
    return_unscheduled_info: bool = False,
    priority: str = "due",
    spares: int = 0,
):
    """
    Select words for an audio lesson. This is the centralized algorithm used by both
    the daily lesson generator and precomputation scripts.

    Strategy:
    0. With priority "struggling": words with recent wrong or helped answers
    1. Prioritize scheduled words due today (need practice)
    2. Fill with other scheduled words if needed (accelerate learning)
    3. If schedule not full, add unscheduled words (introduce new words)
    4. Fall back to recently learned words if still short (keep reinforcing)
    Always excludes words used in audio lessons within the last 14 days.

    Args:
        user: The user to select words for
        num_words: Number of words to select (default 3)
        language: Language to filter by (optional, defaults to user's learned language)
        log_enabled: Whether to enable logging (default True)
        include_recently_learned: Include recently learned words when needed (default True)
        return_unscheduled_info: If True, returns tuple (selected_words, unscheduled_words)
        priority: "struggling" or "due" (UserPreference.AUDIO_LESSON_WORD_PRIORITIES)
        spares: How many more words to select after the num_words, in priority
            order, to stand in for words the lesson check refuses

    Returns:
        List of UserWord objects: the num_words (fewer if not enough words
        available), commonest first, then the spares
        If return_unscheduled_info=True, returns tuple (selected_words, unscheduled_words)
    """
    if language is None:
        language = user.learned_language

    if log_enabled:
        log(
            f"[select_words_for_audio_lesson] Getting learning words for user {user.id} in {language.name}"
        )

    teachable = _teachable()
    unscheduled_word_ids = set()

    meanings_in_recent_lessons = get_meanings_already_in_audio_lessons(user, days=14)
    if log_enabled and meanings_in_recent_lessons:
        log(
            f"[select_words_for_audio_lesson] Excluding {len(meanings_in_recent_lessons)} meanings from recent lessons (last 14 days)"
        )

    wanted = num_words
    num_words = wanted + spares

    # Step 0: words the learner struggles with
    learning_words = []
    if priority == "struggling":
        learning_words = _struggling_words(
            user, language, teachable, meanings_in_recent_lessons, num_words
        )
        if log_enabled:
            log(
                f"[select_words_for_audio_lesson] Found {len(learning_words)} words the learner struggles with"
            )

    # Step 1: scheduled words due today
    if len(learning_words) < num_words:
        due = _due_scheduled_words(
            user,
            language,
            teachable,
            learning_words,
            meanings_in_recent_lessons,
            num_words - len(learning_words),
        )
        learning_words.extend(due)
        if log_enabled:
            log(
                f"[select_words_for_audio_lesson] Found {len(due)} scheduled words due today"
            )

    # Step 2: other scheduled words
    if len(learning_words) < num_words:
        more_words = _other_scheduled_words(
            user,
            language,
            teachable,
            learning_words,
            meanings_in_recent_lessons,
            num_words - len(learning_words),
        )
        learning_words.extend(more_words)
        if log_enabled:
            log(
                f"[select_words_for_audio_lesson] Added {len(more_words)} other scheduled words"
            )

    # Step 3: unscheduled words (only if schedule has room)
    if len(learning_words) < num_words:
        unscheduled_words = _unscheduled_words_if_room(
            user,
            language,
            teachable,
            learning_words,
            meanings_in_recent_lessons,
            num_words - len(learning_words),
            log_enabled,
        )
        learning_words.extend(unscheduled_words)
        unscheduled_word_ids.update(w.id for w in unscheduled_words)

    # Step 4: recently learned words
    if len(learning_words) < num_words and include_recently_learned:
        recently_learned = _recently_learned_words(
            user,
            language,
            teachable,
            learning_words,
            meanings_in_recent_lessons,
            num_words - len(learning_words),
        )
        learning_words.extend(recently_learned)
        if log_enabled and recently_learned:
            log(
                f"[select_words_for_audio_lesson] Added {len(recently_learned)} recently learned words"
            )

    if log_enabled:
        log(
            f"[select_words_for_audio_lesson] Found {len(learning_words)} words in user's learning queue"
        )

    # Which words make the lesson is the priority's; frequency only orders
    # them, commonest first. The spares stay behind, in priority order.
    selected_words = (
        _rank_by_frequency(learning_words[:wanted], wanted) + learning_words[wanted:]
    )

    if log_enabled:
        log(
            f"[select_words_for_audio_lesson] Available words after filtering: {len(learning_words)}"
        )
        log(
            f"[select_words_for_audio_lesson] Selected {len(selected_words)} words: {[w.meaning.origin.content for w in selected_words]}"
        )

    if return_unscheduled_info:
        unscheduled_selected = [
            w for w in selected_words if w.id in unscheduled_word_ids
        ]
        return selected_words, unscheduled_selected
    return selected_words
