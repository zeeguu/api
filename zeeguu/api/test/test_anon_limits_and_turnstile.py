"""
Tests for anonymous (guest) spending limits, structured JSON 429 messages,
the global anonymous sign-up circuit breaker, and Cloudflare Turnstile
verification on /add_anon_user.
"""

from unittest.mock import Mock

import pytest

from zeeguu.api.test.fixtures import client, LoggedInClient
from zeeguu.api.utils.rate_limiter import RATE_LIMITS, get_limiter


@pytest.fixture
def limiting_enabled():
    limiter = get_limiter()
    limiter.enabled = True
    yield limiter
    limiter.enabled = False
    limiter.reset()


def _create_anon_session(client, uuid, headers=None, turnstile_token=None):
    data = {"uuid": uuid, "password": "anonpass"}
    if turnstile_token is not None:
        data["turnstile_token"] = turnstile_token
    rv = client.post("/add_anon_user", data=data, headers=headers or {})
    return rv


# --- tighter caps for anonymous accounts + clear 429 JSON ----------------


def test_every_paid_user_endpoint_has_an_anon_rate_and_label():
    """No paid user endpoint should accidentally give guests the full quota."""
    paid_endpoints = (
        "endpoints.translate_word",
        "endpoints.ask_llm_translation",
        "endpoints.explain_selection_endpoint",
        "endpoints.tts",
        "endpoints.mp3_of_full_article",
        "endpoints.simplify_article",
        "endpoints.simplify_own_text",
        "endpoints.translate_and_adapt_article",
        "endpoints.article_upload_simplify",
        "endpoints.article_upload_translate_and_adapt",
        "endpoints.article_upload_promote",
        "endpoints.assess_llm",
        "endpoints.share_article_with_friend",
        "endpoints.generate_daily_lesson",
        "endpoints.short_text_translate",
    )
    for ep in paid_endpoints:
        limit = RATE_LIMITS[ep]
        assert limit.anon_rate is not None, f"{ep} is missing anon_rate"
        assert limit.label, f"{ep} is missing human-readable label"


def test_anon_user_hits_tighter_cap_with_clear_upgrade_message(client, limiting_enabled):
    """Guests get 2/day on mp3_of_full_article (vs 30/day for verified accounts)."""
    rv = _create_anon_session(client, "anon-listener")
    assert rv.status_code == 200
    session = rv.data.decode("utf-8")

    r1 = client.post(f"/mp3_of_full_article?session={session}")
    r2 = client.post(f"/mp3_of_full_article?session={session}")
    r3 = client.post(f"/mp3_of_full_article?session={session}")

    assert r1.status_code != 429
    assert r2.status_code != 429
    assert r3.status_code == 429

    body = r3.get_json()
    assert body["error"] == "rate_limited"
    assert body["reason"] == "anon_limit"
    assert "full-article audio" in body["message"]
    assert "free account" in body["message"].lower()


def test_anon_user_blocked_immediately_on_account_required_endpoints(
    client, limiting_enabled
):
    """Endpoints with anon_rate='0 per day' refuse guests on the 1st try with clear copy."""
    rv = _create_anon_session(client, "anon-sharer")
    assert rv.status_code == 200
    session = rv.data.decode("utf-8")

    r = client.post(f"/share_article_with_friend?session={session}")
    assert r.status_code == 429

    body = r.get_json()
    assert body["error"] == "rate_limited"
    assert body["reason"] == "anon_limit"
    assert "Create a free account" in body["message"]
    assert "sharing articles with friends" in body["message"]


def test_verified_user_still_gets_full_quota_and_plain_rate_limit_reason(
    client, limiting_enabled, _mock_web
):
    """Verified users keep 30/day on mp3_of_full_article and see reason='rate_limit'."""
    reader = LoggedInClient(client, email="verified.listener@zeeguu.test")
    responses = [reader.response_from_post("/mp3_of_full_article") for _ in range(31)]

    assert all(r.status_code != 429 for r in responses[:30])
    assert responses[30].status_code == 429

    body = responses[30].get_json()
    assert body["error"] == "rate_limited"
    assert body["reason"] == "rate_limit"
    assert "full-article audio" in body["message"]


# --- add_anon_user per-IP and global circuit breaker ---------------------


def test_add_anon_user_has_global_circuit_breaker_configured():
    limits = RATE_LIMITS["endpoints.add_anon_user"]
    keys = {lim.key for lim in limits}
    assert "global" in keys
    assert "ip" in keys


def test_add_anon_user_per_ip_limit_returns_clear_fallback_message(
    client, limiting_enabled
):
    """One host trying to mint >50 anon users in an hour is capped with a clear message."""
    ip = {"X-Forwarded-For": "203.0.113.55"}
    last = None
    for i in range(52):
        last = _create_anon_session(client, f"ip-flood-{i}", headers=ip)
        if last.status_code == 429:
            break

    assert last is not None and last.status_code == 429
    body = last.get_json()
    assert body["error"] == "rate_limited"
    assert body["reason"] == "anon_signup_limit"
    assert "email" in body["message"].lower()


