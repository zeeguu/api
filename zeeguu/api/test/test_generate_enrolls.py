"""
Generating a lesson is the way into daily lessons: whoever makes one gets one
of the same kind every day, whether they had none set up or had turned them
off. A lesson that already exists comes back as it is and changes nothing.
"""

import pytest

from zeeguu.api.endpoints import audio_lessons
from zeeguu.api.test.fixtures import logged_in_client
from zeeguu.core.audio_lessons.daily_lesson_generator import DailyLessonGenerator
from zeeguu.core.model import DailyAudioSubscription, User
from zeeguu.core.model.db import db


@pytest.fixture
def prepared(monkeypatch):
    """prepare_lesson_generation answers with `result`; nothing is generated."""
    result = {"selected_word_ids": []}
    monkeypatch.setattr(DailyLessonGenerator, "prepare_lesson_generation", lambda *args, **kwargs: dict(result))
    monkeypatch.setattr(audio_lessons, "run_in_background", lambda *args, **kwargs: None)
    return result


def _generate(client, **form):
    return client.client.post(client.append_session("/generate_daily_lesson"), data=form)


def _subscription(email):
    user = User.find(email)
    return DailyAudioSubscription.find(user, user.learned_language)


def test_generating_sets_up_daily_lessons(logged_in_client, prepared):
    response = _generate(logged_in_client, lesson_type="three_words_lesson")

    assert response.status_code == 202
    sub = _subscription(logged_in_client.email)
    assert sub.enabled
    assert sub.lesson_type == "three_words_lesson"
    assert sub.raw_suggestion is None


def test_generating_turns_daily_lessons_back_on_with_the_new_subject(logged_in_client, prepared, monkeypatch):
    user = User.find(logged_in_client.email)
    sub = DailyAudioSubscription(user, user.learned_language, "topic", "cooking")
    sub.set_enabled(False)
    db.session.add(sub)
    db.session.commit()
    monkeypatch.setattr(
        audio_lessons, "validate_suggestion", lambda *args: (True, {"canonical": "sleep", "is_general": False})
    )

    response = _generate(logged_in_client, lesson_type="topic", suggestion="sleep")

    assert response.status_code == 202
    sub = _subscription(logged_in_client.email)
    assert sub.enabled
    assert (sub.lesson_type, sub.raw_suggestion) == ("topic", "sleep")


def test_an_existing_lesson_changes_nothing(logged_in_client, prepared):
    prepared.clear()
    prepared["lesson_id"] = 1

    response = _generate(logged_in_client, lesson_type="three_words_lesson")

    assert response.status_code == 200
    assert _subscription(logged_in_client.email) is None
