from fixtures import LoggedInClient, logged_in_client as client


def test_vocabulary_lesson_preferences_default_to_three_struggling_first(client: LoggedInClient):
    preferences = client.get("/user_preferences")
    assert preferences["audio_lesson_words"] == "3"
    assert preferences["audio_lesson_word_priority"] == "struggling"


def test_vocabulary_lesson_preferences_are_saved(client: LoggedInClient):
    client.post(
        "/save_user_preferences",
        data={"audio_lesson_words": "5", "audio_lesson_word_priority": "due"},
    )
    preferences = client.get("/user_preferences")
    assert preferences["audio_lesson_words"] == "5"
    assert preferences["audio_lesson_word_priority"] == "due"


def test_vocabulary_lesson_preferences_refuse_other_values(client: LoggedInClient):
    for data in ({"audio_lesson_words": "12"}, {"audio_lesson_word_priority": "random"}):
        response = client.response_from_post("/save_user_preferences", data=data)
        assert response.status_code == 400
