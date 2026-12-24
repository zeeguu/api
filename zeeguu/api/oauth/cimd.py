"""
Client ID Metadata Document (CIMD) loader with SSRF protection.

In MCP's OAuth 2.1 flow, a client identifies itself with an HTTPS URL pointing
to a small JSON document (draft-ietf-oauth-client-id-metadata-document-00).
Because that URL comes from an untrusted query parameter, every fetch must:
  1. Require a canonical HTTPS URL with a real hostname and a non-root path.
  2. Resolve DNS once and reject any non-public IP (loopback, LAN, link-local,
     cloud metadata, IPv4-mapped IPv6, etc.).
  3. Connect directly to the validated IP (preventing DNS rebinding) with full
     TLS SNI and certificate hostname verification, and with redirects off.
  4. Enforce tight timeout and body-size caps so a slow or huge host cannot
     tie up a Gunicorn worker.
  5. Validate the returned metadata (exact `client_id` match, valid
     `redirect_uris`, public PKCE auth method).
"""

from dataclasses import dataclass
import ipaddress
import json
import socket
from urllib.parse import urlsplit

import certifi
import urllib3

from zeeguu.core.model.oauth_app_session import VALID_SCOPES

MAX_CLIENT_ID_LENGTH = 512
MAX_CLIENT_NAME_LENGTH = 255
MAX_REDIRECT_URI_LENGTH = 512
MAX_DOCUMENT_BYTES = 16 * 1024  # 16 KB
FETCH_TIMEOUT_SECONDS = 5.0

_FORBIDDEN_REDIRECT_SCHEMES = frozenset({"javascript", "data", "vbscript", "blob", "file"})
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


class CIMDError(ValueError):
    """Raised when a Client ID Metadata Document URL or payload is invalid or unsafe."""


@dataclass(frozen=True)
class ParsedClientURL:
    url: str  # original client_id URL string
    hostname: str  # lowercase DNS hostname (used for SNI, TLS cert check, consent screen)
    port: int  # TCP port (default 443)
    request_target: str  # path + optional query string sent in the HTTP request


@dataclass(frozen=True)
class CIMDClient:
    """Validated OAuth 2.1 public client built from a Client ID Metadata Document."""

    client_id: str  # canonical HTTPS URL; exact match with the fetched URL
    client_name: str  # human-readable app name from the metadata document
    client_domain: str  # hostname taken from client_id URL (never from JSON)
    redirect_uris: tuple[str, ...]  # allowed callback URIs (exact match required)
    token_endpoint_auth_method: str = "none"  # public PKCE client

    # --- Authlib ClientMixin interface ---

    def get_client_id(self) -> str:
        return self.client_id

    def get_default_redirect_uri(self) -> str:
        return self.redirect_uris[0]

    def get_allowed_scope(self, scope: str) -> str:
        # Per RFC 6749 §3.3, if a client omits `scope`, grant the default scopes.
        if not scope or not scope.strip():
            return "read write"
        allowed = [s for s in scope.split() if s in VALID_SCOPES]
        # Preserve order while deduplicating
        return " ".join(dict.fromkeys(allowed))

    def check_redirect_uri(self, redirect_uri: str) -> bool:
        return isinstance(redirect_uri, str) and redirect_uri in self.redirect_uris

    def check_grant_type(self, grant_type: str) -> bool:
        return grant_type == "authorization_code"

    def check_response_type(self, response_type: str) -> bool:
        return response_type == "code"

    def check_endpoint_auth_method(self, method: str, endpoint: str) -> bool:
        if endpoint == "token":
            return method == self.token_endpoint_auth_method
        return True


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _is_public_ip(raw_ip: str) -> bool:
    """True only for globally routable unicast addresses (no LAN/loopback/metadata)."""
    try:
        addr = ipaddress.ip_address(raw_ip.split("%")[0])
    except ValueError:
        return False

    # Unwrap IPv4-mapped IPv6 addresses like ::ffff:127.0.0.1 before checking.
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped

    return (
        addr.is_global
        and not addr.is_private
        and not addr.is_loopback
        and not addr.is_link_local
        and not addr.is_multicast
        and not addr.is_reserved
        and not addr.is_unspecified
    )


