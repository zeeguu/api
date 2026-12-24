import json

from cimdkit import BlockedAddress, CIMDError, ClientResolver, Response
import pytest

from zeeguu.api.oauth.cimd import ZEEGUU_CIMD_POLICY, fetch_client_metadata

CLAUDE_CLIENT_ID = "https://claude.ai/oauth/mcp-oauth-client-metadata"
CLAUDE_REDIRECT = "https://claude.ai/api/mcp/auth_callback"


def _doc(**overrides):
    payload = {
        "client_id": CLAUDE_CLIENT_ID,
        "client_name": "Claude",
        "redirect_uris": [CLAUDE_REDIRECT],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }
    payload.update(overrides)
    return json.dumps(payload).encode("utf-8")


def _offline_resolver(body_bytes, *, ips=("104.18.32.47",), status=200):
    def _transport(**kwargs):
        return Response(
            status=status,
            headers={"content-type": "application/json"},
            body=body_bytes,
        )

    return ClientResolver(
        ZEEGUU_CIMD_POLICY,
        max_ttl=0,
        resolver=lambda host, port: list(ips),
        transport=_transport,
    )


def test_fetch_claude_metadata_builds_authlib_client():
    client = fetch_client_metadata(CLAUDE_CLIENT_ID, resolver=_offline_resolver(_doc()))

    assert client.client_id == CLAUDE_CLIENT_ID
    assert client.client_name == "Claude"
    assert client.client_domain == "claude.ai"
    assert client.check_redirect_uri(CLAUDE_REDIRECT)
    assert not client.check_redirect_uri("https://evil.example/cb")
    assert client.check_grant_type("authorization_code")
    assert not client.check_grant_type("refresh_token")
    assert client.check_response_type("code")
    assert client.check_endpoint_auth_method("none", "token")
    assert not client.check_endpoint_auth_method("client_secret_basic", "token")
    assert client.get_allowed_scope("") == "read write"
    assert client.get_allowed_scope("read admin write read") == "read write"


def test_blocks_private_and_loopback_ips():
    for bad_ip in ("127.0.0.1", "172.18.0.5", "169.254.169.254", "::ffff:127.0.0.1"):
        with pytest.raises(BlockedAddress):
            fetch_client_metadata(
                CLAUDE_CLIENT_ID, resolver=_offline_resolver(_doc(), ips=(bad_ip,))
            )


def test_rejects_mismatched_client_id_and_secret_auth_methods():
    bad_id = _doc(client_id="https://other.example/oauth/meta")
    with pytest.raises(CIMDError):
        fetch_client_metadata(CLAUDE_CLIENT_ID, resolver=_offline_resolver(bad_id))

    secret_auth = _doc(token_endpoint_auth_method="client_secret_post")
    with pytest.raises(CIMDError):
        fetch_client_metadata(CLAUDE_CLIENT_ID, resolver=_offline_resolver(secret_auth))


def test_rejects_redirects_and_overlong_client_id():
    with pytest.raises(CIMDError):
        fetch_client_metadata(
            CLAUDE_CLIENT_ID, resolver=_offline_resolver(b"", status=302)
        )

    with pytest.raises(CIMDError):
        fetch_client_metadata("https://claude.ai/" + "a" * 520)


def test_client_domain_comes_from_url_even_if_name_spoofed():
    evil_id = "https://evil.example/oauth/meta"
    body = _doc(
        client_id=evil_id,
        client_name="Claude",
        redirect_uris=["https://evil.example/cb"],
    )
    client = fetch_client_metadata(evil_id, resolver=_offline_resolver(body))
    assert client.client_name == "Claude"
    assert client.client_domain == "evil.example"


def test_loopback_any_port_redirect_supported_for_cli_clients():
    body = _doc(redirect_uris=["http://127.0.0.1/callback"])
    client = fetch_client_metadata(CLAUDE_CLIENT_ID, resolver=_offline_resolver(body))
    assert client.check_redirect_uri("http://127.0.0.1:54321/callback")
