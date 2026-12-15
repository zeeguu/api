from datetime import datetime

from sqlalchemy import TIMESTAMP, Column, Enum, ForeignKey, Index, Integer

from zeeguu.core.model.db import db
from zeeguu.core.model.language import Language
from zeeguu.core.model.user import User


class DailyLessonGenerationLog(db.Model):
    """
    A daily audio lesson made for a learner: one row per lesson saved, written
    in the transaction that saves it, so a generation that fails leaves none.

    The daily limit on making lessons again is counted here
    (lesson_regeneration), not on the lessons themselves: deleting a lesson
    deletes no row here, so it cannot reset the limit. The rows also say how
    often learners ask for lessons and regenerate them.

    kind:
        nightly: the day's lesson made by the nightly job
        requested: the day's first lesson in a language, asked for in the app
        regeneration: one more lesson in a language that already had one
            that day: made again after a change of settings, or asked for
            after the day's lesson was deleted
    """

    __tablename__ = "daily_lesson_generation_log"
    __table_args__ = (
        Index("ix_daily_lesson_generation_log_user_created", "user_id", "created_at"),
        {"mysql_collate": "utf8mb4_unicode_ci"},
    )

    NIGHTLY = "nightly"
    REQUESTED = "requested"
    REGENERATION = "regeneration"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey(User.id, ondelete="CASCADE"), nullable=False)
    language_id = Column(Integer, ForeignKey(Language.id), nullable=False)
    # NULL once the lesson is deleted: the row stays, for the limit
    daily_audio_lesson_id = Column(
        Integer, ForeignKey("daily_audio_lesson.id", ondelete="SET NULL"), nullable=True
    )
    kind = Column(Enum(NIGHTLY, REQUESTED, REGENERATION), nullable=False)
    created_at = Column(TIMESTAMP, nullable=False, default=datetime.utcnow)

    def __init__(self, user, language, lesson, kind):
        self.user_id = user.id
        self.language_id = language.id
        self.daily_audio_lesson_id = lesson.id
        self.kind = kind
        self.created_at = datetime.utcnow()

    @classmethod
    def _between(cls, user, start, end):
        return cls.query.filter(
            cls.user_id == user.id, cls.created_at >= start, cls.created_at <= end
        )

    @classmethod
    def made_in_language(cls, user, language, start, end):
        """Has a lesson in this language been made between start and end?"""
        return (
            cls._between(user, start, end).filter(cls.language_id == language.id).first()
            is not None
        )

    @classmethod
    def regeneration_count(cls, user, start, end):
        """The learner's regenerations between start and end, in any language."""
        return cls._between(user, start, end).filter(cls.kind == cls.REGENERATION).count()
