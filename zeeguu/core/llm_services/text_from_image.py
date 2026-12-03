"""
The text on a photo a learner took: a sign, a flyer, a letter, a menu.

One transcription and nothing else. The result goes into the Translate box
like a paste, so the learner sees it and can correct it before reading. The
photo is not stored anywhere: it is sent to the model and dropped.

Haiku first (faster and cheaper), DeepSeek if Haiku fails.
"""

import base64
import os
import time
from typing import Optional

from zeeguu.core.llm_services import claude, models
from zeeguu.core.llm_services.deepseek_client import deepseek_chat
from zeeguu.logging import log

PROMPT = """Transcribe the text a reader would read in this photo.

- Keep the original language and spelling. Do not translate or correct.
- Keep the reading order: a headline first, then the body.
- Leave out logos, URLs, QR codes, phone numbers, prices in tables, and
  small print such as legal notices.
- Join lines that were only broken by layout; keep real paragraph breaks.

Reply with the text alone. If there is no readable text, reply with exactly
NO_TEXT."""

# Asked to "reply with nothing", both models described the picture instead
# ("There is no readable text in this image. It shows..."), which would land
# in the Translate box as the photo's text. A marker they do write.
NO_TEXT = "NO_TEXT"

# A photo's text is a sign or a page, never more than a short text holds.
MAX_REPLY_TOKENS = 1500

# A learner is waiting with the camera still in hand: this is the whole
# budget, shared by both providers, not one each.
TIMEOUT_SECONDS = 30

# deepseek-flash thinks before it answers and the thinking counts toward
# max_tokens. On one flyer of nine short lines it thought for 850 to 1500+
# tokens (2026-12-03); with max_tokens at MAX_REPLY_TOKENS one call spent all
# 1500 thinking and wrote no text. Thinking off is no way out: the same flyer
# then came back with ae/o/a for æ/ø/å and the layout line breaks kept.
_DEEPSEEK_THINKING_HEADROOM = 4096

# Less than this left, and Haiku is not worth starting.
_MIN_SECONDS_FOR_FALLBACK = 5


class TextTooLong(Exception):
    """The reply was cut off at MAX_REPLY_TOKENS. Another model has the same
    budget and would be cut off too, so there is no fallback for this."""


def text_from_image(image: bytes, media_type: str) -> Optional[str]:
    """The text on the photo, "" when it has none, None when no model could
    read it."""
    deadline = time.monotonic() + TIMEOUT_SECONDS
    for name, read in (("Haiku", _haiku), ("DeepSeek", _deepseek)):
        seconds_left = deadline - time.monotonic()
        if seconds_left < _MIN_SECONDS_FOR_FALLBACK:
            log(f"text_from_image: no time left for {name}")
            return None
        try:
            text = read(image, media_type, int(seconds_left))
            if text is not None:
                text = text.strip()
                return "" if text == NO_TEXT else text
        except TextTooLong:
            log(f"text_from_image: {name} reply cut off at {MAX_REPLY_TOKENS} tokens")
            return None
        except Exception as e:
            log(f"text_from_image: {name} failed: {e}")
    return None


def _deepseek(image: bytes, media_type: str, timeout: int) -> Optional[str]:
    key = os.environ.get("DEEPSEEK_API_SIMPLIFICATIONS")
    if not key:
        return None
    data_url = f"data:{media_type};base64,{base64.b64encode(image).decode()}"
    reply = deepseek_chat(
        [
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": data_url}},
                    {"type": "text", "text": PROMPT},
                ],
            }
        ],
        api_key=key,
        max_tokens=MAX_REPLY_TOKENS + _DEEPSEEK_THINKING_HEADROOM,
        temperature=0.0,
        timeout=timeout,
        model=models.TEXT_FROM_IMAGE_FALLBACK,
    )
    if reply.finish_reason == "length":
        if not reply.text.strip():
            # Cut off while still thinking: no sign the text is long, so Haiku
            # gets its turn.
            raise Exception("DeepSeek used up max_tokens thinking")
        raise TextTooLong()
    return reply.text


def _haiku(image: bytes, media_type: str, timeout: int) -> Optional[str]:
    if not os.environ.get("ANTHROPIC_TEXT_SIMPLIFICATION_KEY"):
        return None
    import anthropic

    model = models.TEXT_FROM_IMAGE
    client = anthropic.Anthropic(
        api_key=os.environ["ANTHROPIC_TEXT_SIMPLIFICATION_KEY"],
        timeout=timeout,
        max_retries=0,
    )
    response = client.messages.create(
        model=model,
        **claude.request_options(model),
        **claude.sampling_options(model, 0.0),
        max_tokens=claude.max_tokens(model, MAX_REPLY_TOKENS),
        messages=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": media_type,
                            "data": base64.b64encode(image).decode(),
                        },
                    },
                    {"type": "text", "text": PROMPT},
                ],
            }
        ],
    )
    if response.stop_reason == "max_tokens":
        if not claude.response_text(response).strip():
            # Haiku thinks too: cut off before any text is no sign of a long one.
            raise Exception("Haiku used up max_tokens thinking")
        raise TextTooLong()
    if response.stop_reason == "refusal":
        log("text_from_image: Haiku declined")
        return None
    return claude.response_text(response)
