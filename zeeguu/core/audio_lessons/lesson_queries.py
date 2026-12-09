"""Read/query helpers and response formatters for daily audio lessons."""

import os
from datetime import datetime, timedelta, timezone

from zeeguu.config import ZEEGUU_DATA_FOLDER
from zeeguu.core.model import DailyAudioLesson, UserWord
from zeeguu.core.model.audio_lesson_feedback import AudioLessonFeedback
from zeeguu.core.model.daily_audio_subscription import DailyAudioSubscription
from zeeguu.logging import log


def user_day_range_utc(timezone_offset=0):
    """
    Get the start and end of today in the user's timezone, converted to UTC.

    Args:
        timezone_offset: Client's timezone offset in minutes from UTC

    Returns:
        tuple: (start_of_today_utc, end_of_today_utc)
    """
    user_timezone = timezone(timedelta(minutes=timezone_offset))
    now_user = datetime.now(user_timezone)
    today_user = now_user.date()
    start_of_today_user = datetime.combine(today_user, datetime.min.time())
    end_of_today_user = datetime.combine(today_user, datetime.max.time())

    start_of_today_utc = (
        start_of_today_user.replace(tzinfo=user_timezone)  # e.g. Jul 5, 01:00, CET
        .astimezone(timezone.utc)  # converts to Jul 4, 23:00, UTC
        .replace(tzinfo=None)  # naive UTC for DB comparison
    )
    end_of_today_utc = (
        end_of_today_user.replace(tzinfo=user_timezone)
        .astimezone(timezone.utc)
        .replace(tzinfo=None)
    )
    return start_of_today_utc, end_of_today_utc


def audio_path(lesson, data_folder=None):
    folder = ZEEGUU_DATA_FOLDER if data_folder is None else data_folder
    return os.path.join(folder, "audio", "daily_lessons", f"{lesson.id}.mp3")


def extract_segment_words(lesson, *, with_user_metadata):
    """Words list from meaning_lesson segments.

    with_user_metadata=True attaches the owner's UserWord state
    (used by the owner's own playback view); False returns just
    origin/translation strings (used by shared/public views).
    """
    words = []
    levels = {}
    for segment in lesson.segments:
        if not (segment.segment_type == "meaning_lesson" and segment.audio_lesson_meaning):
            continue
        meaning = segment.audio_lesson_meaning.meaning
        user_word = (
            UserWord.query.filter_by(
                user_id=lesson.user_id, meaning_id=meaning.id
            ).first()
            if with_user_metadata
            else None
        )
        if user_word:
            words.append(user_word.as_dictionary(learner_level=user_word.learner_level(levels)))
        else:
            # The owner's view renders each word with the web's <Word>,
            # which reads from/to; a word the owner no longer has would
            # otherwise crash the page.
            words.append({
                "origin": meaning.origin.content,
                "translation": meaning.translation.content,
                "from": meaning.origin.content,
                "to": meaning.translation.content,
            })
    return words


def situation_lesson_count(lesson):
    """Which lesson this is in the learner's current run in its situation:
    their lessons in this language up to this one, counted back until one
    is in another situation. Someone back in "grocery shopping" after two
    lessons at the bakery is at 1 again. None for a lesson without one."""
    if not lesson.canonical_suggestion:
        return None
    recent = (
        DailyAudioLesson.query.filter(
            DailyAudioLesson.user_id == lesson.user_id,
            DailyAudioLesson.language_id == lesson.language_id,
            DailyAudioLesson.id <= lesson.id,
        )
        .order_by(DailyAudioLesson.id.desc())
        .limit(100)
        .with_entities(DailyAudioLesson.canonical_suggestion)
        .all()
    )
    run = 0
    for (situation,) in recent:
        if situation != lesson.canonical_suggestion:
            break
        run += 1
    return run


