"""
Reading evidence: how likely a learner already knows a word receptively, judged
by how they read it before and after translating it. ADR 032 (docs/adr), and
the EuroCALL 2026 paper "Estimating receptive vocabulary from incidental reading
behavior", §4.2 -- ported from extract_progression.py in
vocabulary-estimation-from-reading.

Each word (Snowball stem) carries one running score S in log-odds, replayed
over the learner's history in time order:

    clean encounter (read article containing the word):  S <- DECAY*S + ALPHA
    look-up in a read article:                           S <- DECAY*S - (ALPHA + BETA)
    look-up anywhere else:                               S <- DECAY*S - BETA

    P(known) = sigmoid(S); no evidence = 0.5.

A look-up in a read article cancels the +ALPHA its article already gave the
word, netting -BETA, as in the paper. Look-ups made outside a read article (a
skimmed article, an exercise, a preview) count as a plain -BETA: the gate only
ever errs by excluding a word from practice, so any sign the learner did not
know it is worth taking.

The gate decides on the FORM: every meaning of a word the learner reads
fluently is excluded (det = it / this / the). Reading cannot tell senses apart,
and meaning.frequency, an LLM label without context, cannot either. A genuine
second sense hidden this way comes back with its next look-up, since look-ups
count against every meaning of the form. Scheduling itself stays per meaning.

Only the stems of the learner's own user_words are tracked: a word can only be
practised if it was translated, so those are the only words the gate can act
on (ADR 032, "gate scope").

Note on summaries: browsing article previews/summaries (PREVIEW CLOSED events)
is not yet counted here -- only full-article UserReadingSessions. Summaries are
a natural follow-up once full-article evidence is validated.
"""

from collections import defaultdict
from dataclasses import dataclass
from enum import IntEnum
import math

from nltk.stem import SnowballStemmer

from zeeguu.core.util.text import split_words_from_text

READING_GATE_FEATURE = "reading_gate"

ALPHA = 0.5  # per clean encounter
BETA = 1.0  # per look-up
DECAY = 0.9  # per event, so recent behaviour weighs more

# ADR 032 opens at 0.90, not the paper's 0.75: for full exclusion we err on the
# conservative side (at 0.75 a fifth of practised words would be skipped, 28% of
# them answered wrongly at the first attempt). 0.90 takes about eight clean
# articles after a single look-up.
GATE_P_KNOWN = 0.90
GATE_LOG_ODDS = math.log(GATE_P_KNOWN / (1 - GATE_P_KNOWN))

# An article counts as read at 300 wpm or slower, and at least 30 s.
# Same definition as the paper (_common.PLAUSIBLY_READ).
MIN_READ_MS = 30_000
MS_PER_WORD = 200

# Look-ups that say the learner did not know the word. generated_example and
# user_added are not look-ups; NULL is legacy reading.
LOOKUP_SOURCES = ("reading", "exercise", "article_preview")


class EventKind(IntEnum):
    # Ordered intentionally: on equal timestamps, an article runs before a
    # look-up made inside it so the look-up cancels the article's +ALPHA.
    ARTICLE = 0
    LOOKUP_IN_READ_ARTICLE = 1
    LOOKUP_ELSEWHERE = 2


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


def is_reading_gate_enabled(user):
    """Whether the reading gate is active for `user` (ADR 032).

    Registered as the `reading_gate` feature toggle in user_feature_toggles.py.
    Dev accounts only while we read what the gate excludes.
    """
    if not user.is_dev:
        return False
    return True


def apply_reading_gate(query, user):
    """Filter unscheduled candidate queries to skip words known from reading.

    Used only on scheduler admission (unscheduled pools), because words that
    become excluded are actively unscheduled by update_reading_evidence().
    """
    if user.has_feature(READING_GATE_FEATURE):
        from zeeguu.core.model.user_word import UserWord

        return query.filter(UserWord.known_from_reading.isnot(True))
    return query


