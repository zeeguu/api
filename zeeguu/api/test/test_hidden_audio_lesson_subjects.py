"""
Removing a situation or topic from the learner's past ones in the daily
lessons settings: /hide_audio_lesson_subject, /unhide_audio_lesson_subject
(Undo), and choosing it again with /configure_daily_subscription. The old
/hide_audio_lesson_situation stays for the apps already installed.
"""

from zeeguu.api.test.fixtures import logged_in_client
from zeeguu.core.model.db import db
from zeeguu.api.test.test_audio_lesson_feedback import _lesson_for
from zeeguu.core.model import DailyAudioLesson, HiddenAudioLessonSubject, User


def _situations(client, lesson_type="situation"):
    response = client.client.get(client.append_session("/audio_lesson_situations"))
    return [r["raw_suggestion"] for r in response.json if r["lesson_type"] == lesson_type]


def _topic_lesson_for(email, topic):
    user = User.find(email)
    db.session.add(
        DailyAudioLesson(
            user=user, created_by="test", duration_seconds=300,
            raw_suggestion=topic, canonical_suggestion=topic, lesson_type="topic",
        )
    )
    db.session.commit()


def _post(client, endpoint, **data):
    return client.client.post(client.append_session(endpoint), json=data)


def test_a_hidden_situation_leaves_the_picker(logged_in_client):
    _lesson_for(logged_in_client.email, "grocery shopping")
    _lesson_for(logged_in_client.email, "at the bakery")

    response = _post(logged_in_client, "/hide_audio_lesson_subject", lesson_type="situation", raw_suggestion="at the bakery")

    assert response.status_code == 200
    assert _situations(logged_in_client) == ["grocery shopping"]


def test_hiding_keeps_the_lessons(logged_in_client):
    lesson = _lesson_for(logged_in_client.email, "at the bakery")

    _post(logged_in_client, "/hide_audio_lesson_subject", lesson_type="situation", raw_suggestion="at the bakery")

    assert DailyAudioLesson.query.get(lesson) is not None


def test_hiding_twice_is_one_row(logged_in_client):
    _lesson_for(logged_in_client.email, "at the bakery")

    _post(logged_in_client, "/hide_audio_lesson_subject", lesson_type="situation", raw_suggestion="at the bakery")
    response = _post(logged_in_client, "/hide_audio_lesson_subject", lesson_type="situation", raw_suggestion="at the bakery")

    assert response.status_code == 200
    assert HiddenAudioLessonSubject.query.count() == 1


def test_unhide_brings_it_back(logged_in_client):
    _lesson_for(logged_in_client.email, "at the bakery")
    _post(logged_in_client, "/hide_audio_lesson_subject", lesson_type="situation", raw_suggestion="at the bakery")

    response = _post(logged_in_client, "/unhide_audio_lesson_subject", lesson_type="situation", raw_suggestion="at the bakery")

    assert response.status_code == 200
    assert _situations(logged_in_client) == ["at the bakery"]


def test_unhiding_what_is_not_hidden_is_fine(logged_in_client):
    response = _post(logged_in_client, "/unhide_audio_lesson_subject", lesson_type="situation", raw_suggestion="at the bakery")

    assert response.status_code == 200


def test_hiding_is_per_language(logged_in_client):
    _lesson_for(logged_in_client.email, "at the bakery")
    learned = User.find(logged_in_client.email).learned_language.code
    other = "fr" if learned != "fr" else "de"

    _post(logged_in_client, "/hide_audio_lesson_subject", lesson_type="situation", raw_suggestion="at the bakery", language=other)

    assert _situations(logged_in_client) == ["at the bakery"]


def test_hide_needs_a_raw_suggestion_and_a_known_language(logged_in_client):
    assert _post(logged_in_client, "/hide_audio_lesson_subject", lesson_type="situation").status_code == 400
    assert _post(logged_in_client, "/hide_audio_lesson_subject", lesson_type="situation", raw_suggestion="  ").status_code == 400
    assert (
        _post(logged_in_client, "/hide_audio_lesson_subject", lesson_type="situation", raw_suggestion="x", language="xx").status_code
        == 400
    )


