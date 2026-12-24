from datetime import datetime, timedelta, timezone
import hashlib
import secrets

from zeeguu.core.model.db import db
from zeeguu.core.model.user import User

DEFAULT_SESSION_TTL = timedelta(days=30)
VALID_SCOPES = frozenset({"read", "write"})


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def hash_oauth_secret(raw: str) -> str:
    """Return the SHA-256 hex digest of an opaque OAuth token or auth code."""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def generate_oauth_secret() -> str:
    """Generate a 256-bit URL-safe random secret."""
    return secrets.token_urlsafe(32)


class OAuthAppSession(db.Model):
    """
    A long-lived bearer session granted to an external app (e.g. Claude) via
    OAuth 2.1. Distinct from `Session` (user login sessions): scoped to specific
    permissions and revocable independently.

    Only the SHA-256 hash of the bearer token is persisted; the raw token is
    returned once when issued and never stored.
    """

    __tablename__ = "oauth_app_session"
    __table_args__ = {"mysql_collate": "utf8mb4_unicode_ci"}

    id = db.Column(db.Integer, primary_key=True)
    token_hash = db.Column(db.String(64), nullable=False, unique=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey(User.id, ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user = db.relationship(User)
    client_id = db.Column(db.String(512), nullable=False)
    client_name = db.Column(db.String(255), nullable=False)
    scope = db.Column(db.String(255), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False)
    last_used_at = db.Column(db.DateTime, nullable=False)
    expires_at = db.Column(db.DateTime, nullable=False)

    def __init__(
        self,
        *,
        token_hash: str,
        user_id: int,
        client_id: str,
        client_name: str,
        scope: str,
        now: datetime | None = None,
        ttl: timedelta = DEFAULT_SESSION_TTL,
    ):
        now = now or _utc_now()
        self.token_hash = token_hash
        self.user_id = user_id
        self.client_id = client_id
        self.client_name = client_name
        self.scope = scope
        self.created_at = now
        self.last_used_at = now
        self.expires_at = now + ttl

    @classmethod
    def create(
        cls,
        *,
        user_id: int,
        client_id: str,
        client_name: str,
        scope: str,
        raw_token: str | None = None,
        now: datetime | None = None,
        ttl: timedelta = DEFAULT_SESSION_TTL,
    ) -> tuple["OAuthAppSession", str]:
        """Build a new OAuthAppSession and return (session_row, raw_token)."""
        token = raw_token or generate_oauth_secret()
        row = cls(
            token_hash=hash_oauth_secret(token),
            user_id=user_id,
            client_id=client_id,
            client_name=client_name,
            scope=scope,
            now=now,
            ttl=ttl,
        )
        return row, token

    @property
    def scopes(self) -> frozenset[str]:
        return frozenset(self.scope.split())

    def has_scope(self, required: str) -> bool:
        """Return True if this session grants every space-separated scope in `required`."""
        return set(required.split()).issubset(self.scopes)

    def is_expired(self, now: datetime | None = None) -> bool:
        return (now or _utc_now()) >= self.expires_at

    def is_revoked(self) -> bool:
        return False

    def touch(
        self,
        now: datetime | None = None,
        ttl: timedelta = DEFAULT_SESSION_TTL,
    ) -> None:
        """Slide `last_used_at` and `expires_at` forward on use."""
        now = now or _utc_now()
        self.last_used_at = now
        self.expires_at = now + ttl

    # Authlib token-model interface
    def get_client_id(self) -> str:
        return self.client_id

    def get_scope(self) -> str:
        return self.scope

    def get_expires_in(self) -> int:
        return int(DEFAULT_SESSION_TTL.total_seconds())

    @classmethod
    def find_by_token(cls, raw_token: str) -> "OAuthAppSession | None":
        if not raw_token:
            return None
        return cls.query.filter_by(token_hash=hash_oauth_secret(raw_token)).first()

    @classmethod
    def find_active(
        cls,
        raw_token: str,
        now: datetime | None = None,
    ) -> "OAuthAppSession | None":
        row = cls.find_by_token(raw_token)
        if row is None or row.is_expired(now=now):
            return None
        return row

    @classmethod
    def delete_all_for_user(cls, user_id: int) -> int:
        """
        Delete all OAuth app sessions belonging to `user_id`.
        Adds the deletes to the db session; the caller commits.
        """
        rows = cls.query.filter_by(user_id=user_id).all()
        for row in rows:
            db.session.delete(row)
        return len(rows)
