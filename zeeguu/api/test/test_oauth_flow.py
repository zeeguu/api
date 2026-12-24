import base64
from datetime import datetime, timedelta
import hashlib
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from zeeguu.api.oauth.cimd import CIMDClient, CIMDError
from zeeguu.api.oauth.server import create_authorization_server
from zeeguu.api.oauth.token_auth import requires_oauth
from zeeguu.api.test.fixtures import logged_in_client as client
from zeeguu.core.model.db import db
from zeeguu.core.model.oauth_app_session import OAuthAppSession
from zeeguu.core.model.oauth_authorization_code import OAuthAuthorizationCode
from zeeguu.core.model.user import User

CLAUDE_CLIENT_ID = "https://claude.ai/oauth/mcp-oauth-client-metadata"
CLAUDE_REDIRECT = "https://claude.ai/api/mcp/auth_callback"
CLAUDE_CLIENT = CIMDClient(
    client_id=CLAUDE_CLIENT_ID,
    client_name="Claude",
    client_domain="claude.ai",
    redirect_uris=(CLAUDE_REDIRECT,),
)


def _pkce_pair(verifier: str = "a-very-long-random-pkce-code-verifier-1234567890"):
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _auth_params(challenge: str, **overrides):
    params = {
        "response_type": "code",
        "client_id": CLAUDE_CLIENT_ID,
        "redirect_uri": CLAUDE_REDIRECT,
        "state": "opaque-state-123",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    params.update(overrides)
    return params


@pytest.fixture
def mock_cimd(client):
    """Replace the app's OAuth client loader with an in-memory stub (no network)."""
    app = client.client.application

    def _loader(client_id):
        if client_id == CLAUDE_CLIENT_ID:
            return CLAUDE_CLIENT
        raise CIMDError("Unknown test client")

    create_authorization_server(app, client_loader=_loader)
    yield
    create_authorization_server(app)


# --- Discovery metadata ---


def test_protected_resource_metadata(client):
    for path in (
        "/.well-known/oauth-protected-resource",
        "/.well-known/oauth-protected-resource/mcp",
    ):
        resp = client.client.get(path)
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["resource"] == "https://zeeguu.org/mcp"
        assert body["authorization_servers"] == ["https://zeeguu.org"]
        assert body["scopes_supported"] == ["read", "write"]


def test_authorization_server_metadata(client):
    resp = client.client.get("/.well-known/oauth-authorization-server")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["issuer"] == "https://zeeguu.org"
    assert body["authorization_endpoint"] == "https://zeeguu.org/oauth/authorize"
    assert body["token_endpoint"] == "https://zeeguu.org/oauth/token"
    assert body["code_challenge_methods_supported"] == ["S256"]
    assert body["scopes_supported"] == ["read", "write"]
    assert body["client_id_metadata_document_supported"] is True
    assert "registration_endpoint" not in body


# --- Consent info & validation ---


def test_authorize_info_requires_login(client, mock_cimd):
    _, challenge = _pkce_pair()
    qs = urlencode(_auth_params(challenge))
    client.client.delete_cookie("chocolatechip")
    resp = client.client.get(f"/oauth/authorize_info?{qs}")
    assert resp.status_code == 401


def test_authorize_info_returns_verified_client_and_default_scopes(client, mock_cimd):
    _, challenge = _pkce_pair()
    params = _auth_params(challenge)
    params["session"] = client.session
    resp = client.client.get(f"/oauth/authorize_info?{urlencode(params)}")
    assert resp.status_code == 200
    assert resp.get_json() == {
        "client_id": CLAUDE_CLIENT_ID,
        "client_name": "Claude",
        "client_domain": "claude.ai",
        "scopes": ["read", "write"],
    }


def test_authorize_info_respects_explicit_read_scope(client, mock_cimd):
    _, challenge = _pkce_pair()
    params = _auth_params(challenge, scope="read")
    params["session"] = client.session
    resp = client.client.get(f"/oauth/authorize_info?{urlencode(params)}")
    assert resp.status_code == 200
    assert resp.get_json()["scopes"] == ["read"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"code_challenge": ""},  # missing PKCE challenge
        {"code_challenge_method": "plain"},  # plain PKCE forbidden
        {"redirect_uri": "https://evil.example/cb"},  # unregistered redirect
        {"scope": "admin"},  # unknown scope
        {"scope": "read admin"},  # partially unknown scope
        {"client_id": "https://unknown.example/meta.json"},  # CIMD fetch fails
    ],
)
def test_authorize_info_rejects_invalid_requests(client, mock_cimd, overrides):
    _, challenge = _pkce_pair()
    params = _auth_params(challenge, **overrides)
    params["session"] = client.session
    resp = client.client.get(f"/oauth/authorize_info?{urlencode(params)}")
    assert resp.status_code == 400
    assert "error" in resp.get_json()


