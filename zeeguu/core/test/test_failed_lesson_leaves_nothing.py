"""A lesson that fails to generate leaves no lesson behind, only the error.

On 9 Dec 2026 the error was committed before the rollback, which saved the
half-built lesson with no segments and no audio: the learner's app could not
play it and kept loading, and the nightly job counted them as paused on it."""
from unittest import TestCase
from unittest.mock import MagicMock, patch

from zeeguu.core.audio_lessons import daily_lesson_generator
from zeeguu.core.audio_lessons.script_generator import LessonNotCorrect
from zeeguu.core.model import db
from zeeguu.core.model.audio_lesson_generation_progress import AudioLessonGenerationProgress
from zeeguu.core.model.daily_audio_lesson import DailyAudioLesson
from zeeguu.core.test.model_test_mixin import ModelTestMixIn
from zeeguu.core.test.rules.meaning_rule import MeaningRule
from zeeguu.core.test.rules.phrase_rule import PhraseRule
from zeeguu.core.test.rules.user_rule import UserRule
from zeeguu.core.test.rules.user_word_rule import UserWordRule


class FailedLessonLeavesNothingTest(ModelTestMixIn, TestCase):
    def setUp(self):
        super().setUp()
        self.user = UserRule().user
        self.progress = AudioLessonGenerationProgress.create_for_user(self.user)
        db.session.commit()
        self.generator = daily_lesson_generator.DailyLessonGenerator()
        self.generator._voice_synthesizer = MagicMock()
        self.generator._lesson_builder = MagicMock()

    def _generate(self, **kwargs):
        return self.generator.generate_daily_lesson(
            user=self.user,
            origin_language=self.user.learned_language.code,
            translation_language=self.user.native_language.code,
            cefr_level="B1",
            voice_variety=None,
            progress=self.progress,
            **kwargs,
        )

    def _assert_nothing_left_but_the_error(self, result):
        assert "error" in result
        db.session.expire_all()
        assert DailyAudioLesson.query.filter_by(user_id=self.user.id).count() == 0
        progress = AudioLessonGenerationProgress.query.get(self.progress.id)
        assert progress.status == "error"

    def test_a_dialogue_that_cannot_be_written(self):
        with patch.object(
            self.generator, "generate_audio_lesson_dialogue", side_effect=Exception("0 answers marked")
        ):
            result = self._generate(
                selected_words=[],
                unscheduled_words=[],
                canonical_suggestion="German politics",
                lesson_type="topic",
            )

        self._assert_nothing_left_but_the_error(result)
        assert "0 answers marked" in self.progress.message

    def test_a_lesson_where_every_word_is_refused(self):
        words = [
            UserWordRule(
                self.user,
                MeaningRule(
                    PhraseRule(language=self.user.learned_language).phrase,
                    PhraseRule(language=self.user.native_language).phrase,
                ).meaning,
            ).user_word
            for _ in range(2)
        ]
        db.session.commit()

        with patch.object(
            self.generator,
            "generate_audio_lesson_meaning",
            side_effect=LessonNotCorrect("wrong", ["problem"]),
        ), patch.object(self.generator, "_say_at_learners_pace"):
            result = self._generate(selected_words=words, unscheduled_words=[])

        self._assert_nothing_left_but_the_error(result)

    def test_a_failed_build_schedules_none_of_its_words(self):
        from zeeguu.core.word_scheduling.basicSR.basicSR import BasicSRSchedule

        word = UserWordRule(
            self.user,
            MeaningRule(
                PhraseRule(language=self.user.learned_language).phrase,
                PhraseRule(language=self.user.native_language).phrase,
            ).meaning,
        ).user_word
        word.fit_for_study = True
        db.session.commit()
        self.generator._lesson_builder = MagicMock(
            build_daily_lesson=MagicMock(side_effect=Exception("TTS down"))
        )

        with patch.object(
            self.generator, "generate_audio_lesson_meaning", return_value=MagicMock()
        ), patch.object(self.generator, "_say_at_learners_pace"), patch.object(
            daily_lesson_generator.DailyAudioLesson, "add_meaning_segment"
        ):
            result = self._generate(selected_words=[word], unscheduled_words=[word])

        self._assert_nothing_left_but_the_error(result)
        assert BasicSRSchedule.find_by_user_word(word) is None
