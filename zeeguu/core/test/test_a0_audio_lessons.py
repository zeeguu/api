"""
Level A0 and lessons that build on the learner's history.

Design: future-work/a0-audio-lessons.md in the docs repo. A0 is stored as cefr_level 0, which
used to be the "not set" default and read as C2; not set is now NULL.
"""

from collections import Counter

import pytest

from zeeguu.core.audio_lessons.words_heard import (
    HeardLesson,
    history_table,
    target_language_words,
)
from zeeguu.core.model import db
from zeeguu.core.model.audio_lesson_dialogue import AudioLessonDialogue
from zeeguu.core.model.user_language import UserLanguage
from zeeguu.core.test.model_test_mixin import ModelTestMixIn
from zeeguu.core.test.rules.user_rule import UserRule


SCRIPT = """Teacher: Listen to this conversation. [0.5 seconds]
Man: Undskyld. [1 seconds]
Woman: Ja? [1 seconds]
Man: Forstår du engelsk? [1 seconds]
Teacher: How do you say "excuse me"? [5 seconds]
TeacherL2: Undskyld [3 seconds]
Man: Undskyld. [3 seconds]
"""


def test_counts_only_what_the_target_language_voices_say():
    words = target_language_words(SCRIPT)
    assert words == Counter({"undskyld": 3, "ja": 1, "forstår": 1, "du": 1, "engelsk": 1})
    # The Teacher's English never counts, nor do the timing markers.
    assert "listen" not in words and "seconds" not in words


def test_a_slow_line_is_marked_and_the_marker_is_not_text():
    from zeeguu.core.audio_lessons.script_parser import parse_script

    script = "Woman: Kaffe. [slow] [3 seconds]\nWoman: Kaffe. [3 seconds]\n"
    assert [(line.voice, line.text, line.pause, line.slow) for line in parse_script(script)] == [
        ("woman", "Kaffe.", 3.0, True),
        ("woman", "Kaffe.", 3.0, False),
    ]
    assert target_language_words(script) == Counter({"kaffe": 2})


def test_a_slow_marker_on_its_own_line_slows_nobody():
    from zeeguu.core.audio_lessons.script_parser import parse_script

    script = "Teacher: Listen. [1 seconds]\n[slow]\nWoman: Kaffe. [3 seconds]\n"
    assert [(line.voice, line.text, line.pause, line.slow) for line in parse_script(script)] == [
        ("teacher", "Listen.", 1.0, False),
        ("woman", "Kaffe.", 3.0, False),
    ]


def test_a_short_word_inside_a_longer_one_still_counts():
    # "ja" said once, inside "jakke" said often: it was heard, and stays.
    script = "Woman: Ja. [1 seconds]\nMan: En jakke. [1 seconds]\nMan: En jakke. [1 seconds]\n"
    assert target_language_words(script)["ja"] == 1


def test_history_table_puts_the_most_recent_words_first():
    heard = [
        HeardLesson("At the café", Counter({"undskyld": 14, "kaffe": 2})),
        HeardLesson("In the shop", Counter({"undskyld": 3, "kroner": 9})),
    ]
    table = history_table(heard)
    lines = table.splitlines()
    assert lines[0] == "Lesson 1: At the café"
    assert lines[1] == "Lesson 2: In the shop"
    rows = [line.split()[0] for line in lines[4:]]
    # Words of the latest lesson first, those most heard overall before the
    # others (undskyld 17 before kroner 9), then words of lesson 1 only.
    assert rows == ["undskyld", "kroner", "kaffe"]
    assert "2 (3), 1 (14)" in table


_SCRIPT = """Teacher: You are at the café. [0.5 seconds]

[1 seconds]

Man: Hej! Hvad skal det være? [1 seconds]
Woman: En kaffe, tak. [1 seconds]

Teacher: When you order, you say: [1 seconds]
Woman: En kaffe. [slow] [3 seconds]
Woman: En kaffe. [3 seconds]
Teacher: How do you order a coffee? [4 seconds]
Woman: En kaffe, tak. [3 seconds]
Woman: En kaffe, tak. [3 seconds]

Teacher: Listen again. [1 seconds]

[1 seconds]

Man: Hej! Hvad skal det være? [1 seconds]
Woman: En kaffe, tak. [1 seconds]
"""


