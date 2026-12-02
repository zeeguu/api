"""How many words a Vocabulary lesson teaches, which come first, and what
stands in for a word the lesson check refuses."""
from datetime import datetime, timedelta
from unittest import TestCase
from unittest.mock import MagicMock, patch

import zeeguu.core
from zeeguu.core.audio_lessons import daily_lesson_generator
from zeeguu.core.audio_lessons.script_generator import LessonNotCorrect
from zeeguu.core.audio_lessons.word_selector import (
    is_struggle,
    select_words_for_audio_lesson,
)
from zeeguu.core.model.exercise import Exercise
from zeeguu.core.model.exercise_outcome import ExerciseOutcome
from zeeguu.core.model.user_preference import UserPreference
from zeeguu.core.model.user_word import UserWord
from zeeguu.core.test.model_test_mixin import ModelTestMixIn
from zeeguu.core.test.rules.exercise_source_rule import ExerciseSourceRule
from zeeguu.core.test.rules.meaning_rule import MeaningRule
from zeeguu.core.test.rules.phrase_rule import PhraseRule
from zeeguu.core.test.rules.user_rule import UserRule
from zeeguu.core.test.rules.user_word_rule import UserWordRule
from zeeguu.core.word_scheduling.basicSR.basicSR import BasicSRSchedule
from zeeguu.core.word_scheduling.basicSR.four_levels_per_word import FourLevelsPerWord

session = zeeguu.core.model.db.session


def test_what_counts_as_struggling():
    for outcome in ("W", "Wrong", "Show solution", "asked_for_hint", "WC", "HC", "TC", "WWHC", "HA"):
        assert is_struggle(outcome), outcome
    for outcome in ("C", "Correct", "A", "Too easy", "too_easy", "Listened", "other_feedback"):
        assert not is_struggle(outcome), outcome


