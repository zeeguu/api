from datetime import datetime

from sqlalchemy import TIMESTAMP, Column, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import relationship

from zeeguu.core.model.db import db
from zeeguu.core.model.language import Language
from zeeguu.core.model.user import User

# The lesson types with a subject the learner can remove from their past ones
HIDEABLE_LESSON_TYPES = ("situation", "topic")


class HiddenAudioLessonSubject(db.Model):
    """A situation or topic the learner removed from their past ones in the
    daily lessons settings. It hides it from that list only: the lessons in it
    stay in Past Lessons. Choosing it again for the daily lessons
    (configure_daily_subscription) brings it back.

    Keyed by lesson_type and raw_suggestion, the text as the learner typed it,
    which is what the settings save and match on: removing the topic "Travel"
    leaves the situation "Travel" where it is.
    """

    __tablename__ = "hidden_audio_lesson_subject"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "language_id", "lesson_type", "raw_suggestion", name="uq_hidden_subject_user_lang_type_raw"
        ),
        {"mysql_collate": "utf8mb4_unicode_ci"},
    )

    id = Column(Integer, primary_key=True)

    user_id = Column(Integer, ForeignKey(User.id, ondelete="CASCADE"), nullable=False)
    user = relationship(User)

    language_id = Column(Integer, ForeignKey(Language.id), nullable=False)
    language = relationship(Language)

    # One of HIDEABLE_LESSON_TYPES; same length as daily_audio_lesson.lesson_type
    lesson_type = Column(String(20), nullable=False)

    # Same length as daily_audio_lesson.raw_suggestion
    raw_suggestion = Column(String(128), nullable=False)

    created_at = Column(TIMESTAMP, default=datetime.utcnow)

    def __init__(self, user, language, lesson_type, raw_suggestion):
        self.user = user
        self.language = language
        self.lesson_type = lesson_type
        self.raw_suggestion = raw_suggestion

    @classmethod
    def hidden_for(cls, user, language):
        """{(lesson_type, raw_suggestion)} this learner hid in this language."""
        rows = cls.query.filter_by(user_id=user.id, language_id=language.id).with_entities(
            cls.lesson_type, cls.raw_suggestion
        )
        return {(lesson_type, raw) for (lesson_type, raw) in rows}

    # --- transitions (caller commits) --------------------------------------

    @classmethod
    def hide(cls, session, user, language, lesson_type, raw_suggestion):
        if not cls._find(user, language, lesson_type, raw_suggestion):
            session.add(cls(user, language, lesson_type, raw_suggestion))

    @classmethod
    def unhide(cls, session, user, language, lesson_type, raw_suggestion):
        row = cls._find(user, language, lesson_type, raw_suggestion)
        if row:
            session.delete(row)

    @classmethod
    def _find(cls, user, language, lesson_type, raw_suggestion):
        return cls.query.filter_by(
            user_id=user.id, language_id=language.id, lesson_type=lesson_type, raw_suggestion=raw_suggestion
        ).first()