def test_backfill_infers_the_last_exchange_and_the_voice_heard_most():
    from tools.backfill_a0_dialogue_learner import infer

    dialogue, learner, doubts = infer(_SCRIPT)
    assert dialogue == (("man", "Hej! Hvad skal det være?"), ("woman", "En kaffe, tak."))
    assert learner == "woman" and doubts == []


def test_backfill_doubts_a_closing_dialogue_unlike_the_opening():
    from tools.backfill_a0_dialogue_learner import infer

    script = _SCRIPT.replace("Teacher: Listen again. [1 seconds]", "Teacher: Listen again. [1 seconds]\nMan: Undskyld. [1 seconds]\nTeacher: No. [1 seconds]")
    # The stray line ends up in its own run, so the closing run is still the
    # dialogue; a closing run that differs from the opening one is doubtful.
    script = script.rstrip() + "\nMan: Tak. [1 seconds]\n"
    _, _, doubts = infer(script)
    assert "opening and closing dialogues differ" in doubts


def test_the_stored_dialogue_is_read_back():
    from types import SimpleNamespace
    from zeeguu.core.audio_lessons.words_heard import stored_dialogue

    row = SimpleNamespace(dialogue_script="Man: Hej! Hvad skal det være?\nWoman: En kaffe, tak.")
    assert stored_dialogue(row) == (("man", "Hej! Hvad skal det være?"), ("woman", "En kaffe, tak."))
    assert stored_dialogue(SimpleNamespace(dialogue_script=None)) == ()


def test_no_history_is_an_empty_table():
    assert history_table([]) == ""


class LevelTest(ModelTestMixIn):
    def setUp(self):
        super().setUp()
        self.user = UserRule().user
        self.ul = UserLanguage.find_or_create(db.session, self.user, self.user.learned_language)

    def _level(self, stored):
        self.ul.cefr_level = stored
        db.session.add(self.ul)
        db.session.commit()

    def _audio(self):
        from zeeguu.core.audio_lessons.script_generator import audio_lesson_level

        return audio_lesson_level(self.user)

    def _reading(self):
        from zeeguu.core.model.user_article import reading_level

        return reading_level(self.user)

    def test_a0_is_a0_for_audio_and_a1_for_reading(self):
        self._level(0)
        assert self.user.level(self.user.learned_language) == "A0"
        assert self._audio() == "A0"
        assert self._reading() == "A1"  # crawled articles start at A1

    def test_other_levels_unchanged(self):
        self._level(3)
        assert self.user.level(self.user.learned_language) == "B1"
        assert self._audio() == "B1"
        assert self._reading() == "B1"

    def test_unset_is_not_c2(self):
        self._level(None)
        assert self.user.level(self.user.learned_language) is None
        assert self._audio() == "A1"
        assert self._reading() is None

    def test_new_user_language_has_no_level(self):
        other = UserLanguage(self.user, self.user.native_language)
        assert other.cefr_level is None

    def test_a0_is_saved_when_switching_language(self):
        # The reason for parse_cefr_level: 0 is falsy, and `if cefr_level:` dropped it.
        self._level(3)
        self.user.set_learned_language(self.user.learned_language.code, "0", db.session)
        assert self._audio() == "A0"

    def test_a_bad_level_changes_nothing(self):
        self._level(3)
        with pytest.raises(ValueError):
            self.user.set_learned_language(self.user.learned_language.code, "7", db.session)
        assert self._audio() == "B1"

    def test_no_level_given_leaves_the_level_alone(self):
        self._level(3)
        self.user.set_learned_language(self.user.learned_language.code, "", db.session)
        assert self._audio() == "B1"

    def test_an_unusable_level_falls_back_to_a1_for_audio(self):
        self._level(7)
        assert self.user.level(self.user.learned_language) is None
        assert self._audio() == "A1"

    def test_parse_cefr_level(self):
        assert UserLanguage.parse_cefr_level(None) is None
        assert UserLanguage.parse_cefr_level("") is None
        assert UserLanguage.parse_cefr_level("0") == 0
        assert UserLanguage.parse_cefr_level(6) == 6
        with pytest.raises(ValueError):
            UserLanguage.parse_cefr_level("7")