def exclude_from_study(user_word, word_evidence):
    """Whether reading evidence is strong enough to exclude `user_word` from study.

    Never excludes a word the learner explicitly opted into exercises.
    """
    from zeeguu.core.model.study_choice import StudyChoice

    if word_evidence is None:
        return False
    return (
        word_evidence.log_odds >= GATE_LOG_ODDS
        and user_word.study_choice != StudyChoice.STUDY
    )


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
    strip = lambda w: w.lower().replace("'", "").replace("’", "")
    if language_code not in SNOWBALL:
        return strip
    stem = SnowballStemmer(SNOWBALL[language_code]).stem
    cache = {}

    def reduce(word):
        if word not in cache:
            cache[word] = stem(strip(word))
        return cache[word]

    return reduce


@dataclass
class WordEvidence:
    log_odds: float = 0.0
    clean_encounters: int = 0
    lookups: int = 0

    @property
    def p_known(self):
        return p_known(self.log_odds)


def _record_clean_read(entry):
    """Update running log-odds after reading an article containing the word."""
    entry.log_odds = DECAY * entry.log_odds + ALPHA
    entry.clean_encounters += 1


def _record_lookup(entry, in_read_article):
    """Update running log-odds after looking the word up.

    When the look-up happened inside a read article, the ARTICLE event for that
    article has already added +ALPHA (and +1 clean_encounter) for every stem in
    the article. Subtracting (ALPHA + BETA) cancels that +ALPHA and applies the
    -BETA look-up penalty, and decrements clean_encounters back by 1.
    """
    penalty = ALPHA + BETA if in_read_article else BETA
    entry.log_odds = DECAY * entry.log_odds - penalty
    entry.lookups += 1
    if in_read_article and entry.clean_encounters:
        entry.clean_encounters -= 1


def replay(events):
    """Fold chronological (time, EventKind, payload) events into {stem: WordEvidence}.

    Each event decays the prior score by DECAY (0.9) so recent behaviour weighs
    more than old look-ups:
      - Clean read in an article:   S <- 0.9 * S + 0.5
      - Look-up in a read article:  S <- 0.9 * S - 1.5  (undoes +0.5, nets -1.0)
      - Look-up elsewhere:          S <- 0.9 * S - 1.0

    An ARTICLE event's payload is the set of stems read in it; a look-up's is
    one stem. On equal timestamps, EventKind sorts ARTICLE (0) before look-ups
    (1, 2) because a look-up inside an article happened while reading it.
    """
    evidence = defaultdict(WordEvidence)
    for _time, kind, payload in sorted(events, key=lambda e: (e[0], e[1])):
        if kind == EventKind.ARTICLE:
            for stem in payload:
                _record_clean_read(evidence[stem])
        else:
            _record_lookup(
                evidence[payload],
                in_read_article=(kind == EventKind.LOOKUP_IN_READ_ARTICLE),
            )
    return dict(evidence)


def _plausibly_read_articles(user, language):
    """Return {article_id: earliest_start_time} for articles read in a single
    qualifying session (>= 30 s and <= 300 wpm).

    We require a single session to clear the threshold rather than summing
    durations across multiple visits: summing turns several brief skims into a
    'read' and leaves no clean timestamp for when the article was read.
    """
    from zeeguu.core.model import Article
    from zeeguu.core.model.db import db
    from zeeguu.core.model.user_reading_session import UserReadingSession

    sessions = (
        db.session.query(
            UserReadingSession.article_id,
            Article.word_count,
            UserReadingSession.duration,
            UserReadingSession.start_time,
        )
        .join(Article, UserReadingSession.article_id == Article.id)
        .filter(UserReadingSession.user_id == user.id)
        .filter(Article.language_id == language.id)
        .filter(UserReadingSession.start_time != None)
        .all()
    )
    read_time = {}
    for article_id, word_count, duration_ms, start_time in sessions:
        min_ms = max(MIN_READ_MS, (word_count or 0) * MS_PER_WORD)
        if (duration_ms or 0) >= min_ms:
            if article_id not in read_time or start_time < read_time[article_id]:
                read_time[article_id] = start_time
    return read_time


