"""Reading the dialogue of an audio lesson, line by line."""

import pytest

from fixtures import LoggedInClient, add_context_types, add_source_types
from fixtures import logged_in_client as client

from zeeguu.core.model import LessonDialogueText, User
from zeeguu.core.model.audio_lesson_dialogue import AudioLessonDialogue
from zeeguu.core.model.context_type import ContextType
from zeeguu.core.model.daily_audio_lesson import DailyAudioLesson
from zeeguu.core.model.daily_audio_lesson_segment import DailyAudioLessonSegment
from zeeguu.core.model.db import db
from zeeguu.core.model.source_type import SourceType

SCRIPT = """Teacher: Listen to a conversation at a café. [1 seconds]
Man: Hallo! Was möchten Sie? [1 seconds]
Woman: Einen Kaffee, bitte. [1 seconds]
Man: Gern. [1 seconds]
Teacher: Now let's practice. [1 seconds]
Woman: Einen Kaffee, bitte. [3 seconds]
"""


@pytest.fixture(autouse=True)
def _types(app):
    with app.app_context():
        add_source_types()
        add_context_types()


# By email, not User: each request ends the session and detaches the objects.
def _dialogue(email, script=SCRIPT, dialogue_script=None):
    dialogue = AudioLessonDialogue(
        script=script, canonical_suggestion="cafe", lesson_type="situation",
        language=User.find(email).learned_language, title="Ordering coffee", difficulty_level="A0",
    )
    dialogue.dialogue_script = dialogue_script
    db.session.add(dialogue)
    db.session.commit()
    return dialogue


def _lesson(email, dialogue=None):
    lesson = DailyAudioLesson(user=User.find(email), created_by="test", duration_seconds=300)
    db.session.add(lesson)
    if dialogue:
        db.session.add(
            DailyAudioLessonSegment(lesson, segment_type="dialogue_lesson", audio_lesson_dialogue=dialogue)
        )
    db.session.commit()
    return lesson.id


def _read(client, lesson_id):
    return client.client.get(client.append_session(f"/lesson_dialogue/{lesson_id}"))


def _words(paragraph):
    return [token["text"] for sentence in paragraph for token in sentence]


def test_one_paragraph_per_line_and_who_says_it(client):
    me = client.email
    response = _read(client, _lesson(me, _dialogue(me)))

    assert response.status_code == 200
    result = response.json
    assert result["title"] == "Ordering coffee"
    assert result["speakers"] == ["Man", "Woman", "Man"]
    assert [_words(p) for p in result["tokenized_paragraphs"]] == [
        ["Hallo", "!", "Was", "möchten", "Sie", "?"],
        ["Einen", "Kaffee", ",", "bitte", "."],
        ["Gern", "."],
    ]
    text = LessonDialogueText.query.one()
    assert text.source_id == result["source_id"]
    assert text.source.source_type.type == SourceType.LESSON_DIALOGUE


def test_everyone_who_heard_the_dialogue_reads_the_same_text(client):
    me = client.email
    dialogue = _dialogue(me)
    other = LoggedInClient(client.client, email="other@zeeguu.test")

    mine = _read(client, _lesson(me, dialogue)).json["source_id"]
    theirs = _read(other, _lesson(other.email, dialogue)).json["source_id"]
    again = _read(client, _lesson(me, dialogue)).json["source_id"]

    assert mine == theirs == again
    assert LessonDialogueText.query.count() == 1


def test_tapped_word_becomes_a_bookmark_shown_again_on_reopening(client):
    """Through /translate_word, the way the reader sends a tap."""
    from zeeguu.core.model import Bookmark

    me = client.email
    lesson_id = _lesson(me, _dialogue(me))
    source_id = _read(client, lesson_id).json["source_id"]

    result = client.post(
        "/translate_word/de/en",
        json={
            "word": "Kaffee",
            "context": "Einen Kaffee, bitte.",
            "source_id": source_id,
            "w_sent_i": 0,
            "w_token_i": 1,
            "w_total_tokens": 1,
            "c_paragraph_i": 1,
            "c_sent_i": 2,
            "c_token_i": 0,
            "left_ellipsis": False,
            "right_ellipsis": False,
            "context_identifier": {"context_type": ContextType.LESSON_DIALOGUE},
            "translation_source": "reading",
        },
    )

    bookmark = Bookmark.find(result["bookmark_id"])
    assert bookmark.context.context_type.type == ContextType.LESSON_DIALOGUE
    assert bookmark.source_id == source_id
    assert [b["id"] for b in _read(client, lesson_id).json["past_bookmarks"]] == [bookmark.id]

    # In exercises the line stays: it is at the lesson's level (A0, as A1)
    from zeeguu.core.exercises.example_contexts import why_not_a_good_exercise_context

    assert why_not_a_good_exercise_context(Bookmark.find(result["bookmark_id"]), "A1") is None


def test_an_a0_lesson_reads_the_dialogue_it_stored(client):
    me = client.email
    stored = "Man: Guten Tag!\nWoman: Hallo!"

    result = _read(client, _lesson(me, _dialogue(me, dialogue_script=stored))).json

    assert [_words(p) for p in result["tokenized_paragraphs"]] == [["Guten", "Tag", "!"], ["Hallo", "!"]]


def test_a_line_that_would_split_into_two_paragraphs_is_refused():
    from zeeguu.core.audio_lessons.script_parser import DialogueLine
    from zeeguu.core.model.lesson_dialogue_text import NotOneParagraphPerLine

    lines = [DialogueLine("Man", "Hallo!\u2028Was möchten Sie?"), DialogueLine("Woman", "Kaffee.")]
    with pytest.raises(NotOneParagraphPerLine):
        LessonDialogueText.find_or_create(db.session, None, lines)