def test_a_lesson_built_on_history_cannot_be_general():
    class _Lang:
        id = 1

    with pytest.raises(ValueError):
        AudioLessonDialogue("s", "café", "situation", _Lang(), is_general=True, builds_on_history=True)


class AudioLessonCharacterTest(ModelTestMixIn):
    def setUp(self):
        super().setUp()
        self.user = UserRule().user

    def test_unset_and_either_mean_not_chosen(self):
        from zeeguu.core.model.user_preference import UserPreference

        assert UserPreference.get_audio_lesson_character(self.user) is None
        UserPreference.set(db.session, self.user, UserPreference.AUDIO_LESSON_CHARACTER, "either")
        assert UserPreference.get_audio_lesson_character(self.user) is None

    def test_a_chosen_character_is_kept(self):
        from zeeguu.core.model.user_preference import UserPreference

        UserPreference.set(db.session, self.user, UserPreference.AUDIO_LESSON_CHARACTER, "woman")
        assert UserPreference.get_audio_lesson_character(self.user) == "woman"


class StoredDialogueTest(ModelTestMixIn):
    """A new A0 lesson stores the learner's role and its dialogue, so later
    lessons rehearse it without inferring either from the script."""

    def setUp(self):
        super().setUp()
        self.user = UserRule().user

    def test_a_new_a0_lesson_stores_the_role_and_the_dialogue(self):
        from unittest.mock import MagicMock, patch

        from zeeguu.core.audio_lessons import daily_lesson_generator
        from zeeguu.core.audio_lessons.script_generator import GeneratedScript
        from zeeguu.core.model.user_preference import UserPreference

        UserPreference.set(db.session, self.user, UserPreference.AUDIO_LESSON_CHARACTER, "woman")
        dialogue = GeneratedScript("Man: Hej! Hvad skal det være?\nWoman: En kaffe, tak.", "deepseek-chat", "v1")
        earlier = AudioLessonDialogue(
            script="Man: Hej.", canonical_suggestion="bus", lesson_type="situation",
            language=self.user.learned_language, builds_on_history=True,
        )
        db.session.add(earlier)
        db.session.flush()
        from zeeguu.core.audio_lessons.lesson_script.challenges import Challenge, Utterance
        from zeeguu.core.model.audio_challenge import AudioChallenge

        earlier_challenge = AudioChallenge(earlier.id, 0, Challenge(None, Utterance("teacher", "How do you say bus?"), Utterance("woman", "bus")))
        db.session.add(earlier_challenge)
        db.session.flush()
        new_challenge = Challenge("The waiter asks what you want. Ask for a coffee.", Utterance("man", "Hvad skal det være?"), Utterance("woman", "En kaffe, tak."))
        lesson = GeneratedScript(
            "Teacher: At the café. [1 seconds]", "claude-sonnet-5-5", "v4", dialogue,
            "Teacher: At the café.", (earlier_challenge.id,), (new_challenge,), exchanges=2,
        )
        generator = daily_lesson_generator.DailyLessonGenerator()
        generator._voice_synthesizer = MagicMock(get_audio_duration=MagicMock(return_value=600))
        with patch.object(daily_lesson_generator, "generate_dialogue_script", return_value=("At the café", lesson)), \
             patch.object(daily_lesson_generator, "_ai_generator_for", return_value=None):
            row = generator.generate_audio_lesson_dialogue(
                self.user, self.user.learned_language.code, "en", "A0", "at the café", "situation",
                voice_variety=None,
            )

        assert row.learner_character == "woman"
        assert row.dialogue_script == dialogue.script
        assert row.marked_script == "Teacher: At the café."
        # What was asked is recorded with the lesson, so lessons can be compared.
        assert row.tuning["exchanges"] == 2
        assert row.tuning["minutes"] == 10

        from zeeguu.core.model.audio_lesson_review import AudioLessonReview

        assert AudioLessonReview.reviewed_by({row.id}) == {row.id: (earlier_challenge.id,)}
        stored = AudioChallenge.for_dialogues({row.id})[row.id]
        assert [challenge for _, challenge in stored] == [new_challenge]

    def test_with_no_character_chosen_the_latest_lessons_character_is_kept(self):
        """No alternating: in many languages the learner's words depend on
        their gender, so an unchosen character stays what it last was, also
        when that lesson was never played (so not in heard_lessons)."""
        from unittest.mock import MagicMock, patch

        from zeeguu.core.audio_lessons import daily_lesson_generator
        from zeeguu.core.audio_lessons.script_generator import GeneratedScript

        self._history_lesson("man", hours_ago=48)
        self._history_lesson("woman", hours_ago=24)  # the latest, never played
        dialogue = GeneratedScript("Man: Hej.\nWoman: Tak.", "deepseek-chat", "v1")
        lesson = GeneratedScript("Teacher: Hi. [1 seconds]", "claude-sonnet-5-5", "v4", dialogue, "Teacher: Hi.")
        generator = daily_lesson_generator.DailyLessonGenerator()
        generator._voice_synthesizer = MagicMock(get_audio_duration=MagicMock(return_value=600))
        with patch.object(daily_lesson_generator, "heard_lessons", return_value=[]), \
             patch.object(daily_lesson_generator, "generate_dialogue_script", return_value=("Hi", lesson)), \
             patch.object(daily_lesson_generator, "_ai_generator_for", return_value=None):
            row = generator.generate_audio_lesson_dialogue(
                self.user, self.user.learned_language.code, "en", "A0", "at the café", "situation",
                voice_variety=None,
            )
        assert row.learner_character == "woman"

    def test_a_dialogue_with_challenges_and_reviews_can_be_deleted(self):
        from zeeguu.core.audio_lessons.daily_lesson_generator import _delete_challenges_and_reviews
        from zeeguu.core.audio_lessons.lesson_script.challenges import Challenge, Utterance
        from zeeguu.core.model.audio_challenge import AudioChallenge
        from zeeguu.core.model.audio_lesson_review import AudioLessonReview

        def dialogue():
            row = AudioLessonDialogue(
                script="Man: Hej.", canonical_suggestion="bus", lesson_type="situation",
                language=self.user.learned_language, builds_on_history=True,
            )
            db.session.add(row)
            db.session.flush()
            return row

        doomed, later = dialogue(), dialogue()
        challenge = AudioChallenge(doomed.id, 0, Challenge(None, Utterance("teacher", "Bus?"), Utterance("woman", "bus")))
        db.session.add(challenge)
        db.session.flush()
        db.session.add(AudioLessonReview(later.id, challenge.id))
        db.session.flush()

        _delete_challenges_and_reviews(doomed.id)
        db.session.delete(doomed)
        db.session.commit()

        assert AudioChallenge.query.count() == 0 and AudioLessonReview.query.count() == 0

    def _history_lesson(self, learner_character, hours_ago):
        from datetime import datetime, timedelta

        from zeeguu.core.model.daily_audio_lesson import DailyAudioLesson
        from zeeguu.core.model.daily_audio_lesson_segment import DailyAudioLessonSegment

        dialogue = AudioLessonDialogue(
            script="Man: Hej.", canonical_suggestion="bus", lesson_type="situation",
            language=self.user.learned_language, builds_on_history=True,
        )
        dialogue.learner_character = learner_character
        daily = DailyAudioLesson(self.user, "test", language=self.user.learned_language)
        daily.created_at = datetime.utcnow() - timedelta(hours=hours_ago)
        db.session.add_all([dialogue, daily])
        db.session.add(DailyAudioLessonSegment(daily, "dialogue_lesson", audio_lesson_dialogue=dialogue))
        db.session.flush()


