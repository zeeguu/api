"""
OAuth 2.1 blueprint: discovery metadata, consent API, and token exchange.

Routes:
  - GET  /.well-known/oauth-protected-resource        (RFC 9728)
  - GET  /.well-known/oauth-protected-resource/mcp    (RFC 9728 path-scoped)
  - GET  /.well-known/oauth-authorization-server      (RFC 8414)
  - GET  /oauth/authorize_info                        (consent details for React UI)
  - POST /oauth/authorize                             (Allow/Deny -> redirect_url)
  - POST /oauth/token                                 (PKCE code -> Bearer token)
"""

import flask
from flask import Blueprint, current_app, jsonify, request
from authlib.oauth2.rfc6749.errors import OAuth2Error

from zeeguu.api.oauth.server import get_authorization_server
from zeeguu.api.oauth.token_auth import oauth_issuer, oauth_resource_url
from zeeguu.api.utils.route_wrappers import cross_domain, requires_session
from zeeguu.core.model.user import User

oauth = Blueprint("oauth", __name__)


@oauth.route("/.well-known/oauth-protected-resource", methods=["GET"])
@oauth.route("/.well-known/oauth-protected-resource/mcp", methods=["GET"])
@cross_domain
def protected_resource_metadata():
    """RFC 9728 OAuth 2.0 Protected Resource Metadata for Zeeguu MCP."""
    issuer = oauth_issuer()
    return jsonify(
        {
            "resource": oauth_resource_url(),
            "authorization_servers": [issuer],
            "scopes_supported": ["read", "write"],
            "bearer_methods_supported": ["header"],
        }
    )


@oauth.route("/.well-known/oauth-authorization-server", methods=["GET"])
@cross_domain
def authorization_server_metadata():
    """RFC 8414 OAuth 2.0 Authorization Server Metadata (with CIMD, no DCR)."""
    issuer = oauth_issuer()
    return jsonify(
        {
            "issuer": issuer,
            "authorization_endpoint": f"{issuer}/oauth/authorize",
            "token_endpoint": f"{issuer}/oauth/token",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code"],
            "token_endpoint_auth_methods_supported": ["none"],
            "code_challenge_methods_supported": ["S256"],
            "scopes_supported": ["read", "write"],
            "client_id_metadata_document_supported": True,
        }
    )


def _reject_anonymous(user: User):
    if user is None or user.is_anonymous():
        return (
            jsonify(
                {
                    "error": "anonymous_user",
                    "error_description": (
                        "Please sign in with a Zeeguu account to connect external apps."
                    ),
                }
            ),
            403,
        )
    return None


@oauth.route("/oauth/authorize_info", methods=["GET"])
@cross_domain
@requires_session
def authorize_info():
    """
    Validate an incoming OAuth authorization request and return the verified
    app identity and requested scopes for the React consent page on zeeguu.org.
    """
    user = User.find_by_id(flask.g.user_id)
    anon_error = _reject_anonymous(user)
    if anon_error is not None:
        return anon_error

    server = get_authorization_server(current_app)
    try:
        grant = server.get_consent_grant(end_user=user)
    except OAuth2Error as err:
        return (
            jsonify(
                {
                    "error": err.error,
                    "error_description": err.description or err.error,
                }
            ),
            400,
        )

    client = grant.client
    scope_str = getattr(grant.request, "scope", None) or client.get_allowed_scope(
        grant.request.payload.scope
    )
    return jsonify(
        {
            "client_id": client.client_id,
            "client_name": client.client_name,
            "client_domain": client.client_domain,
            "scopes": scope_str.split(),
        }
    )


@oauth.route("/oauth/authorize", methods=["POST"])
@cross_domain
@requires_session
def authorize():
    """
    Complete the user's Allow/Deny consent decision and return the callback URL
    to redirect the browser to (so the React SPA navigates instead of following
    a cross-origin 302 inside fetch()).
    """
    user = User.find_by_id(flask.g.user_id)
    anon_error = _reject_anonymous(user)
    if anon_error is not None:
        return anon_error

    payload = request.get_json(silent=True) or {}
    decision = payload.get("decision") or request.form.get("decision")
    if decision not in ("allow", "deny"):
        return (
            jsonify(
                {
                    "error": "invalid_request",
                    "error_description": "decision must be 'allow' or 'deny'",
                }
            ),
            400,
        )

    grant_user = user if decision == "allow" else None
    server = get_authorization_server(current_app)
    response = server.create_authorization_response(grant_user=grant_user)

    if response.status_code in (301, 302, 303, 307, 308) and "Location" in response.headers:
        return jsonify({"redirect_url": response.headers["Location"]})

    return response


@oauth.route("/oauth/token", methods=["POST"])
@cross_domain
def issue_token():
    """Exchange an authorization code + PKCE verifier for an opaque Bearer token."""
    server = get_authorization_server(current_app)
    return server.create_token_response()
