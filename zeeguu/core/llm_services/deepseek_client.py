"""
The one place that talks HTTP to DeepSeek's chat completions API.

Every DeepSeek call goes through `deepseek_chat`, so each gets the same
endpoint, model token cap, error type and, above all, the same deadline (see
`_read_body`). `deepseek_completion` is the one-shot convenience on top of it,
the counterpart of `haiku_client.py`.
"""

import json
import os
import time
from dataclasses import dataclass
from typing import List, Optional

import requests

from zeeguu.core.llm_services import ledger, models
from zeeguu.core.llm_services.ledger_labels import CallOutcome

DEEPSEEK_BASE_URL = "https://api.deepseek.com/v1"


class DeepSeekAPIError(Exception):
    """DeepSeek answered with a non-200 status. Callers that fail over read
    `status_code` and `body` to tell a provider outage from a bad request."""

    def __init__(self, status_code: int, body: str):
        self.status_code = status_code
        self.body = body
        super().__init__(f"DeepSeek API error: {status_code} - {body[:500]}")


class DeepSeekEmptyReply(Exception):
    """DeepSeek answered 200 with a body that has no choices."""


@dataclass(frozen=True)
class DeepSeekReply:
    text: str  # as the model wrote it, not stripped; "" when it wrote nothing
    finish_reason: Optional[str]  # "stop", "length", ...


def deepseek_chat(
    messages: List[dict],
    *,
    api_key: str,
    max_tokens: int,
    temperature: float,
    timeout: int,
    model: str = models.DEEPSEEK_GENERAL,
    stop: Optional[List[str]] = None,
    json_output: bool = False,
    base_url: str = DEEPSEEK_BASE_URL,
) -> DeepSeekReply:
    """Send `messages` to DeepSeek and return its first choice.

    `timeout` is a deadline for the whole request, connect to last byte.
    `max_tokens` is what the reply needs; the model's own cap is applied here.
    With `json_output`, DeepSeek's JSON mode: the reply is one valid JSON object
    (not checked against a schema; the prompt must say "json").

    Raises DeepSeekAPIError on a non-200 status, requests.exceptions.ReadTimeout
    past the deadline, and the other requests exceptions as they come (a
    ConnectionError means DeepSeek was never reached), and DeepSeekEmptyReply
    on a reply without choices. Every call is counted in the LLM ledger
    (ledger.provider_call), with the task its caller labeled.
    """
    payload = {
        "model": model,
        "messages": messages,
        "max_tokens": models.output_tokens(model, max_tokens),
        "temperature": temperature,
    }
    if stop:
        payload["stop"] = stop
    if json_output:
        payload["response_format"] = {"type": "json_object"}

    with ledger.provider_call(model, _outcome_of_error) as call:
        deadline = time.monotonic() + timeout
        response = requests.post(
            f"{base_url}/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=timeout,
            stream=True,
        )
        try:
            if response.status_code != 200:
                raise DeepSeekAPIError(response.status_code, response.text)
            result = json.loads(_read_body(response, deadline, timeout))
        finally:
            response.close()

        if not result.get("choices"):
            raise DeepSeekEmptyReply(f"DeepSeek API returned no choices: {str(result)[:500]}")
        usage = result.get("usage") or {}
        call.answered(usage.get("prompt_tokens"), usage.get("completion_tokens"))
    choice = result["choices"][0]
    return DeepSeekReply(
        text=choice["message"]["content"] or "",
        finish_reason=choice.get("finish_reason"),
    )


def _outcome_of_error(e: Exception):
    """How a failed call counts in the ledger; None when it is not DeepSeek's
    doing. A Timeout is our deadline (connect, or _read_body's)."""
    if isinstance(e, requests.exceptions.Timeout):
        return CallOutcome.TIMED_OUT
    # RequestException: never reached, or the connection dropped;
    # JSONDecodeError (a ValueError): a body that is not JSON
    if isinstance(e, (DeepSeekAPIError, DeepSeekEmptyReply, requests.exceptions.RequestException, json.JSONDecodeError)):
        return CallOutcome.PROVIDER_ERROR
    return None


def _read_body(response, deadline: float, timeout: int) -> bytes:
    """
    requests' own timeout only bounds each read, and while DeepSeek queues a
    request it keeps the connection alive by sending empty lines, so that never
    fires: on Oct 1 2026 alternative_sentences calls hung 900s and then got a
    body with no "choices". So the body is streamed and abandoned at the deadline.

    chunk_size=1: a bigger chunk blocks until it fills, and the keep-alive
    lines are one byte each. Answers are a few KB. The leading newlines are
    whitespace to json.loads.
    """
    body = bytearray()
    for chunk in response.iter_content(chunk_size=1):
        body += chunk
        if time.monotonic() > deadline:
            raise requests.exceptions.ReadTimeout(
                f"DeepSeek API timeout: no complete reply within {timeout}s"
            )
    return bytes(body)


def deepseek_completion(
    prompt: str,
    *,
    api_key: Optional[str] = None,
    max_tokens: int = 8000,
    temperature: float = 0.1,
    timeout: int = 60,
    model: str = models.DEEPSEEK_GENERAL,
) -> str:
    """Send a single-turn prompt to DeepSeek and return the stripped reply text.

    Raises on missing key, on any error of `deepseek_chat`, and on output
    truncated at max_tokens.
    """
    key = api_key or os.getenv("DEEPSEEK_API_SIMPLIFICATIONS")
    if not key:
        raise RuntimeError("DeepSeek API key not set")

    reply = deepseek_chat(
        [{"role": "user", "content": prompt}],
        api_key=key,
        max_tokens=max_tokens,
        temperature=temperature,
        timeout=timeout,
        model=model,
    )
    if reply.finish_reason == "length":
        raise Exception(
            f"DeepSeek output truncated at max_tokens={models.output_tokens(model, max_tokens)}"
        )
    return reply.text.strip()
