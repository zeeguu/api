from datetime import datetime

from zeeguu.core.model.content_trust import ContentTrust
from zeeguu.core.model.db import db
from zeeguu.core.model.user import User


class UserContentBrokenReport(db.Model):
    """
    A user reported a generated artifact as broken: any artifact, by its trust
    row. At most one per user and artifact. Written by
    ContentTrustService.record_report, which also applies it to the trust.
    """

    __tablename__ = "user_content_broken_report"
    __table_args__ = (
        db.UniqueConstraint("user_id", "content_trust_id", name="uq_user_content_broken_report"),
        {"mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_bin"},
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey(User.id, ondelete="CASCADE"), nullable=False)
    user = db.relationship(User)
    content_trust_id = db.Column(
        db.Integer, db.ForeignKey(ContentTrust.id, ondelete="CASCADE"), nullable=False
    )
    report_time = db.Column(db.DateTime, nullable=False, default=datetime.now)
    reason = db.Column(db.Text)

    @classmethod
    def find(cls, session, user, content_trust_id):
        return (
            session.query(cls)
            .filter_by(user_id=user.id, content_trust_id=content_trust_id)
            .one_or_none()
        )

    @classmethod
    def all_for_artifact(cls, session, artifact):
        """All broken reports for an artifact, or [] if it has no trust row."""
        trust = ContentTrust.find(session, artifact)
        if not trust:
            return []
        return session.query(cls).filter_by(content_trust_id=trust.id).all()

    @classmethod
    def count_for_artifact(cls, session, artifact):
        trust = ContentTrust.find(session, artifact)
        return trust.report_count if trust else 0

    @classmethod
    def reported_ids_for_user(cls, session, user, model):
        """IDs of rows of `model` (e.g. Article) that `user` has reported."""
        fk_col = getattr(ContentTrust, ContentTrust._column_name_for(model))
        rows = (
            session.query(fk_col)
            .join(cls, cls.content_trust_id == ContentTrust.id)
            .filter(cls.user_id == user.id, fk_col.isnot(None))
            .all()
        )
        return [row[0] for row in rows]

    @classmethod
    def report_article(cls, session, user, article, reason=None):
        """Record a broken-article report in ContentTrust and mark
        `article.broken` once its trust is rejected. Returns `(trust, was_marked)`."""
        from zeeguu.core.llm_services.content_trust_service import ContentTrustService
        from zeeguu.core.model.article_broken_code_map import (
            ArticleBrokenMap,
            LowQualityTypes,
        )

        # Inserts the UserContentBrokenReport row (idempotently) and updates
        # report_count, log_odds, and state on the article's ContentTrust row.
        trust = ContentTrustService.record_report(session, article, user, reason)

        # Article feeds and search still filter on article.broken (not ContentTrust yet).
        was_marked = False
        if trust.state == ContentTrust.REJECTED:
            existing_mark = ArticleBrokenMap.query.filter(
                ArticleBrokenMap.article_id == article.id,
                ArticleBrokenMap.broken_code == LowQualityTypes.USER_REPORTED,
            ).first()
            if not existing_mark:
                article.set_as_broken(session, LowQualityTypes.USER_REPORTED)
                was_marked = True

        session.commit()
        return trust, was_marked
