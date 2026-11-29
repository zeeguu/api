"""
Shared client for one-shot completions against DeepSeek's chat completions API.

Mirror of `haiku_client.py`: encapsulates the HTTP endpoint, model token cap,
non-200 error handling, and truncation check (`finish_reason == "length"`) so
individual services don't hand-roll `requests.post` calls.
"""

import os
from typing import Optional

import requests

from zeeguu.core.llm_services import models

DEEPSEEK_CHAT_COMPLETIONS_URL = "https://api.deepseek.com/v1/chat/completions"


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

    Raises on missing key, non-200 HTTP status, or output truncated at max_tokens.
    """
    key = api_key or os.getenv("DEEPSEEK_API_SIMPLIFICATIONS")
    if not key:
        raise RuntimeError("DeepSeek API key not set")

    sent_max_tokens = models.output_tokens(model, max_tokens)
    response = requests.post(
        DEEPSEEK_CHAT_COMPLETIONS_URL,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
        json={
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": sent_max_tokens,
            "temperature": temperature,
        },
        timeout=timeout,
    )
    if response.status_code != 200:
        raise Exception(
            f"DeepSeek API error: {response.status_code} - {response.text[:200]}"
        )
    choice = response.json()["choices"][0]
    if choice.get("finish_reason") == "length":
        raise Exception(f"DeepSeek output truncated at max_tokens={sent_max_tokens}")
    return (choice["message"]["content"] or "").strip()
