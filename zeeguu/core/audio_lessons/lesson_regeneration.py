"""
Regenerating today's daily lesson after the learner changes its settings.

A lesson keeps the settings it was made with (DailyAudioLesson.made_with).
When the learner changes any of them, today's lesson no longer matches, and
they may have it made again: at most MAX_REGENERATIONS_PER_DAY times a day,
per learner, whatever the language. LLM and TTS costs stay predictable that way.

The limit is counted in the log of lessons made (DailyLessonGenerationLog), one
row per lesson saved, in the transaction that saves it: a generation that
fails counts for nothing. A lesson in a language that already had one that
day is a regeneration, whether it replaces today's lesson or comes after the
day's lesson was deleted (More > Delete): deleting a lesson keeps its row in
the log, so it cannot reset the limit. The day's first lesson in each
language, made at night or on request, does not count.

The limit is checked in DailyLessonGenerator.prepare_lesson_generation, which
every path that makes a lesson goes through (the generate endpoint, the
nightly job), so no caller can get around it.
"""

from zeeguu.core.audio_lessons.lesson_queries import user_day_range_utc
from zeeguu.core.model import DailyAudioLesson, DailyAudioSubscription
from zeeguu.core.model.daily_lesson_generation_log import DailyLessonGenerationLog
from zeeguu.core.model.db import db
from zeeguu.core.model.user_preference import UserPreference
from zeeguu.logging import log

MAX_REGENERATIONS_PER_DAY = 1


def _subject(suggestion):
    return (suggestion or "").strip().lower()


def settings_for(user, language, lesson_type, suggestion):
    """The learner's settings that shape a lesson, as they are now, for a
    lesson of `lesson_type` about `suggestion` (the subject as the learner
    typed or chose it). Everything the Listen page lets them set: what the
    lesson is about, how it is said (pace), and for vocabulary lessons how
    many words and which; at A0 also who they speak as and how long."""
    from zeeguu.core.audio_lessons import lesson_tuning

    a0 = lesson_tuning.learner_is_a0(user)
    return {
        "lesson_type": lesson_type or "",
        "subject": _subject(suggestion),
        "answer_time": lesson_tuning.answer_time_for(user, language),
        "repetition": lesson_tuning.repetition_for(user, language, a0),
        "words": UserPreference.get_audio_lesson_words(user),
        "word_priority": UserPreference.get_audio_lesson_word_priority(user),
        "character": UserPreference.get_audio_lesson_character(user),
        "minutes": UserPreference.get_audio_lesson_minutes(user),
    }


def settings_now(user, language, lesson):
    """The settings a lesson for this learner would be made with now: the
    daily lesson's type and subject when they have them set up, else this
    lesson's own (a lesson made with Generate now, without daily lessons)."""
    sub = DailyAudioSubscription.find(user, language)
    if sub is not None and sub.lesson_type:
        return settings_for(user, language, sub.lesson_type, sub.raw_suggestion)
    return settings_for(
        user, language, lesson.lesson_type, lesson.raw_suggestion or lesson.canonical_suggestion
    )


def settings_changed(lesson, wanted):
    """Would a lesson made with `wanted` differ from this one? For a lesson
    made before made_with was kept, only its type and subject are known."""
    if lesson.made_with:
        return {k: lesson.made_with.get(k) for k in wanted} != wanted
    made = {
        "lesson_type": lesson.lesson_type or "",
        "subject": _subject(lesson.raw_suggestion or lesson.canonical_suggestion),
    }
    return {k: wanted[k] for k in made} != made


def has_regeneration_left(user, timezone_offset=0):
    """May the learner have one more lesson made today, in any language?"""
    start, end = user_day_range_utc(timezone_offset)
    return DailyLessonGenerationLog.regeneration_count(user, start, end) < MAX_REGENERATIONS_PER_DAY


def generation_kind(user, language, timezone_offset=0, *, nightly=False):
    """What making a lesson now would be (DailyLessonGenerationLog.kind): a
    regeneration when the language already had one made today (replaced
    now, or deleted); else the day's first, made at night or on request."""
    start, end = user_day_range_utc(timezone_offset)
    if DailyLessonGenerationLog.made_in_language(user, language, start, end):
        return DailyLessonGenerationLog.REGENERATION
    return DailyLessonGenerationLog.NIGHTLY if nightly else DailyLessonGenerationLog.REQUESTED


def log_generation(user, lesson, kind):
    """Log a lesson made, in the transaction that saves it (lesson flushed)."""
    db.session.add(DailyLessonGenerationLog(user, lesson.language, lesson, kind))


def can_regenerate(lesson, user, language, timezone_offset=0):
    """Would asking for today's lesson again make a new one? Only when the
    settings changed since it was made and the day's regeneration is left."""
    return settings_changed(lesson, settings_now(user, language, lesson)) and has_regeneration_left(
        user, timezone_offset
    )


def delete_if_unheard(user, lesson, data_folder=None):
    """Today's lesson, when a regeneration is about to be made in its place:
    deleted if the learner had not heard any of it (they gave it up unheard),
    left as it is if they had (it goes to history, to finish). Its row in the
    log stays, so it still counts. Should the regeneration then fail, it
    writes no row, so the learner may ask again."""
    from zeeguu.core.audio_lessons.lesson_lifecycle import delete_lesson_for_user

    if lesson.was_started:
        return
    result = delete_lesson_for_user(user, lesson.id, data_folder=data_folder)
    if result.get("error"):
        # Then the learner has both of today's lessons: today's is the newest
        log(f"[delete_if_unheard] Could not delete replaced lesson {lesson.id}: {result['error']}")
