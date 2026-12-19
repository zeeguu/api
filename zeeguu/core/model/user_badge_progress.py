from sqlalchemy.exc import IntegrityError

from zeeguu.core.model.db import db


class UserBadgeProgress(db.Model):
    """
        Tracks a user's current value for a specific activity type.
        Used to determine badge threshold eligibility.
    """
    __tablename__ = "user_badge_progress"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    badge_category_id = db.Column(db.Integer, db.ForeignKey("badge_category.id"), nullable=False)
    value = db.Column(db.Integer, nullable=False, default=0)

    __table_args__ = (
        db.UniqueConstraint("user_id", "badge_category_id"),
    )

    badge_category = db.relationship("BadgeCategory")
    user = db.relationship("User")

    def __init__(
            self,
            user_id,
            badge_category_id,
            value=0
    ):
        self.user_id = user_id
        self.badge_category_id = badge_category_id
        self.value = value

    def __repr__(self):
        return f"<UserBadgeProgress User:{self.user_id} BadgeCategory:{self.badge_category_id} Value:{self.value}>"

    @classmethod
    def find_all(cls, user_id: int) -> list["UserBadgeProgress"]:
        """Return all metric records for a user."""
        return cls.query.filter_by(user_id=user_id).all()

    @classmethod
    def find(cls, user_id: int, badge_category_ids: list[int]) -> list["UserBadgeProgress"]:
        """Return metric records for the given activity type IDs."""
        if not badge_category_ids:
            return []
        return cls.query.filter(cls.user_id == user_id, cls.badge_category_id.in_(badge_category_ids)).all()

    @classmethod
    def _upsert_with_lock(
            cls,
            session,
            user_id: int,
            badge_category_id: int,
            initial_value: int,
            update_fn,
    ) -> "UserBadgeProgress":
        """
        Race-safe fetch-or-create and mutate for (user_id, badge_category_id).

        Avoids InnoDB gap-lock deadlocks on missing rows (by never taking
        FOR UPDATE before the row exists) and prevents both duplicate-key
        IntegrityErrors and lost updates under MySQL REPEATABLE READ.
        Does not commit.
        """
        record = session.query(cls).filter_by(
            user_id=user_id,
            badge_category_id=badge_category_id,
        ).one_or_none()

        if record is None:
            try:
                with session.begin_nested():
                    record = cls(
                        user_id=user_id,
                        badge_category_id=badge_category_id,
                        value=initial_value,
                    )
                    session.add(record)
                return record
            except IntegrityError:
                # Another request inserted the row first. Now that it exists,
                # lock it exclusively (avoiding S->X upgrade deadlocks) and
                # populate_existing() so we see the winner's committed value.
                record = (
                    session.query(cls)
                    .filter_by(
                        user_id=user_id,
                        badge_category_id=badge_category_id,
                    )
                    .with_for_update()
                    .populate_existing()
                    .one_or_none()
                )
                if record is None:
                    raise
        else:
            # Flush any prior modification to this row in the same transaction
            # before refreshing, then acquire an exclusive row lock so we read
            # the latest committed value rather than a stale REPEATABLE READ
            # snapshot.
            if session.is_modified(record):
                session.flush([record])
            session.refresh(record, with_for_update=True)

        update_fn(record)
        session.add(record)
        return record

    @classmethod
    def create_or_increment(
            cls,
            session,
            user_id: int,
            badge_category_id: int,
            increment: int
    ) -> "UserBadgeProgress":
        """
        Increment value by the given amount.
        """
        def _increment(record):
            record.value += increment

        return cls._upsert_with_lock(
            session,
            user_id,
            badge_category_id,
            initial_value=increment,
            update_fn=_increment,
        )

    @classmethod
    def create_or_update(
            cls,
            session,
            user_id: int,
            badge_category_id: int,
            value: int
    ) -> "UserBadgeProgress":
        """
        Overwrite value with a new value.
        """
        def _overwrite(record):
            record.value = value

        return cls._upsert_with_lock(
            session,
            user_id,
            badge_category_id,
            initial_value=value,
            update_fn=_overwrite,
        )
