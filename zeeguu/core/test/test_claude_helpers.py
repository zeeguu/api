from types import SimpleNamespace

from zeeguu.core.llm_services import claude_client, models


def _block(type, **fields):
    return SimpleNamespace(type=type, **fields)


def test_text_is_read_by_block_type_not_position():
    # Sonnet 5.5 can start a reply with a thinking block, which has no .text
    response = SimpleNamespace(content=[
        _block("thinking", thinking=""),
        _block("text", text="VALID"),
    ])
    assert claude_client.response_text(response) == "VALID"


def test_sonnet_5_5_runs_without_thinking():
    assert claude_client.request_options("claude-sonnet-5-5") == {"thinking": {"type": "between_tools"}}


def test_haiku_5_5_thinks_a_little():
    assert claude_client.request_options("claude-haiku-5-5") == {
        "thinking": {"type": "adaptive"},
        "output_config": {"effort": "low"},
    }
    # thinking counts toward max_tokens, so a 30-token reply gets room for it
    assert claude_client.max_tokens_for("claude-haiku-5-5", 30) > 30


def test_other_models_get_nothing_they_would_reject():
    assert claude_client.request_options("claude-haiku-4-5-20251001") == {}
    assert claude_client.request_options("claude-sonnet-4-5-20250929") == {}
    assert claude_client.max_tokens_for("claude-sonnet-5-5", 30) == 30


def test_temperature_goes_only_to_models_that_take_it():
    assert claude_client.sampling_options("claude-haiku-4-5-20251001", 0.1) == {"extra_body": {"temperature": 0.1}}
    assert claude_client.sampling_options("claude-haiku-5-5", 0.1) == {}
    assert claude_client.sampling_options("claude-sonnet-5-5", 0.1) == {}


def test_every_sonnet_role_is_on_5_5():
    for role in (models.WORD_TRANSLATION, models.MWE_TRANSLATION, models.MWE_DETECTION,
                 models.TRANSLATION_VALIDATION, models.MEANING_FREQUENCY, models.ANTHROPIC_GENERAL):
        assert role == "claude-sonnet-5-5"


# claude_chat: what every Claude call sends

from zeeguu.core.llm_services.claude_client import claude_chat


def _sent(monkeypatch, model, **kwargs):
    clients, requests = [], []

    def create(**request):
        requests.append(request)
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text="ok")], stop_reason="end_turn", stop_sequence=None
        )

    def client(api_key, timeout, max_retries):
        clients.append((api_key, timeout, max_retries))
        return SimpleNamespace(messages=SimpleNamespace(create=create))

    monkeypatch.setattr(claude_client, "_client", client)
    reply = claude_chat([{"role": "user", "content": "p"}], model=model, max_tokens=30, timeout=6, **kwargs)
    assert reply.text == "ok" and reply.stop_reason == "end_turn"
    return clients[0], requests[0]


def test_the_key_timeout_and_retries_reach_the_client(monkeypatch):
    client, _ = _sent(monkeypatch, "claude-sonnet-5-5", api_key="k", max_retries=0)
    assert client == ("k", 6, 0)


def test_a_schema_is_merged_with_haikus_effort(monkeypatch):
    _, request = _sent(monkeypatch, "claude-haiku-5-5", schema={"type": "object"})
    assert request["output_config"] == {"effort": "low", "format": {"type": "json_schema", "schema": {"type": "object"}}}
    assert request["max_tokens"] > 30  # room to think


def test_temperature_reaches_only_the_models_that_take_it(monkeypatch):
    _, request = _sent(monkeypatch, "claude-sonnet-5-5", temperature=0.1)
    assert "extra_body" not in request and "temperature" not in request
    _, request = _sent(monkeypatch, "claude-haiku-4-5-20251001", temperature=0.1)
    assert request["extra_body"] == {"temperature": 0.1}


def test_system_and_stop_are_sent_only_when_given(monkeypatch):
    _, request = _sent(monkeypatch, "claude-sonnet-5-5")
    assert "system" not in request and "stop_sequences" not in request
    _, request = _sent(monkeypatch, "claude-sonnet-5-5", system="s", stop=["X"])
    assert request["system"] == "s" and request["stop_sequences"] == ["X"]
