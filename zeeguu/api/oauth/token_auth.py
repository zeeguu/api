"""
Single token-verification boundary for OAuth 2.1 Bearer tokens.

Every MCP call (and any future OAuth-protected API endpoint) passes through
`resolve_oauth_token` / `@requires_oauth`. That one boundary turns an opaque
`Authorization: Bearer <token>` header into an authenticated user and scope,
slides the session's 30-day expiry forward, and emits the RFC 9728
`WWW-Authenticate` header on 401/403 so clients can auto-discover OAuth.
"""

from dataclasses import dataclass
import functools

import flask

from zeeguu.core.model.db import db
from zeeguu.core.model.oauth_app_session import OAuthAppSession

DEFAULT_OAUTH_ISSUER = "https://zeeguu.org"
DEFAULT_OAUTH_RESOURCE = "https://zeeguu.org/mcp"


@dataclass(frozen=True)
class OAuthPrincipal:
    """Verified caller resolved from a Bearer token."""

    user_id: int  # oauth_app_session.user_id
    session_id: int  # oauth_app_session.id
    client_id: str  # oauth_app_session.client_id (CIMD URL)
    client_name: str  # oauth_app_session.client_name
    scope: str  # space-separated granted scopes (e.g. "read write")

    @property
    def scopes(self) -> frozenset[str]:
        return frozenset(self.scope.split())

    def has_scope(self, required: str) -> bool:
        return set(required.split()).issubset(self.scopes)


def oauth_issuer(app=None) -> str:
    cfg = (app or flask.current_app).config
    return cfg.get("OAUTH_ISSUER", DEFAULT_OAUTH_ISSUER).rstrip("/")


def oauth_resource_url(app=None) -> str:
    cfg = (app or flask.current_app).config
    return cfg.get("OAUTH_RESOURCE_URL", DEFAULT_OAUTH_RESOURCE).rstrip("/")


def protected_resource_metadata_url(app=None) -> str:
    return f"{oauth_issuer(app)}/.well-known/oauth-protected-resource"


def _extract_bearer_token() -> str | None:
    header = flask.request.headers.get("Authorization", "")
    parts = header.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


def make_oauth_error_response(status: int, error: str, description: str, required_scope: str | None = None):
    """Build a 401/403 JSON response with the RFC 9728 WWW-Authenticate header."""
    metadata_url = protected_resource_metadata_url()
    params = [f'resource_metadata="{metadata_url}"']
    if error:
        params.append(f'error="{error}"')
    if description:
        params.append(f'error_description="{description}"')
    if required_scope:
        params.append(f'scope="{required_scope}"')

    response = flask.make_response(
        flask.jsonify({"error": error, "error_description": description}),
        status,
    )
    response.headers["WWW-Authenticate"] = "Bearer " + ", ".join(params)
    return response


def resolve_oauth_token(*, touch: bool = True) -> OAuthPrincipal | None:
    """
    Resolve `Authorization: Bearer <token>` on the current request into an
    `OAuthPrincipal`, sliding the session's expiry forward when `touch=True`.
    Returns None if no token is present, unknown, or expired.
    """
    raw_token = _extract_bearer_token()
    if not raw_token:
        return None

    app_session = OAuthAppSession.find_active(raw_token)
    if app_session is None:
        return None

    principal = OAuthPrincipal(
        user_id=app_session.user_id,
        session_id=app_session.id,
        client_id=app_session.client_id,
        client_name=app_session.client_name,
        scope=app_session.scope,
    )

    if touch:
        app_session.touch()
        db.session.add(app_session)
        db.session.commit()

    return principal


def requires_oauth(required_scope: str | None = None):
    """
    Decorator protecting an endpoint with an OAuth 2.1 Bearer token.

    Sets `flask.g.user_id` and `flask.g.oauth_principal` on success.
    Returns 401 with `WWW-Authenticate: Bearer resource_metadata=...` if
    unauthenticated, or 403 `insufficient_scope` if the token lacks
    `required_scope`.
    """

    def decorator(view):
        @functools.wraps(view)
        def wrapped(*args, **kwargs):
            principal = resolve_oauth_token(touch=True)
            if principal is None:
                return make_oauth_error_response(
                    401,
                    "invalid_token",
                    "Valid OAuth bearer token required",
                )
            if required_scope and not principal.has_scope(required_scope):
                return make_oauth_error_response(
                    403,
                    "insufficient_scope",
                    f"Token requires scope '{required_scope}'",
                    required_scope=required_scope,
                )

            flask.g.user_id = principal.user_id
            flask.g.oauth_principal = principal
            return view(*args, **kwargs)

        return wrapped

    return decorator
