"""
Haiku through `claude_client.claude_chat`, on the "real-time,
text-simplification key" (ANTHROPIC_TEXT_SIMPLIFICATION_KEY), so its spend
and its cap are apart from the other Anthropic calls on ANTHROPIC_API_KEY.

`haiku_chat` sends any message content (text, or blocks such as an image) and
returns the text with its stop reason, for callers that read the stop reason
themselves -- the counterpart of `deepseek_client.deepseek_chat`. On top of it,
two one-shot text entry points:
- haiku_completion: returns None on any failure (no key, network,
  API error, truncated reply). Use when the caller has a fail-soft
  contract — e.g. article ingestion that must not block on a flaky LLM.
- haiku_completion_or_raise: raises on failure. Use when the caller's
  contract is "this MUST succeed" — e.g. an explicit user-initiated
  correction request.
"""

import os
from typing import Optional

from zeeguu.logging import log
from zeeguu.core.llm_services import models
from zeeguu.core.llm_services.claude_client import ClaudeReply, claude_chat

HAIKU_MODEL = models.ANTHROPIC_HAIKU


def _create(
    content: str | list[dict],  # a message's content: text, or blocks (image, text, ...)
    max_tokens: int,
    temperature: float,
    timeout: int,
    stop_sequences: Optional[list] = None,
    model: str = HAIKU_MODEL,
) -> ClaudeReply:
    api_key = os.environ.get("ANTHROPIC_TEXT_SIMPLIFICATION_KEY")
    if not api_key:
        raise RuntimeError("ANTHROPIC_TEXT_SIMPLIFICATION_KEY not set")
    # No retries: `timeout` is what the caller budgets for the whole call (some
    # are fallbacks a user is waiting on), and the SDK retries timeouts too, so
    # its default of 2 would triple the wait.
    return claude_chat(
        [{"role": "user", "content": content}],
        model=model,
        max_tokens=max_tokens,
        timeout=timeout,
        api_key=api_key,
        max_retries=0,
        temperature=temperature,
        stop=stop_sequences,
    )


def haiku_chat(
    content: str | list[dict],  # a message's content: text, or blocks (image, text, ...)
    *,
    max_tokens: int,
    temperature: float,
    timeout: int,
    model: str = HAIKU_MODEL,
) -> ClaudeReply:
    """Send one user message (a string, or content blocks such as an image and
    a text) and return the reply's text and stop reason. `max_tokens` is what
    the reply needs; room for thinking is added by claude_chat.

    Raises RuntimeError without the key, and the SDK's typed errors as they come.
    """
    return _create(content, max_tokens, temperature, timeout, model=model)


def haiku_completion(
    prompt: str,
    max_tokens: int,
    temperature: float = 0.0,
    timeout: int = 30,
    model: str = HAIKU_MODEL,
) -> Optional[str]:
    """
    Send a single-turn prompt to Haiku. Returns the response text, or
    None on any failure (key missing, network error, API error,
    truncated reply). Logs the failure.
    """
    try:
        reply = _create(prompt, max_tokens, temperature, timeout, model=model)
        # stop_reason "max_tokens" means the reply was cut off at the cap — the
        # text is incomplete and any caller parsing it (JSON, structured fields)
        # gets garbage. Treat truncation as a failure so callers fall back or
        # surface an error instead of promoting a half-finished result. Callers
        # that need longer output should raise max_tokens.
        if reply.stop_reason == "max_tokens":
            log(f"Haiku output truncated at max_tokens={max_tokens}")
            return None
        if reply.stop_reason == "refusal":
            log("Haiku declined the request")
            return None
        return reply.text
    except Exception as e:
        log(f"Haiku completion failed: {e}")
        return None


def haiku_completion_or_raise(
    prompt: str,
    max_tokens: int,
    temperature: float = 0.0,
    timeout: int = 30,
    stop_sequences: Optional[list] = None,
    model: str = HAIKU_MODEL,
) -> str:
    """
    Send a single-turn prompt to Haiku. Returns the response text, or
    raises on any failure (the SDK's typed errors, e.g. APIStatusError,
    APITimeoutError). Use when caller expects an exception.

    When one of `stop_sequences` ends the reply, the matched sequence is put
    back on the end of the text (Anthropic strips it), so the caller reads the
    reply exactly as the model wrote it, just cut short.
    """
    reply = _create(prompt, max_tokens, temperature, timeout, stop_sequences, model=model)
    # Haiku 5.5's safety classifiers can decline (HTTP 200, no text); Haiku has
    # no server-side fallback model, so this surfaces as a failure.
    if reply.stop_reason == "refusal":
        raise Exception("Haiku declined the request (stop_reason refusal)")
    # NOTE: deliberately does NOT treat stop_reason "max_tokens" as an error.
    # The fail-soft haiku_completion does (truncation -> None -> fallback), but
    # the batch crawl simplification pipeline calls this variant and has long
    # inputs that can legitimately hit the cap; raising here would turn stored
    # (truncated) simplifications into pipeline failures and shrink feed
    # inventory. Left as-is on purpose — revisit alongside the chunking work.
    text = reply.text
    if reply.stop_reason == "stop_sequence" and reply.stop_sequence:
        text += reply.stop_sequence
    return text
