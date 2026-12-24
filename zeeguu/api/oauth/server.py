"""
Authlib OAuth 2.1 authorization server configuration.

Supports ONLY:
  - Authorization Code grant with mandatory PKCE (S256 only)
  - Public clients identified by Client ID Metadata Documents (CIMD)
  - Opaque bearer tokens stored hashed in `oauth_app_session` (no JWTs, no refresh tokens)
"""

import os

from authlib.integrations.flask_oauth2 import AuthorizationServer
from authlib.oauth2.rfc6749.errors import InvalidRequestError, InvalidScopeError
from authlib.oauth2.rfc6749.grants import AuthorizationCodeGrant
from authlib.oauth2.rfc7636 import CodeChallenge

from zeeguu.api.oauth.cimd import CIMDError, fetch_client_metadata
from zeeguu.core.model.db import db
from zeeguu.core.model.oauth_app_session import (
    DEFAULT_SESSION_TTL,
    OAuthAppSession,
    generate_oauth_secret,
)
from zeeguu.core.model.oauth_authorization_code import OAuthAuthorizationCode
from zeeguu.core.model.user import User

DEFAULT_SCOPE = "read write"


class S256CodeChallenge(CodeChallenge):
    """
    OAuth 2.1 PKCE extension: S256 only, and mandatory at BOTH the
    authorization endpoint (fail fast before showing consent) and the token
    endpoint.
    """

    DEFAULT_CODE_CHALLENGE_METHOD = "S256"
    SUPPORTED_CODE_CHALLENGE_METHOD = ["S256"]

    def validate_code_challenge(self, grant, redirect_uri):
        challenge = grant.request.payload.data.get("code_challenge")
        method = grant.request.payload.data.get("code_challenge_method")
        if not challenge:
            raise InvalidRequestError("Missing 'code_challenge'")
        if method != "S256":
            raise InvalidRequestError("code_challenge_method must be 'S256'")
        super().validate_code_challenge(grant, redirect_uri)


class ZeeguuAuthorizationCodeGrant(AuthorizationCodeGrant):
    """Authorization Code grant backed by `oauth_authorization_code` and `oauth_app_session`."""

    TOKEN_ENDPOINT_AUTH_METHODS = ["none"]

    def validate_requested_scope(self):
        requested = self.request.payload.scope
        allowed = self.client.get_allowed_scope(requested)
        if not allowed:
            raise InvalidScopeError("Requested scope is not supported")
        # If the client explicitly asked for a scope we don't recognize, reject it
        # rather than silently dropping it.
        if requested and set(requested.split()) != set(allowed.split()):
            raise InvalidScopeError("Requested scope is not supported")
        self.request.scope = allowed

    def generate_authorization_code(self):
        return generate_oauth_secret()

    def save_authorization_code(self, code, request):
        scope = getattr(request, "scope", None) or request.client.get_allowed_scope(
            request.payload.scope
        )
        row, _ = OAuthAuthorizationCode.create(
            user_id=request.user.id,
            client_id=request.client.get_client_id(),
            client_name=request.client.client_name,
            redirect_uri=request.payload.redirect_uri,
            scope=scope or DEFAULT_SCOPE,
            code_challenge=request.payload.data["code_challenge"],
            code_challenge_method="S256",
            raw_code=code,
        )
        db.session.add(row)
        db.session.commit()
        return row

    def query_authorization_code(self, code, client):
        # Atomically claim & delete on first redemption attempt so:
        # 1. Parallel requests cannot exchange the same code twice.
        # 2. A failed PKCE guess burns the single-use code immediately.
        return OAuthAuthorizationCode.consume(
            db.session,
            code,
            client.get_client_id(),
        )

    def delete_authorization_code(self, authorization_code):
        # Already atomically deleted in query_authorization_code().
        return None

    def authenticate_user(self, authorization_code):
        return User.find_by_id(authorization_code.user_id)


def _save_token(token, request):
    row, _ = OAuthAppSession.create(
        user_id=request.user.id,
        client_id=request.client.get_client_id(),
        client_name=request.client.client_name,
        scope=token.get("scope") or DEFAULT_SCOPE,
        raw_token=token["access_token"],
    )
    db.session.add(row)
    db.session.commit()


def _make_query_client(client_loader):
    def query_client(client_id):
        if not client_id:
            return None
        try:
            return client_loader(client_id)
        except CIMDError:
            return None

    return query_client


def create_authorization_server(app, *, client_loader=fetch_client_metadata) -> AuthorizationServer:
    """Create and bind an Authlib AuthorizationServer to `app`."""
    if app.testing or app.config.get("DEBUG", False):
        os.environ.setdefault("AUTHLIB_INSECURE_TRANSPORT", "1")

    app.config.setdefault(
        "OAUTH2_TOKEN_EXPIRES_IN",
        {"authorization_code": int(DEFAULT_SESSION_TTL.total_seconds())},
    )
    app.config["OAUTH2_REFRESH_TOKEN_GENERATOR"] = False

    server = AuthorizationServer(
        app,
        query_client=_make_query_client(client_loader),
        save_token=_save_token,
    )
    server.register_grant(ZeeguuAuthorizationCodeGrant, [S256CodeChallenge(required=True)])
    app.extensions["zeeguu_oauth_server"] = server
    return server


def get_authorization_server(app) -> AuthorizationServer:
    return app.extensions["zeeguu_oauth_server"]
