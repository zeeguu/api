"""Feedback recording and tuning adjustments for daily audio lessons."""

from sqlalchemy.exc import IntegrityError

from zeeguu.core.audio_lessons import lesson_tuning
from zeeguu.core.model import db, DailyAudioLesson
from zeeguu.core.model.audio_lesson_feedback import AudioLessonFeedback
from zeeguu.core.model.daily_audio_subscription import DailyAudioSubscription
from zeeguu.core.model.user_preference import UserPreference


def record_lesson_feedback(user, lesson_id, aspect, value):
    """
    Record what the learner said about a lesson that takes feedback
    (AudioLessonFeedback, DailyAudioLesson.takes_feedback).

    Pace and repetition tune their next lessons, A0 or above (lesson_tuning.py);
    length, their next A0 lessons. A situation moves the daily lessons: one of the
    lesson's next_situations becomes the subscription's subject, and "stay"
    puts back this lesson's own, undoing an earlier choice.
    """
    lesson = DailyAudioLesson.query.filter_by(id=lesson_id, user_id=user.id).first()
    if not lesson:
        return {"error": "Lesson not found", "status_code": 404}
    if not lesson_tuning.is_valid(aspect, value, lesson):
        return {"error": f"Invalid feedback: {aspect}={value}", "status_code": 400}
    # Recorded on a lesson that cannot be tuned, an answer would still move
    # the learner's next lessons (tuning_for reads them all) while the box
    # said nothing of the kind. Length is a setting of A0 lessons only.
    if not lesson.takes_feedback or (aspect == "length" and not lesson.builds_on_history):
        return {"error": "This lesson takes no feedback", "status_code": 400}

    def record():
        # Length answers come only from apps from before the length slider
        # (web#1405). Moved before storing: the default counts stored ones.
        if aspect == "length":
            _move_lesson_minutes(user, lesson, value)
        if aspect == "pace":
            _move_answer_time(user, lesson, value)
        if aspect == "repetition":
            _move_repetition(user, lesson, value)
        AudioLessonFeedback.set(user, lesson, aspect, value)
        if aspect == lesson_tuning.SITUATION:
            _move_daily_situation(user, lesson, value)

    record()
    try:
        db.session.commit()
    except IntegrityError:
        # Two taps at once: the other request created the row first. Ours
        # is the later answer, so all of it is done again, into that row.
        db.session.rollback()
        record()
        db.session.commit()

    a0 = lesson_tuning.learner_is_a0(user)
    return {
        "lesson_id": lesson.id,
        "feedback": AudioLessonFeedback.for_lesson(lesson),
        # What the next lessons will be written for, shown with the answer.
        "lesson_minutes": lesson_tuning.lesson_minutes_for(user, lesson.language),
        "answer_time": lesson_tuning.answer_time_for(user, lesson.language),
        # Counted at the learner's level, which their next lessons are at
        "repetition": lesson_tuning.repetition_for(user, lesson.language, a0),
        # The same in seconds and times, for the box to say after an answer
        "next_lesson": lesson_tuning.next_lesson_summary(user, lesson.language, a0),
    }


def _move_lesson_minutes(user, lesson, value):
    """
    "Too short" / "too long" set the learner's lesson length
    (UserPreference.AUDIO_LESSON_MINUTES) a step from the length this
    lesson was written for: answered on two lessons of 10 minutes, "too
    short" asks for 15, not 20, and changing the answer on one lesson
    moves from the same place. A lesson from before the length was stored
    moves from the current setting.
    """
    minutes = None
    for segment in lesson.segments:
        dialogue = segment.audio_lesson_dialogue
        if dialogue is not None and dialogue.tuning:
            minutes = dialogue.tuning.get("minutes") or minutes
    if minutes is None:
        minutes = lesson_tuning.lesson_minutes_for(user, lesson.language)
    UserPreference.set_audio_lesson_minutes(
        db.session, user, lesson_tuning.lesson_minutes_after(minutes, value)
    )


