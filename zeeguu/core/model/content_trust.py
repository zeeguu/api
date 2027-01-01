import math
from datetime import datetime

from zeeguu.core.model.db import db
from zeeguu.core.model.user import User


class ContentTrust(db.Model):
    """
    How far a generated artifact (an example sentence; later simplified
    articles, summaries, audio lessons) has proven itself: automated checks,
    learners who used it without complaint, teachers who confirmed it, reports.

    One row per artifact, created at its first signal: most generated content
    is never used or reported, and has no row. No row reads as unverified with
    log_odds 0, so join it with a LEFT JOIN (`is_about`).

    Each trusted artifact type has a nullable UNIQUE foreign key column here
    with ON DELETE CASCADE, so no content table is altered and deleting an
    artifact (via ORM, bulk delete, or raw SQL) cleans up its trust, signals,
    and reports automatically.

    Written only by ContentTrustService, which holds the weights and rules.
    """

    __tablename__ = "content_trust"
    __table_args__ = (
        {"mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_bin"},
    )

    UNVERIFIED = "unverified"
    AUTO_VERIFIED = "auto_verified"  # an automated check passed
    ACCEPTED = "accepted"  # enough clean uses
    CONFIRMED = "confirmed"  # a teacher or admin vouched for it
    REJECTED = "rejected"  # not to be shown
    STATES = (UNVERIFIED, AUTO_VERIFIED, ACCEPTED, CONFIRMED, REJECTED)

    # Artifact table name -> nullable UNIQUE FK column on ContentTrust.
    _ARTIFACT_COLUMNS = {
        "example_sentence": "example_sentence_id",
        "article": "article_id",
    }

    id = db.Column(db.Integer, primary_key=True)
    example_sentence_id = db.Column(
        db.Integer,
        db.ForeignKey("example_sentence.id", ondelete="CASCADE"),
        unique=True,
        nullable=True,
    )
    article_id = db.Column(
        db.Integer,
        db.ForeignKey("article.id", ondelete="CASCADE"),
        unique=True,
        nullable=True,
    )
    state = db.Column(db.Enum(*STATES), nullable=False, default=UNVERIFIED)
    log_odds = db.Column(db.Float, nullable=False, default=0.0)
    # Distinct users: ContentTrustUserSignal, UserContentBrokenReport
    clean_uses = db.Column(db.Integer, nullable=False, default=0)
    report_count = db.Column(db.Integer, nullable=False, default=0)
    rejected_reason = db.Column(db.Text)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.now, onupdate=datetime.now)

    def __init__(self, artifact):
        setattr(self, self._column_name_for(artifact), artifact.id)
        # Set here and not only as column defaults, which apply at flush
        self.state = self.UNVERIFIED
        self.log_odds = 0.0
        self.clean_uses = 0
        self.report_count = 0

    def __repr__(self):
        target = next(
            (
                f"{table} {getattr(self, col)}"
                for table, col in self._ARTIFACT_COLUMNS.items()
                if getattr(self, col) is not None
            ),
            "?",
        )
        return f"<ContentTrust {target}: {self.state} {self.log_odds:+.2f}>"

    @property
    def p_good(self):
        return 1 / (1 + math.exp(-self.log_odds))

    @classmethod
    def _column_name_for(cls, model_or_artifact):
        table = model_or_artifact.__tablename__
        column = cls._ARTIFACT_COLUMNS.get(table)
        if column is None:
            raise ValueError(f"ContentTrust does not support {table!r}")
        return column

    @classmethod
    def lookup_key(cls, artifact):
        """Column-value dict identifying this artifact's trust row."""
        return {cls._column_name_for(artifact): artifact.id}

    @classmethod
    def is_about(cls, model):
        """The condition to join it to a model on."""
        return getattr(cls, cls._column_name_for(model)) == model.id

    @classmethod
    def find(cls, session, artifact):
        return session.query(cls).filter_by(**cls.lookup_key(artifact)).one_or_none()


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