def test_authorize_info_rejects_anonymous_user(client, mock_cimd):
    resp = client.client.post("/add_anon_user", data={"uuid": "anon-oauth-1", "password": "pw"})
    assert resp.status_code == 200
    anon_session = resp.data.decode("utf-8")

    _, challenge = _pkce_pair()
    params = _auth_params(challenge)
    params["session"] = anon_session
    info = client.client.get(f"/oauth/authorize_info?{urlencode(params)}")
    assert info.status_code == 403
    assert info.get_json()["error"] == "anonymous_user"


# --- End-to-end authorization code + PKCE + token exchange ---


def _authorize(client, params, decision="allow"):
    qs_params = dict(params)
    qs_params["session"] = client.session
    return client.client.post(
        f"/oauth/authorize?{urlencode(qs_params)}",
        json={"decision": decision},
    )


def test_full_oauth_flow_allow_exchange_and_use_token(client, mock_cimd):
    verifier, challenge = _pkce_pair()
    params = _auth_params(challenge)

    # 1. User clicks Allow on consent screen
    auth_resp = _authorize(client, params, decision="allow")
    assert auth_resp.status_code == 200
    redirect_url = auth_resp.get_json()["redirect_url"]

    parsed = urlsplit(redirect_url)
    assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == CLAUDE_REDIRECT
    qs = parse_qs(parsed.query)
    assert qs["state"] == ["opaque-state-123"]
    code = qs["code"][0]

    # Code is stored hashed in oauth_authorization_code
    assert OAuthAuthorizationCode.find_by_code(code, CLAUDE_CLIENT_ID) is not None

    # 2. Claude exchanges code + PKCE verifier at /oauth/token
    tok_resp = client.client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": CLAUDE_REDIRECT,
            "client_id": CLAUDE_CLIENT_ID,
            "code_verifier": verifier,
        },
    )
    assert tok_resp.status_code == 200
    tok = tok_resp.get_json()
    assert tok["token_type"] == "Bearer"
    assert tok["scope"] == "read write"
    assert "refresh_token" not in tok
    access_token = tok["access_token"]

    # Code was deleted (single-use)
    assert OAuthAuthorizationCode.find_by_code(code, CLAUDE_CLIENT_ID) is None
    # Session row exists and resolves to the right user
    user = User.find(client.email)
    app_session = OAuthAppSession.find_active(access_token)
    assert app_session is not None
    assert app_session.user_id == user.id
    assert app_session.client_name == "Claude"

    # 3. Replaying the same code fails
    replay = client.client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": CLAUDE_REDIRECT,
            "client_id": CLAUDE_CLIENT_ID,
            "code_verifier": verifier,
        },
    )
    assert replay.status_code == 400
    assert replay.get_json()["error"] == "invalid_grant"


