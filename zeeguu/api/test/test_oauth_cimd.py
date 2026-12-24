import json
import socket

import pytest

from zeeguu.api.oauth.cimd import (
    CIMDError,
    MAX_DOCUMENT_BYTES,
    fetch_client_metadata,
    parse_client_metadata,
    resolve_public_ips,
    validate_client_id_url,
)

CLAUDE_CLIENT_ID = "https://claude.ai/oauth/client-metadata.json"
CLAUDE_REDIRECT = "https://claude.ai/api/mcp/auth_callback"


def _fake_resolver(*ips):
    def _resolve(host, port, type=0):
        return [
            (
                socket.AF_INET6 if ":" in ip else socket.AF_INET,
                socket.SOCK_STREAM,
                6,
                "",
                (ip, port),
            )
            for ip in ips
        ]

    return _resolve


def _valid_doc(**overrides):
    doc = {
        "client_id": CLAUDE_CLIENT_ID,
        "client_name": "Claude",
        "redirect_uris": [CLAUDE_REDIRECT],
        "token_endpoint_auth_method": "none",
    }
    doc.update(overrides)
    return json.dumps(doc).encode("utf-8")


# --- URL validation ---


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "not-a-url",
        "http://claude.ai/oauth/client-metadata.json",  # not HTTPS
        "file:///etc/passwd",
        "https://claude.ai",  # missing path
        "https://claude.ai/",  # root path only
        "https://user:pass@claude.ai/oauth/meta.json",  # userinfo
        "https://claude.ai/oauth/meta.json#frag",  # fragment
        "https://claude.ai/oauth/../secret.json",  # dot segment
        "https://127.0.0.1/oauth/meta.json",  # IP literal
        "https://[::1]/oauth/meta.json",  # IPv6 literal
        "https://169.254.169.254/latest/meta-data",  # cloud metadata IP
        "https://localhost/oauth/meta.json",  # no dot / local host
        "https://claude.ai/oauth/meta.json " + "x",  # whitespace
        "https://claude.ai/" + "a" * 520,  # exceeds max length
    ],
)
def test_validate_client_id_url_rejects_unsafe_urls(bad_url):
    with pytest.raises(CIMDError):
        validate_client_id_url(bad_url)


def test_validate_client_id_url_accepts_valid_https_url():
    parsed = validate_client_id_url(CLAUDE_CLIENT_ID)
    assert parsed.hostname == "claude.ai"
    assert parsed.port == 443
    assert parsed.url == CLAUDE_CLIENT_ID


# --- SSRF IP checks ---


@pytest.mark.parametrize(
    "bad_ip",
    [
        "127.0.0.1",  # IPv4 loopback
        "10.0.0.1",  # RFC 1918 private
        "172.18.0.5",  # Docker bridge LAN
        "192.168.1.10",  # home LAN
        "169.254.169.254",  # AWS/GCP metadata service
        "100.64.0.1",  # CGNAT
        "0.0.0.0",  # unspecified
        "224.0.0.1",  # multicast
        "::1",  # IPv6 loopback
        "fc00::1",  # IPv6 unique local
        "fe80::1",  # IPv6 link-local
        "::ffff:127.0.0.1",  # IPv4-mapped IPv6 loopback
        "::ffff:169.254.169.254",  # IPv4-mapped IPv6 metadata
    ],
)
def test_resolve_public_ips_rejects_non_public_addresses(bad_ip):
    with pytest.raises(CIMDError):
        resolve_public_ips("evil.example", 443, resolver=_fake_resolver(bad_ip))


def test_resolve_public_ips_rejects_mixed_public_and_private():
    # If DNS returns both a public IP and an internal IP, refuse the whole host.
    with pytest.raises(CIMDError):
        resolve_public_ips(
            "dual.example", 443, resolver=_fake_resolver("93.184.216.34", "127.0.0.1")
        )


def test_resolve_public_ips_accepts_public_ipv4_and_ipv6():
    ips = resolve_public_ips(
        "claude.ai", 443, resolver=_fake_resolver("104.18.32.47", "2606:4700::6812:202f")
    )
    assert ips == ["104.18.32.47", "2606:4700::6812:202f"]


def test_resolve_public_ips_handles_dns_failure():
    def _fail(host, port, type=0):
        raise socket.gaierror("not found")

    with pytest.raises(CIMDError):
        resolve_public_ips("missing.example", 443, resolver=_fail)


# --- Metadata document validation ---


def test_fetch_client_metadata_happy_path():
    seen = {}

    def _fake_fetch(url):
        seen["url"] = url
        return _valid_doc()

    client = fetch_client_metadata(
        CLAUDE_CLIENT_ID,
        resolver=_fake_resolver("104.18.32.47"),
        fetcher=_fake_fetch,
    )

    assert seen == {"url": CLAUDE_CLIENT_ID}
    assert client.client_id == CLAUDE_CLIENT_ID
    assert client.client_name == "Claude"
    assert client.client_domain == "claude.ai"
    assert client.check_redirect_uri(CLAUDE_REDIRECT)
    assert not client.check_redirect_uri("https://claude.ai/other")
    assert not client.check_redirect_uri("https://evil.example/cb")
    assert client.check_grant_type("authorization_code")
    assert not client.check_grant_type("client_credentials")
    assert client.check_response_type("code")
    assert client.check_endpoint_auth_method("none", "token")
    assert not client.check_endpoint_auth_method("client_secret_basic", "token")
    assert client.get_allowed_scope("read write admin read") == "read write"


