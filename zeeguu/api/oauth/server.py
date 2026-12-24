"""
Authlib OAuth 2.1 authorization server wiring.

Connects Authlib's `AuthorizationServer` to:
  - CIMD client lookup (`fetch_client_metadata`)
  - Opaque hashed token storage (`oauth_app_session`, no JWTs, no refresh tokens)
  - Authorization Code grant + mandatory S256 PKCE (`grants.py`)
"""

import os

from authlib.integrations.flask_oauth2 import AuthorizationServer

from zeeguu.api.oauth.cimd import CIMDError, fetch_client_metadata
from zeeguu.api.oauth.grants import (
    DEFAULT_SCOPE,
    S256CodeChallenge,
    ZeeguuAuthorizationCodeGrant,
)
from zeeguu.core.model.db import db
from zeeguu.core.model.oauth_app_session import DEFAULT_SESSION_TTL, OAuthAppSession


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


def create_authorization_server(
    app, *, client_loader=fetch_client_metadata
) -> AuthorizationServer:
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