def test_configuring_a_hidden_situation_unhides_it(logged_in_client):
    _lesson_for(logged_in_client.email, "at the bakery")
    _post(logged_in_client, "/hide_audio_lesson_subject", lesson_type="situation", raw_suggestion="at the bakery")

    response = logged_in_client.client.post(
        logged_in_client.append_session("/configure_daily_subscription"),
        data={"lesson_type": "situation", "suggestion": "at the bakery"},
    )

    assert response.status_code == 200
    assert _situations(logged_in_client) == ["at the bakery"]


def test_configuring_another_situation_keeps_the_hidden_one_hidden(logged_in_client):
    _lesson_for(logged_in_client.email, "at the bakery")
    _post(logged_in_client, "/hide_audio_lesson_subject", lesson_type="situation", raw_suggestion="at the bakery")

    logged_in_client.client.post(
        logged_in_client.append_session("/configure_daily_subscription"),
        data={"lesson_type": "situation", "suggestion": "grocery shopping"},
    )

    assert _situations(logged_in_client) == []


def test_the_situations_keep_their_shape(logged_in_client):
    """Installed apps read /audio_lesson_situations: hiding only removes entries."""
    _lesson_for(logged_in_client.email, "grocery shopping")
    _lesson_for(logged_in_client.email, "at the bakery")
    _post(logged_in_client, "/hide_audio_lesson_subject", lesson_type="situation", raw_suggestion="at the bakery")

    response = logged_in_client.client.get(logged_in_client.append_session("/audio_lesson_situations"))

    assert set(response.json[0]) == {
        "raw_suggestion", "canonical_suggestion", "lesson_type", "lessons", "last_lesson_at",
    }


def test_a_hidden_situation_is_not_suggested_after_a_lesson(logged_in_client):
    """The picker offers the lesson's next_situations too: a removed one would
    come back every time the dialog opens."""
    from zeeguu.core.audio_lessons.lesson_queries import feedback_fields

    lesson = _lesson_for(logged_in_client.email, "grocery shopping")  # suggests the bakery, the time, the bus

    _post(logged_in_client, "/hide_audio_lesson_subject", lesson_type="situation", raw_suggestion="at the bakery")

    assert feedback_fields(DailyAudioLesson.query.get(lesson))["next_situations"] == [
        "asking the time", "taking the bus",
    ]


def test_hiding_a_topic_leaves_the_situation_with_the_same_wording(logged_in_client):
    _lesson_for(logged_in_client.email, "travel")
    _topic_lesson_for(logged_in_client.email, "travel")

    _post(logged_in_client, "/hide_audio_lesson_subject", lesson_type="topic", raw_suggestion="travel")

    assert _situations(logged_in_client, "topic") == []
    assert _situations(logged_in_client, "situation") == ["travel"]


def test_configuring_a_topic_unhides_only_the_topic(logged_in_client):
    _lesson_for(logged_in_client.email, "travel")
    _topic_lesson_for(logged_in_client.email, "travel")
    _post(logged_in_client, "/hide_audio_lesson_subject", lesson_type="topic", raw_suggestion="travel")
    _post(logged_in_client, "/hide_audio_lesson_subject", lesson_type="situation", raw_suggestion="travel")

    logged_in_client.client.post(
        logged_in_client.append_session("/configure_daily_subscription"),
        data={"lesson_type": "topic", "suggestion": "travel"},
    )

    assert _situations(logged_in_client, "topic") == ["travel"]
    assert _situations(logged_in_client, "situation") == []


def test_hide_needs_a_lesson_type_with_a_subject(logged_in_client):
    assert _post(logged_in_client, "/hide_audio_lesson_subject", raw_suggestion="x").status_code == 400
    assert (
        _post(logged_in_client, "/hide_audio_lesson_subject", raw_suggestion="x", lesson_type="three_words_lesson").status_code
        == 400
    )


def test_the_old_endpoint_without_a_type_hides_both(logged_in_client):
    """The installed apps send no lesson_type: as before, the wording goes from both lists."""
    _lesson_for(logged_in_client.email, "travel")
    _topic_lesson_for(logged_in_client.email, "travel")

    response = _post(logged_in_client, "/hide_audio_lesson_situation", raw_suggestion="travel")

    assert response.status_code == 200
    assert _situations(logged_in_client, "topic") == []
    assert _situations(logged_in_client, "situation") == []
    _post(logged_in_client, "/unhide_audio_lesson_situation", raw_suggestion="travel")
    assert _situations(logged_in_client, "topic") == ["travel"]
    assert _situations(logged_in_client, "situation") == ["travel"]
