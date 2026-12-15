"""Regenerating today's daily lesson after its settings change: one
regeneration a day per learner, counted in the log of lessons made; an
unheard lesson replaced is deleted, a started one kept in history
(lesson_settings)."""

import os
import tempfile
from contextlib import contextmanager
from datetime import datetime, timedelta
from unittest.mock import patch

from zeeguu.core.audio_lessons import (
    daily_lesson_generator,
    lesson_lifecycle,
    lesson_queries,
    lesson_settings,
)
from zeeguu.core.audio_lessons.daily_lesson_generator import DailyLessonGenerator
from zeeguu.core.model.daily_audio_lesson import DailyAudioLesson
from zeeguu.core.model.daily_audio_subscription import DailyAudioSubscription
from zeeguu.core.model.daily_lesson_generation import DailyLessonGeneration
from zeeguu.core.model.language import Language
from zeeguu.core.model.db import db
from zeeguu.core.model.user_preference import UserPreference
from zeeguu.core.test.model_test_mixin import ModelTestMixIn
from zeeguu.core.test.rules.user_rule import UserRule

session = db.session


class LessonRegenerationTest(ModelTestMixIn):
    def setUp(self):
        super().setUp()
        self.user = UserRule().user
        self.language = self.user.learned_language
        self.sub = DailyAudioSubscription(self.user, self.language, "topic", "cooking")
        session.add(self.sub)
        session.commit()
        self._folder = tempfile.TemporaryDirectory()
        os.makedirs(os.path.join(self._folder.name, "audio", "daily_lessons"))
        self.lesson = self._lesson("cooking")

    def tearDown(self):
        self._folder.cleanup()
        super().tearDown()

    def _lesson(self, subject, created_at=None, kind=DailyLessonGeneration.REQUESTED):
        """A lesson made, and its row in the log of lessons made."""
        lesson = DailyAudioLesson(
            user=self.user, created_by="test", duration_seconds=600,
            language=self.language, lesson_type="topic",
        )
        lesson.raw_suggestion = subject
        lesson.made_with = lesson_settings.settings_for(self.user, self.language, "topic", subject)
        lesson.created_at = created_at or datetime.utcnow()
        session.add(lesson)
        session.flush()
        self._log(kind, created_at=lesson.created_at, lesson=lesson)
        open(os.path.join(self._folder.name, "audio", "daily_lessons", f"{lesson.id}.mp3"), "w").close()
        return lesson

    def _log(self, kind, language=None, created_at=None, lesson=None):
        row = DailyLessonGeneration(self.user, language or self.language, lesson or self.lesson, kind)
        row.created_at = created_at or datetime.utcnow()
        session.add(row)
        session.commit()

    def _other_language(self):
        return Language.find_or_create("fr" if self.language.code != "fr" else "es")

    def _delete(self, lesson):
        with self._with_audio():
            assert "error" not in lesson_lifecycle.delete_lesson_for_user(self.user, lesson.id)

    def _choose(self, subject):
        self.sub.configure("topic", subject)
        session.commit()

    @contextmanager
    def _with_audio(self):
        with patch.object(lesson_queries, "ZEEGUU_DATA_FOLDER", self._folder.name), \
                patch.object(daily_lesson_generator, "ZEEGUU_DATA_FOLDER", self._folder.name), \
                patch.object(lesson_lifecycle, "ZEEGUU_DATA_FOLDER", self._folder.name), \
                patch.object(daily_lesson_generator, "is_language_supported_for_audio", return_value=True):
            yield

    def _today(self):
        with self._with_audio():
            return lesson_queries.get_todays_lesson_for_user(
                self.user, include_paused=True, language=self.language
            )

    def _prepare(self, subject):
        with self._with_audio():
            return DailyLessonGenerator().prepare_lesson_generation(
                self.user, 0, subject, "topic", raw_suggestion=subject
            )

    def _history(self):
        with self._with_audio():
            result = lesson_queries.get_past_daily_lessons_for_user(self.user)
        return [lesson["lesson_id"] for lesson in result["lessons"]]

    # --- settings changed ---------------------------------------------------

    def test_the_same_settings_are_no_change(self):
        assert not lesson_settings.settings_changed(
            self.lesson, lesson_settings.wanted_settings(self.user, self.language, self.lesson)
        )

    def test_another_subject_is_a_change(self):
        self._choose("football")
        assert lesson_settings.settings_changed(
            self.lesson, lesson_settings.wanted_settings(self.user, self.language, self.lesson)
        )

    def test_another_pace_is_a_change(self):
        UserPreference.set_audio_lesson_answer_time(session, self.user, 2)
        session.commit()
        assert lesson_settings.settings_changed(
            self.lesson, lesson_settings.wanted_settings(self.user, self.language, self.lesson)
        )

    def test_a_lesson_from_before_settings_were_kept_compares_type_and_subject(self):
        self.lesson.made_with = None
        UserPreference.set_audio_lesson_answer_time(session, self.user, 2)
        session.commit()
        wanted = lesson_settings.wanted_settings(self.user, self.language, self.lesson)
        assert not lesson_settings.settings_changed(self.lesson, wanted)
        self._choose("football")
        wanted = lesson_settings.wanted_settings(self.user, self.language, self.lesson)
        assert lesson_settings.settings_changed(self.lesson, wanted)

    # --- can_regenerate on today's lesson -----------------------------------

    def test_unchanged_lesson_cannot_be_regenerated(self):
        assert self._today()["can_regenerate"] is False

    def test_changed_lesson_can_be_regenerated_once(self):
        self._choose("football")
        assert self._today()["can_regenerate"] is True
        self._lesson("football", kind=DailyLessonGeneration.REGENERATION)
        self._choose("sleep")
        assert self._today()["can_regenerate"] is False

    # --- the generate path (prepare_lesson_generation) ----------------------

    def test_asking_again_with_the_same_settings_returns_the_lesson(self):
        assert self._prepare("cooking")["lesson_id"] == self.lesson.id

    def test_asking_with_other_settings_prepares_a_replacement(self):
        result = self._prepare("football")
        assert "lesson_id" not in result
        assert result["replaces_lesson_id"] == self.lesson.id
        assert result["made_with"]["subject"] == "football"
        assert result["generation_kind"] == DailyLessonGeneration.REGENERATION

    def test_the_days_first_lesson_is_no_regeneration(self):
        self._delete(self.lesson)
        DailyLessonGeneration.query.delete()
        session.commit()
        assert self._prepare("cooking")["generation_kind"] == DailyLessonGeneration.REQUESTED

    def test_with_the_regeneration_used_the_lesson_there_is_comes_back(self):
        second = self._lesson("football", kind=DailyLessonGeneration.REGENERATION)
        assert self._prepare("sleep")["lesson_id"] == second.id

    def test_a_lesson_asked_for_after_deleting_todays_is_a_regeneration(self):
        self._delete(self.lesson)
        result = self._prepare("cooking")
        assert "lesson_id" not in result
        assert result["generation_kind"] == DailyLessonGeneration.REGENERATION

    def test_deleting_lessons_does_not_reset_the_limit(self):
        second = self._lesson("football", kind=DailyLessonGeneration.REGENERATION)
        self._delete(self.lesson)
        self._delete(second)
        assert self._prepare("sleep")["status_code"] == 429

    def test_the_limit_is_per_learner_not_per_language(self):
        self._log(DailyLessonGeneration.REGENERATION, language=self._other_language())
        assert self._prepare("football")["lesson_id"] == self.lesson.id

    def test_the_days_first_lesson_in_another_language_does_not_count(self):
        self._log(DailyLessonGeneration.REQUESTED, language=self._other_language())
        self._choose("football")
        assert self._today()["can_regenerate"] is True

    def test_yesterdays_regenerations_do_not_count(self):
        self._log(DailyLessonGeneration.REGENERATION, created_at=datetime.utcnow() - timedelta(days=1))
        assert lesson_settings.regeneration_left(self.user)

    # --- history ------------------------------------------------------------

    def test_an_unheard_lesson_replaced_is_deleted_and_still_counts(self):
        old_id = self.lesson.id
        new = self._lesson("football", kind=DailyLessonGeneration.REGENERATION)
        with self._with_audio():
            lesson_settings.delete_if_unheard(self.user, old_id)
        assert DailyAudioLesson.query.get(old_id) is None
        assert self._today()["lesson_id"] == new.id
        assert old_id not in self._history()
        assert DailyLessonGeneration.query.filter_by(user_id=self.user.id).count() == 2

    def test_a_started_lesson_replaced_stays_in_history(self):
        self.lesson.pause_at(60)
        session.commit()
        new = self._lesson("football", kind=DailyLessonGeneration.REGENERATION)
        with self._with_audio():
            lesson_settings.delete_if_unheard(self.user, self.lesson.id)
        assert DailyAudioLesson.query.get(self.lesson.id) is not None
        assert self._today()["lesson_id"] == new.id
        assert self._history() == [self.lesson.id]

    def test_todays_lesson_is_not_in_history(self):
        assert self._history() == []

    def test_another_learners_lesson_is_not_deleted(self):
        other = UserRule().user
        with self._with_audio():
            lesson_settings.delete_if_unheard(other, self.lesson.id)
        assert DailyAudioLesson.query.get(self.lesson.id) is not None