def test_a0_builds_on_history_and_has_no_word_lessons():
    from zeeguu.core.audio_lessons.script_generator import builds_on_history, word_lesson_level

    assert builds_on_history("A0") and not builds_on_history("A1")
    # Word lessons are cached and shared by word: there is no A0 version.
    assert word_lesson_level("A0") == "A1"
    assert word_lesson_level("B2") == "B2"


class HistoryTest(ModelTestMixIn):
    def setUp(self):
        super().setUp()
        self.user = UserRule().user
        self.language = self.user.learned_language

    def _lesson(self, script, builds_on_history, completed):
        from zeeguu.core.model.daily_audio_lesson import DailyAudioLesson

        dialogue = AudioLessonDialogue(
            script, "café", "situation", self.language, builds_on_history=builds_on_history
        )
        db.session.add(dialogue)
        lesson = DailyAudioLesson(
            user=self.user, created_by="test", duration_seconds=600,
            language=self.language, lesson_type="situation",
        )
        lesson.add_dialogue_segment(audio_lesson_dialogue=dialogue, sequence_order=1)
        if completed:
            lesson.mark_completed()
        db.session.add(lesson)
        db.session.commit()
        return lesson

    def test_only_heard_lessons_built_on_history_count(self):
        from zeeguu.core.audio_lessons.words_heard import heard_lessons, history_lesson_count

        self._lesson("Man: En kaffe, tak. [1 seconds]", builds_on_history=True, completed=True)
        self._lesson("Man: Jeg forstår ikke. [1 seconds]", builds_on_history=True, completed=False)
        self._lesson("Man: Hvor er stationen? [1 seconds]", builds_on_history=False, completed=True)

        heard = heard_lessons(self.user, self.language)
        assert [set(h.words) for h in heard] == [{"en", "kaffe", "tak"}]
        # Roles alternate over every lesson of this kind, heard or not.
        assert history_lesson_count(self.user, self.language) == 2

    def test_a_lesson_counts_as_heard_from_its_first_listening_not_its_last_replay(self):
        from datetime import datetime, timedelta

        from zeeguu.core.audio_lessons.words_heard import heard_lessons
        from zeeguu.core.model.user_listening_session import UserListeningSession

        lesson = self._lesson("Man: En kaffe, tak. [1 seconds]", builds_on_history=True, completed=True)
        first = datetime(2026, 11, 1, 9, 0)
        for started in (first, first + timedelta(days=7)):
            db.session.add(UserListeningSession(self.user.id, lesson.id, current_time=started))
        db.session.commit()

        assert heard_lessons(self.user, self.language)[0].heard_at == first

    def test_lessons_never_played_do_not_push_heard_ones_out(self):
        from zeeguu.core.audio_lessons.words_heard import heard_lessons

        self._lesson("Man: En kaffe, tak. [1 seconds]", builds_on_history=True, completed=True)
        for _ in range(3):
            self._lesson("Man: Jeg forstår ikke. [1 seconds]", builds_on_history=True, completed=False)

        assert [set(h.words) for h in heard_lessons(self.user, self.language, limit=1)] == [
            {"en", "kaffe", "tak"}
        ]