class VocabularyLessonWordsTest(ModelTestMixIn, TestCase):
    def setUp(self):
        super().setUp()
        self.user = UserRule().user
        self.language = self.user.learned_language
        self.translation_language = self.user.native_language
        # Five scheduled words, all due, in the learned language
        self.words = [self._word(scheduled=True) for _ in range(5)]
        session.commit()

    def _word(self, scheduled):
        meaning = MeaningRule(
            PhraseRule(language=self.language).phrase,
            PhraseRule(language=self.translation_language).phrase,
        ).meaning
        user_word = UserWordRule(self.user, meaning).user_word
        user_word.fit_for_study = True
        session.add(user_word)
        if scheduled:
            schedule = FourLevelsPerWord.find_or_create(session, user_word)
            schedule.next_practice_time = datetime.now() - timedelta(days=1)
            session.add(schedule)
        return user_word

    def _answered(self, user_word, outcome, days_ago=1):
        session.add(
            Exercise(
                ExerciseOutcome.find_or_create(session, outcome),
                ExerciseSourceRule().random,
                1000,
                datetime.now() - timedelta(days=days_ago),
                None,
                user_word,
            )
        )
        session.commit()

    def _select(self, num_words=2, priority="struggling", spares=0):
        return select_words_for_audio_lesson(
            self.user,
            num_words,
            language=self.language,
            log_enabled=False,
            priority=priority,
            spares=spares,
        )

    # Which words come first

    def test_struggling_words_come_first(self):
        hard, harder = self.words[3], self.words[4]
        self._answered(hard, "W")
        self._answered(harder, "W")
        self._answered(harder, "HC")
        self._answered(self.words[0], "C")

        selected = self._select(num_words=2)

        assert set(selected) == {hard, harder}

    def test_the_most_struggled_with_win_when_there_are_too_many(self):
        for word in self.words[2:]:
            self._answered(word, "W")
        self._answered(self.words[4], "WC")

        assert self.words[4] in self._select(num_words=1)

    def test_old_struggles_do_not_count(self):
        self._answered(self.words[4], "W", days_ago=60)
        with patch("zeeguu.core.audio_lessons.word_selector._due_scheduled_words", return_value=[]), \
             patch("zeeguu.core.audio_lessons.word_selector._other_scheduled_words", return_value=[]):
            assert self._select(num_words=2) == []

    def test_a_learned_word_is_not_struggling_any_more(self):
        self._answered(self.words[4], "W")
        self.words[4].learned_time = datetime.now()
        session.add(self.words[4])
        session.commit()
        assert self.words[4] not in self._select(num_words=4)

    def test_a_word_taken_off_the_schedule_is_not_struggling(self):
        # As give_slots_to_more_frequent_words leaves a word: fit for study,
        # not learned, its schedule row deleted
        parked = self._word(scheduled=False)
        session.commit()
        self._answered(parked, "W")
        self._answered(parked, "W")
        with patch("zeeguu.core.audio_lessons.word_selector._due_scheduled_words", return_value=[]), \
             patch("zeeguu.core.audio_lessons.word_selector._other_scheduled_words", return_value=[]), \
             patch("zeeguu.core.audio_lessons.word_selector._unscheduled_words_if_room", return_value=[]):
            assert self._select(num_words=2) == []

    def test_with_due_priority_struggles_are_not_looked_at(self):
        self._answered(self.words[4], "W")
        with patch(
            "zeeguu.core.audio_lessons.word_selector._struggling_words"
        ) as struggling:
            self._select(num_words=2, priority="due")
        struggling.assert_not_called()

    # Spares

    def test_spares_follow_the_lesson_words(self):
        self._answered(self.words[4], "W")
        selected = self._select(num_words=2, spares=2)
        assert len(selected) == 4
        assert self.words[4] in selected[:2]
        assert len(set(selected)) == 4

    # The preferences

    def test_the_preferences_default_to_three_words_struggling_first(self):
        assert UserPreference.get_audio_lesson_words(self.user) == 3
        assert UserPreference.get_audio_lesson_word_priority(self.user) == "struggling"

    def test_the_preferences_read_the_newest_valid_value(self):
        session.add(UserPreference(self.user, UserPreference.AUDIO_LESSON_WORDS, "5"))
        session.add(UserPreference(self.user, UserPreference.AUDIO_LESSON_WORD_PRIORITY, "due"))
        session.commit()
        assert UserPreference.get_audio_lesson_words(self.user) == 5
        assert UserPreference.get_audio_lesson_word_priority(self.user) == "due"

        session.add(UserPreference(self.user, UserPreference.AUDIO_LESSON_WORDS, "50"))
        session.commit()
        assert UserPreference.get_audio_lesson_words(self.user) == 3

    # A refused word's place

    def _generate(self, selected, unscheduled, words_wanted, refuse):
        generator = daily_lesson_generator.DailyLessonGenerator()
        generator._voice_synthesizer = MagicMock(get_audio_duration=MagicMock(return_value=60))
        generator._lesson_builder = MagicMock(build_daily_lesson=MagicMock(return_value="x.mp3"))

        def meaning_lesson(user_word, *args, **kwargs):
            if user_word in refuse:
                raise LessonNotCorrect("wrong", ["problem"])
            return MagicMock(name=f"lesson for {user_word.id}")

        with patch.object(generator, "generate_audio_lesson_meaning", side_effect=meaning_lesson), \
             patch.object(generator, "_say_at_learners_pace"), \
             patch.object(daily_lesson_generator.DailyAudioLesson, "add_meaning_segment"), \
             patch.object(UserWord, "as_dictionary", lambda self: {"id": self.id}):
            return generator.generate_daily_lesson(
                user=self.user,
                selected_words=selected,
                unscheduled_words=unscheduled,
                origin_language=self.language.code,
                translation_language=self.translation_language.code,
                cefr_level="B1",
                voice_variety=None,
                words_wanted=words_wanted,
            )

    def _taught(self, result):
        assert "error" not in result, result
        return [w["id"] for w in result["words"]]

    def test_a_refused_word_is_replaced_by_a_spare(self):
        first, refused, second, spare, unused = self.words
        result = self._generate(
            [first, refused, second, spare, unused], [], words_wanted=3, refuse={refused}
        )
        assert self._taught(result) == [first.id, second.id, spare.id]

    def test_two_refusals_still_make_a_full_lesson(self):
        a, b, c, d, e = self.words
        result = self._generate([a, b, c, d, e], [], words_wanted=3, refuse={a, c})
        assert self._taught(result) == [b.id, d.id, e.id]

    def test_without_words_wanted_every_word_is_taught(self):
        result = self._generate(self.words[:3], [], words_wanted=None, refuse=set())
        assert len(self._taught(result)) == 3

    def test_only_the_unscheduled_words_taught_are_scheduled(self):
        taught, spare = self._word(scheduled=False), self._word(scheduled=False)
        session.commit()
        result = self._generate(
            [taught, spare], [taught, spare], words_wanted=1, refuse=set()
        )
        assert self._taught(result) == [taught.id]
        assert BasicSRSchedule.find_by_user_word(taught) is not None
        assert BasicSRSchedule.find_by_user_word(spare) is None

    def test_when_every_word_is_refused_there_is_no_lesson(self):
        result = self._generate(self.words[:2], [], words_wanted=2, refuse=set(self.words[:2]))
        assert "error" in result

    # The Listen page says which words come next

    def _subscribe(self, lesson_type):
        from zeeguu.core.model.daily_audio_subscription import DailyAudioSubscription

        session.add(DailyAudioSubscription(self.user, self.language, lesson_type, None))
        session.commit()

    def test_vocabulary_daily_lessons_say_their_next_words(self):
        from zeeguu.core.audio_lessons.lesson_queries import subscription_fields

        self._subscribe("three_words_lesson")
        fields = subscription_fields(self.user, 0, False, False, language=self.language)
        words = fields["next_lesson_words"]
        assert len(words) == 3
        origins = {w.meaning.origin.content for w in self.words}
        assert {w["origin"] for w in words} <= origins
        assert all(w["translation"] for w in words)

    def test_the_preview_follows_the_word_count(self):
        from zeeguu.core.audio_lessons.lesson_queries import subscription_fields

        self._subscribe("three_words_lesson")
        session.add(UserPreference(self.user, UserPreference.AUDIO_LESSON_WORDS, "2"))
        session.commit()
        assert len(subscription_fields(self.user, 0, False, False, language=self.language)["next_lesson_words"]) == 2

    def test_other_daily_lessons_have_no_next_words(self):
        from zeeguu.core.audio_lessons.lesson_queries import subscription_fields

        self._subscribe("topic")
        assert "next_lesson_words" not in subscription_fields(self.user, 0, False, False, language=self.language)
