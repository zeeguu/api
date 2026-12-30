import json

from zeeguu.api.mcp.tools import MCP_MS_PER_WORD, MCP_SESSION_IDLE_MINUTES
from zeeguu.api.test.fixtures import logged_in_client as client
from zeeguu.core.constants import PLATFORM_MCP, PLATFORM_WEB_DESKTOP
from zeeguu.core.model import (
    Exercise,
    ExerciseSource,
    Language,
    TranslationService,
    User,
    UserExerciseSession,
    UserWord,
)
from zeeguu.core.model.db import db
from zeeguu.core.model.oauth_app_session import OAuthAppSession
from zeeguu.core.model.user_word import StudyChoice
from zeeguu.core.user_statistics.activity_time import activity_time
from zeeguu.core.user_statistics.session_history import session_history
from zeeguu.core.word_scheduling import BasicSRSchedule

CLAUDE_CLIENT_ID = "https://claude.ai/oauth/mcp-oauth-client-metadata"


def _make_token(client, scope="read write"):
    user = User.find(client.email)
    row, raw_token = OAuthAppSession.create(
        user_id=user.id,
        client_id=CLAUDE_CLIENT_ID,
        client_name="Claude",
        scope=scope,
    )
    db.session.add(row)
    db.session.commit()
    return raw_token


def _rpc(client, token, method, params=None, req_id=1):
    body = {"jsonrpc": "2.0", "method": method}
    if req_id is not None:
        body["id"] = req_id
    if params is not None:
        body["params"] = params
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return client.client.post("/mcp", json=body, headers=headers)


# --- Auth & transport ---


def test_mcp_without_token_returns_401_with_resource_metadata(client):
    resp = _rpc(client, None, "initialize", {"protocolVersion": "2025-06-18"})
    assert resp.status_code == 401
    www_auth = resp.headers["WWW-Authenticate"]
    assert 'resource_metadata="https://zeeguu.org/.well-known/oauth-protected-resource"' in www_auth


