"""
Whole-article translation (Google Translate first, DeepSeek / Haiku fallback)
and translate-then-simplify adaptation.
"""

import os
import re
from typing import Dict, Optional, Tuple

from zeeguu.core.language.generate_in_language import (
    LanguageMismatchError,
    generate_in_language,
)
from zeeguu.core.llm_services.haiku_client import haiku_completion
from zeeguu.core.llm_services.simplification_service import (
    SimplificationService,
    _text_fields,
    complete_deepseek,
)
from zeeguu.core.model.language import Language
from zeeguu.core.translation_services.google_article_translate import (
    google_translate_article,
)
from zeeguu.logging import log

# A whole chapter translated in one reply runs at least as long as the input.
# Asked of both LLM translators; output_tokens caps it per model.
TRANSLATION_MAX_TOKENS = 16000
TRANSLATION_TIMEOUT = 120


def _title_rule(source_language: str, target_language: str) -> str:
    """
    A guard for the title, in the prompt of the LLM translators.

    Measured 2026-09-08 on ro->da: across every model and every prompt variant
    tried, the `summary` field carried the article's negation correctly and the
    `title` field did not -- same model, same JSON response. So this is not a
    comprehension failure and not the level constraints; the title alone
    anchors on the source's surface form. Romanian `Nu` (a negation) survived
    untranslated because it is also a Danish word meaning "now", which inverted
    the headline's claim and shipped to a reader.

    The guard therefore belongs on the title and not on the body's level rules.
    Those rules read as excessive, but they are load-bearing: softening them let
    B2 vocabulary into A1 output, pushed Sonnet past the max_tokens cap, and
    broke a title DeepSeek had previously got right.
    """
    return f"""TITLE - TRANSLATE IT, DO NOT ECHO IT:
The title is the likeliest place to make a meaning error, because it is short
and you are tempted to keep the original's shape. Do not.
- Read the original title, state its claim to yourself, then write that claim
  in {target_language} from scratch.
- NEVER keep a leading word from the {source_language} title because it is
  short or because that spelling also exists in {target_language}. It is a
  different word with a different meaning, and keeping it can reverse the
  title's claim.
- If the original title says something is NOT the case, your title must also
  say it is NOT the case, using a real {target_language} negation.
- Final check on the title alone: does it assert the SAME thing as the
  original, or the opposite? If the opposite, rewrite it."""


def _translation_prompt(
    title: str, content: str, source_language: str, target_language: str
) -> str:
    """A full translation, its Markdown structure kept; the level comes after, from simplify_text."""
    return f"""Translate this {source_language} article into {target_language}, completely and faithfully: every sentence,
name, number and quote. Do not simplify, shorten or explain anything.

The article is in Markdown, one block per paragraph, blocks separated by blank lines. Return its blocks in the
same order, separated by blank lines. A block that starts with ## or ### is a heading: keep the marker. A block
that starts with - or 1. is a list item: keep the marker. A block that starts with > is a quote: keep the >. A
block that starts with \\- is a paragraph opening with a dash: keep the \\- exactly. Add no formatting.

{_title_rule(source_language, target_language)}

Respond in exactly this format, with no other text:
TITLE: <the title in {target_language}>
CONTENT:
<the article in {target_language}>

TITLE: {title}

{content}"""


def parse_translation_reply(reply: str) -> Dict:
    """
    The title and content of a reply to _translation_prompt: the TITLE: line,
    and everything after it. DeepSeek often leaves out the CONTENT: line, and a
    model may write a sentence before the TITLE: line.
    """
    match = re.search(r"^TITLE:(.*)$", reply, re.M)
    if not match:
        raise Exception("no TITLE: line in the translation")
    content = reply[match.end():].strip().removeprefix("CONTENT:").strip()
    if not content:
        raise Exception("no content in the translation")
    return {"title": match.group(1).strip(), "content": content}