def test_add_anon_user_global_cap_stops_rotating_ips(
    app, client, limiting_enabled
):
    """Even when every request comes from a different IP (Tor), the global bucket trips."""
    limiter = get_limiter()

    # 1st request creates the global bucket entry in memory storage.
    first = _create_anon_session(
        client, "tor-node-0", headers={"X-Forwarded-For": "198.51.100.1"}
    )
    assert first.status_code == 200

    # Fast-forward the global bucket to 499/500 without running 500 DB inserts.
    global_keys = [k for k in limiter._storage.storage if "global" in str(k)]
    assert len(global_keys) == 1
    limiter._storage.storage[global_keys[0]] = 499

    # 500th from a brand-new IP still succeeds; 501st from another new IP is blocked.
    at_cap = _create_anon_session(
        client, "tor-node-500", headers={"X-Forwarded-For": "198.51.100.2"}
    )
    over_cap = _create_anon_session(
        client, "tor-node-501", headers={"X-Forwarded-For": "198.51.100.3"}
    )
    assert at_cap.status_code == 200
    assert over_cap.status_code == 429
    body = over_cap.get_json()
    assert body["reason"] == "anon_signup_limit"
    assert "email" in body["message"].lower()


# --- Cloudflare Turnstile verification -----------------------------------


def test_turnstile_is_noop_when_unconfigured(app, client, monkeypatch):
    monkeypatch.delenv("TURNSTILE_SECRET_KEY", raising=False)
    monkeypatch.setitem(app.config, "TURNSTILE_SECRET_KEY", None)

    rv = _create_anon_session(client, "dev-no-turnstile")
    assert rv.status_code == 200


def test_turnstile_rejects_missing_token_when_enabled(app, client, monkeypatch):
    monkeypatch.setitem(app.config, "TURNSTILE_SECRET_KEY", "test-secret")

    rv = _create_anon_session(client, "missing-token-user")
    assert rv.status_code == 403
    assert "verification" in rv.get_json()["message"].lower()


def test_turnstile_accepts_valid_token(app, client, monkeypatch):
    monkeypatch.setitem(app.config, "TURNSTILE_SECRET_KEY", "test-secret")
    monkeypatch.setitem(app.config, "TURNSTILE_ALLOWED_HOSTNAMES", "zeeguu.org")

    fake_resp = Mock()
    fake_resp.raise_for_status = Mock()
    fake_resp.json.return_value = {"success": True, "hostname": "zeeguu.org"}
    post_mock = Mock(return_value=fake_resp)
    monkeypatch.setattr("zeeguu.api.utils.turnstile.requests.post", post_mock)

    rv = _create_anon_session(client, "valid-turnstile-user", turnstile_token="good-tok")
    assert rv.status_code == 200
    assert post_mock.call_count == 1
    assert post_mock.call_args.kwargs["data"]["response"] == "good-tok"


def test_turnstile_rejects_failed_verification_and_hostname_mismatch(
    app, client, monkeypatch
):
    monkeypatch.setitem(app.config, "TURNSTILE_SECRET_KEY", "test-secret")
    monkeypatch.setitem(app.config, "TURNSTILE_ALLOWED_HOSTNAMES", "zeeguu.org")

    bad_resp = Mock()
    bad_resp.raise_for_status = Mock()
    bad_resp.json.return_value = {"success": False, "error-codes": ["invalid-input-response"]}
    monkeypatch.setattr("zeeguu.api.utils.turnstile.requests.post", Mock(return_value=bad_resp))

    rv = _create_anon_session(client, "bad-turnstile-user", turnstile_token="bad-tok")
    assert rv.status_code == 403

    wrong_host = Mock()
    wrong_host.raise_for_status = Mock()
    wrong_host.json.return_value = {"success": True, "hostname": "evil.example"}
    monkeypatch.setattr("zeeguu.api.utils.turnstile.requests.post", Mock(return_value=wrong_host))

    rv2 = _create_anon_session(client, "wrong-host-user", turnstile_token="other-tok")
    assert rv2.status_code == 403


def test_turnstile_fails_closed_when_cloudflare_unreachable(app, client, monkeypatch):
    monkeypatch.setitem(app.config, "TURNSTILE_SECRET_KEY", "test-secret")
    monkeypatch.setattr(
        "zeeguu.api.utils.turnstile.requests.post",
        Mock(side_effect=RuntimeError("network down")),
    )

    rv = _create_anon_session(client, "outage-turnstile-user", turnstile_token="tok")
    assert rv.status_code == 403


def test_rejected_turnstile_requests_do_not_consume_global_anon_budget(
    app, client, limiting_enabled, monkeypatch
):
    """Bots rejected by Turnstile must not drain the 500/day global human budget."""
    monkeypatch.setitem(app.config, "TURNSTILE_SECRET_KEY", "test-secret")
    limiter = get_limiter()

    for i in range(5):
        rv = _create_anon_session(
            client,
            f"bot-{i}",
            headers={"X-Forwarded-For": f"198.51.100.{i + 10}"},
        )
        assert rv.status_code == 403

    global_keys = [k for k in limiter._storage.storage if "global" in str(k)]
    assert global_keys == [] or limiter._storage.storage[global_keys[0]] == 0
