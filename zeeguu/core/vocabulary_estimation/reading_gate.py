"""
Reading gate policy & persistence (ADR 032).

Decides on the FORM: every meaning of a word the learner reads fluently is
excluded from exercises (det = it / this / the), unless the learner explicitly
opted into studying it (StudyChoice.STUDY). Only `user_word.reading_log_odds`
is stored; gating is evaluated at query time against `GATE_LOG_ODDS`, so
threshold changes, opt-ins, and toggle flips take effect immediately without
backfilling or deleting schedules.

Only the lemmas of the learner's own user_words are tracked (ADR 032, "gate
scope"): a word can only be practised if it was translated.
"""

import math

from zeeguu.core.util.text import split_words_from_text
from zeeguu.core.vocabulary_estimation.model import lemmatizer_for, replay
from zeeguu.core.vocabulary_estimation.reading_events import reading_events

READING_GATE_FEATURE = "reading_gate"

# ADR 032 opens at 0.90, not the paper's 0.75: for full exclusion we err on the
# conservative side (at 0.75 a fifth of practised words would be skipped, 28% of
# them answered wrongly at the first attempt). 0.90 takes about eight clean
# reads after a single look-up, and reopens a well-read word in 2 look-ups.
GATE_P_KNOWN = 0.90
GATE_LOG_ODDS = math.log(GATE_P_KNOWN / (1 - GATE_P_KNOWN))


def _is_gated_score(user_word, log_odds):
    from zeeguu.core.model.study_choice import StudyChoice

    return (
        log_odds is not None
        and log_odds >= GATE_LOG_ODDS
        and user_word.study_choice != StudyChoice.STUDY
    )


def is_known_from_reading(user_word):
    """Whether `user_word`'s stored reading evidence clears the practice gate."""
    return _is_gated_score(user_word, user_word.reading_log_odds)


def apply_reading_gate(query, user):
    """Filter scheduler queries to skip words known from reading.

    Filtering on reading_log_odds (not deleting schedules or materializing a
    boolean) keeps UserWord.level, cooling intervals, rollback, opt-ins, and
    threshold changes immediate; scheduled_user_words_count delegates to the
    same filtered query, so gated words also release their practice slots.
    """
    if user.has_feature(READING_GATE_FEATURE):
        from sqlalchemy import or_

        from zeeguu.core.model.study_choice import StudyChoice
        from zeeguu.core.model.user_word import UserWord

        return query.filter(
            or_(
                UserWord.reading_log_odds.is_(None),
                UserWord.reading_log_odds < GATE_LOG_ODDS,
                UserWord.study_choice == StudyChoice.STUDY,
            )
        )
    return query


def _user_words_for_language(user, language):
    from sqlalchemy.orm import joinedload

    from zeeguu.core.model import Meaning, Phrase
    from zeeguu.core.model.user_word import UserWord

    return (
        UserWord.query.options(
            joinedload(UserWord.meaning).joinedload(Meaning.origin),
            joinedload(UserWord.meaning).joinedload(Meaning.translation),
        )
        .join(Meaning, UserWord.meaning_id == Meaning.id)
        .join(Phrase, Meaning.origin_id == Phrase.id)
        .filter(UserWord.user_id == user.id)
        .filter(Phrase.language_id == language.id)
        .all()
    )


def _single_word_lemmas(user_words, reduce):
    """Map {user_word.id: lemma} for single-word origins (multi-word phrases skipped).

    Checks whitespace before splitting words so origins with digits like
    'omkring 350' aren't collapsed to a single word when numbers are stripped.
    """
    lemma_of = {}
    for user_word in user_words:
        content = (user_word.meaning.origin.content or "").strip()
        if len(content.split()) != 1:
            continue
        words = split_words_from_text(content)
        if len(words) == 1:
            lemma_of[user_word.id] = reduce(words[0])
    return lemma_of


def _log_odds_changed(old_value, new_value):
    """Compare log-odds allowing for MySQL's 32-bit FLOAT rounding."""
    if old_value is None and new_value is None:
        return False
    if old_value is None or new_value is None:
        return True
    return not math.isclose(old_value, new_value, abs_tol=1e-4)


def _save_word_evidence(session, user_word, word_evidence):
    """Stage updated reading_log_odds on `user_word`.

    Returns True iff the word crossed the gate threshold (for logging).
    """
    old_log_odds = user_word.reading_log_odds
    new_log_odds = word_evidence.log_odds if word_evidence is not None else None
    gate_flipped = _is_gated_score(user_word, old_log_odds) != _is_gated_score(
        user_word, new_log_odds
    )

    if gate_flipped or _log_odds_changed(old_log_odds, new_log_odds):
        user_word.reading_log_odds = new_log_odds
        session.add(user_word)

    return gate_flipped


def update_reading_evidence(session, user, language):
    """Recompute `reading_log_odds` for `user`'s words in `language`.

    Replays the full history every time (idempotent). Does not commit so the
    caller controls transaction boundaries (including --dry-run rollback).
    Schedules are never deleted: BasicSRSchedule queries filter gated words out
    for users with the reading_gate feature.

    Returns [(user_word, WordEvidence)] for words that crossed the gate.
    """
    user_words = _user_words_for_language(user, language)
    reduce = lemmatizer_for(language.code)
    lemma_of = _single_word_lemmas(user_words, reduce)

    if lemma_of:
        events = reading_events(user, language, reduce, set(lemma_of.values()))
        evidence_by_lemma = replay(events)
    else:
        evidence_by_lemma = {}

    changed = []
    for user_word in user_words:
        lemma = lemma_of.get(user_word.id)
        word_evidence = evidence_by_lemma.get(lemma) if lemma is not None else None

        if _save_word_evidence(session, user_word, word_evidence):
            changed.append((user_word, word_evidence))

    return changed