def test_a_level_must_be_a_whole_number():
    with pytest.raises(ValueError):
        UserLanguage.parse_cefr_level(2.9)
    with pytest.raises(ValueError):
        UserLanguage.parse_cefr_level(False)
    assert UserLanguage.parse_cefr_level(2.0) == 2


def test_slow_beside_a_standalone_pause_slows_nobody():
    from zeeguu.core.audio_lessons.script_parser import parse_script

    script = "Teacher: Listen. [1 seconds]\n[slow] [3 seconds]\nWoman: Kaffe. [3 seconds]\n"
    assert [(line.voice, line.text, line.pause, line.slow) for line in parse_script(script)] == [
        ("teacher", "Listen.", 1.0, False),
        ("silence", "", 3.0, False),
        ("woman", "Kaffe.", 3.0, False),
    ]


def test_each_of_the_two_calls_records_its_own_model(monkeypatch):
    # The fallback chain works per call: the dialogue may come from DeepSeek
    # while the lesson around it comes from Sonnet.
    from zeeguu.core.audio_lessons import script_generator

    answers = iter([
        ("Woman: Hej! Hvad vil du have?\nMan: En kaffe, tak.", "deepseek-chat"),
        ("Ordering a coffee\n\nTeacher: You are in a café. [1 seconds]\nMan: En kaffe, tak. [1 seconds]", "claude-sonnet-5-5"),
    ])
    monkeypatch.setattr(script_generator, "generate_script_in_languages", lambda *a, **k: next(answers))

    title, generated = script_generator.generate_dialogue_script(
        "da", "en", "at a café", "situation", cefr_level="A0", heard=[], learner_character="man"
    )
    assert generated.model_name == "claude-sonnet-5-5"
    assert generated.prompt_version == "a0_dialogue_lesson-v6"
    assert generated.dialogue.model_name == "deepseek-chat"
    assert generated.dialogue.script.startswith("Woman: Hej!")


