import math
from datetime import datetime

from zeeguu.core.model.db import db
from zeeguu.core.model.user import User


class ContentTrust(db.Model):
    """
    How far a generated artifact (an example sentence; later simplified
    articles, summaries, audio lessons) has proven itself: automated checks,
    learners who used it without complaint, teachers who confirmed it, reports.

    One row per artifact, pointed at by the artifact's nullable
    content_trust_id and created at its first signal. No row reads as
    unverified with log_odds 0, so join it with a LEFT JOIN.

    Written only by ContentTrustService, which holds the weights and rules.
    """

    __tablename__ = "content_trust"
    __table_args__ = {"mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_bin"}

    UNVERIFIED = "unverified"
    AUTO_VERIFIED = "auto_verified"  # an automated check passed
    ACCEPTED = "accepted"  # enough clean uses
    CONFIRMED = "confirmed"  # a teacher or admin vouched for it
    REJECTED = "rejected"  # not to be shown
    STATES = (UNVERIFIED, AUTO_VERIFIED, ACCEPTED, CONFIRMED, REJECTED)

    id = db.Column(db.Integer, primary_key=True)
    state = db.Column(db.Enum(*STATES), nullable=False, default=UNVERIFIED)
    log_odds = db.Column(db.Float, nullable=False, default=0.0)
    # Distinct users: ContentTrustUserSignal, UserContentBrokenReport
    clean_uses = db.Column(db.Integer, nullable=False, default=0)
    report_count = db.Column(db.Integer, nullable=False, default=0)
    rejected_reason = db.Column(db.Text)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.now, onupdate=datetime.now)

    def __init__(self):
        # Set here and not only as column defaults, which apply at flush
        self.state = self.UNVERIFIED
        self.log_odds = 0.0
        self.clean_uses = 0
        self.report_count = 0

    def __repr__(self):
        return f"<ContentTrust {self.id}: {self.state} {self.log_odds:+.2f}>"

    @property
    def probability(self):
        return 1 / (1 + math.exp(-self.log_odds))


class ContentTrustUserSignal(db.Model):
    """
    That this user gave this kind of signal in favor of the artifact, so each
    user counts once: a learner who practices one example 20 times is one
    clean use. Reports are UserContentBrokenReport rows.
    """

    __tablename__ = "content_trust_user_signal"
    __table_args__ = (
        db.UniqueConstraint(
            "content_trust_id", "user_id", "signal_type", name="uq_content_trust_user_signal"
        ),
        {"mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_bin"},
    )

    CLEAN_USE = "clean_use"
    CONFIRMATION = "confirmation"
    TYPES = (CLEAN_USE, CONFIRMATION)

    id = db.Column(db.Integer, primary_key=True)
    content_trust_id = db.Column(
        db.Integer, db.ForeignKey(ContentTrust.id, ondelete="CASCADE"), nullable=False
    )
    user_id = db.Column(db.Integer, db.ForeignKey(User.id, ondelete="CASCADE"), nullable=False)
    signal_type = db.Column(db.Enum(*TYPES), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.now)