def feedback_fields(lesson):
    """Only lessons that can be tuned take feedback (takes_feedback): the
    others are spared the queries on every poll of today's lesson. The app
    shows the feedback box on takes_feedback, and the lesson length, a
    setting of A0 lessons only, on builds_on_history."""
    if not lesson.takes_feedback:
        return {
            "takes_feedback": False,
            "builds_on_history": False,
            "feedback": {},
            "next_situations": [],
            "situation_lesson_count": None,
        }
    return {
        "takes_feedback": True,
        "builds_on_history": lesson.builds_on_history,
        "feedback": AudioLessonFeedback.for_lesson(lesson),
        "next_situations": next_situations_shown(lesson),
        "situation_lesson_count": situation_lesson_count(lesson),
    }


def next_situations_shown(lesson):
    """The lesson's next_situations, without the ones the learner removed from
    their past situations (HiddenAudioLessonSubject): the settings offer these
    too, and a removed one would come back every time they are opened."""
    from zeeguu.core.model.hidden_audio_lesson_subject import HiddenAudioLessonSubject

    if not lesson.next_situations or lesson.language is None:
        return lesson.next_situations or []
    hidden = HiddenAudioLessonSubject.hidden_for(lesson.user, lesson.language)
    return [s for s in lesson.next_situations if ("situation", s) not in hidden]


def format_lesson_response(lesson, data_folder=None):
    """Format a lesson into the standard (owner) response format."""
    if not os.path.exists(audio_path(lesson, data_folder)):
        return {"error": "Audio file not found for this lesson", "status_code": 404}

    return {
        "lesson_id": lesson.id,
        "share_uuid": lesson.share_uuid,
        "audio_url": f"/audio/daily_lessons/{lesson.id}.mp3",
        "duration_seconds": lesson.duration_seconds,
        "created_at": lesson.created_at.isoformat() if lesson.created_at else None,
        "words": extract_segment_words(lesson, with_user_metadata=True),
        "pause_position_seconds": lesson.pause_position_seconds,
        "max_position_seconds": lesson.max_position_seconds,
        "is_paused": lesson.is_paused,
        "is_completed": lesson.is_completed,
        "listened_count": lesson.listened_count,
        "canonical_suggestion": lesson.canonical_suggestion,
        "lesson_type": lesson.lesson_type,
        "language_code": lesson.language.code if lesson.language else None,
        "title": lesson.display_title(),
        "cefr_level": lesson.cefr_level(),
        # What the learner said about this lesson (AudioLessonFeedback),
        # and for A0 the situations they could move on to.
        **feedback_fields(lesson),
    }


def subscription_fields(user, timezone_offset, has_lesson_today, is_paused, language=None):
    """Daily-subscription state for the Today UI, layered on top of #643's
    engagement `paused` flag: whether the learner is subscribed/off, and the
    next lesson's date (None when off or paused waiting for engagement).

    `language` is the language to look up; defaults to user.learned_language."""
    if language is None:
        language = user.learned_language
    sub = DailyAudioSubscription.find(user, language)
    if sub is None:
        return {"subscription_status": "not_subscribed", "next_lesson_date": None}
    if not sub.enabled:
        return {"subscription_status": "off", "next_lesson_date": None}
    today_local = datetime.now(timezone(timedelta(minutes=timezone_offset))).date()
    next_date = sub.next_lesson_date(today_local, has_lesson_today, is_paused)
    return {
        "subscription_status": "active",
        "next_lesson_date": next_date.isoformat() if next_date else None,
    }


def get_shared_lesson_view(share_uuid, data_folder=None):
    """Public-safe view for share links: no owner playback state, no UserWord rows.
    Looked up by share_uuid (not integer id) to prevent enumeration."""
    lesson = DailyAudioLesson.query.filter_by(share_uuid=share_uuid).first()
    if not lesson:
        return {"error": "Lesson not found", "status_code": 404}
    if not os.path.exists(audio_path(lesson, data_folder)):
        return {"error": "Audio file not found for this lesson", "status_code": 404}

    return {
        "lesson_id": lesson.id,
        "audio_url": f"/audio/daily_lessons/{lesson.id}.mp3",
        "duration_seconds": lesson.duration_seconds,
        "created_at": lesson.created_at.isoformat() if lesson.created_at else None,
        "words": extract_segment_words(lesson, with_user_metadata=False),
        "canonical_suggestion": lesson.canonical_suggestion,
        "lesson_type": lesson.lesson_type,
        "language_code": lesson.language.code if lesson.language else None,
        "language_name": lesson.language.name if lesson.language else None,
        "title": lesson.display_title(),
        "cefr_level": lesson.cefr_level(),
    }


