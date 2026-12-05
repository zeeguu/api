"""Today's lesson counts as missing once the learner chose another subject,
as long as they have not started it."""

from datetime import datetime

from zeeguu.core.audio_lessons import lesson_queries
from zeeguu.core.model.daily_audio_lesson import DailyAudioLesson
from zeeguu.core.model.daily_audio_subscription import DailyAudioSubscription
from zeeguu.core.model.db import db
from zeeguu.core.test.model_test_mixin import ModelTestMixIn
from zeeguu.core.test.rules.user_rule import UserRule

session = db.session


class LessonSupersededBySettingsTest(ModelTestMixIn):
    def setUp(self):
        super().setUp()
        self.user = UserRule().user
        self.language = self.user.learned_language
        self.lesson = DailyAudioLesson(
            user=self.user,
            created_by="test",
            duration_seconds=600,
            language=self.language,
            lesson_type="topic",
        )
        self.lesson.raw_suggestion = "cooking"
        self.lesson.created_at = datetime.utcnow()
        session.add(self.lesson)
        self.sub = DailyAudioSubscription(self.user, self.language, "topic", "cooking")
        session.add(self.sub)
        session.commit()

    def _choose(self, lesson_type, suggestion):
        self.sub.configure(lesson_type, suggestion)
        session.commit()

    def _superseded(self):
        return lesson_queries.superseded_by_settings(self.lesson, self.user, self.language)

    def test_same_subject_is_kept(self):
        assert not self._superseded()

    def test_same_subject_in_other_case_or_spacing_is_kept(self):
        self._choose("topic", "  Cooking ")
        assert not self._superseded()

    def test_another_topic_supersedes_a_lesson_not_started(self):
        self._choose("topic", "football")
        assert self._superseded()

    def test_another_lesson_type_supersedes_it(self):
        self._choose("three_words_lesson", None)
        assert self._superseded()

    def test_a_started_lesson_is_kept(self):
        # At A0 the next situation is picked after a lesson: the lesson just
        # heard stays
        self.lesson.pause_at(30)
        self._choose("topic", "football")
        assert not self._superseded()

    def test_a_completed_lesson_is_kept(self):
        self.lesson.last_completed_at = datetime.utcnow()
        self._choose("topic", "football")
        assert not self._superseded()

    def test_lessons_turned_off_keep_it(self):
        self._choose("topic", "football")
        self.sub.set_enabled(False)
        session.commit()
        assert not self._superseded()

    def test_todays_lesson_is_none_once_superseded(self):
        self._choose("topic", "football")
        result = lesson_queries.get_todays_lesson_for_user(
            self.user, include_paused=True, language=self.language
        )
        assert not result.get("lesson_id")
        assert result.get("lesson") is None
