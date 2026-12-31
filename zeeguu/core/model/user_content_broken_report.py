from datetime import datetime

from zeeguu.core.model.content_trust import ContentTrust
from zeeguu.core.model.db import db
from zeeguu.core.model.user import User


class UserContentBrokenReport(db.Model):
    """
    A user reported a generated artifact as broken: any artifact, by its trust
    row. At most one per user and artifact. Written by
    ContentTrustService.record_report, which also applies it to the trust.

    The general form of UserArticleBrokenReport. Article reports are written to
    both while they move here (UserArticleBrokenReport.create).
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
