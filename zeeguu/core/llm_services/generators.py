"""
Which generator serves each feature: the one place that decides which
provider/model serves a feature, with which prompt, and what it falls back to.

The crawler and the services do not choose a provider; they name a feature
(ASSESS_AND_SUMMARIZE, ...) and the generators declared here decide the rest.
Running them is _run_generators in simplification_and_classification.py.
"""

from collections import namedtuple

from .prompts.article_simplification import (
    get_adaptive_simplification_prompt,
    get_assessment_and_summary_prompt,
)


# A generator pairs a provider/model with its prompt (and, at the call site,
# the feature's parser) into a single component. Different models interpret the
# same wording differently, and the difference arrives as well-formed but
# different answers rather than errors. In Aug 2026 DeepSeek took the assess
# prompt's bare-word "unfinished" exit on 6/6 complete articles (api#717), and
# it was read as DeepSeek being broken.
#
# So the unit of fallback is a Generator: a provider/model paired with its
# prompt. Each feature declares its generators in fallback order, and a failover
# swaps the whole generator rather than sending one model's prompt to another.
#
# A generator without a prompt gets the prompt of the generator before it
# (SAME_PROMPT): the cheap default. Before adding one, see how the new provider
# behaves on recorded production inputs and compare the DECISIONS (e.g.
# rejection rate and level distribution, not only whether it parses), and give
# it a prompt of its own when it reads the shared one differently.
SAME_PROMPT = object()

# The features that run on declared generators.
ASSESS_AND_SUMMARIZE = "assess_and_summarize"
ADAPTIVE_SIMPLIFICATION = "adaptive_simplification"

Generator = namedtuple("Generator", ["provider", "prompt"], defaults=[SAME_PROMPT])
# provider: LLM provider name; prompt: `language -> template`


def prioritized(*generators):
    """
    A feature's generators in priority order: the first runs, each next one is
    the fallback for the one before. A generator without a prompt gets the
    prompt of the generator before it (SAME_PROMPT).
    """
    declared = []
    for generator in generators:
        if generator.prompt is SAME_PROMPT:
            if not declared:
                raise ValueError("the first generator of a feature needs a prompt")
            generator = generator._replace(prompt=declared[-1].prompt)
        declared.append(generator)
    return declared


GENERATORS = {
    # The field-based assess prompt (api#717) runs on DeepSeek in the crawl;
    # Haiku 5.5 at low effort parsed 200/200 prod articles on the same prompt
    # (tools/eval_haiku_models.py).
    ASSESS_AND_SUMMARIZE: prioritized(
        Generator(provider="deepseek", prompt=get_assessment_and_summary_prompt),
        Generator(provider="anthropic"),
    ),
    # Anthropic only: the adaptive prompt still has the bare-word "unfinished" /
    # "advertorial" exit that DeepSeek takes (api#717), so SAME_PROMPT is
    # known to be wrong here. A DeepSeek generator needs a field-based wording
    # of this prompt first, evaluated on DeepSeek.
    ADAPTIVE_SIMPLIFICATION: prioritized(
        Generator(provider="anthropic", prompt=get_adaptive_simplification_prompt),
    ),
}