def test_mcp_get_returns_405_for_stateless_server(client):
    token = _make_token(client)
    resp = client.client.get("/mcp", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 405
    assert resp.headers["Allow"] == "POST"


def test_mcp_initialize_notification_ping_and_list_tools(client):
    token = _make_token(client)

    init = _rpc(client, token, "initialize", {"protocolVersion": "2025-06-18"}, req_id=1)
    assert init.status_code == 200
    data = init.get_json()
    assert data["id"] == 1
    assert data["result"]["protocolVersion"] == "2025-06-18"
    assert data["result"]["serverInfo"]["name"] == "zeeguu"
    assert "tools" in data["result"]["capabilities"]

    notif = _rpc(client, token, "notifications/initialized", req_id=None)
    assert notif.status_code == 202

    ping = _rpc(client, token, "ping", req_id=2)
    assert ping.status_code == 200
    assert ping.get_json()["result"] == {}

    listed = _rpc(client, token, "tools/list", req_id=3)
    assert listed.status_code == 200
    tools = {t["name"]: t for t in listed.get_json()["result"]["tools"]}
    assert set(tools.keys()) == {"add_word", "get_due_words", "report_practice"}
    assert tools["add_word"]["title"] == "Add word to study"
    assert tools["get_due_words"]["title"] == "Get due words"
    assert tools["report_practice"]["title"] == "Report practice results"
    assert tools["get_due_words"]["annotations"]["readOnlyHint"] is True
    assert tools["add_word"]["annotations"]["readOnlyHint"] is False
    assert tools["report_practice"]["annotations"]["readOnlyHint"] is False


def test_mcp_unknown_method_and_invalid_body(client):
    token = _make_token(client)

    unknown = _rpc(client, token, "resources/list", req_id=9)
    assert unknown.status_code == 200
    assert unknown.get_json()["error"]["code"] == -32601

    bad = client.client.post(
        "/mcp",
        json={"not": "jsonrpc"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert bad.status_code == 400
    assert bad.get_json()["error"]["code"] == -32600


# --- add_word & get_due_words ---


def test_add_word_and_get_due_words_round_trip(client):
    user = User.find(client.email)
    user.learned_language = Language.find_or_create("da")
    user.native_language = Language.find_or_create("en")
    db.session.commit()

    token = _make_token(client, scope="read write")

    # Add a Danish idiom (using default from_lang / to_lang from the user profile)
    add_resp = _rpc(
        client,
        token,
        "tools/call",
        {
            "name": "add_word",
            "arguments": {
                "word": "skue hunden på hårene",
                "translation": "judge a book by its cover",
                "context": "Man skal ikke skue hunden på hårene.",
            },
        },
        req_id=10,
    )
    assert add_resp.status_code == 200
    add_result = add_resp.get_json()["result"]
    assert add_result["isError"] is False

    added = add_result["structuredContent"]
    assert added == json.loads(add_result["content"][0]["text"])
    assert added["word"] == "skue hunden på hårene"
    assert added["translation"] == "judge a book by its cover"
    assert added["context"] == "Man skal ikke skue hunden på hårene."
    assert added["from_lang"] == "da"
    assert added["to_lang"] == "en"
    assert added["scheduled"] is True
    assert added["user_word_id"] > 0

    # Provenance recorded in translation_service
    assert TranslationService.query.filter_by(name="MCP (Claude)").first() is not None

    # Fetch due words and verify the added expression comes back
    due_resp = _rpc(
        client,
        token,
        "tools/call",
        {"name": "get_due_words", "arguments": {"limit": 5}},
        req_id=11,
    )
    assert due_resp.status_code == 200
    due = due_resp.get_json()["result"]["structuredContent"]
    assert due["learned_language"] == "da"
    assert due["native_language"] == "en"
    assert due["total_due"] >= 1
    assert any(
        w["user_word_id"] == added["user_word_id"]
        and w["word"] == "skue hunden på hårene"
        and w["translation"] == "judge a book by its cover"
        for w in due["words"]
    )


def test_add_word_falls_back_when_word_not_verbatim_in_context(client):
    user = User.find(client.email)
    user.learned_language = Language.find_or_create("da")
    user.native_language = Language.find_or_create("en")
    db.session.commit()

    token = _make_token(client)
    resp = _rpc(
        client,
        token,
        "tools/call",
        {
            "name": "add_word",
            "arguments": {
                "word": "ophæve",
                "translation": "to cancel",
                # Inflected form in context ("ophævede") doesn't match "ophæve" verbatim
                "context": "De ophævede aftalen i går.",
            },
        },
        req_id=12,
    )
    assert resp.status_code == 200
    result = resp.get_json()["result"]
    assert result["isError"] is False
    assert result["structuredContent"]["word"] == "ophæve"
    assert result["structuredContent"]["context"] == "ophæve"


def test_add_word_validation_errors_return_tool_error(client):
    token = _make_token(client)
    resp = _rpc(
        client,
        token,
        "tools/call",
        {"name": "add_word", "arguments": {"word": "hej", "translation": ""}},
        req_id=13,
    )
    assert resp.status_code == 200
    result = resp.get_json()["result"]
    assert result["isError"] is True
    assert "translation" in result["content"][0]["text"]


def test_mcp_enforces_read_and_write_scopes(client):
    read_token = _make_token(client, scope="read")
    write_token = _make_token(client, scope="write")

    # read-only token cannot call add_word
    denied_write = _rpc(
        client,
        read_token,
        "tools/call",
        {
            "name": "add_word",
            "arguments": {"word": "hund", "translation": "dog", "from_lang": "da", "to_lang": "en"},
        },
        req_id=20,
    )
    assert denied_write.status_code == 403
    assert 'error="insufficient_scope"' in denied_write.headers["WWW-Authenticate"]
    assert 'scope="write"' in denied_write.headers["WWW-Authenticate"]

    # write-only token cannot call get_due_words
    denied_read = _rpc(
        client,
        write_token,
        "tools/call",
        {"name": "get_due_words", "arguments": {}},
        req_id=21,
    )
    assert denied_read.status_code == 403
    assert 'error="insufficient_scope"' in denied_read.headers["WWW-Authenticate"]
    assert 'scope="read"' in denied_read.headers["WWW-Authenticate"]

    # read-only token cannot call report_practice
    denied_report = _rpc(
        client,
        read_token,
        "tools/call",
        {
            "name": "report_practice",
            "arguments": {"results": [{"user_word_id": 1, "outcome": "correct"}]},
        },
        req_id=22,
    )
    assert denied_report.status_code == 403
    assert 'error="insufficient_scope"' in denied_report.headers["WWW-Authenticate"]
    assert 'scope="write"' in denied_report.headers["WWW-Authenticate"]


# --- report_practice ---


def _add_word_via_mcp(client, token, word, translation, context=""):
    resp = _rpc(
        client,
        token,
        "tools/call",
        {
            "name": "add_word",
            "arguments": {
                "word": word,
                "translation": translation,
                "context": context or word,
            },
        },
        req_id=30,
    )
    assert resp.status_code == 200
    result = resp.get_json()["result"]
    assert result["isError"] is False
    return result["structuredContent"]["user_word_id"]


def test_report_practice_records_batch_outcomes_and_modes(client):
    user = User.find(client.email)
    user.learned_language = Language.find_or_create("da")
    user.native_language = Language.find_or_create("en")
    db.session.commit()
    user_id = user.id
    da_id = user.learned_language.id

    token = _make_token(client, scope="read write")
    uw_correct = _add_word_via_mcp(client, token, "cykel", "bicycle")
    uw_hint = _add_word_via_mcp(client, token, "tog", "train")
    uw_wrong = _add_word_via_mcp(client, token, "fly", "airplane")
    uw_easy = _add_word_via_mcp(client, token, "hus", "house")

    resp = _rpc(
        client,
        token,
        "tools/call",
        {
            "name": "report_practice",
            "arguments": {
                "results": [
                    {"user_word_id": uw_correct, "outcome": "correct"},
                    {
                        "user_word_id": uw_hint,
                        "outcome": "correct_with_hint",
                        "mode": "recognition",
                    },
                    {"user_word_id": uw_wrong, "outcome": "wrong", "mode": "production"},
                    {"user_word_id": uw_easy, "outcome": "too_easy"},
                ]
            },
        },
        req_id=31,
    )
    assert resp.status_code == 200
    result = resp.get_json()["result"]
    assert result["isError"] is False

    body = result["structuredContent"]
    assert body["recorded_count"] == 4
    by_id = {r["user_word_id"]: r for r in body["results"]}
    assert by_id[uw_correct]["recorded"] is True
    assert by_id[uw_hint]["recorded"] is True
    assert by_id[uw_wrong]["recorded"] is True
    assert by_id[uw_easy]["recorded"] is True
    assert by_id[uw_easy]["fit_for_study"] is False

    # Verify Exercise rows recorded with the right sources, outcomes, and no context bookmark
    ex_correct = Exercise.query.filter_by(user_word_id=uw_correct).one()
    assert ex_correct.source.source == ExerciseSource.MCP_PRODUCTION
    assert ex_correct.outcome.outcome == "C"
    assert ex_correct.bookmark_id is None

    ex_hint = Exercise.query.filter_by(user_word_id=uw_hint).one()
    assert ex_hint.source.source == ExerciseSource.MCP_RECOGNITION
    assert ex_hint.outcome.outcome == "HC"
    assert ex_hint.bookmark_id is None

    ex_wrong = Exercise.query.filter_by(user_word_id=uw_wrong).one()
    assert ex_wrong.source.source == ExerciseSource.MCP_PRODUCTION
    assert ex_wrong.outcome.outcome == "W"

    # too_easy removes from schedule and marks as known
    easy_uw = UserWord.query.get(uw_easy)
    assert easy_uw.study_choice == StudyChoice.KNOWN
    assert BasicSRSchedule.find_by_user_word(easy_uw) is None

    # One MCP exercise session created with 20s/word, linked to all 4 exercises,
    # and visible in activity_time (while solving_speed remains 0).
    sessions = UserExerciseSession.query.filter_by(user_id=user_id).all()
    assert len(sessions) == 1
    assert sessions[0].platform == PLATFORM_MCP
    assert sessions[0].language_id == da_id
    assert sessions[0].client_name == "Claude"
    assert sessions[0].duration == 4 * MCP_MS_PER_WORD
    assert ex_correct.session_id == sessions[0].id
    assert ex_correct.solving_speed == 0
    assert ex_hint.session_id == sessions[0].id
    assert ex_wrong.session_id == sessions[0].id

    from datetime import datetime, timedelta

    rows = activity_time(
        user_id,
        da_id,
        datetime.now() - timedelta(hours=1),
        datetime.now() + timedelta(hours=1),
    )
    exercise_rows = [r for r in rows if r["session_type"] == "exercise"]
    assert len(exercise_rows) == 1
    assert exercise_rows[0]["duration"] == 4 * MCP_MS_PER_WORD

    history = session_history(
        user_id,
        da_id,
        datetime.now() - timedelta(hours=1),
        datetime.now() + timedelta(hours=1),
    )
    exercise_history = [s for s in history if s["session_type"] == "exercise"]
    assert len(exercise_history) == 1
    assert exercise_history[0]["client_name"] == "Claude"


def test_report_practice_extends_recent_mcp_session_and_splits_after_idle(client):
    from datetime import datetime, timedelta

    user = User.find(client.email)
    user.learned_language = Language.find_or_create("da")
    user.native_language = Language.find_or_create("en")
    db.session.commit()
    user_id = user.id
    da_id = user.learned_language.id

    # An existing web session must never be extended by MCP reports
    web_session = UserExerciseSession(
        user_id,
        datetime.now(),
        platform=PLATFORM_WEB_DESKTOP,
        language_id=da_id,
    )
    web_session.duration = 5000
    db.session.add(web_session)
    db.session.commit()
    web_session_id = web_session.id

    token = _make_token(client, scope="read write")
    uw1 = _add_word_via_mcp(client, token, "stol", "chair")
    uw2 = _add_word_via_mcp(client, token, "bord", "table")
    uw3 = _add_word_via_mcp(client, token, "lampe", "lamp")

    # First report starts a fresh MCP session (+20s)
    r1 = _rpc(
        client,
        token,
        "tools/call",
        {"name": "report_practice", "arguments": {"results": [{"user_word_id": uw1, "outcome": "correct"}]}},
        req_id=40,
    )
    assert r1.status_code == 200

    # Second report within 15 min extends the same MCP session (+20s -> 40s)
    r2 = _rpc(
        client,
        token,
        "tools/call",
        {"name": "report_practice", "arguments": {"results": [{"user_word_id": uw2, "outcome": "wrong"}]}},
        req_id=41,
    )
    assert r2.status_code == 200

    mcp_sessions = (
        UserExerciseSession.query.filter_by(user_id=user_id, platform=PLATFORM_MCP)
        .order_by(UserExerciseSession.id.asc())
        .all()
    )
    assert len(mcp_sessions) == 1
    assert mcp_sessions[0].duration == 2 * MCP_MS_PER_WORD
    assert UserExerciseSession.query.get(web_session_id).duration == 5000

    # Age the MCP session past the idle window -> next report starts a new session
    mcp_sessions[0].last_action_time = datetime.now() - timedelta(
        minutes=MCP_SESSION_IDLE_MINUTES + 5
    )
    db.session.commit()

    r3 = _rpc(
        client,
        token,
        "tools/call",
        {"name": "report_practice", "arguments": {"results": [{"user_word_id": uw3, "outcome": "correct"}]}},
        req_id=42,
    )
    assert r3.status_code == 200

    mcp_sessions = (
        UserExerciseSession.query.filter_by(user_id=user_id, platform=PLATFORM_MCP)
        .order_by(UserExerciseSession.id.asc())
        .all()
    )
    assert len(mcp_sessions) == 2
    assert mcp_sessions[0].duration == 2 * MCP_MS_PER_WORD
    assert mcp_sessions[1].duration == MCP_MS_PER_WORD


def test_report_practice_production_graduates_level_4_word(client):
    user = User.find(client.email)
    user.learned_language = Language.find_or_create("da")
    user.native_language = Language.find_or_create("en")
    db.session.commit()

    token = _make_token(client, scope="read write")
    uw_id = _add_word_via_mcp(client, token, "bro", "bridge")

    uw = UserWord.query.get(uw_id)
    uw.level = 4
    scheduler_cls = uw.get_scheduler()
    sched = scheduler_cls.find_by_user_word(uw)
    sched.cooling_interval = sched.get_max_interval()
    db.session.commit()

    # Recognition at level 4 must NOT graduate the word to learned
    rec_resp = _rpc(
        client,
        token,
        "tools/call",
        {
            "name": "report_practice",
            "arguments": {
                "results": [
                    {"user_word_id": uw_id, "outcome": "correct", "mode": "recognition"}
                ]
            },
        },
        req_id=32,
    )
    assert rec_resp.status_code == 200
    assert rec_resp.get_json()["result"]["structuredContent"]["results"][0]["learned"] is False

    # Make it due again and answer with production -> graduates to learned
    sched = scheduler_cls.find_by_user_word(UserWord.query.get(uw_id))
    from datetime import datetime, timedelta

    sched.next_practice_time = datetime.now() - timedelta(days=1)
    sched.cooling_interval = sched.get_max_interval()
    db.session.commit()

    prod_resp = _rpc(
        client,
        token,
        "tools/call",
        {
            "name": "report_practice",
            "arguments": {
                "results": [
                    {"user_word_id": uw_id, "outcome": "correct", "mode": "production"}
                ]
            },
        },
        req_id=33,
    )
    assert prod_resp.status_code == 200
    prod_item = prod_resp.get_json()["result"]["structuredContent"]["results"][0]
    assert prod_item["learned"] is True


def test_report_practice_hides_foreign_word_and_rejects_bad_input(client):
    user = User.find(client.email)
    user.learned_language = Language.find_or_create("da")
    user.native_language = Language.find_or_create("en")
    db.session.commit()
    user_id = user.id

    # Create a second user with their own word
    other = User(
        "other-mcp-user@example.com",
        "Other",
        "secretpass",
        "other_mcp_user",
        learned_language=user.learned_language,
        native_language=user.native_language,
    )
    db.session.add(other)
    db.session.commit()
    other_row, other_token = OAuthAppSession.create(
        user_id=other.id,
        client_id=CLAUDE_CLIENT_ID,
        client_name="Claude",
        scope="read write",
    )
    db.session.add(other_row)
    db.session.commit()
    other_uw_id = _add_word_via_mcp(client, other_token, "sol", "sun")

    # First user tries to report practice on second user's word -> "Word not found"
    token = _make_token(client, scope="read write")
    resp = _rpc(
        client,
        token,
        "tools/call",
        {
            "name": "report_practice",
            "arguments": {
                "results": [
                    {"user_word_id": other_uw_id, "outcome": "correct"},
                    {"user_word_id": 999999, "outcome": "correct"},
                ]
            },
        },
        req_id=34,
    )
    assert resp.status_code == 200
    body = resp.get_json()["result"]["structuredContent"]
    assert body["recorded_count"] == 0
    assert body["results"][0] == {
        "user_word_id": other_uw_id,
        "recorded": False,
        "error": "Word not found",
    }
    assert body["results"][1] == {
        "user_word_id": 999999,
        "recorded": False,
        "error": "Word not found",
    }
    assert Exercise.query.filter_by(user_word_id=other_uw_id).count() == 0
    assert UserExerciseSession.query.filter_by(user_id=user_id, platform=PLATFORM_MCP).count() == 0

    # Invalid outcome returns MCP tool error without mutating anything
    bad = _rpc(
        client,
        token,
        "tools/call",
        {
            "name": "report_practice",
            "arguments": {"results": [{"user_word_id": 1, "outcome": "kinda"}]},
        },
        req_id=35,
    )
    assert bad.status_code == 200
    assert bad.get_json()["result"]["isError"] is True
    assert "outcome" in bad.get_json()["result"]["content"][0]["text"]
