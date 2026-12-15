"""
Regenerating today's daily lesson after the learner changes its settings.

A lesson keeps the settings it was made with (DailyAudioLesson.made_with).
When the learner changes any of them, today's lesson no longer matches, and
they may have it made again: at most MAX_REGENERATIONS_PER_DAY times a day,
per learner, whatever the language. LLM and TTS costs stay predictable that way.

The limit is counted in the log of lessons made (DailyLessonGeneration), one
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
from zeeguu.core.model.daily_lesson_generation import DailyLessonGeneration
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


def wanted_settings(user, language, lesson):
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


def regeneration_left(user, timezone_offset=0):
    """May the learner have one more lesson made today, in any language?"""
    start, end = user_day_range_utc(timezone_offset)
    return DailyLessonGeneration.regenerations(user, start, end) < MAX_REGENERATIONS_PER_DAY


def generation_kind(
    user, language, timezone_offset=0, *, replacing=False, nightly=False, first_lost=False
):
    """What making a lesson now would be (DailyLessonGeneration.kind): a
    regeneration when it replaces today's lesson or the language already had
    one made today; else the day's first, made at night or on request.
    first_lost: the day's first lesson was lost (its audio missing) and is
    made again, which is not the learner's doing, so no regeneration."""
    start, end = user_day_range_utc(timezone_offset)
    if replacing:
        return DailyLessonGeneration.REGENERATION
    if not first_lost and DailyLessonGeneration.made_in_language(user, language, start, end):
        return DailyLessonGeneration.REGENERATION
    return DailyLessonGeneration.NIGHTLY if nightly else DailyLessonGeneration.REQUESTED


def log_generation(user, lesson, kind):
    """Log a lesson made, in the transaction that saves it (lesson flushed)."""
    db.session.add(DailyLessonGeneration(user, lesson.language, lesson, kind))


def can_regenerate(lesson, user, language, timezone_offset=0):
    """Would asking for today's lesson again make a new one? Only when the
    settings changed since it was made and the day's regeneration is left."""
    return settings_changed(lesson, wanted_settings(user, language, lesson)) and regeneration_left(
        user, timezone_offset
    )


def delete_if_unheard(user, lesson_id):
    """Today's lesson, once a regeneration is saved in its place: deleted if
    the learner had not heard any of it (they never saw it), left as it is if
    they had (it stays in history, to finish). Its row in the log stays, so it
    still counts. Called after the new lesson is committed, so it happens only
    if that is saved, and looks at the lesson as it is then, not as it was
    when the regeneration was asked for."""
    from zeeguu.core.audio_lessons.lesson_lifecycle import delete_lesson_for_user

    lesson = DailyAudioLesson.query.filter_by(id=lesson_id, user_id=user.id).first()
    if lesson is None or lesson.was_started:
        return
    result = delete_lesson_for_user(user, lesson_id)
    if result.get("error"):
        # Then the learner has both of today's lessons: today's is the newest
        log(f"[delete_if_unheard] Could not delete replaced lesson {lesson_id}: {result['error']}")
