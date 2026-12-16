"""
The one place that talks to Anthropic's Messages API.

Every Claude call goes through `claude_chat`, the counterpart of
`deepseek_client.deepseek_chat`, so each gets what every call here needs
besides the prompt (below), and a model change stays a one-line edit in
models.py. What differs between callers is passed in: the API key, the
timeout and retries a caller can afford, a JSON schema, a system prompt.
Whether to fall back to another provider, and when, stays with the caller.

Claude Sonnet 5.5 thinks by default, and a thinking turn starts with a
`thinking` block: reading `response.content[0].text` then fails. Our calls are
short classifications and translations that ran without thinking on Sonnet
4.5, so they turn it off; `between_tools` is how (`disabled` is a 400 on this
model, and every other model rejects `between_tools`).

Claude Haiku 5.5 is the other way round: our Haiku calls run with a little
thinking (adaptive, effort low). An offline comparison on 200 prod articles
(tools/eval_haiku_models.py, 14 Oct 2026) found that with thinking off it
missed war, terrorism and violent-crime articles as disturbing and let twice
as much junk through, while low effort matched Haiku 4.5 at about a quarter of
the cost. Thinking counts toward max_tokens, so these calls get extra room.

SDK 1.x dropped `temperature` from messages.create(). The API still takes it
from the older models, so where a call relied on a low temperature it goes in
`extra_body` for those models only; newer ones reject non-default values.
"""

import functools
from dataclasses import dataclass
from typing import List, Optional

from zeeguu.core.llm_services import ledger, models
from zeeguu.core.llm_services.ledger_labels import CallOutcome

# Models on which `thinking: {"type": "between_tools"}` is the way to turn
# thinking off. Any other model rejects the value, so only send it to these.
_THINKING_OFF_WITH_BETWEEN_TOOLS = ("claude-sonnet-5-5",)

# Models that run with adaptive thinking at effort low, and how many tokens of
# max_tokens to add for that thinking (2048 left no reply truncated in the eval).
_LOW_EFFORT_THINKING = ("claude-haiku-5-5",)
_THINKING_HEADROOM = 2048

# Models that still accept a non-default `temperature`. Any model not listed
# runs at its default, so moving a role to Haiku 5.5 needs no change here.
_ACCEPTS_TEMPERATURE = ("claude-haiku-4-5",)


def request_options(model: str) -> dict:
    """Extra messages.create() arguments for `model`: its thinking setting."""
    if model.startswith(_THINKING_OFF_WITH_BETWEEN_TOOLS):
        return {"thinking": {"type": "between_tools"}}
    if model.startswith(_LOW_EFFORT_THINKING):
        return {"thinking": {"type": "adaptive"}, "output_config": {"effort": "low"}}
    return {}


def max_tokens_for(model: str, reply_tokens: int) -> int:
    """max_tokens for `model` when the reply itself needs `reply_tokens`: more
    where the model thinks first, since thinking counts toward the cap."""
    if model.startswith(_LOW_EFFORT_THINKING):
        return reply_tokens + _THINKING_HEADROOM
    return reply_tokens


def sampling_options(model: str, temperature: float) -> dict:
    """Extra messages.create() arguments that send `temperature` to `model`
    where the API still accepts it, and nothing where it doesn't."""
    if model.startswith(_ACCEPTS_TEMPERATURE):
        return {"extra_body": {"temperature": temperature}}
    return {}


def response_text(response) -> str:
    """The reply's text, read by block type: a response may start with a
    `thinking` block, which has no `.text`."""
    return "".join(block.text for block in response.content if block.type == "text")


# The Anthropic SDK's own default, for callers that never set one
SDK_DEFAULT_TIMEOUT = 600


@functools.cache
def _client(api_key: Optional[str], timeout: float, max_retries: int):
    """One Anthropic client per process for each (key, timeout, max_retries),
    so calls reuse its connections instead of opening new ones per request.
    Without a key the SDK reads ANTHROPIC_API_KEY, and raises if that is unset
    too; since a raise isn't cached, the next call tries again."""
    import anthropic

    return anthropic.Anthropic(api_key=api_key, timeout=timeout, max_retries=max_retries)


@dataclass(frozen=True)
class ClaudeReply:
    text: str  # the text blocks as the model wrote them; "" when it wrote none
    stop_reason: Optional[str]  # "end_turn", "max_tokens", "refusal", "stop_sequence", ...
    stop_sequence: Optional[str] = None  # which of `stop` ended the reply, if one did


def claude_chat(
    messages: List[dict],
    *,
    model: str,
    max_tokens: int,
    timeout: float,
    api_key: Optional[str] = None,
    max_retries: int = 2,
    temperature: Optional[float] = None,
    system: Optional[str] = None,
    stop: Optional[List[str]] = None,
    schema: Optional[dict] = None,
) -> ClaudeReply:
    """Send `messages` to `model` and return the reply's text and stop reason.

    `max_tokens` is what the reply needs; room for thinking is added here
    (max_tokens below). `timeout` is per attempt; `max_retries` is the SDK's,
    which retries timeouts too, so a caller a learner waits on passes 0.
    `api_key`: None for ANTHROPIC_API_KEY, else the key of a feature that is
    billed apart. `temperature` reaches only the models that still take it
    (sampling_options). With `schema`, the reply is JSON matching it.

    Raises the SDK's typed errors as they come. Every call is counted in the
    LLM ledger (ledger.provider_call), with the task its caller labeled.
    """
    options = request_options(model)
    if temperature is not None:
        options.update(sampling_options(model, temperature))
    if schema:
        # Merged, not passed separately: request_options may carry its own
        # output_config (Haiku 5.5's effort), and a second one is a TypeError
        options["output_config"] = {
            **options.get("output_config", {}),
            "format": {"type": "json_schema", "schema": schema},
        }
    if system is not None:
        options["system"] = system
    if stop:
        options["stop_sequences"] = stop

    with ledger.provider_call(model, _outcome_of_error) as call:
        response = _client(api_key, timeout, max_retries).messages.create(
            model=model,
            **options,
            max_tokens=max_tokens_for(model, models.output_tokens(model, max_tokens)),
            messages=messages,
        )
        call.answered(*_tokens(getattr(response, "usage", None)))
    return ClaudeReply(
        text=response_text(response),
        stop_reason=response.stop_reason,
        stop_sequence=getattr(response, "stop_sequence", None),
    )


def _outcome_of_error(e: Exception):
    """How a failed call counts in the ledger; None when it is not the
    provider's doing. A timeout is the SDK's last one: it retries timeouts
    `max_retries` times on its own, and the ledger counts the call once."""
    import anthropic

    if isinstance(e, anthropic.APITimeoutError):
        return CallOutcome.TIMED_OUT
    # APIConnectionError: never reached, or the connection dropped
    if isinstance(e, (anthropic.APIStatusError, anthropic.APIConnectionError)):
        return CallOutcome.PROVIDER_ERROR
    return None


def _tokens(usage):
    """(input, output) tokens of a reply. Input counts the cached prompt
    tokens too (read or written), as DeepSeek's prompt_tokens does."""
    if usage is None:
        return 0, 0
    input_tokens = sum(
        n
        for n in (
            getattr(usage, "input_tokens", 0),
            getattr(usage, "cache_creation_input_tokens", 0),
            getattr(usage, "cache_read_input_tokens", 0),
        )
        if isinstance(n, int)
    )
    return input_tokens, getattr(usage, "output_tokens", 0)
