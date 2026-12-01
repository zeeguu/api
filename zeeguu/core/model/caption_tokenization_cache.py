from datetime import datetime, timedelta
import logging

from sqlalchemy import Column, DateTime, ForeignKey, Integer, UnicodeText
from sqlalchemy.exc import OperationalError

from zeeguu.core.model.db import db
from zeeguu.core.model.race_safe import find_or_create_and_report

log = logging.getLogger(__name__)


class CaptionTokenizationCache(db.Model):
    """
    Caches the Stanza-based tokenized text for video captions to avoid
    re-running tokenization on every GET /user_video. Mirrors the
    ArticleTokenizationCache pattern.

    Captions are immutable once a video is ingested, so entries are populated
    lazily on first read and cleared via `delete_for_language` (after a
    tokenization/MWE change) or `delete_older_than` (age sweep).
    """

    __tablename__ = "caption_tokenization_cache"

    caption_id = Column(
        Integer, ForeignKey("caption.id", ondelete="CASCADE"), primary_key=True
    )
    tokenized_text = Column(UnicodeText)
    created_at = Column(DateTime, default=datetime.now)

    @classmethod
    def find_or_create(cls, session, caption_id, tokenized_text=None):
        """Find existing cache row or create one inside a savepoint so a
        concurrent insert race or lock wait never rolls back earlier rows in
        the caller's transaction.

        Returns None on OperationalError; callers must guard against None.
        """
        try:
            row, created = find_or_create_and_report(
                session,
                cls,
                {"caption_id": caption_id},
                lambda: cls(caption_id=caption_id, tokenized_text=tokenized_text),
                commit=False,
            )
        except OperationalError as e:
            log.warning(
                f"[CACHE] OperationalError during cache creation for caption "
                f"{caption_id}: {e}"
            )
            return None

        if not created and tokenized_text is not None and not row.tokenized_text:
            row.tokenized_text = tokenized_text
        return row

    @classmethod
    def get_many(cls, session, caption_ids):
        """One query for many caption ids. Returns {caption_id: tokenized_text_json_string}."""
        if not caption_ids:
            return {}
        rows = (
            session.query(cls.caption_id, cls.tokenized_text)
            .filter(cls.caption_id.in_(caption_ids))
            .all()
        )
        return {cid: tok for (cid, tok) in rows}

    @classmethod
    def count_for_language(cls, session, language_code):
        """How many cache entries belong to video captions in `language_code`."""
        return cls._query_for_language(session, language_code).count()

    @classmethod
    def delete_for_language(cls, session, language_code):
        """Drop every cache entry for one language. Returns rows deleted."""
        deleted = (
            session.query(cls)
            .filter(
                cls.caption_id.in_(
                    cls._caption_ids_for_language(session, language_code)
                )
            )
            .delete(synchronize_session=False)
        )
        session.commit()
        log.info(
            f"[CACHE] Deleted {deleted} caption-cache entries for language {language_code}"
        )
        return deleted

    @classmethod
    def _caption_ids_for_language(cls, session, language_code):
        """Sub-selectable query over caption ids whose video is in `language_code`."""
        from zeeguu.core.model.caption import Caption
        from zeeguu.core.model.language import Language
        from zeeguu.core.model.video import Video

        return (
            session.query(Caption.id)
            .join(Video, Video.id == Caption.video_id)
            .join(Language, Language.id == Video.language_id)
            .filter(Language.code == language_code)
            .scalar_subquery()
        )

    @classmethod
    def _query_for_language(cls, session, language_code):
        """Cache rows whose caption belongs to a video in `language_code`."""
        return session.query(cls.caption_id).filter(
            cls.caption_id.in_(cls._caption_ids_for_language(session, language_code))
        )

    @classmethod
    def delete_older_than(cls, session, days=30):
        cutoff = datetime.now() - timedelta(days=days)
        deleted = session.query(cls).filter(cls.created_at < cutoff).delete()
        session.commit()
        log.info(
            f"[CACHE-CLEANUP] Deleted {deleted} caption-cache entries older than {days} days"
        )
        return deleted