def get_daily_lesson_for_user(user, lesson_id=None, *, data_folder=None):
    """Get a daily audio lesson for a user (specific ID or most recent)."""
    if lesson_id:
        try:
            lesson_id = int(lesson_id)
            lesson = DailyAudioLesson.query.filter_by(
                id=lesson_id, user_id=user.id
            ).first()
        except ValueError:
            return {"error": "Invalid lesson_id parameter", "status_code": 400}
    else:
        lesson = (
            DailyAudioLesson.query.filter_by(
                user_id=user.id, language_id=user.learned_language.id
            )
            .order_by(DailyAudioLesson.id.desc())
            .first()
        )

    if not lesson:
        return {"error": "No daily lesson found", "status_code": 404}

    return format_lesson_response(lesson, data_folder)


def today_lesson_exists(user, timezone_offset=0):
    """Cheap existence check for today's lesson — no response formatting,
    word extraction, or filesystem stat. Used by the cron so it can skip a
    user without building (and discarding) a full lesson response."""
    start_of_today_utc, end_of_today_utc = user_day_range_utc(timezone_offset)
    return (
        DailyAudioLesson.query.with_entities(DailyAudioLesson.id)
        .filter_by(user_id=user.id, language_id=user.learned_language.id, replaced_at=None)
        .filter(DailyAudioLesson.created_at >= start_of_today_utc)
        .filter(DailyAudioLesson.created_at <= end_of_today_utc)
        .first()
        is not None
    )


def _subject(lesson_type, suggestion):
    return (lesson_type or "", (suggestion or "").strip().lower())


def todays_lesson(user, language, timezone_offset=0):
    """The lesson made today the learner is offered: the newest, leaving out
    any replaced by a regeneration before being heard. None if there is none."""
    start_of_today_utc, end_of_today_utc = user_day_range_utc(timezone_offset)
    return (
        DailyAudioLesson.query.filter_by(user_id=user.id, language_id=language.id, replaced_at=None)
        .filter(DailyAudioLesson.created_at >= start_of_today_utc)
        .filter(DailyAudioLesson.created_at <= end_of_today_utc)
        .order_by(DailyAudioLesson.id.desc())
        .first()
    )


def superseded_by_settings(lesson, user, language):
    """Has the learner chosen something else since this lesson was made, before
    hearing any of it? Then, for all practical purposes, there is no lesson for
    what they want: the app shows "make a lesson now" instead of it.

    A learner changed the topic and still got the lesson on the old one until
    the next day (Danish challenge, Nov 2026).

    Only for a waiting lesson from an earlier day: today's lesson stays after a
    change, and the learner may have it made again (lesson_settings).

    Only a lesson not started: at A0 the next situation is picked after a
    lesson, which changes the subscription for the next lesson, and the lesson
    just heard must not disappear then."""
    if lesson.was_started:
        return False
    sub = DailyAudioSubscription.find(user, language)
    if sub is None or not sub.enabled:
        return False
    wanted = _subject(sub.lesson_type, sub.raw_suggestion)
    made = _subject(lesson.lesson_type, lesson.raw_suggestion or lesson.canonical_suggestion)
    return wanted != made