def test_authorize_deny_redirects_with_access_denied_and_no_code(client, mock_cimd):
    _, challenge = _pkce_pair()
    auth_resp = _authorize(client, _auth_params(challenge), decision="deny")
    assert auth_resp.status_code == 200
    redirect_url = auth_resp.get_json()["redirect_url"]
    qs = parse_qs(urlsplit(redirect_url).query)
    assert qs["error"] == ["access_denied"]
    assert qs["state"] == ["opaque-state-123"]
    assert "code" not in qs


def test_wrong_pkce_verifier_fails_and_burns_code(client, mock_cimd):
    verifier, challenge = _pkce_pair()
    auth_resp = _authorize(client, _auth_params(challenge), decision="allow")
    code = parse_qs(urlsplit(auth_resp.get_json()["redirect_url"]).query)["code"][0]

    bad = client.client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": CLAUDE_REDIRECT,
            "client_id": CLAUDE_CLIENT_ID,
            "code_verifier": "wrong-verifier-value-that-has-valid-length-1234567890",
        },
    )
    assert bad.status_code == 400
    assert bad.get_json()["error"] == "invalid_grant"

    # Even the legitimate verifier cannot redeem the burned code afterwards
    retry = client.client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": CLAUDE_REDIRECT,
            "client_id": CLAUDE_CLIENT_ID,
            "code_verifier": verifier,
        },
    )
    assert retry.status_code == 400
    assert retry.get_json()["error"] == "invalid_grant"


def test_expired_authorization_code_is_rejected(client, mock_cimd):
    verifier, challenge = _pkce_pair()
    auth_resp = _authorize(client, _auth_params(challenge), decision="allow")
    code = parse_qs(urlsplit(auth_resp.get_json()["redirect_url"]).query)["code"][0]

    row = OAuthAuthorizationCode.find_by_code(code, CLAUDE_CLIENT_ID)
    row.expires_at = datetime.utcnow() - timedelta(seconds=5)
    db.session.commit()

    resp = client.client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": CLAUDE_REDIRECT,
            "client_id": CLAUDE_CLIENT_ID,
            "code_verifier": verifier,
        },
    )
    assert resp.status_code == 400
    assert resp.get_json()["error"] == "invalid_grant"


# --- Token verification boundary (@requires_oauth) ---


def test_requires_oauth_decorator_enforces_token_scope_and_slides_expiry(client):
    import flask

    app = client.client.application

    @requires_oauth("read")
    def read_view():
        return {"user_id": flask.g.user_id, "client": flask.g.oauth_principal.client_name}

    @requires_oauth("write")
    def write_view():
        return {"ok": True}

    # Missing token -> 401 with RFC 9728 WWW-Authenticate header
    with app.test_request_context("/mcp"):
        unauth = read_view()
        assert unauth.status_code == 401
        www_auth = unauth.headers["WWW-Authenticate"]
        assert 'resource_metadata="https://zeeguu.org/.well-known/oauth-protected-resource"' in www_auth

    # Valid read-only token -> passes read, slides expiry, fails write with 403
    user = User.find(client.email)
    old_time = datetime(2026, 12, 1, 12, 0, 0)
    row, raw_token = OAuthAppSession.create(
        user_id=user.id,
        client_id=CLAUDE_CLIENT_ID,
        client_name="Claude",
        scope="read",
        now=old_time,
        ttl=timedelta(days=365),
    )
    db.session.add(row)
    db.session.commit()
    original_last_used = row.last_used_at

    headers = {"Authorization": f"Bearer {raw_token}"}
    with app.test_request_context("/mcp", headers=headers):
        ok = read_view()
        assert ok == {"user_id": user.id, "client": "Claude"}

    refreshed = OAuthAppSession.find_active(raw_token)
    assert refreshed.last_used_at > original_last_used

    with app.test_request_context("/mcp", headers=headers):
        forbidden = write_view()
        assert forbidden.status_code == 403
        assert 'error="insufficient_scope"' in forbidden.headers["WWW-Authenticate"]
        assert 'scope="write"' in forbidden.headers["WWW-Authenticate"]
