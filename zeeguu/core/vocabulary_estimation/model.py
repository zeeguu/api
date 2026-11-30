"""
Word-knowledge evidence model (EuroCALL 2026 §4.2, ADR 032).

Pure, database-free math: each word (Snowball stem) carries one running score S
in log-odds, replayed chronologically over the learner's reading and look-up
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

from nltk.stem import SnowballStemmer

ALPHA = 0.5  # per clean encounter
BETA = 1.0  # per look-up
DECAY = 0.9  # per event, so recent behaviour weighs more

SNOWBALL = {
    "da": "danish",
    "de": "german",
    "en": "english",
    "es": "spanish",
    "fr": "french",
    "it": "italian",
    "nl": "dutch",
    "no": "norwegian",
    "pt": "portuguese",
    "ro": "romanian",
    "ru": "russian",
    "sv": "swedish",
    "hu": "hungarian",
    "fi": "finnish",
}


@dataclass(frozen=True)
class TextRead:
    """A plausibly-read article slice, full article, or feed preview and its clean stems."""

    time: datetime
    clean_stems: frozenset[str]


@dataclass(frozen=True)
class WordLookup:
    """A single-word look-up (in an article, exercise, or preview)."""

    time: datetime
    stem: str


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


def stemmer_for(language_code):
    """Word form -> stem, or the bare form where Snowball has no stemmer.

    Apostrophes go first: the tokeniser drops them ("l'homme" -> "l", "homme").
    """
    def strip(word):
        return word.lower().replace("'", "").replace("’", "")

    if language_code not in SNOWBALL:
        return strip
    stem = SnowballStemmer(SNOWBALL[language_code]).stem
    cache = {}

    def reduce(word):
        if word not in cache:
            cache[word] = stem(strip(word))
        return cache[word]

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
    """Replay a learner's reading and look-up history into {stem: WordEvidence}.

    `events` mixes `TextRead` and `WordLookup` instances in any order.
    Timestamps are used only to sort them chronologically; decay is per-event
    rather than time-based:
      - TextRead:   S <- 0.9 * S + 0.5 for each clean stem in that read
      - WordLookup: S <- 0.9 * S - 1.0 for the looked-up stem
    """
    def chronological_order(event):
        # On equal timestamps, run reads before look-ups so the order is
        # deterministic and the look-up comes last (weighs more after decay).
        tie_break = 0 if isinstance(event, TextRead) else 1
        return (event.time, tie_break)

    evidence = defaultdict(WordEvidence)
    for event in sorted(events, key=chronological_order):
        if isinstance(event, TextRead):
            for stem in event.clean_stems:
                _record_clean_encounter(evidence[stem])
        elif isinstance(event, WordLookup):
            _record_lookup_encounter(evidence[event.stem])
        else:
            raise TypeError(f"Unexpected event: {event!r}")
    return dict(evidence)
