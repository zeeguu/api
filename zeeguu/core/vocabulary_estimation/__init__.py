"""
Receptive word-knowledge estimation from incidental reading behavior
(EuroCALL 2026 §4.2, ADR 031, ADR 032).

Modules:
  - model:          DB-free log-odds evidence accumulation (replay, p_known, stemmer_for)
  - scroll:         SCROLL trace -> (start_frac, end_frac) read-span estimation
  - reading_events: extracting TextRead & WordLookup events from articles and previews
  - reading_gate:   practice-queue gating policy, scheduler query filter, DB persistence
"""

from zeeguu.core.vocabulary_estimation.model import (
    ALPHA,
    BETA,
    DECAY,
    ReadingEvent,
    SNOWBALL,
    TextRead,
    WordEvidence,
    WordLookup,
    p_known,
    replay,
    stemmer_for,
)
from zeeguu.core.vocabulary_estimation.reading_events import (
    LOOKUP_SOURCES,
    MIN_PREVIEW_MS,
    MIN_READ_MS,
    MS_PER_WORD,
    PREVIEW_CLOSED_EVENT,
    SCROLL_EVENT,
    reading_events,
)
from zeeguu.core.vocabulary_estimation.reading_gate import (
    GATE_LOG_ODDS,
    GATE_P_KNOWN,
    READING_GATE_FEATURE,
    apply_reading_gate,
    is_known_from_reading,
    update_reading_evidence,
)

__all__ = [
    "ALPHA",
    "BETA",
    "DECAY",
    "GATE_LOG_ODDS",
    "GATE_P_KNOWN",
    "LOOKUP_SOURCES",
    "MIN_PREVIEW_MS",
    "MIN_READ_MS",
    "MS_PER_WORD",
    "PREVIEW_CLOSED_EVENT",
    "READING_GATE_FEATURE",
    "ReadingEvent",
    "SCROLL_EVENT",
    "SNOWBALL",
    "TextRead",
    "WordEvidence",
    "WordLookup",
    "apply_reading_gate",
    "is_known_from_reading",
    "p_known",
    "reading_events",
    "replay",
    "stemmer_for",
    "update_reading_evidence",
]