def validate_client_id_url(client_id: str) -> ParsedClientURL:
    """Validate that `client_id` is a canonical, non-root HTTPS URL with a DNS hostname."""
    if not isinstance(client_id, str) or not client_id or len(client_id) > MAX_CLIENT_ID_LENGTH:
        raise CIMDError("client_id must be a valid HTTPS URL")

    if any(ch.isspace() for ch in client_id):
        raise CIMDError("client_id must not contain whitespace")

    parsed = urlsplit(client_id)
    if parsed.scheme != "https":
        raise CIMDError("client_id must use the https scheme")

    if parsed.username is not None or parsed.password is not None:
        raise CIMDError("client_id must not contain userinfo")

    if parsed.fragment:
        raise CIMDError("client_id must not contain a fragment")

    hostname = (parsed.hostname or "").rstrip(".").lower()
    if not hostname or "." not in hostname:
        raise CIMDError("client_id must have a valid public hostname")

    if _is_ip_literal(hostname):
        raise CIMDError("client_id must use a domain name, not an IP address")

    try:
        port = parsed.port or 443
    except ValueError as exc:
        raise CIMDError("client_id has an invalid port") from exc

    # CIMD draft requires a path component (not the bare origin "/").
    if not parsed.path or parsed.path == "/":
        raise CIMDError("client_id must include a path component")

    if any(segment in (".", "..") for segment in parsed.path.split("/")):
        raise CIMDError("client_id path must not contain dot segments")

    request_target = parsed.path + (f"?{parsed.query}" if parsed.query else "")
    return ParsedClientURL(
        url=client_id,
        hostname=hostname,
        port=port,
        request_target=request_target,
    )


