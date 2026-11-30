"""Lifecycle operations for daily audio lessons: deletion, playback state, completion."""

import os

from zeeguu.config import ZEEGUU_DATA_FOLDER
from zeeguu.core.audio_lessons.lesson_queries import user_day_range_utc
from zeeguu.core.model import db, DailyAudioLesson
from zeeguu.logging import log


def delete_todays_lesson_for_user(user, timezone_offset=0, *, data_folder=None):
    """Delete today's daily audio lesson for a user."""
    folder = ZEEGUU_DATA_FOLDER if data_folder is None else data_folder
    start_of_today_utc, end_of_today_utc = user_day_range_utc(timezone_offset)

    lesson = (
        DailyAudioLesson.query.filter_by(
            user_id=user.id, language_id=user.learned_language.id
        )
        .filter(DailyAudioLesson.created_at >= start_of_today_utc)
        .filter(DailyAudioLesson.created_at <= end_of_today_utc)
        .order_by(DailyAudioLesson.id.desc())
        .first()
    )

    if not lesson:
        # Stays a 200: clients that don't send lesson_id treat this as "clear
        # the way" before regenerating, and a 404 would block that.
        return {"message": "No lesson found for today to delete"}

    return _delete_lesson(lesson, user, folder)


def delete_lesson_for_user(user, lesson_id, *, data_folder=None):
    """
    Delete one of the user's own daily audio lessons by id.

    The app can show a lesson from an earlier day (the paused one waiting to
    be listened to), which the today-only lookup above never finds -- so the
    client names the lesson it is actually showing.
    """
    folder = ZEEGUU_DATA_FOLDER if data_folder is None else data_folder
    lesson = DailyAudioLesson.query.filter_by(id=lesson_id, user_id=user.id).first()
    if not lesson:
        return {"error": "Lesson not found", "status_code": 404}

    return _delete_lesson(lesson, user, folder)


def _delete_lesson(lesson, user, data_folder):
    """Remove a lesson's record and audio file, plus any dialogue only it used."""
    from zeeguu.core.model.daily_audio_lesson_segment import DailyAudioLessonSegment

    lesson_id = lesson.id
    try:
        # Delete its audio files if they exist: the lesson's, and its own
        # copy of its dialogue's (dialogue_tuning)
        for relative in lesson.own_audio_file_paths:
            audio_path = data_folder + relative
            if os.path.exists(audio_path):
                os.remove(audio_path)
                log(f"Deleted audio file: {audio_path}")

        # Dialogues are a cache shared across users, and deleting one
        # cascades to every segment that uses it -- i.e. it would cut a
        # piece out of someone else's lesson. Only delete a dialogue (and
        # its audio) when no other lesson references it.
        for segment in lesson.segments:
            dialogue = segment.audio_lesson_dialogue
            if not dialogue:
                continue
            used_elsewhere = (
                DailyAudioLessonSegment.query.filter(
                    DailyAudioLessonSegment.audio_lesson_dialogue_id == dialogue.id,
                    DailyAudioLessonSegment.daily_audio_lesson_id != lesson_id,
                ).first()
                is not None
            )
            if used_elsewhere:
                continue
            teacher_code = (
                dialogue.teacher_language.code if dialogue.teacher_language else "en"
            )
            dialogue_audio = os.path.join(
                data_folder, "audio", "lessons", f"dialogue-{dialogue.id}-{teacher_code}.mp3"
            )
            if os.path.exists(dialogue_audio):
                os.remove(dialogue_audio)
            _delete_challenges_and_reviews(dialogue.id)
            db.session.delete(dialogue)

        db.session.delete(lesson)
        db.session.commit()

        log(f"Deleted lesson {lesson_id} for user {user.id}")
        return {
            "message": f"Lesson (ID: {lesson_id}) has been deleted successfully"
        }

    except Exception as e:
        db.session.rollback()
        log(f"Error deleting lesson {lesson_id} for user {user.id}: {str(e)}")
        return {
            "error": f"Failed to delete lesson: {str(e)}",
            "status_code": 500,
        }


