"""How text_from_image reads DeepSeek's reply. The providers are faked here;
the live check is in the commit that added _DEEPSEEK_THINKING_HEADROOM."""
import pytest

from zeeguu.core.llm_services import text_from_image as t
from zeeguu.core.llm_services.deepseek_client import DeepSeekReply


@pytest.fixture
def providers(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_SIMPLIFICATIONS", "k")
    sent = {}

    def fake_haiku(image, media_type, timeout):
        sent["haiku"] = True
        return "Fra Haiku"

    monkeypatch.setattr(t, "_haiku", fake_haiku)

    def use_deepseek_reply(reply):
        def fake_chat(messages, **kwargs):
            sent["max_tokens"] = kwargs["max_tokens"]
            return reply

        monkeypatch.setattr(t, "deepseek_chat", fake_chat)

    sent["reply"] = use_deepseek_reply
    return sent


def test_deepseek_gets_room_to_think_on_top_of_the_reply(providers):
    providers["reply"](DeepSeekReply(text=" Gratis lektiehjælp \n", finish_reason="stop"))
    assert t.text_from_image(b"img", "image/jpeg") == "Gratis lektiehjælp"
    assert providers["max_tokens"] > t.MAX_REPLY_TOKENS
    assert "haiku" not in providers


def test_cut_off_while_thinking_falls_back_to_haiku(providers):
    providers["reply"](DeepSeekReply(text="", finish_reason="length"))
    assert t.text_from_image(b"img", "image/jpeg") == "Fra Haiku"


def test_cut_off_mid_text_is_too_long_for_any_model(providers):
    providers["reply"](DeepSeekReply(text="Gratis lektie", finish_reason="length"))
    assert t.text_from_image(b"img", "image/jpeg") is None
    assert "haiku" not in providers
