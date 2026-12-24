"""
Client ID Metadata Document (CIMD) adapter backed by `cimdkit`.

`cimdkit` owns the IETF draft validation and SSRF-safe fetch (HTTPS-only,
public-IP DNS check, IP-pinned stdlib TLS connection, no redirects, 5 KB size
cap, duplicate-key rejection, and loopback any-port redirect matching).

This module only defines Zeeguu's policy and adapts `cimdkit.ClientMetadata`
into the `CIMDClient` interface that Authlib expects.
"""

from dataclasses import dataclass

from cimdkit import CIMDError, ClientResolver, Policy, redirect_uri_matches
from cimdkit.fetch import system_resolver

from zeeguu.core.model.oauth_app_session import VALID_SCOPES

MAX_CLIENT_ID_LENGTH = 512
MAX_CLIENT_NAME_LENGTH = 255

ZEEGUU_CIMD_POLICY = Policy(
    grant_types=("authorization_code",),
    response_types=("code",),
    auth_methods=("none",),
    forbidden_client_ids=("https://zeeguu.org",),
)


def _ipv4_first_resolver(host: str, port: int) -> list[str]:
    """Resolve all IPs (so cimdkit checks every IPv4 & IPv6 address),
    listing IPv4 first so Docker containers without IPv6 routing still connect."""
    addrs = system_resolver(host, port)
    return sorted(addrs, key=lambda ip: ":" in ip)


# No caching for now (max_ttl=0); logins are rare, and caching can be enabled
# later by raising max_ttl.
_default_resolver = ClientResolver(
    ZEEGUU_CIMD_POLICY,
    max_ttl=0,
    resolver=_ipv4_first_resolver,
)


@dataclass(frozen=True)
class CIMDClient:
    """Validated OAuth 2.1 public client exposing Authlib's ClientMixin methods."""

    client_id: str  # canonical HTTPS URL; exact match with the fetched URL
    client_name: str  # display name from metadata (falls back to client_domain)
    client_domain: str  # hostname taken from client_id URL (never from JSON)
    redirect_uris: tuple[str, ...]  # registered callback URIs
    token_endpoint_auth_method: str = "none"  # public PKCE client

    def get_client_id(self) -> str:
        return self.client_id

    def get_default_redirect_uri(self) -> str:
        return self.redirect_uris[0]

    def get_allowed_scope(self, scope: str) -> str:
        # Per RFC 6749 §3.3, if a client omits `scope`, grant the default scopes.
        if not scope or not scope.strip():
            return "read write"
        allowed = [s for s in scope.split() if s in VALID_SCOPES]
        return " ".join(dict.fromkeys(allowed))

    def check_redirect_uri(self, redirect_uri: str) -> bool:
        return isinstance(redirect_uri, str) and any(
            redirect_uri_matches(redirect_uri, registered)
            for registered in self.redirect_uris
        )

    def check_grant_type(self, grant_type: str) -> bool:
        return grant_type == "authorization_code"

    def check_response_type(self, response_type: str) -> bool:
        return response_type == "code"

    def check_endpoint_auth_method(self, method: str, endpoint: str) -> bool:
        if endpoint == "token":
            return method == self.token_endpoint_auth_method
        return True


def fetch_client_metadata(
    client_id: str,
    *,
    resolver: ClientResolver = _default_resolver,
) -> CIMDClient:
    """Fetch and validate a Client ID Metadata Document via `cimdkit`."""
    if not isinstance(client_id, str) or len(client_id) > MAX_CLIENT_ID_LENGTH:
        raise CIMDError("client_id must be a valid HTTPS URL")

    metadata = resolver.resolve(client_id)
    return CIMDClient(
        client_id=metadata.client_id,
        client_name=metadata.display_name[:MAX_CLIENT_NAME_LENGTH],
        client_domain=metadata.host,
        redirect_uris=metadata.redirect_uris,
        token_endpoint_auth_method=metadata.token_endpoint_auth_method,
    )