def _delete_challenges_and_reviews(dialogue_id):
    """
    What an A0 dialogue left for the review, before the dialogue is deleted:
    the reviews it made, the reviews of its challenges by other lessons, and
    its challenges. Their foreign keys would refuse the delete (MySQL 1451).
    """
    from zeeguu.core.model.audio_challenge import AudioChallenge
    from zeeguu.core.model.audio_lesson_review import AudioLessonReview

    challenge_ids = [c.id for c in AudioChallenge.query.filter_by(dialogue_id=dialogue_id)]
    AudioLessonReview.query.filter(
        (AudioLessonReview.dialogue_id == dialogue_id)
        | (AudioLessonReview.challenge_id.in_(challenge_ids))
    ).delete(synchronize_session=False)
    AudioChallenge.query.filter_by(dialogue_id=dialogue_id).delete(synchronize_session=False)


def update_lesson_state_for_user(user, lesson_id, state_data):
    """
    Update the playback state of a daily audio lesson for a user.

    state_data keys:
        - action: 'play', 'pause', 'complete', 'resume'
        - position_seconds: Current playback position (for pause)
    """
    try:
        lesson = DailyAudioLesson.query.filter_by(
            id=lesson_id, user_id=user.id
        ).first()

        if not lesson:
            return {"error": "Lesson not found", "status_code": 404}

        action = state_data.get("action")
        # Coerce defensively: the value comes straight from client JSON, so
        # null / a string / a float / a negative all reach here. `.get(_, 0)`
        # only covers a MISSING key, not an explicit null — without this an
        # explicit null would make `pause_at` do `None > duration` → TypeError
        # → 500, and a negative would corrupt is_paused / the resume counter.
        try:
            position_seconds = max(0, int(state_data.get("position_seconds") or 0))
        except (TypeError, ValueError):
            position_seconds = 0

        if action == "pause":
            lesson.pause_at(position_seconds)

        elif action == "resume":
            # Resume from pause or start a new play. Completion is sticky
            # — replaying a completed lesson does NOT clear last_completed_at,
            # only bumps the listen counter so we can show how many times
            # the user has come back to it.
            if lesson.pause_position_seconds < 1:
                lesson.listened_count += 1

        elif action == "complete":
            lesson.mark_completed()

            if lesson.listened_count == 1:
                _progress_words_from_completed_lesson(lesson, user)

            _send_lesson_completion_notification(lesson, user)

            from zeeguu.core import events
            events.audio_lesson_completed.send(None, user_id=user.id, db_session=db.session)

        else:
            return {
                "error": f"Invalid action: {action}. Must be 'play', 'pause', 'resume', or 'complete'",
                "status_code": 400,
            }

        db.session.commit()

        # After the commit: the words of a lesson that was not recorded as
        # completed must not go on the study list. On every completion, not
        # only the first: the job does each lesson once, and catches up on
        # earlier ones whose run failed.
        if action == "complete":
            _schedule_words_taught_to_say(lesson, user)

        return {
            "message": "Lesson state updated successfully",
            "lesson_id": lesson.id,
            "action": action,
            "is_completed": lesson.is_completed,
            "is_paused": lesson.is_paused,
            "listened_count": lesson.listened_count,
            "pause_position_seconds": lesson.pause_position_seconds,
        }

    except Exception as e:
        db.session.rollback()
        log(
            f"Error updating lesson state for user {user.id}, lesson {lesson_id}: {str(e)}"
        )
        return {
            "error": f"Failed to update lesson state: {str(e)}",
            "status_code": 500,
        }


