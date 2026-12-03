"""
The text on a photo a learner took: a sign, a flyer, a letter, a menu.

One transcription and nothing else. The result goes into the Translate box
like a paste, so the learner sees it and can correct it before reading. The
photo is not stored anywhere: it is sent to the model and dropped.

DeepSeek first (cheaper), Haiku if DeepSeek fails.
"""

import base64
import os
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

Reply with the text alone. If there is no readable text, reply with nothing."""

# A photo's text is a sign or a page, never more than a short text holds.
MAX_REPLY_TOKENS = 1500

# A learner is waiting with the camera still in hand.
TIMEOUT_SECONDS = 30


def text_from_image(image: bytes, media_type: str) -> Optional[str]:
    """The text on the photo, "" when it has none, None when no model could
    read it."""
    for name, read in (("DeepSeek", _deepseek), ("Haiku", _haiku)):
        try:
            text = read(image, media_type)
            if text is not None:
                return text.strip()
        except Exception as e:
            log(f"text_from_image: {name} failed: {e}")
    return None


def _deepseek(image: bytes, media_type: str) -> Optional[str]:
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
        max_tokens=MAX_REPLY_TOKENS,
        temperature=0.0,
        timeout=TIMEOUT_SECONDS,
        model=models.TEXT_FROM_IMAGE,
    )
    if reply.finish_reason == "length":
        log("text_from_image: DeepSeek reply truncated")
        return None
    return reply.text


def _haiku(image: bytes, media_type: str) -> Optional[str]:
    if not os.environ.get("ANTHROPIC_TEXT_SIMPLIFICATION_KEY"):
        return None
    import anthropic

    model = models.TEXT_FROM_IMAGE_FALLBACK
    client = anthropic.Anthropic(
        api_key=os.environ["ANTHROPIC_TEXT_SIMPLIFICATION_KEY"],
        timeout=TIMEOUT_SECONDS,
        max_retries=0,
    )
    response = client.messages.create(
        model=model,
        **claude.request_options(model),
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
    if response.stop_reason in ("max_tokens", "refusal"):
        log(f"text_from_image: Haiku stopped with {response.stop_reason}")
        return None
    return claude.response_text(response)