def get_todays_lesson_for_user(
    user, timezone_offset=0, include_paused=False, language=None, *, data_folder=None
):
    """Get today's daily audio lesson for a user (or waiting paused lesson)."""
    if language is None:
        language = user.learned_language

    # Today's lesson stays after the learner changes its settings: the app
    # says the change applies from tomorrow, and offers to make it again while
    # the day's regeneration is left (can_regenerate below).
    lesson = todays_lesson(user, language, timezone_offset)

    if not lesson:
        # No lesson today. For the app view (include_paused), if the most
        # recent lesson wasn't engaged with (< halfway) generation is PAUSED
        # — surface that waiting lesson flagged `paused` so the app shows it
        # instead of making a new one. Generation callers pass the default
        # (today-only) so a paused older lesson never blocks on-demand
        # creation (e.g. change-topic / first day).
        if include_paused:
            paused = DailyAudioLesson.waiting_paused_for(user, language.id)
            if paused and not superseded_by_settings(paused, user, language):
                response = format_lesson_response(paused, data_folder)
                if response.get("lesson_id"):
                    response["paused"] = True
                    # Not today's: asking for a lesson makes today's anyway
                    response["can_regenerate"] = False
                    response.update(
                        subscription_fields(
                            user,
                            timezone_offset,
                            has_lesson_today=False,
                            is_paused=True,
                            language=language,
                        )
                    )
                    return response
        return {
            "lesson": None,
            "message": "No lesson generated yet today",
            **subscription_fields(
                user,
                timezone_offset,
                has_lesson_today=False,
                is_paused=False,
                language=language,
            ),
        }

    from zeeguu.core.audio_lessons import lesson_settings

    response = format_lesson_response(lesson, data_folder)
    if response.get("lesson_id"):
        response["can_regenerate"] = lesson_settings.can_regenerate(
            lesson, user, language, timezone_offset
        )
        response.update(
            subscription_fields(
                user,
                timezone_offset,
                has_lesson_today=True,
                is_paused=False,
                language=language,
            )
        )
    return response


def get_past_daily_lessons_for_user(
    user, limit=20, offset=0, timezone_offset=0, *, data_folder=None
):
    """Get past daily audio lessons for a user with pagination."""
    try:
        # Every lesson but today's: those of earlier days, and one of today's
        # that a regeneration replaced after the learner had started it (kept,
        # so they can finish it). One replaced before being heard is left out.
        language = user.learned_language
        query = DailyAudioLesson.query.filter_by(
            user_id=user.id, language_id=language.id, replaced_at=None
        )
        today = todays_lesson(user, language, timezone_offset)
        if today is not None:
            query = query.filter(DailyAudioLesson.id != today.id)
        else:
            start_of_today_utc, _ = user_day_range_utc(timezone_offset)
            query = query.filter(DailyAudioLesson.created_at < start_of_today_utc)

        total_count = query.count()

        lessons = (
            query.order_by(DailyAudioLesson.created_at.desc())
            .limit(limit)
            .offset(offset)
            .all()
        )

        lessons_data = []
        for lesson in lessons:
            audio_exists = os.path.exists(audio_path(lesson, data_folder))

            words = [
                {
                    "origin": segment.audio_lesson_meaning.meaning.origin.content,
                    "translation": segment.audio_lesson_meaning.meaning.translation.content,
                }
                for segment in lesson.segments
                if segment.segment_type == "meaning_lesson"
                and segment.audio_lesson_meaning
            ]

            lessons_data.append({
                "lesson_id": lesson.id,
                "share_uuid": lesson.share_uuid,
                "title": lesson.display_title(),
                "cefr_level": lesson.cefr_level(),
                "audio_url": (
                    f"/audio/daily_lessons/{lesson.id}.mp3" if audio_exists else None
                ),
                "audio_exists": audio_exists,
                "duration_seconds": lesson.duration_seconds,
                "created_at": (
                    lesson.created_at.isoformat() if lesson.created_at else None
                ),
                "last_completed_at": (
                    lesson.last_completed_at.isoformat()
                    if lesson.last_completed_at
                    else None
                ),
                "is_completed": lesson.is_completed,
                "words": words,
                "word_count": len(words),
                "pause_position_seconds": lesson.pause_position_seconds,
                "is_paused": lesson.is_paused,
                "listened_count": lesson.listened_count,
                "canonical_suggestion": lesson.canonical_suggestion,
                "lesson_type": lesson.lesson_type,
            })

        return {
            "lessons": lessons_data,
            "pagination": {
                "total": total_count,
                "limit": limit,
                "offset": offset,
                "has_more": offset + limit < total_count,
            },
        }

    except Exception as e:
        log(f"Error fetching past lessons for user {user.id}: {str(e)}")
        return {
            "error": f"Failed to fetch past lessons: {str(e)}",
            "status_code": 500,
        }
