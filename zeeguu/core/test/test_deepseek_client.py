"""Every DeepSeek call goes through deepseek_client; the deadline itself is
tested against a real socket in test_deepseek_deadline.py."""
import pytest

from zeeguu.core.llm_services import deepseek_client
from zeeguu.core.llm_services.deepseek_client import (
    DeepSeekAPIError,
    DeepSeekReply,
    deepseek_chat,
    deepseek_completion,
)

# An address of its own: the suite's request mock is shared by every test.
BASE_URL = "https://deepseek.test-client/v1"


def _reply(content="hej", finish_reason="stop", status=200, text=None):
    from zeeguu.core.test.conftest import get_mock

    body = (
        {"text": text}
        if text is not None
        else {"json": {"choices": [{"message": {"content": content}, "finish_reason": finish_reason}]}}
    )
    get_mock().post(f"{BASE_URL}/chat/completions", status_code=status, **body)
    return get_mock()


def _chat(**kwargs):
    return deepseek_chat(
        [{"role": "user", "content": "u"}],
        api_key="k",
        max_tokens=100,
        temperature=0.1,
        timeout=5,
        base_url=BASE_URL,
        **kwargs,
    )


def test_stop_and_json_mode_are_sent_only_when_asked():
    mock = _reply()
    _chat()
    sent = mock.last_request.json()
    assert "stop" not in sent and "response_format" not in sent

    _chat(stop=["X"], json_output=True)
    sent = mock.last_request.json()
    assert sent["stop"] == ["X"]
    assert sent["response_format"] == {"type": "json_object"}


def test_the_reply_keeps_its_finish_reason():
    _reply(content=" hej ", finish_reason="length")
    reply = _chat()
    assert reply.text == " hej "
    assert reply.finish_reason == "length"


def test_a_non_200_carries_status_and_body():
    _reply(status=402, text='{"error":"Insufficient Balance"}')
    with pytest.raises(DeepSeekAPIError) as raised:
        _chat()
    assert raised.value.status_code == 402
    assert "Insufficient Balance" in raised.value.body


def test_completion_refuses_a_truncated_reply(monkeypatch):
    def answer(finish_reason, text=" hej \n"):
        monkeypatch.setattr(
            deepseek_client, "deepseek_chat",
            lambda *args, **kwargs: DeepSeekReply(text, finish_reason),
        )

    answer("length")
    with pytest.raises(Exception, match="truncated"):
        deepseek_completion("u", api_key="k")

    answer("stop")
    assert deepseek_completion("u", api_key="k") == "hej"
