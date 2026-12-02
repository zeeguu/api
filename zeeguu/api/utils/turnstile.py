"""Cloudflare Turnstile verification for unauthenticated web endpoints.

Turnstile runs standalone without proxying zeeguu.org through Cloudflare:
configure TURNSTILE_SECRET_KEY (and optionally TURNSTILE_ALLOWED_HOSTNAMES)
in api.cfg or the environment. When TURNSTILE_SECRET_KEY is unset (local dev
and tests), verification is a no-op so development stays offline-friendly.
"""

import os

import flask
import requests
from flask_limiter.util import get_remote_address

from zeeguu.logging import log

SITEVERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
VERIFY_TIMEOUT_SECONDS = 5


def _secret_key():
    return (
        flask.current_app.config.get("TURNSTILE_SECRET_KEY")
        or os.environ.get("TURNSTILE_SECRET_KEY")
        or ""
    ).strip()


def _allowed_hostnames():
    raw = (
        flask.current_app.config.get("TURNSTILE_ALLOWED_HOSTNAMES")
        or os.environ.get("TURNSTILE_ALLOWED_HOSTNAMES")
        or ""
    )
    if isinstance(raw, (list, tuple, set)):
        return {h.strip().lower() for h in raw if h and h.strip()}
    return {h.strip().lower() for h in str(raw).split(",") if h.strip()}


def is_turnstile_enabled():
    return bool(_secret_key())


def verify_turnstile_token(token: str | None) -> tuple[bool, str | None]:
    """Verify a single-use Turnstile response token with Cloudflare.

    Returns (ok, reason). When Turnstile is not configured, returns (True, None).
    Fails closed when configured: callers (e.g. add_anon_user) fall back to
    standard email signup rather than blocking real users during an outage.
    """
    secret = _secret_key()
    if not secret:
        return True, None

    cleaned = (token or "").strip()
    if not cleaned:
        return False, "missing-token"

    payload = {
        "secret": secret,
        "response": cleaned,
    }
    remote_ip = get_remote_address()
    if remote_ip:
        payload["remoteip"] = remote_ip

    try:
        response = requests.post(
            SITEVERIFY_URL,
            data=payload,
            timeout=VERIFY_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        body = response.json()
    except Exception as exc:
        log(f"TURNSTILE VERIFY ERROR: {exc}")
        return False, "verification-unavailable"

    if not body.get("success"):
        codes = ",".join(body.get("error-codes") or []) or "rejected"
        log(f"TURNSTILE REJECTED: ip={remote_ip} codes={codes}")
        return False, codes

    allowed = _allowed_hostnames()
    hostname = (body.get("hostname") or "").strip().lower()
    if allowed and hostname not in allowed:
        log(f"TURNSTILE HOSTNAME MISMATCH: ip={remote_ip} hostname={hostname}")
        return False, "hostname-mismatch"

    return True, None
