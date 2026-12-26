"""
Which generator serves each feature: the one place that declares each feature's
generators (pinned model + prompt + prompt_version) in priority order.

The crawler and the services do not choose a model; they name a feature
(ASSESS_AND_SUMMARIZE, LEVEL_SIMPLIFICATION, ...) and the generators declared
here decide the model, its prompt, its prompt version, and what it falls back
to. Running crawl generators is _run_generators in
simplification_and_classification.py; on-demand single-level simplification
walks GENERATORS[LEVEL_SIMPLIFICATION] in simplification_service.py.
"""

from dataclasses import dataclass
from functools import partial
from typing import Callable

from . import models
from .prompts.article_simplification import (
    get_adaptive_simplification_prompt,
    get_assessment_and_summary_prompt,
)
from .prompts.level_simplification import get_level_simplification_prompt


# A generator pairs a pinned model identifier with its prompt template and
# prompt version into one unit. Different models interpret the same wording
# differently, and the difference arrives as well-formed but different answers
# rather than errors. In Jul/Aug 2026 DeepSeek took the assess prompt's
# bare-word "unfinished" exit on 6/6 complete articles (api#717), and it was
# read as DeepSeek being broken.
#
# Multiple generators can point to the same prompt by default (copy-on-
# divergence): fork a model-specific prompt only when evaluation on recorded
# production inputs shows a model reads the shared one differently.

ASSESS_AND_SUMMARIZE = "assess_and_summarize"
LEVEL_SIMPLIFICATION = "level_simplification"
ADAPTIVE_SIMPLIFICATION = "adaptive_simplification"

strict_level_simplification_prompt = partial(
    get_level_simplification_prompt, strict=True
)
plain_level_simplification_prompt = partial(
    get_level_simplification_prompt, strict=False
)


@dataclass(frozen=True)
class Generator:
    model: str
    prompt: Callable
    prompt_version: str = ""

    @property
    def provider(self) -> str:
        return "deepseek" if self.model.startswith("deepseek") else "anthropic"

    @property
    def name(self) -> str:
        return f"{self.model}:{self.prompt_version}" if self.prompt_version else self.model


GENERATORS = {
    # Shared prompt, evaluated on both models (api#717, tools/eval_haiku_models.py):
    # DeepSeek runs the daily crawl; Haiku 5.5 at low effort parsed 200/200 prod
    # articles and matched Haiku 4.5's decisions as backup.
    ASSESS_AND_SUMMARIZE: [
        Generator(
            model=models.DEEPSEEK_CHAT,
            prompt=get_assessment_and_summary_prompt,
            prompt_version="assess_summary_v2",
        ),
        Generator(
            model=models.ANTHROPIC_HAIKU,
            prompt=get_assessment_and_summary_prompt,
            prompt_version="assess_summary_v2",
        ),
    ],
    # Forked prompts on divergence (prompts/level_simplification.py):
    # On 66 articles in 11 languages, strict raised DeepSeek from ~3.3 to ~4.1/5
    # but hurt Haiku's faithfulness, so Haiku gets the plain prompt.
    LEVEL_SIMPLIFICATION: [
        Generator(
            model=models.DEEPSEEK_CHAT,
            prompt=strict_level_simplification_prompt,
            prompt_version="level_strict_v1",
        ),
        Generator(
            model=models.ANTHROPIC_HAIKU,
            prompt=plain_level_simplification_prompt,
            prompt_version="level_plain_v1",
        ),
    ],
    # Anthropic only: the legacy all-levels prompt still has the bare-word
    # "unfinished" / "advertorial" exit that DeepSeek takes (api#717). A DeepSeek
    # generator needs a field-based wording first, evaluated on DeepSeek.
    ADAPTIVE_SIMPLIFICATION: [
        Generator(
            model=models.ANTHROPIC_HAIKU,
            prompt=get_adaptive_simplification_prompt,
            prompt_version="adaptive_v1",
        ),
    ],
}
