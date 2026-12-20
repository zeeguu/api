"""
Word-knowledge evidence model (EuroCALL 2026 §4.2, ADR 032).

Pure, database-free math: each word (simplemma lemma) carries one running score
S in log-odds, replayed chronologically over the learner's reading and look-up
history:

    clean reading encounter (TextRead):  S <- DECAY*S + ALPHA
    look-up (WordLookup):                S <- DECAY*S - BETA

    P(known) = sigmoid(S); no evidence = 0.5.

Ported from extract_progression.py in vocabulary-estimation-from-reading.
"""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
import math

import simplemma

ALPHA = 0.5  # per clean encounter
BETA = 1.0  # per look-up
DECAY = 0.9  # per event, so recent behaviour weighs more

# Zeeguu uses ISO 639-1 'no'; simplemma separates 'nb' (Bokmål) and 'nn'.
SIMPLEMMA_LANG_MAP = {
    "no": "nb",
}


@dataclass(frozen=True)
class TextRead:
    """A plausibly-read article slice, full article, or feed preview and its clean lemmas."""

    time: datetime
    clean_lemmas: frozenset[str]


@dataclass(frozen=True)
class WordLookup:
    """A single-word look-up (in an article, exercise, or preview)."""

    time: datetime
    lemma: str


ReadingEvent = TextRead | WordLookup


@dataclass
class WordEvidence:
    log_odds: float = 0.0
    clean_encounters: int = 0
    lookups: int = 0

    @property
    def p_known(self):
        return p_known(self.log_odds)


def p_known(log_odds):
    if log_odds is None:
        return None
    if log_odds >= 0:
        return 1.0 / (1.0 + math.exp(-log_odds))
    e = math.exp(log_odds)
    return e / (1.0 + e)


def lemmatizer_for(language_code):
    """Word form -> lowercased lemma via simplemma, or stripped lowercase where
    simplemma has no dictionary for `language_code`.

    Apostrophes go first: the tokeniser drops them ("l'homme" -> "l", "homme").
    Original casing is preserved on input (except ALL-CAPS) so German nouns
    like "Haus" aren't confused with verbs ("hausen"), then lowercased on output.
    """
    def strip(word):
        return word.replace("'", "").replace("’", "")

    def fallback(word):
        return strip(word).lower()

    lang = SIMPLEMMA_LANG_MAP.get(language_code, language_code)
    try:
        simplemma.lemmatize("a", lang=lang)
    except ValueError:
        return fallback

    cache = {}

    def reduce(word):
        cleaned = strip(word)
        if not cleaned:
            return ""
        if cleaned.isupper() and len(cleaned) > 1:
            cleaned = cleaned.lower()
        if cleaned not in cache:
            cache[cleaned] = simplemma.lemmatize(cleaned, lang=lang).lower()
        return cache[cleaned]

    return reduce


def _record_clean_encounter(entry):
    """Update running log-odds after a clean reading encounter."""
    entry.log_odds = DECAY * entry.log_odds + ALPHA
    entry.clean_encounters += 1


def _record_lookup_encounter(entry):
    """Update running log-odds after looking the word up."""
    entry.log_odds = DECAY * entry.log_odds - BETA
    entry.lookups += 1


def replay(events: Iterable[ReadingEvent]) -> dict[str, WordEvidence]:
    """Replay a learner's reading and look-up history into {lemma: WordEvidence}.

    `events` mixes `TextRead` and `WordLookup` instances in any order.
    Timestamps are used only to sort them chronologically; decay is per-event
    rather than time-based:
      - TextRead:   S <- 0.9 * S + 0.5 for each clean lemma in that read
      - WordLookup: S <- 0.9 * S - 1.0 for the looked-up lemma
    """
    def chronological_order(event):
        # On equal timestamps, run reads before look-ups so the order is
        # deterministic and the look-up comes last (weighs more after decay).
        tie_break = 0 if isinstance(event, TextRead) else 1
        return (event.time, tie_break)

    evidence = defaultdict(WordEvidence)
    for event in sorted(events, key=chronological_order):
        if isinstance(event, TextRead):
            for lemma in event.clean_lemmas:
                _record_clean_encounter(evidence[lemma])
        elif isinstance(event, WordLookup):
            _record_lookup_encounter(evidence[event.lemma])
        else:
            raise TypeError(f"Unexpected event: {event!r}")
    return dict(evidence)