def _lookup_events(user, language, reduce, stems_of_interest, read_time):
    """Return (events, ambiguous_pairs) for the learner's look-ups in `language`.

    A multi-word selection says the learner needed help somewhere in the phrase,
    not which word: best-effort, we put its stems into `ambiguous_pairs` so
    they get neither credit nor penalty from that article. Single-word clicks
    are deduplicated to one per (stem, reading_session).
    """
    from sqlalchemy import or_

    from zeeguu.core.model import Bookmark, Meaning, Phrase
    from zeeguu.core.model.bookmark_context import BookmarkContext
    from zeeguu.core.model.context_type import ContextType
    from zeeguu.core.model.db import db
    from zeeguu.core.model.user_reading_session import UserReadingSession
    from zeeguu.core.model.user_word import UserWord

    lookups = (
        db.session.query(
            Phrase.content,
            Bookmark.time,
            Bookmark.is_mwe,
            Bookmark.reading_session_id,
            Bookmark.id,
            UserReadingSession.article_id,
        )
        .join(UserWord, Bookmark.user_word_id == UserWord.id)
        .join(Meaning, UserWord.meaning_id == Meaning.id)
        .join(Phrase, Meaning.origin_id == Phrase.id)
        .outerjoin(
            UserReadingSession, Bookmark.reading_session_id == UserReadingSession.id
        )
        .outerjoin(BookmarkContext, Bookmark.context_id == BookmarkContext.id)
        .outerjoin(ContextType, BookmarkContext.context_type_id == ContextType.id)
        .filter(UserWord.user_id == user.id)
        .filter(Phrase.language_id == language.id)
        .filter(Bookmark.time != None)
        .filter(
            or_(
                Bookmark.translation_source == None,
                Bookmark.translation_source.in_(LOOKUP_SOURCES),
            )
        )
        # Before api#789, practice re-anchors were labelled 'reading' too.
        .filter(
            or_(
                ContextType.type == None,
                ContextType.type != ContextType.EXAMPLE_SENTENCE,
            )
        )
        .all()
    )

    ambiguous_pairs = set()
    first_click = {}  # (stem, session) -> (time, article_id): one per session
    for content, time, is_mwe, session_id, bookmark_id, article_id in lookups:
        stems = {reduce(w) for w in split_words_from_text(content or "")}
        if is_mwe or len(stems) > 1:
            ambiguous_pairs |= {(s, article_id) for s in stems}
            continue
        for stem in stems & stems_of_interest:
            key = (stem, session_id or -bookmark_id)
            if key not in first_click or time < first_click[key][0]:
                first_click[key] = (time, article_id)

    events = []
    for (stem, _session), (time, article_id) in first_click.items():
        kind = (
            EventKind.LOOKUP_IN_READ_ARTICLE
            if article_id in read_time
            else EventKind.LOOKUP_ELSEWHERE
        )
        events.append((time, kind, stem))

    return events, ambiguous_pairs


def _article_events(read_time, reduce, stems_of_interest, ambiguous_pairs):
    """Return one EventKind.ARTICLE event per plausibly-read article, containing
    the stems of interest that appeared in it (excluding ambiguous MWE stems)."""
    from zeeguu.core.model import Article
    from zeeguu.core.model.db import db

    events = []
    article_ids = list(read_time)
    for i in range(0, len(article_ids), 200):
        chunk = article_ids[i : i + 200]
        for article_id, content in db.session.query(Article.id, Article.content).filter(
            Article.id.in_(chunk)
        ):
            stems = {reduce(w) for w in split_words_from_text(content or "")}
            stems &= stems_of_interest
            stems -= {s for s in stems if (s, article_id) in ambiguous_pairs}
            if stems:
                events.append((read_time[article_id], EventKind.ARTICLE, stems))
    return events