def _move_answer_time(user, lesson, value):
    """
    "Too fast" / "too slow" set the learner's time to answer
    (UserPreference.AUDIO_LESSON_ANSWER_TIME) a step from the pace this
    lesson was said at, as length answers move the length: changing the
    answer on one lesson moves from the same place. The pace it was said
    at: the learner's, for shared dialogues and word lessons said at it
    (dialogue_tuning), an A0 dialogue's (its tuning), the default for a
    shared dialogue or marked word lesson said as it is; for a lesson from
    before any of those, the current setting.
    """
    pace = _level_said_at(lesson, "pace")
    if pace is None:
        pace = -lesson_tuning.answer_time_for(user, lesson.language)
    UserPreference.set_audio_lesson_answer_time(
        db.session, user, lesson_tuning.answer_time_after(pace, value)
    )


def _move_repetition(user, lesson, value):
    """
    "Too little" / "too much" set the learner's repetition
    (UserPreference.AUDIO_LESSON_REPETITION) a step from the repetition
    this lesson was said with, as pace answers move the time to answer.
    """
    a0 = lesson_tuning.learner_is_a0(user)
    repetition = _level_said_at(lesson, "repetition")
    if repetition is None:
        repetition = -lesson_tuning.repetition_for(user, lesson.language, a0)
    UserPreference.set_audio_lesson_repetition(
        db.session, user, lesson_tuning.repetition_after(repetition, value, a0)
    )


def _level_said_at(lesson, aspect):
    """The tuning level of `aspect` ("pace", "repetition") this lesson was
    said with: the learner's, for shared dialogues and word lessons said at
    it (dialogue_tuning), an A0 dialogue's (its tuning), the default for a
    shared dialogue or marked word lesson said as it is; None for a lesson
    from before any of those."""
    if lesson.dialogue_tuning:
        return lesson.dialogue_tuning.get(aspect, 0)
    level = None
    a0 = None  # looked up once, for the first marked word lesson
    for segment in lesson.segments:
        meaning = segment.audio_lesson_meaning
        if meaning is not None and meaning.marked_script:
            if a0 is None:
                a0 = lesson_tuning.learner_is_a0(lesson.user)
        if meaning is not None and meaning.marked_script and not a0:
            # A word lesson said as it is: the default. Not for an A0
            # learner, whose settings count in steps word lessons do not have
            # (_say_at_learners_pace): None, so they move from where they are
            level = 0
        dialogue = segment.audio_lesson_dialogue
        if dialogue is None:
            continue
        if dialogue.builds_on_history and dialogue.tuning and aspect in dialogue.tuning:
            level = dialogue.tuning[aspect]
        elif not dialogue.builds_on_history and dialogue.marked_script:
            level = 0
    return level


def _move_daily_situation(user, lesson, value):
    """
    Set the daily lessons' subject from a situation answer on `lesson`.

    Only while the subscription is still where this lesson left it: on the
    latest lesson, or on an earlier one in the same situation (the learner
    finishes yesterday's lesson after today's was made). Once the learner
    has moved on, an answer on an older lesson ("stay" on one still waiting
    to be heard) would undo that move, so it changes nothing.

    Only the subject changes: not configure(), which also turns the lessons
    back on for a learner who turned them off.
    """
    subscription = DailyAudioSubscription.find(user, lesson.language)
    if not subscription:
        return
    own_subject = lesson.raw_suggestion or lesson.canonical_suggestion
    latest = DailyAudioLesson.latest_for_language(user, lesson.language_id)
    is_latest = latest is not None and latest.id == lesson.id
    if not is_latest and subscription.raw_suggestion != own_subject:
        return
    if value != lesson_tuning.STAY:
        subscription.lesson_type = "situation"
        subscription.raw_suggestion = value
    elif own_subject:
        subscription.lesson_type = lesson.lesson_type or "situation"
        subscription.raw_suggestion = own_subject