def _a0_lesson_prompts(monkeypatch, minutes, heard=()):
    """The prompts an A0 lesson of `minutes` sends: the dialogue's, the lesson's."""
    from zeeguu.core.audio_lessons import script_generator

    prompts = []
    answers = iter([
        "Woman: Hej! Hvad vil du have?\nMan: En kaffe, tak.",
        "Ordering a coffee\n\nTeacher: You are in a café.\n[dialogue]\n",
    ])

    def answer(prompt, **kwargs):
        prompts.append(prompt)
        return next(answers), "claude-sonnet-5-5"

    monkeypatch.setattr(script_generator, "generate_script_in_languages", answer)
    _, generated = script_generator.generate_dialogue_script(
        "da", "en", "at a café", "situation", cefr_level="A0", heard=list(heard),
        learner_character="man", lesson_minutes=minutes,
    )
    return prompts, generated


@pytest.mark.parametrize("minutes, steps, exchanges", [
    (5, "the first step of the situation", 1),
    (10, "the first two steps of the situation", 2),
    (25, "the first three steps of the situation", 3),
])
def test_a_longer_first_lesson_asks_for_more_of_the_situation(monkeypatch, minutes, steps, exchanges):
    # Nothing to review on a first lesson: the length goes to the situation.
    (dialogue_prompt, _), generated = _a0_lesson_prompts(monkeypatch, minutes)
    assert steps in dialogue_prompt
    assert generated.exchanges == exchanges
    assert generated.dialogue.prompt_version == "a0_dialogue-v2"


def test_with_much_due_for_review_a_long_lesson_is_one_exchange(monkeypatch):
    from datetime import datetime, timedelta

    from zeeguu.core.audio_lessons.lesson_script.challenges import Challenge, Utterance

    # 30 answers heard three days ago, all due: about 8 minutes of review.
    challenges = tuple(
        (n, Challenge(None, Utterance("teacher", f"How do you say {n}?"), Utterance("man", f"ord {n}")))
        for n in range(30)
    )
    earlier = HeardLesson(
        "At the bakery", Counter({"brød": 1}), "man", 1, datetime.utcnow() - timedelta(days=3), (), challenges,
    )
    (dialogue_prompt, _), generated = _a0_lesson_prompts(monkeypatch, 10, [earlier])
    assert "the first step of the situation" in dialogue_prompt
    assert generated.exchanges == 1


def test_a_dialogue_of_two_steps_may_be_longer_than_six_lines(monkeypatch):
    from zeeguu.core.audio_lessons import script_generator

    eight = "\n".join(["Woman: Hej!", "Man: Hej."] * 4)
    monkeypatch.setattr(
        script_generator, "generate_script_in_languages", lambda *a, **k: (eight, "claude-sonnet-5-5")
    )
    assert script_generator._dialogue_for_beginner("da", "en", "at a café", [], "Man", 2).script == eight
    with pytest.raises(Exception, match="not 2-6"):
        script_generator._dialogue_for_beginner("da", "en", "at a café", [], "Man", 1)


def test_a_lesson_written_in_one_call_has_no_dialogue_record():
    from zeeguu.core.audio_lessons.script_generator import GeneratedScript

    assert GeneratedScript("s", "m", "v").dialogue is None


def _dialogue_answering(monkeypatch, text):
    from zeeguu.core.audio_lessons import script_generator

    monkeypatch.setattr(
        script_generator, "generate_script_in_languages", lambda *a, **k: (text, "claude-sonnet-5-5")
    )
    return script_generator._dialogue_for_beginner("da", "en", "at a café", [], "Man")


