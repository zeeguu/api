from datetime import datetime

from sqlalchemy import TIMESTAMP, Column, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import relationship

from zeeguu.core.model.db import db
from zeeguu.core.model.language import Language
from zeeguu.core.model.user import User


class HiddenAudioLessonSituation(db.Model):
    """A situation (or topic) the learner removed from the situation picker in
    the daily lessons settings. It hides the situation from the picker only:
    the lessons in it stay in Past Lessons. Choosing it again for the daily
    lessons (configure_daily_subscription) brings it back.

    Keyed by raw_suggestion, the text as the learner typed it, which is what
    the picker saves and matches on.
    """

    __tablename__ = "hidden_audio_lesson_situation"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "language_id", "raw_suggestion", name="uq_hidden_situation_user_lang_raw"
        ),
        {"mysql_collate": "utf8mb4_unicode_ci"},
    )

    id = Column(Integer, primary_key=True)

    user_id = Column(Integer, ForeignKey(User.id, ondelete="CASCADE"), nullable=False)
    user = relationship(User)

    language_id = Column(Integer, ForeignKey(Language.id), nullable=False)
    language = relationship(Language)

    # Same length as daily_audio_lesson.raw_suggestion
    raw_suggestion = Column(String(128), nullable=False)

    created_at = Column(TIMESTAMP, default=datetime.utcnow)

    def __init__(self, user, language, raw_suggestion):
        self.user = user
        self.language = language
        self.raw_suggestion = raw_suggestion

    @classmethod
    def raw_suggestions_for(cls, user, language):
        """The raw suggestions this learner hid in this language."""
        rows = cls.query.filter_by(user_id=user.id, language_id=language.id).with_entities(cls.raw_suggestion)
        return {raw for (raw,) in rows}

    # --- transitions (caller commits) --------------------------------------

    @classmethod
    def hide(cls, session, user, language, raw_suggestion):
        if not cls._find(user, language, raw_suggestion):
            session.add(cls(user, language, raw_suggestion))

    @classmethod
    def unhide(cls, session, user, language, raw_suggestion):
        row = cls._find(user, language, raw_suggestion)
        if row:
            session.delete(row)

    @classmethod
    def _find(cls, user, language, raw_suggestion):
        return cls.query.filter_by(
            user_id=user.id, language_id=language.id, raw_suggestion=raw_suggestion
        ).first()
