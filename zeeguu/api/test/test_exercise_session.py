import json
import time

from fixtures import (
    logged_in_client as client,
    add_one_bookmark,
    add_context_types,
    add_source_types,
)
from zeeguu.core.model import User, UserExerciseSession
from zeeguu.core.test.mocking_the_web import URL_SPIEGEL_VENEZUELA


def test_start_new_exercise_session(client):
    new_exercise_session = client.post("/exercise_session_start")
    assert new_exercise_session
    assert new_exercise_session["id"]


def test_exercise_session_captures_language_at_start(client):
    """Streak attribution must survive a later learned_language toggle, so
    the session captures the user's language at creation time."""
    session_id = client.post("/exercise_session_start")["id"]

    session = UserExerciseSession.find_by_id(session_id)
    user = User.find(client.email)
    assert session.language_id == user.learned_language_id


def test_add_exercise_to_session(client):
    add_context_types()
    add_source_types()
    bookmark_id = add_one_bookmark(client)
    session_id = client.post("/exercise_session_start")["id"]

    assert bookmark_id

    # Get the user_word_id from the bookmark
    from zeeguu.core.model.bookmark import Bookmark
    bookmark = Bookmark.find(bookmark_id)
    user_word_id = bookmark.user_word_id

    data = dict(
        outcome=1,
        source=1,
        solving_speed=100,
        user_word_id=user_word_id,
        other_feedback=1,
        session_id=session_id,
    )
    new_exercise = client.post("/report_exercise_outcome", data=data)
    assert b"OK" == new_exercise

    client.post("/exercise_session_update", data=dict(id=1, duration=2000))

    session_info = client.get(f"/exercise_session_info/{session_id}")
    assert session_info["duration"] == 2000


def test_practice_count_matches_practice_list(client):
    """The badge count is the length of the list the exercises get."""
    add_context_types()
    add_source_types()
    add_one_bookmark(client)

    words = client.get("/user_words_recommended_for_practice")
    count = client.get("/count_of_user_words_recommended_for_practice")
    assert count == len(words) >= 1


def _report(client, **extra):
    add_context_types()
    add_source_types()
    bookmark_id = add_one_bookmark(client)
    from zeeguu.core.model.bookmark import Bookmark

    data = dict(
        outcome="WWC",
        source=1,
        solving_speed=100,
        user_word_id=Bookmark.find(bookmark_id).user_word_id,
        session_id=client.post("/exercise_session_start")["id"],
        **extra,
    )
    return client.post("/report_exercise_outcome", data=data)


def test_wrong_answers_are_stored_in_order(client):
    from zeeguu.core.model import Exercise

    result = _report(client, wrong_answers=json.dumps(["feel sad", "  ", " unhappy "]))

    assert result == b"OK"
    exercise = Exercise.query.one()
    assert [(w.attempt_i, w.answer) for w in exercise.wrong_answers] == [
        (0, "feel sad"),
        (1, "unhappy"),
    ]


def test_malformed_wrong_answers_still_record_the_outcome(client):
    from zeeguu.core.model import Exercise, ExerciseWrongAnswer

    result = _report(client, wrong_answers="feel sad")

    assert result == b"OK"
    assert Exercise.query.count() == 1
    assert ExerciseWrongAnswer.query.count() == 0


def test_wrong_answers_are_capped(client):
    from zeeguu.core.model import ExerciseWrongAnswer

    _report(client, wrong_answers=json.dumps(["x" * 300] * 30))

    answers = ExerciseWrongAnswer.query.all()
    assert len(answers) == ExerciseWrongAnswer.MAX_PER_EXERCISE
    assert all(len(a.answer) == ExerciseWrongAnswer.MAX_LENGTH for a in answers)


def test_outcome_without_session_id_is_still_recorded(client):
    """An empty session_id (the web client posts "session_id=" before it has
    an exercise session) used to 500 and lose the answer."""
    from zeeguu.core.model.bookmark import Bookmark
    from zeeguu.core.model.exercise import Exercise

    add_context_types()
    add_source_types()
    user_word_id = Bookmark.find(add_one_bookmark(client)).user_word_id

    for session_id in ["", None]:
        data = dict(
            outcome="Correct",
            source="Recognize_L1W_in_L2T",
            solving_speed=100,
            user_word_id=user_word_id,
        )
        if session_id is not None:
            data["session_id"] = session_id
        assert b"OK" == client.post("/report_exercise_outcome", data=data)

    exercises = Exercise.query.filter_by(user_word_id=user_word_id).all()
    assert len(exercises) == 2
    assert all(e.session_id is None for e in exercises)


