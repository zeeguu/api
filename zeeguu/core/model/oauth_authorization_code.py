from datetime import datetime, timedelta

from zeeguu.core.model.db import db
from zeeguu.core.model.oauth_app_session import (
    _utc_now,
    generate_oauth_secret,
    hash_oauth_secret,
)
from zeeguu.core.model.user import User

AUTHORIZATION_CODE_TTL = timedelta(seconds=60)


class OAuthAuthorizationCode(db.Model):
    """
    Short-lived, single-use OAuth 2.1 authorization code bound to a PKCE S256
    challenge, client_id, and redirect_uri.

    Only the SHA-256 hash of the code is persisted. Redemption deletes the row
    atomically so parallel requests cannot redeem the same code twice.
    """

    __tablename__ = "oauth_authorization_code"
    __table_args__ = {"mysql_collate": "utf8mb4_unicode_ci"}

    id = db.Column(db.Integer, primary_key=True)
    code_hash = db.Column(db.String(64), nullable=False, unique=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey(User.id, ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user = db.relationship(User)
    client_id = db.Column(db.String(512), nullable=False)
    client_name = db.Column(db.String(255), nullable=False)
    redirect_uri = db.Column(db.String(512), nullable=False)
    scope = db.Column(db.String(255), nullable=False)
    code_challenge = db.Column(db.String(128), nullable=False)
    code_challenge_method = db.Column(db.String(16), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False)
    expires_at = db.Column(db.DateTime, nullable=False)

    def __init__(
        self,
        *,
        code_hash: str,
        user_id: int,
        client_id: str,
        client_name: str,
        redirect_uri: str,
        scope: str,
        code_challenge: str,
        code_challenge_method: str = "S256",
        now: datetime | None = None,
        ttl: timedelta = AUTHORIZATION_CODE_TTL,
    ):
        now = now or _utc_now()
        self.code_hash = code_hash
        self.user_id = user_id
        self.client_id = client_id
        self.client_name = client_name
        self.redirect_uri = redirect_uri
        self.scope = scope
        self.code_challenge = code_challenge
        self.code_challenge_method = code_challenge_method
        self.created_at = now
        self.expires_at = now + ttl

    @classmethod
    def create(
        cls,
        *,
        user_id: int,
        client_id: str,
        client_name: str,
        redirect_uri: str,
        scope: str,
        code_challenge: str,
        code_challenge_method: str = "S256",
        raw_code: str | None = None,
        now: datetime | None = None,
        ttl: timedelta = AUTHORIZATION_CODE_TTL,
    ) -> tuple["OAuthAuthorizationCode", str]:
        """Build a new OAuthAuthorizationCode and return (code_row, raw_code)."""
        code = raw_code or generate_oauth_secret()
        row = cls(
            code_hash=hash_oauth_secret(code),
            user_id=user_id,
            client_id=client_id,
            client_name=client_name,
            redirect_uri=redirect_uri,
            scope=scope,
            code_challenge=code_challenge,
            code_challenge_method=code_challenge_method,
            now=now,
            ttl=ttl,
        )
        return row, code

    def is_expired(self, now: datetime | None = None) -> bool:
        return (now or _utc_now()) >= self.expires_at

    # Authlib AuthorizationCodeMixin interface
    def get_redirect_uri(self) -> str:
        return self.redirect_uri

    def get_scope(self) -> str:
        return self.scope

    def get_auth_time(self) -> int:
        return int(self.created_at.timestamp())

    @classmethod
    def find_by_code(
        cls,
        raw_code: str,
        client_id: str,
    ) -> "OAuthAuthorizationCode | None":
        if not raw_code or not client_id:
            return None
        return cls.query.filter_by(
            code_hash=hash_oauth_secret(raw_code),
            client_id=client_id,
        ).first()

    @classmethod
    def consume(
        cls,
        session,
        raw_code: str,
        client_id: str,
        now: datetime | None = None,
    ) -> "OAuthAuthorizationCode | None":
        """
        Atomically claim and delete a single-use authorization code.

        Returns the code row if it existed, matched `client_id`, and was not
        expired; returns None otherwise. The conditional DELETE ensures two
        parallel token-exchange requests cannot both redeem the same code.
        """
        row = cls.find_by_code(raw_code, client_id)
        if row is None:
            return None

        # Snapshot attributes and detach before committing the DELETE so
        # expire_on_commit does not try to reload a deleted row on access.
        row_id = row.id
        expired = row.is_expired(now=now)
        session.expunge(row)
        deleted = (
            session.query(cls)
            .filter(cls.id == row_id)
            .delete(synchronize_session=False)
        )
        session.commit()
        if deleted != 1 or expired:
            return None
        return row

    @classmethod
    def delete_all_for_user(cls, user_id: int) -> int:
        """
        Delete all pending authorization codes belonging to `user_id`.
        Adds the deletes to the db session; the caller commits.
        """
        rows = cls.query.filter_by(user_id=user_id).all()
        for row in rows:
            db.session.delete(row)
        return len(rows)