def resolve_public_ips(
    hostname: str,
    port: int,
    *,
    resolver=socket.getaddrinfo,
) -> list[str]:
    """
    Resolve `hostname` and verify EVERY returned address is globally routable.
    Raises CIMDError if DNS fails, returns nothing, or includes any private IP.
    """
    try:
        infos = resolver(hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise CIMDError("Could not resolve client_id hostname") from exc

    ips: list[str] = []
    for _family, _socktype, _proto, _canonname, sockaddr in infos:
        ip = sockaddr[0]
        if not _is_public_ip(ip):
            raise CIMDError("client_id resolves to a non-public IP address")
        if ip not in ips:
            ips.append(ip)

    if not ips:
        raise CIMDError("Could not resolve client_id hostname")
    return ips


def _fetch_bytes_pinned(parsed: ParsedClientURL, pinned_ip: str) -> bytes:
    """
    Fetch the metadata URL by connecting directly to `pinned_ip` while sending
    the original hostname for TLS SNI, certificate validation, and HTTP Host.
    Redirects are disabled and body size is strictly bounded.
    """
    host_header = (
        parsed.hostname if parsed.port == 443 else f"{parsed.hostname}:{parsed.port}"
    )
    pool = urllib3.HTTPSConnectionPool(
        host=pinned_ip,
        port=parsed.port,
        cert_reqs="CERT_REQUIRED",
        ca_certs=certifi.where(),
        assert_hostname=parsed.hostname,
        server_hostname=parsed.hostname,
    )
    resp = None
    try:
        resp = pool.request(
            "GET",
            parsed.request_target,
            headers={
                "Host": host_header,
                "Accept": "application/json",
                "User-Agent": "Zeeguu-OAuth/1.0",
            },
            redirect=False,
            retries=False,
            timeout=urllib3.Timeout(
                connect=FETCH_TIMEOUT_SECONDS, read=FETCH_TIMEOUT_SECONDS
            ),
            preload_content=False,
        )
        if resp.status != 200:
            raise CIMDError(f"Client metadata fetch returned HTTP {resp.status}")

        content_length = resp.headers.get("Content-Length")
        if content_length is not None:
            try:
                if int(content_length) > MAX_DOCUMENT_BYTES:
                    raise CIMDError("Client metadata document exceeds size limit")
            except ValueError:
                pass

        chunks: list[bytes] = []
        total = 0
        for chunk in resp.stream(4096):
            total += len(chunk)
            if total > MAX_DOCUMENT_BYTES:
                raise CIMDError("Client metadata document exceeds size limit")
            chunks.append(chunk)
        return b"".join(chunks)
    except CIMDError:
        raise
    except urllib3.exceptions.HTTPError as exc:
        raise CIMDError("Failed to fetch client metadata document") from exc
    finally:
        if resp is not None:
            resp.release_conn()
        pool.close()


def _is_valid_redirect_uri(uri: str) -> bool:
    if not isinstance(uri, str) or not uri or len(uri) > MAX_REDIRECT_URI_LENGTH:
        return False
    if any(ch.isspace() for ch in uri):
        return False

    parsed = urlsplit(uri)
    scheme = parsed.scheme.lower()
    if not scheme or parsed.fragment:
        return False
    if scheme in _FORBIDDEN_REDIRECT_SCHEMES:
        return False
    if scheme == "https":
        return bool(parsed.hostname)
    if scheme == "http":
        # OAuth 2.1 allows plain HTTP only for loopback native clients.
        return (parsed.hostname or "").lower() in _LOOPBACK_HOSTS
    # Custom native app schemes (e.g. cursor://callback) are allowed.
    return True


def parse_client_metadata(expected_client_id: str, client_domain: str, raw_body: bytes) -> CIMDClient:
    """Parse and validate a fetched Client ID Metadata Document JSON payload."""
    if len(raw_body) > MAX_DOCUMENT_BYTES:
        raise CIMDError("Client metadata document exceeds size limit")

    try:
        doc = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CIMDError("Client metadata document is not valid JSON") from exc

    if not isinstance(doc, dict):
        raise CIMDError("Client metadata document must be a JSON object")

    if doc.get("client_id") != expected_client_id:
        raise CIMDError("client_id in metadata document does not match URL")

    client_name = doc.get("client_name")
    if not isinstance(client_name, str) or not client_name.strip():
        raise CIMDError("Client metadata document must include a non-empty client_name")
    client_name = client_name.strip()[:MAX_CLIENT_NAME_LENGTH]

    redirect_uris = doc.get("redirect_uris")
    if not isinstance(redirect_uris, list) or not redirect_uris:
        raise CIMDError("Client metadata document must include non-empty redirect_uris")
    if not all(_is_valid_redirect_uri(u) for u in redirect_uris):
        raise CIMDError("Client metadata document contains an invalid redirect_uri")

    auth_method = doc.get("token_endpoint_auth_method", "none")
    if auth_method != "none":
        raise CIMDError("Only public PKCE clients (token_endpoint_auth_method='none') are supported")

    return CIMDClient(
        client_id=expected_client_id,
        client_name=client_name,
        client_domain=client_domain,
        redirect_uris=tuple(redirect_uris),
        token_endpoint_auth_method="none",
    )


def fetch_client_metadata(
    client_id: str,
    *,
    resolver=socket.getaddrinfo,
    fetcher=_fetch_bytes_pinned,
) -> CIMDClient:
    """
    Validate `client_id`, guard against SSRF, fetch its metadata JSON document,
    and return a verified `CIMDClient`. Raises `CIMDError` on any violation.
    """
    parsed = validate_client_id_url(client_id)
    public_ips = resolve_public_ips(parsed.hostname, parsed.port, resolver=resolver)
    raw_body = fetcher(parsed, public_ips[0])
    return parse_client_metadata(parsed.url, parsed.hostname, raw_body)