def test_parse_rejects_mismatched_client_id():
    body = _valid_doc(client_id="https://other.example/oauth/meta.json")
    with pytest.raises(CIMDError, match="does not match"):
        parse_client_metadata(CLAUDE_CLIENT_ID, "claude.ai", body)


def test_parse_rejects_missing_client_name():
    with pytest.raises(CIMDError):
        parse_client_metadata(CLAUDE_CLIENT_ID, "claude.ai", _valid_doc(client_name="   "))


def test_parse_rejects_oversized_document():
    big = b" " * (MAX_DOCUMENT_BYTES + 1)
    with pytest.raises(CIMDError, match="size limit"):
        parse_client_metadata(CLAUDE_CLIENT_ID, "claude.ai", big)


def test_parse_rejects_secret_auth_method():
    body = _valid_doc(token_endpoint_auth_method="client_secret_post")
    with pytest.raises(CIMDError, match="public PKCE"):
        parse_client_metadata(CLAUDE_CLIENT_ID, "claude.ai", body)


@pytest.mark.parametrize(
    "bad_redirect",
    [
        "http://evil.example/callback",  # plain HTTP non-loopback
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "https://claude.ai/callback#frag",  # fragment forbidden
        "",
    ],
)
def test_parse_rejects_unsafe_redirect_uris(bad_redirect):
    body = _valid_doc(redirect_uris=[bad_redirect])
    with pytest.raises(CIMDError, match="redirect_uri"):
        parse_client_metadata(CLAUDE_CLIENT_ID, "claude.ai", body)


def test_parse_allows_loopback_http_and_native_scheme_redirects():
    body = _valid_doc(
        redirect_uris=[
            "https://claude.ai/api/mcp/auth_callback",
            "http://127.0.0.1:6274/oauth/callback",
            "http://localhost:3000/cb",
            "cursor://oauth/callback",
        ]
    )
    client = parse_client_metadata(CLAUDE_CLIENT_ID, "claude.ai", body)
    assert client.check_redirect_uri("http://127.0.0.1:6274/oauth/callback")
    assert client.check_redirect_uri("cursor://oauth/callback")


def test_client_domain_comes_from_url_not_json_name():
    evil_url = "https://evil.example/oauth/meta.json"
    body = _valid_doc(
        client_id=evil_url,
        client_name="Claude",  # spoofing Claude's display name
        redirect_uris=["https://evil.example/cb"],
    )
    client = fetch_client_metadata(
        evil_url,
        resolver=_fake_resolver("93.184.216.34"),
        fetcher=lambda url: body,
    )
    assert client.client_name == "Claude"
    assert client.client_domain == "evil.example"


# --- HTTPS fetcher behavior (redirects, size cap, timeout) ---


class _FakeResponse:
    def __init__(self, status_code=200, chunks=(b"{}",), headers=None):
        self.status_code = status_code
        self._chunks = chunks
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def iter_content(self, chunk_size=4096):
        yield from self._chunks


def test_fetch_bytes_disables_redirects_and_streams(monkeypatch):
    from zeeguu.api.oauth import cimd

    captured = {}

    def _fake_get(url, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return _FakeResponse(status_code=200, chunks=(_valid_doc(),))

    monkeypatch.setattr(cimd.requests, "get", _fake_get)
    body = cimd._fetch_bytes(CLAUDE_CLIENT_ID)

    assert json.loads(body)["client_name"] == "Claude"
    assert captured["url"] == CLAUDE_CLIENT_ID
    assert captured["kwargs"]["allow_redirects"] is False
    assert captured["kwargs"]["stream"] is True
    assert captured["kwargs"]["timeout"] == cimd.FETCH_TIMEOUT_SECONDS


def test_fetch_bytes_rejects_redirect_status(monkeypatch):
    from zeeguu.api.oauth import cimd

    monkeypatch.setattr(
        cimd.requests,
        "get",
        lambda url, **kwargs: _FakeResponse(
            status_code=302, headers={"Location": "http://127.0.0.1/"}
        ),
    )
    with pytest.raises(CIMDError, match="HTTP 302"):
        cimd._fetch_bytes(CLAUDE_CLIENT_ID)


def test_fetch_bytes_aborts_streaming_over_size_limit(monkeypatch):
    from zeeguu.api.oauth import cimd

    monkeypatch.setattr(
        cimd.requests,
        "get",
        lambda url, **kwargs: _FakeResponse(status_code=200, chunks=(b"a" * 4096,) * 5),
    )
    with pytest.raises(CIMDError, match="size limit"):
        cimd._fetch_bytes(CLAUDE_CLIENT_ID)