def test_retry_outcome_records_exercise_without_advancing_schedule(client):
    """An in-session retry (is_retry=true) logs the attempt but does not undo
    the earlier miss or advance spaced repetition."""
    from zeeguu.core.model.bookmark import Bookmark
    from zeeguu.core.model.exercise import Exercise
    from zeeguu.core.word_scheduling.basicSR.basicSR import BasicSRSchedule

    add_context_types()
    add_source_types()
    bookmark = Bookmark.find(add_one_bookmark(client))
    user_word = bookmark.user_word
    session_id = client.post("/exercise_session_start")["id"]

    # First attempt: miss the word so SRS creates a schedule with 0 cooling & 30m cooldown.
    res = client.post(
        "/report_exercise_outcome",
        data=dict(
            outcome="W",
            source="Recognize_L1W_in_L2T",
            solving_speed=1500,
            user_word_id=user_word.id,
            session_id=session_id,
        ),
    )
    assert res == b"OK"
    schedule = BasicSRSchedule.find(user_word)
    assert schedule is not None
    cooling_after_miss = schedule.cooling_interval
    next_time_after_miss = schedule.next_practice_time
    consecutive_after_miss = schedule.consecutive_correct_answers
    fast_track_after_miss = schedule.fast_track
    level_after_miss = user_word.level

    # Quick retry a few cards later: learner gets it right, with is_retry=true.
    from unittest.mock import patch
    from zeeguu.core import events

    with patch.object(events.exercise_correct, "send") as mock_correct_event:
        res_retry = client.post(
            "/report_exercise_outcome",
            data=dict(
                outcome="C",
                source="Recognize_L1W_in_L2T",
                solving_speed=900,
                user_word_id=user_word.id,
                session_id=session_id,
                is_retry="true",
            ),
        )
    assert res_retry == b"OK"
    mock_correct_event.assert_not_called()

    # Both exercises are logged, but the schedule did not advance.
    exercises = Exercise.query.filter_by(user_word_id=user_word.id).all()
    assert [e.outcome.outcome for e in exercises] == ["W", "C"]
    schedule = BasicSRSchedule.find(user_word)
    assert schedule.cooling_interval == cooling_after_miss
    assert schedule.next_practice_time == next_time_after_miss
    assert schedule.consecutive_correct_answers == consecutive_after_miss
    assert schedule.fast_track == fast_track_after_miss
    assert user_word.level == level_after_miss
    assert user_word.learned_time is None


def test_retry_other_feedback_still_removes_word_from_practice(client):
    """Even on a retry card, 'I know this word' / 'Not worth learning' still
    removes the word from practice."""
    from zeeguu.core.model.bookmark import Bookmark
    from zeeguu.core.model.user_word import UserWord
    from zeeguu.core.word_scheduling.basicSR.basicSR import BasicSRSchedule

    add_context_types()
    add_source_types()
    bookmark = Bookmark.find(add_one_bookmark(client))
    user_word_id = bookmark.user_word_id
    session_id = client.post("/exercise_session_start")["id"]

    # Schedule the word first via a miss.
    client.post(
        "/report_exercise_outcome",
        data=dict(
            outcome="W",
            source="Recognize_L1W_in_L2T",
            solving_speed=1000,
            user_word_id=user_word_id,
            session_id=session_id,
        ),
    )
    assert BasicSRSchedule.find_by_user_word(UserWord.query.get(user_word_id)) is not None

    res = client.post(
        "/report_exercise_outcome",
        data=dict(
            outcome="other_feedback",
            other_feedback="i_know_this",
            source="Recognize_L1W_in_L2T",
            solving_speed=0,
            user_word_id=user_word_id,
            session_id=session_id,
            is_retry="true",
        ),
    )
    assert res == b"OK"
    user_word = UserWord.query.get(user_word_id)
    assert user_word.fit_for_study == 0
    assert BasicSRSchedule.find_by_user_word(user_word) is None

