"""
Dialogue lessons above A0 ask DeepSeek first, with Anthropic behind it.
No Flask app context, DB or network.
"""

from unittest.mock import patch

import pytest

from zeeguu.core.audio_lessons import script_generator
from zeeguu.core.llm_services.llm_service import UnifiedLLMService

SCRIPT = """A Title

Teacher: Two friends meet.
Man: Hej!
Woman: Hej!
""" + "Teacher: Say hello.\nMan: Hej! [answer]\n" * 8  # marked, as the prompts above A0 ask


def _dialogue_asks(cefr_level):
    seen = {}

    def generate(prompt, **kwargs):
        seen.update(kwargs)
        return SCRIPT, "model"

    with patch.object(script_generator, "generate_audio_lesson_script", generate), patch.object(
        script_generator, "find_language_mismatches", lambda *a, **k: []
    ), patch.object(script_generator, "_dialogue_for_beginner", lambda *a: script_generator.GeneratedScript("Man: Hej", "m", "v1")):
        script_generator.generate_dialogue_script("da", "en", "at the café", "situation", cefr_level=cefr_level)
    return seen.get("deepseek_first", False)


def test_a_dialogue_above_a0_asks_deepseek_first():
    assert _dialogue_asks("A1") is True


def test_an_a0_dialogue_keeps_anthropic_first():
    assert _dialogue_asks("A0") is False


class _Service:
    def __init__(self, model, fails=False):
        self.model, self.fails, self.calls = model, fails, 0

    def generate_text(self, *args):
        self.calls += 1
        if self.fails:
            raise Exception(f"{self.model} down")
        return f"from {self.model}"


def _unified(deepseek, anthropic):
    unified = UnifiedLLMService()
    unified.deepseek_service, unified.anthropic_service = deepseek, anthropic
    return unified


def test_deepseek_first_answers_from_deepseek():
    deepseek, anthropic = _Service("deepseek-chat"), _Service("claude")
    assert _unified(deepseek, anthropic).generate_text_with_model("p", deepseek_first=True) == (
        "from deepseek-chat",
        "deepseek-chat",
    )
    assert anthropic.calls == 0


def test_deepseek_first_falls_back_to_anthropic_and_says_so():
    deepseek, anthropic = _Service("deepseek-chat", fails=True), _Service("claude")
    assert _unified(deepseek, anthropic).generate_text_with_model("p", deepseek_first=True) == (
        "from claude",
        "claude",
    )


def test_deepseek_first_raises_when_both_fail():
    with pytest.raises(Exception, match="both APIs failed"):
        _unified(_Service("deepseek-chat", True), _Service("claude", True)).generate_text_with_model(
            "p", deepseek_first=True
        )


def test_the_default_order_is_unchanged():
    deepseek, anthropic = _Service("deepseek-chat"), _Service("claude")
    assert _unified(deepseek, anthropic).generate_text_with_model("p")[1] == "claude"
    assert deepseek.calls == 0


# A script without its [answer] markers is rewritten by Anthropic: DeepSeek,
# asked again, wrote a learner's lesson twice without them (2026-12-09).

UNMARKED = "Title\n\n" + "Teacher: Ask for a coffee.\nMan: En kaffe, tak.\n" * 12


def _asks_until_refused(write):
    """deepseek_first of each call while write() gets unmarked scripts until refused."""
    from zeeguu.core.audio_lessons.lesson_script.expand import MarkupError

    asked = []

    def generate(prompt, **kwargs):
        asked.append(kwargs["deepseek_first"])
        return UNMARKED, "deepseek-chat" if kwargs["deepseek_first"] else "claude"

    with patch.object(script_generator, "generate_script_in_languages", generate):
        with pytest.raises(MarkupError):
            write()
    return asked


def test_a_dialogue_without_its_markers_is_rewritten_by_anthropic():
    asked = _asks_until_refused(
        lambda: script_generator._write_dialogue_lesson(
            "prompt", None, origin_language="da", translation_language="en", suggestion="politics",
            max_tokens=100, short_lines=False, marked=True,
        )
    )
    assert asked == [True, False]


def test_a_word_lesson_without_its_markers_is_rewritten_by_anthropic():
    asked = _asks_until_refused(
        lambda: script_generator._meaning_script("prompt", "kaffe", "da", "en", marked_prompt=True)
    )
    assert asked == [True, False]


def test_an_a0_rewrite_stays_with_anthropic():
    assert script_generator._deepseek_first(False, 1) is False
    assert script_generator._deepseek_first(False, 2) is False


def test_a_refused_script_is_logged_with_its_model():
    logged = []
    with patch.object(script_generator, "log", logged.append):
        _asks_until_refused(
            lambda: script_generator._write_dialogue_lesson(
                "prompt", None, origin_language="da", translation_language="en", suggestion="politics",
                max_tokens=100, short_lines=False, marked=True,
            )
        )
    refusals = [line for line in logged if line.startswith("[lesson markup]")]
    assert "attempt 1/2 by deepseek-chat" in refusals[0] and "Man: En kaffe, tak." in refusals[0]
    assert "attempt 2/2 by claude" in refusals[1]