class ArticleTranslationService:
    """Whole-article translation (Google first, DeepSeek/Haiku fallback) and
    translate-then-simplify adaptation."""

    def __init__(self, simplifier: Optional[SimplificationService] = None):
        self.anthropic_api_key = os.getenv("ANTHROPIC_TEXT_SIMPLIFICATION_KEY")
        self.deepseek_api_key = os.getenv("DEEPSEEK_API_SIMPLIFICATIONS")
        self._simplifier = simplifier or SimplificationService()

    def _complete_deepseek(
        self,
        prompt: str,
        max_tokens: int = TRANSLATION_MAX_TOKENS,
        timeout: int = TRANSLATION_TIMEOUT,
    ) -> str:
        return complete_deepseek(
            self.deepseek_api_key, prompt, max_tokens=max_tokens, timeout=timeout
        )

    def _complete_haiku(
        self,
        prompt: str,
        max_tokens: int = TRANSLATION_MAX_TOKENS,
        timeout: int = TRANSLATION_TIMEOUT,
    ) -> Optional[str]:
        return haiku_completion(
            prompt, max_tokens=max_tokens, temperature=0.1, timeout=timeout
        )

    def translate_and_adapt(
        self,
        title: str,
        content: str,
        source_language: str,
        target_language: str,
        target_level: str = "B1",
    ) -> Optional[Dict]:
        """
        Translate an article into target_language, then simplify it to target_level.

        Two steps: a full translation (see translate), then the level simplifier
        that same-language articles get (SimplificationService.simplify_text).
        One prompt that did both reached A1 by dropping facts and missed B1.
        Measured 2026-10-31 on 16 uploads in 8 languages, A1 and B1, judged blind
        by Claude Opus 5.5: level fit went from 3.7 to 4.3 (B1 from 2.8 to 4.7),
        faithfulness from 3.4 to 4.1, and the paragraphs and headings of every
        page were kept. DeepL then simplify ranked first most often, ahead of
        DeepSeek then simplify (DeepL no longer translates articles: Google does,
        see translate). Data and scripts: zeeguu-experiments,
        simplification/2026-10-30-markdown-input.

        content may be Markdown (an upload's page) or plain text with paragraphs
        separated by blank lines.

        Returns: Dict with 'title', 'content' (HTML), 'summary' and 'model_name'
        (the model that simplified it), or None if failed
        """
        translated = self.translate(title, content, source_language, target_language)
        if not translated:
            return None
        return self._simplifier.simplify_text(
            translated["title"], translated["content"], target_level, target_language
        )

    def translate(
        self, title: str, content: str, source_language: str, target_language: str
    ) -> Optional[Dict]:
        """
        A complete, faithful translation of an article, its structure kept.

        Google first: about as fast as DeepL was (1s instead of DeepSeek's 6).
        DeepL was first until 19 Nov 2026 (in the 2026-10-31 measurement it was
        as good a start for the simplifier as DeepSeek), but its API is now paid
        per character and whole articles used up the free quota; it stays on
        word lookups, where the context sentence is not billed. Google was not
        in that measurement. The LLMs (DeepSeek, then Haiku) are the fallback
        (no key, a failed call, the wrong language). Every translation is
        checked for language: "left it in the source language" is the likeliest
        way for it to go wrong. An LLM is asked again once, then the next
        provider is tried.

        Returns: Dict with 'title' and 'content' (Markdown), or None if failed
        """
        return self._translate_with_google(
            title, content, source_language, target_language
        ) or self._translate_with_llms(
            title, content, source_language, target_language
        )

    @staticmethod
    def _language_check_context(title: str, target_language: str) -> Tuple[str, str]:
        """The target's name, and the label a language check failure is logged under."""
        target_name = Language.LANGUAGE_NAMES.get(target_language, target_language)
        return target_name, f"{target_name} translation of '{title[:50]}'"

    def _translate_with_google(
        self, title: str, content: str, source_language: str, target_language: str
    ) -> Optional[Dict]:
        """Google's translation if it is in the target language, else None. Not retried."""
        translated = google_translate_article(
            title, content, source_language, target_language
        )
        if not translated:
            return None
        target_name, context = self._language_check_context(title, target_language)
        try:
            return generate_in_language(
                lambda _: translated, target_language, _text_fields, context, attempts=1
            )
        except LanguageMismatchError as e:
            log(f"Google did not translate into {target_name}: {e}")
            return None

    def _translate_with_llms(
        self, title: str, content: str, source_language: str, target_language: str
    ) -> Optional[Dict]:
        """DeepSeek, then Haiku: each asked again once if it answers in the wrong language."""
        target_name, context = self._language_check_context(title, target_language)
        source_name = Language.LANGUAGE_NAMES.get(source_language, source_language)
        prompt = _translation_prompt(title, content, source_name, target_name)
        providers = [
            ("DeepSeek", self.deepseek_api_key, self._complete_deepseek),
            ("Anthropic", self.anthropic_api_key, self._complete_haiku),
        ]
        for provider, api_key, complete in providers:
            if not api_key:
                continue
            log(
                f"Using {provider} to translate from {source_language} to {target_language}"
            )

            def generate(correction):
                reply = complete(
                    prompt + correction, TRANSLATION_MAX_TOKENS, TRANSLATION_TIMEOUT
                )
                if not reply:
                    raise Exception(f"{provider} returned no translation")
                return parse_translation_reply(reply)

            try:
                return generate_in_language(
                    generate, target_language, _text_fields, context
                )
            except LanguageMismatchError as e:
                log(f"{provider} did not translate into {target_name}: {e}")
            except Exception as e:
                log(f"{provider} translation failed: {e}")

        log("No translation provider succeeded (or none is configured)")
        return None