def reading_events(user, language, reduce, stems_of_interest):
    """The learner's reading history in `language` as replay() events,
    restricted to `stems_of_interest`."""
    read_time = _plausibly_read_articles(user, language)
    lookup_events, ambiguous_pairs = _lookup_events(
        user, language, reduce, stems_of_interest, read_time
    )
    article_events = _article_events(
        read_time, reduce, stems_of_interest, ambiguous_pairs
    )
    return lookup_events + article_events


def _user_words_for_language(user, language):
    from sqlalchemy.orm import joinedload

    from zeeguu.core.model import Meaning, Phrase
    from zeeguu.core.model.user_word import UserWord

    return (
        UserWord.query.options(joinedload(UserWord.meaning).joinedload(Meaning.origin))
        .join(Meaning, UserWord.meaning_id == Meaning.id)
        .join(Phrase, Meaning.origin_id == Phrase.id)
        .filter(UserWord.user_id == user.id)
        .filter(Phrase.language_id == language.id)
        .all()
    )


def _single_word_stems(user_words, reduce):
    """Map {user_word.id: stem} for single-word origins (multi-word phrases skipped)."""
    stem_of = {}
    for user_word in user_words:
        words = split_words_from_text(user_word.meaning.origin.content or "")
        if len(words) == 1:
            stem_of[user_word.id] = reduce(words[0])
    return stem_of


def _log_odds_changed(old_value, new_value):
    """Compare log-odds allowing for MySQL's 32-bit FLOAT rounding."""
    if old_value is None and new_value is None:
        return False
    if old_value is None or new_value is None:
        return True
    return not math.isclose(old_value, new_value, abs_tol=1e-4)


def _save_word_evidence(session, user_word, word_evidence, excluded):
    """Stage updated reading evidence on `user_word`.

    Returns True iff `known_from_reading` flipped (for logging).
    """
    new_log_odds = word_evidence.log_odds if word_evidence is not None else None
    exclusion_flipped = user_word.known_from_reading != excluded
    score_changed = _log_odds_changed(user_word.reading_log_odds, new_log_odds)

    if exclusion_flipped or score_changed:
        user_word.reading_log_odds = new_log_odds
        user_word.known_from_reading = excluded
        session.add(user_word)

    return exclusion_flipped


def _unschedule_words(session, user_word_ids):
    """Delete active schedule rows in one batch without committing so --dry-run
    can roll back. UserWord.level lives on user_word and stays intact."""
    from zeeguu.core.word_scheduling.basicSR.basicSR import BasicSRSchedule

    session.query(BasicSRSchedule).filter(
        BasicSRSchedule.user_word_id.in_(user_word_ids)
    ).delete(synchronize_session="fetch")


def update_reading_evidence(session, user, language):
    """Recompute reading_log_odds and known_from_reading for `user`'s words
    in `language`, and unschedule excluded words when the reading gate is on.

    Replays the full history every time (idempotent). Does not commit so the
    caller controls transaction boundaries (including --dry-run rollback).

    Returns [(user_word, WordEvidence)] for words whose exclusion status flipped.
    """
    user_words = _user_words_for_language(user, language)
    reduce = stemmer_for(language.code)
    stem_of = _single_word_stems(user_words, reduce)

    if stem_of:
        events = reading_events(user, language, reduce, set(stem_of.values()))
        evidence_by_stem = replay(events)
    else:
        evidence_by_stem = {}

    changed = []
    excluded_word_ids = []
    for user_word in user_words:
        stem = stem_of.get(user_word.id)
        word_evidence = evidence_by_stem.get(stem) if stem is not None else None
        excluded = exclude_from_study(user_word, word_evidence)

        if _save_word_evidence(session, user_word, word_evidence, excluded):
            changed.append((user_word, word_evidence))
        if excluded:
            excluded_word_ids.append(user_word.id)

    if excluded_word_ids and user.has_feature(READING_GATE_FEATURE):
        _unschedule_words(session, excluded_word_ids)

    return changed
