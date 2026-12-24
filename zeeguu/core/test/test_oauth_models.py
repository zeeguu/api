from datetime import datetime, timedelta

from zeeguu.core.model.db import db
from zeeguu.core.model.oauth_app_session import (
    DEFAULT_SESSION_TTL,
    OAuthAppSession,
    hash_oauth_secret,
)
from zeeguu.core.model.oauth_authorization_code import (
    AUTHORIZATION_CODE_TTL,
    OAuthAuthorizationCode,
)
from zeeguu.core.test.model_test_mixin import ModelTestMixIn
from zeeguu.core.test.rules.user_rule import UserRule

CLIENT_ID = "https://claude.ai/oauth/client-metadata.json"
CLIENT_NAME = "Claude"
REDIRECT_URI = "https://claude.ai/api/mcp/auth_callback"


class OAuthAppSessionTest(ModelTestMixIn):
    def setUp(self):
        super().setUp()
        self.user = UserRule().user

    def test_create_stores_hash_not_plaintext(self):
        now = datetime(2026, 12, 20, 12, 0, 0)
        row, raw_token = OAuthAppSession.create(
            user_id=self.user.id,
            client_id=CLIENT_ID,
            client_name=CLIENT_NAME,
            scope="read write",
            now=now,
        )
        db.session.add(row)
        db.session.commit()

        assert row.token_hash == hash_oauth_secret(raw_token)
        assert row.token_hash != raw_token
        assert len(row.token_hash) == 64
        assert row.expires_at == now + DEFAULT_SESSION_TTL

        found = OAuthAppSession.find_active(raw_token, now=now + timedelta(days=1))
        assert found is not None
        assert found.id == row.id
        assert found.user_id == self.user.id

        # Searching by the hash itself must not authenticate
        assert OAuthAppSession.find_active(row.token_hash, now=now) is None

    def test_expired_session_is_not_active(self):
        now = datetime(2026, 12, 20, 12, 0, 0)
        row, raw_token = OAuthAppSession.create(
            user_id=self.user.id,
            client_id=CLIENT_ID,
            client_name=CLIENT_NAME,
            scope="read",
            now=now,
        )
        db.session.add(row)
        db.session.commit()

        at_expiry = now + DEFAULT_SESSION_TTL
        assert row.is_expired(now=at_expiry)
        assert OAuthAppSession.find_active(raw_token, now=at_expiry) is None

    def test_touch_slides_expiry_forward(self):
        created = datetime(2026, 12, 20, 12, 0, 0)
        row, raw_token = OAuthAppSession.create(
            user_id=self.user.id,
            client_id=CLIENT_ID,
            client_name=CLIENT_NAME,
            scope="read write",
            now=created,
        )
        db.session.add(row)
        db.session.commit()

        used = created + timedelta(days=20)
        row.touch(now=used)
        db.session.commit()

        assert row.last_used_at == used
        assert row.expires_at == used + DEFAULT_SESSION_TTL
        # Still active 35 days after creation because it was touched at day 20
        assert (
            OAuthAppSession.find_active(raw_token, now=created + timedelta(days=35))
            is not None
        )

    def test_has_scope(self):
        row, _ = OAuthAppSession.create(
            user_id=self.user.id,
            client_id=CLIENT_ID,
            client_name=CLIENT_NAME,
            scope="read",
        )
        assert row.has_scope("read")
        assert not row.has_scope("write")
        assert not row.has_scope("read write")

        rw_row, _ = OAuthAppSession.create(
            user_id=self.user.id,
            client_id=CLIENT_ID,
            client_name=CLIENT_NAME,
            scope="read write",
        )
        assert rw_row.has_scope("read")
        assert rw_row.has_scope("write")
        assert rw_row.has_scope("write read")

    def test_delete_all_for_user_leaves_other_users_intact(self):
        other = UserRule().user
        r1, tok1 = OAuthAppSession.create(
            user_id=self.user.id,
            client_id=CLIENT_ID,
            client_name=CLIENT_NAME,
            scope="read",
        )
        r2, tok2 = OAuthAppSession.create(
            user_id=other.id,
            client_id=CLIENT_ID,
            client_name=CLIENT_NAME,
            scope="read",
        )
        db.session.add_all([r1, r2])
        db.session.commit()

        deleted = OAuthAppSession.delete_all_for_user(self.user.id)
        db.session.commit()

        assert deleted == 1
        assert OAuthAppSession.find_active(tok1) is None
        assert OAuthAppSession.find_active(tok2) is not None


class OAuthAuthorizationCodeTest(ModelTestMixIn):
    def setUp(self):
        super().setUp()
        self.user = UserRule().user

    def test_consume_is_single_use_and_returns_readable_attributes(self):
        now = datetime(2026, 12, 20, 12, 0, 0)
        row, raw_code = OAuthAuthorizationCode.create(
            user_id=self.user.id,
            client_id=CLIENT_ID,
            client_name=CLIENT_NAME,
            redirect_uri=REDIRECT_URI,
            scope="read write",
            code_challenge="abc123challenge",
            now=now,
        )
        db.session.add(row)
        db.session.commit()

        assert row.code_hash == hash_oauth_secret(raw_code)
        assert row.code_hash != raw_code

        claimed = OAuthAuthorizationCode.consume(
            db.session, raw_code, CLIENT_ID, now=now + timedelta(seconds=10)
        )
        assert claimed is not None
        # Attributes remain readable even though the row is deleted & committed
        assert claimed.user_id == self.user.id
        assert claimed.client_id == CLIENT_ID
        assert claimed.client_name == CLIENT_NAME
        assert claimed.redirect_uri == REDIRECT_URI
        assert claimed.scope == "read write"
        assert claimed.code_challenge == "abc123challenge"
        assert claimed.code_challenge_method == "S256"

        # Second redemption must fail
        assert (
            OAuthAuthorizationCode.consume(
                db.session, raw_code, CLIENT_ID, now=now + timedelta(seconds=11)
            )
            is None
        )

    def test_consume_rejects_wrong_client_id_without_deleting(self):
        now = datetime(2026, 12, 20, 12, 0, 0)
        row, raw_code = OAuthAuthorizationCode.create(
            user_id=self.user.id,
            client_id=CLIENT_ID,
            client_name=CLIENT_NAME,
            redirect_uri=REDIRECT_URI,
            scope="read",
            code_challenge="challenge",
            now=now,
        )
        db.session.add(row)
        db.session.commit()

        assert (
            OAuthAuthorizationCode.consume(
                db.session, raw_code, "https://evil.example/client.json", now=now
            )
            is None
        )
        # Legitimate client can still consume it
        assert (
            OAuthAuthorizationCode.consume(db.session, raw_code, CLIENT_ID, now=now)
            is not None
        )

    def test_consume_rejects_and_deletes_expired_code(self):
        now = datetime(2026, 12, 20, 12, 0, 0)
        row, raw_code = OAuthAuthorizationCode.create(
            user_id=self.user.id,
            client_id=CLIENT_ID,
            client_name=CLIENT_NAME,
            redirect_uri=REDIRECT_URI,
            scope="read",
            code_challenge="challenge",
            now=now,
        )
        db.session.add(row)
        db.session.commit()

        after_expiry = now + AUTHORIZATION_CODE_TTL
        assert (
            OAuthAuthorizationCode.consume(
                db.session, raw_code, CLIENT_ID, now=after_expiry
            )
            is None
        )
        assert OAuthAuthorizationCode.find_by_code(raw_code, CLIENT_ID) is None