def test_not_for_someone_elses_lesson(client):
    other = LoggedInClient(client.client, email="other@zeeguu.test")

    assert _read(client, _lesson(other.email, _dialogue(client.email))).status_code == 404


def test_not_for_a_lesson_without_a_dialogue(client):
    me = client.email

    assert _read(client, _lesson(me)).status_code == 404
    assert _read(client, _lesson(me, _dialogue(me, script="Teacher: Hello."))).status_code == 404



# The dialogues of a Vocabulary lesson: one per word lesson

WORD_SCRIPT = """TeacherL2: kaffe [0.5 seconds]
Teacher: In the following conversation you will hear it. [1 seconds]
Woman: Vil du have en kaffe? [1 seconds]
Man: Ja tak, en kaffe. [1 seconds]
Teacher: Let's practice. [1 seconds]
Teacher: Say: I would like a coffee. [5 seconds]
Man: Jeg vil gerne have en kaffe. [3 seconds]
"""


def _word_lesson(email, scripts):
    from zeeguu.core.model.audio_lesson_meaning import AudioLessonMeaning
    from zeeguu.core.test.rules.meaning_rule import MeaningRule

    lesson = DailyAudioLesson(user=User.find(email), created_by="test", duration_seconds=300)
    db.session.add(lesson)
    words = []
    for order, script in enumerate(scripts, start=1):
        word = AudioLessonMeaning(meaning=MeaningRule().meaning, script=script, difficulty_level="B1")
        db.session.add(word)
        db.session.add(
            DailyAudioLessonSegment(lesson, segment_type="meaning_lesson", audio_lesson_meaning=word, sequence_order=order)
        )
        words.append(word)
    db.session.commit()
    return lesson.id, [(w.meaning.origin.content, w.meaning.translation.content) for w in words]


def _read_all(client, lesson_id):
    return client.client.get(client.append_session(f"/lesson_dialogues/{lesson_id}"))


def test_each_word_of_a_vocabulary_lesson_has_its_dialogue(client):
    lesson, words = _word_lesson(client.email, [WORD_SCRIPT, WORD_SCRIPT.replace("kaffe", "te")])

    response = _read_all(client, lesson)

    assert response.status_code == 200
    dialogues = response.json["dialogues"]
    assert [(d["word"], d["translation"]) for d in dialogues] == words  # in the order heard
    assert [d["title"] for d in dialogues] == [word for word, _ in words]
    assert [_words(p) for p in dialogues[1]["tokenized_paragraphs"]] == [
        ["Vil", "du", "have", "en", "te", "?"],
        ["Ja", "tak", ",", "en", "te", "."],
    ]
    assert dialogues[0]["speakers"] == ["Woman", "Man"]
    # Made once, then shared
    assert LessonDialogueText.query.count() == 2
    assert _read_all(client, lesson).json["dialogues"][0]["source_id"] == dialogues[0]["source_id"]


def test_a_word_lesson_without_a_dialogue_is_left_out(client):
    lesson, words = _word_lesson(client.email, ["Teacher: Hello. [1 seconds]", WORD_SCRIPT])

    assert [d["word"] for d in _read_all(client, lesson).json["dialogues"]] == [words[1][0]]


def test_a_dialogue_lesson_has_its_one_dialogue_in_the_list_too(client):
    me = client.email

    dialogues = _read_all(client, _lesson(me, _dialogue(me))).json["dialogues"]

    assert [d["title"] for d in dialogues] == ["Ordering coffee"]
    assert "word" not in dialogues[0]


def test_no_dialogues_for_someone_elses_lesson_or_one_without_any(client):
    other = LoggedInClient(client.client, email="other@zeeguu.test")

    assert _read_all(client, _word_lesson(other.email, [WORD_SCRIPT])[0]).status_code == 404
    assert _read_all(client, _word_lesson(client.email, ["Teacher: Hello."])[0]).status_code == 404


def test_a_tap_in_a_word_lessons_dialogue_is_at_the_word_lessons_level(client):
    from zeeguu.core.model.lesson_dialogue_text import lesson_dialogue_level

    lesson, _ = _word_lesson(client.email, [WORD_SCRIPT])
    source_id = _read_all(client, lesson).json["dialogues"][0]["source_id"]

    assert lesson_dialogue_level(source_id) == "B1"


def test_a_word_whose_dialogue_fails_does_not_cost_the_others(client, monkeypatch):
    from zeeguu.api.endpoints import short_texts

    lesson, words = _word_lesson(client.email, [WORD_SCRIPT, WORD_SCRIPT.replace("kaffe", "te")])
    real = short_texts.tokenize_for_reader
    calls = []

    def first_fails(content, language):
        calls.append(content)
        if len(calls) == 1:
            raise RuntimeError("Stanza down")
        return real(content, language)

    monkeypatch.setattr(short_texts, "tokenize_for_reader", first_fails)
    monkeypatch.setattr("sentry_sdk.capture_exception", lambda e: None)

    response = _read_all(client, lesson)

    assert response.status_code == 200
    assert [d["word"] for d in response.json["dialogues"]] == [words[1][0]]


def test_a_vocabulary_lessons_title_says_what_its_words_mean(client):
    lesson_id, words = _word_lesson(client.email, [WORD_SCRIPT, WORD_SCRIPT])
    title = db.session.get(DailyAudioLesson, lesson_id).display_title()
    assert title == ", ".join(f"{word} ({translation})" for word, translation in words)
