"""How text_from_image reads the providers' replies. The order and the shared
deadline are tested in test_short_texts.py. The model calls are faked here;
the live eval is in zeeguu-experiments, under text-from-image/."""
from types import SimpleNamespace

import pytest

from zeeguu.core.llm_services import text_from_image as t
from zeeguu.core.llm_services.deepseek_client import DeepSeekReply


def _haiku_response(text, stop_reason="end_turn"):
    blocks = [SimpleNamespace(type="text", text=text)] if text else []
    return SimpleNamespace(content=blocks, stop_reason=stop_reason)


@pytest.fixture
def providers(monkeypatch):
    """Both providers faked at the HTTP-client boundary, so the code under
    test is the real _haiku/_deepseek. Set .haiku / .deepseek to a reply
    (or an exception) per test; .calls records who was asked, in order."""
    monkeypatch.setenv("ANTHROPIC_TEXT_SIMPLIFICATION_KEY", "k")
    monkeypatch.setenv("DEEPSEEK_API_SIMPLIFICATIONS", "k")
    state = SimpleNamespace(haiku=None, deepseek=None, calls=[], deepseek_max_tokens=None, haiku_request=None)

    def answer(name, reply):
        state.calls.append(name)
        if isinstance(reply, Exception):
            raise reply
        return reply

    class FakeAnthropic:
        def __init__(self, **kwargs):
            def create(**request):
                state.haiku_request = request
                return answer("haiku", state.haiku)

            self.messages = SimpleNamespace(create=create)

    import anthropic

    monkeypatch.setattr(anthropic, "Anthropic", FakeAnthropic)

    def fake_deepseek_chat(messages, **kwargs):
        state.deepseek_max_tokens = kwargs["max_tokens"]
        return answer("deepseek", state.deepseek)

    monkeypatch.setattr(t, "deepseek_chat", fake_deepseek_chat)
    return state


def read():
    return t.text_from_image(b"img", "image/jpeg")


def test_deepseek_gets_room_to_think_on_top_of_the_reply(providers):
    providers.haiku = RuntimeError("overloaded")
    providers.deepseek = DeepSeekReply(text="hej", finish_reason="stop")
    read()
    assert providers.deepseek_max_tokens > t.MAX_REPLY_TOKENS


def test_no_text_marker_is_an_empty_text(providers):
    providers.haiku = _haiku_response("NO_TEXT")
    assert read() == ""


def test_cut_off_while_thinking_falls_back(providers):
    providers.haiku = _haiku_response("", stop_reason="max_tokens")
    providers.deepseek = DeepSeekReply(text="Gratis lektiehjælp", finish_reason="stop")
    assert read() == "Gratis lektiehjælp"


def test_deepseek_cut_off_while_thinking_is_a_failure(providers):
    providers.haiku = RuntimeError("overloaded")
    providers.deepseek = DeepSeekReply(text="", finish_reason="length")
    assert read() is None


def test_the_photo_goes_to_haiku_as_an_image_then_the_prompt(providers):
    providers.haiku = _haiku_response("Udgang")
    assert t.text_from_image(b"\xff\xd8\xff", "image/jpeg") == "Udgang"
    image, prompt = providers.haiku_request["messages"][0]["content"]
    assert image["source"] == {"type": "base64", "media_type": "image/jpeg", "data": "/9j/"}
    assert prompt == {"type": "text", "text": t.PROMPT}
