"""
Regenerating today's daily lesson after the learner changes its settings.

A lesson keeps the settings it was made with (DailyAudioLesson.made_with).
When the learner changes any of them, today's lesson no longer matches, and
they may have it made again, once a day: at most MAX_LESSONS_PER_DAY lessons
per learner and language per day, the first one (made by the nightly job or
on request) and one regeneration. LLM and TTS costs stay predictable that way.

The limit is checked in DailyLessonGenerator.prepare_lesson_generation, which
every path that makes a lesson goes through (the generate endpoint, the
nightly job), so no caller can get around it. It counts the lessons saved
today, those replaced by a regeneration included (they are kept, hidden, for
that), so a generation that fails counts for nothing: it saves no lesson.

The one way around it is deleting a lesson (More > Delete), which removes its
row; that endpoint has its own per-account rate limit.
"""

from datetime import datetime

from zeeguu.core.audio_lessons.lesson_queries import user_day_range_utc
from zeeguu.core.model import DailyAudioLesson, DailyAudioSubscription
from zeeguu.core.model.user_preference import UserPreference

MAX_LESSONS_PER_DAY = 2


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


def lessons_made_today(user, language, timezone_offset=0):
    """Lessons saved today in this language, replaced ones included."""
    start, end = user_day_range_utc(timezone_offset)
    return (
        DailyAudioLesson.query.filter_by(user_id=user.id, language_id=language.id)
        .filter(DailyAudioLesson.created_at >= start)
        .filter(DailyAudioLesson.created_at <= end)
        .count()
    )


def regeneration_left(user, language, timezone_offset=0):
    return lessons_made_today(user, language, timezone_offset) < MAX_LESSONS_PER_DAY


def can_regenerate(lesson, user, language, timezone_offset=0):
    """Would asking for today's lesson again make a new one? Only when the
    settings changed since it was made and the day's regeneration is left."""
    return settings_changed(lesson, wanted_settings(user, language, lesson)) and regeneration_left(
        user, language, timezone_offset
    )


def retire_replaced_lesson(user, lesson_id):
    """Today's lesson, once a regeneration is saved in its place: hidden from
    today and from history if the learner had not heard any of it (they never
    saw it), left as it is if they had (it stays in history, to finish). Kept
    in the table either way, so it still counts towards the day's limit.
    Called in the new lesson's transaction, so it happens only if that is
    saved, and looks at the lesson as it is then, not as it was when the
    regeneration was asked for."""
    lesson = DailyAudioLesson.query.get(lesson_id)
    if lesson is not None and lesson.user_id == user.id and not lesson.was_started:
        lesson.replaced_at = datetime.utcnow()