def test_a_preamble_before_the_dialogue_is_dropped(monkeypatch):
    generated = _dialogue_answering(
        monkeypatch, "Here is the dialogue:\nWoman: Hej! Hvad vil du have?\nMan: En kaffe, tak."
    )
    assert generated.script == "Woman: Hej! Hvad vil du have?\nMan: En kaffe, tak."


def test_a_dialogue_of_one_line_is_not_built_on(monkeypatch):
    with pytest.raises(Exception, match="1 lines"):
        _dialogue_answering(monkeypatch, "Woman: Hej! Hvad vil du")


def test_slow_variants_are_not_read_aloud():
    from zeeguu.core.audio_lessons.script_parser import parse_script

    line, = parse_script("Woman: Kaffe. [slowly] [3 seconds]")
    assert (line.voice, line.text, line.pause, line.slow) == ("woman", "Kaffe.", 3.0, True)


def test_the_example_drills_the_learners_own_voice():
    from zeeguu.core.audio_lessons.script_generator import get_prompt_template

    prompt = get_prompt_template("a0_dialogue_lesson--pimsleur_style_situation-v2.txt")
    assert "{learner_role}: <the word> [slow]" in prompt
    assert "Woman: <the word>" not in prompt


def test_a_speaker_written_in_markdown_or_capitals_is_kept(monkeypatch):
    generated = _dialogue_answering(
        monkeypatch, "**Woman:** Hej! Hvad vil du have?\nMAN: En kaffe, tak."
    )
    assert generated.script == "Woman: Hej! Hvad vil du have?\nMan: En kaffe, tak."


def test_a_lost_turn_is_not_dropped_silently(monkeypatch):
    with pytest.raises(Exception, match="not a speaker's"):
        _dialogue_answering(
            monkeypatch, "Woman: Hej! Hvad vil du have?\n(she smiles)\nMan: En kaffe, tak."
        )


A0_DANISH = "\n".join(
    f"Man: {line} [3 seconds]"
    for line in [
        "Hej!", "Hvad vil du have?", "En kaffe, tak.", "Værsgo.", "Det er tyve kroner.",
        "Tak skal du have.", "Jeg forstår kun lidt dansk.", "Taler du engelsk?", "Ja, lidt.",
        "Undskyld.", "Farvel.",
    ]
)


def test_an_a0_script_in_the_right_language_passes():
    from zeeguu.core.audio_lessons.script_language_validator import find_language_mismatches

    assert find_language_mismatches(A0_DANISH, "da", short_lines=True) == []


def test_an_a0_script_in_a_sibling_language_is_caught():
    # One- and two-word lines: the ordinary check would not judge this at all.
    from zeeguu.core.audio_lessons.script_language_validator import find_language_mismatches

    norwegian = "\n".join(
        f"Man: {line} [3 seconds]"
        for line in [
            "Hei!", "Hva vil du ha?", "En kaffe, takk.", "Vær så god.", "Det blir tjue kroner.",
            "Takk skal du ha.", "Jeg forstår bare litt norsk.", "Snakker du engelsk?", "Ja, litt.",
        ]
    )
    assert find_language_mismatches(norwegian, "da") == []
    assert find_language_mismatches(norwegian, "da", short_lines=True) != []


def test_an_a0_rewrite_asks_for_the_role_labels_not_man_and_woman():
    from zeeguu.core.audio_lessons.script_generator import _correction_note, _labels_note

    note = _labels_note(["Mette"], ("Learner", "Other"), l2_tags=True)
    assert "Learner: or Other:" in note and "Man:" not in note and "TeacherL2" not in note
    note = _correction_note([], "Danish", "English", ("Learner", "Other"), l2_tags=True)
    assert "The Learner and Other lines MUST be in Danish" in note and "<l2> tags" in note
    assert "Man: or Woman:" in _labels_note(["Mette"])


def test_a_parsed_script_is_written_out_as_it_was():
    from zeeguu.core.audio_lessons.script_parser import parse_script

    script = "Teacher: Listen. [1 seconds]\n[3 seconds]\nWoman: Kaffe. [slow] [3 seconds]"
    assert "\n".join(str(line) for line in parse_script(script)) == script