def _schedule_words_taught_to_say(lesson, user):
    """
    After a lesson built on the learner's history (A0) is heard to the end,
    the words it taught them to say go on their study list (once per
    lesson; see lesson_words.schedule_words_after_lesson) -- in the
    background (a model call takes seconds), and never in the way of the
    lesson being marked complete.
    """
    from zeeguu.api.utils.background import run_in_background
    from zeeguu.core.audio_lessons.lesson_words import schedule_words_after_lesson

    if any(
        segment.audio_lesson_dialogue is not None
        and segment.audio_lesson_dialogue.builds_on_history
        for segment in lesson.segments
    ):
        try:
            run_in_background(schedule_words_after_lesson, user.id, lesson.id)
        except Exception as e:
            log(f"[schedule_words_taught_to_say] lesson {lesson.id}: {e}")


def _progress_words_from_completed_lesson(lesson, user):
    """Progress words when an audio lesson is completed."""
    from zeeguu.core.model.user_word import UserWord
    from zeeguu.core.model.exercise_source import ExerciseSource
    from zeeguu.core.model.exercise_outcome import ExerciseOutcome

    try:
        audio_lesson_source = ExerciseSource.find_or_create(
            db.session, "DAILY_AUDIO_LESSON"
        )

        # Progress each word in the lesson (meaning lessons only;
        # dialogue lessons are topic immersion and don't track specific words)
        for segment in lesson.segments:
            if (
                segment.segment_type == "meaning_lesson"
                and segment.audio_lesson_meaning
            ):
                meaning = segment.audio_lesson_meaning.meaning
                user_word = UserWord.find_or_create(db.session, user, meaning)

                user_word.report_exercise_outcome(
                    db.session,
                    audio_lesson_source,
                    ExerciseOutcome.LISTENED,
                    0,
                    None,
                    f"Audio lesson completion for lesson {lesson.id}",
                )

                log(
                    f"[audio_lesson_completion] Progressed word: {meaning.origin.content}"
                )

        log(
            f"[audio_lesson_completion] Successfully progressed words for lesson {lesson.id}"
        )

    except Exception as e:
        # Don't fail lesson completion if word progression fails
        log(
            f"[audio_lesson_completion] Error progressing words for lesson {lesson.id}: {str(e)}"
        )
        from sentry_sdk import capture_exception

        capture_exception(e)


def _send_lesson_completion_notification(lesson, user):
    """Send email notification when a user completes an audio lesson."""
    try:
        from zeeguu.core.emailer.zeeguu_mailer import ZeeguuMailer
        from flask import current_app

        lesson_words = []
        for segment in lesson.segments:
            if (
                segment.segment_type == "meaning_lesson"
                and segment.audio_lesson_meaning
            ):
                meaning = segment.audio_lesson_meaning.meaning
                lesson_words.append(
                    f"{meaning.origin.content} → {meaning.translation.content}"
                )

        subject = f"🎧 Audio Lesson Completed - {user.name}"
        completion_time = (
            lesson.last_completed_at.strftime("%Y-%m-%d %H:%M:%S")
            if lesson.last_completed_at
            else "Unknown"
        )
        words_block = "\n".join("• " + word for word in lesson_words)
        was_paused = "Yes" if lesson.last_paused_at else "No"

        body = f"""User Completed Audio Lesson

User: {user.name} ({user.email})
User ID: {user.id}
Lesson ID: {lesson.id}
Language: {lesson.language.name}
Completion Time: {completion_time}
Duration: {lesson.duration_seconds}s
Words Practiced: {len(lesson_words)}

Words in Lesson:
{words_block}

Lesson Stats:
- Times listened: {lesson.listened_count}
- Was paused: {was_paused}

View lesson: https://www.zeeguu.org/audio_lessons/{lesson.id}

---
Generated by Zeeguu Audio Lesson System
"""

        to_email = current_app.config.get(
            "LESSON_COMPLETION_EMAIL", current_app.config.get("SMTP_EMAIL")
        )

        if to_email:
            mailer = ZeeguuMailer(subject, body, to_email)
            mailer.send()
            log(
                f"[lesson_completion] Sent completion notification for lesson {lesson.id}"
            )

    except Exception as e:
        # Don't fail lesson completion if email fails
        log(f"[lesson_completion] Failed to send email notification: {str(e)}")
        from sentry_sdk import capture_exception

        capture_exception(e)
