#!/usr/bin/env python
"""
Recompute the reading evidence of learners' user_words (ADR 032): the
log-odds that a word is known receptively from how it was read, and whether
it is excluded from study. Meant to run nightly over the learners active in the
last --days; --days 100000 backfills everyone.

Prints every word whose exclusion status changes, so the exclusions can be
audited before the reading_gate feature reaches anyone but dev accounts.

    python -m tools.update_reading_evidence                 # active in the last 2 days
    python -m tools.update_reading_evidence --user 534 --dry-run --show-all
"""

import argparse
import os
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy.orm import joinedload

from zeeguu.api.app import create_app_for_scripts
from zeeguu.core.model import db

app = create_app_for_scripts()
app.app_context().push()

from zeeguu.core.model import Bookmark, Language, Meaning, Phrase, User
from zeeguu.core.model.user_reading_session import UserReadingSession
from zeeguu.core.model.user_word import UserWord
from zeeguu.core.word_scheduling.reading_evidence import (
    GATE_P_KNOWN,
    p_known,
    update_reading_evidence,
)


def active_user_ids(days):
    since = datetime.now() - timedelta(days=days)
    readers = db.session.query(UserReadingSession.user_id).filter(
        UserReadingSession.start_time >= since
    )
    translators = (
        db.session.query(UserWord.user_id)
        .join(Bookmark, Bookmark.user_word_id == UserWord.id)
        .filter(Bookmark.time >= since)
    )
    return sorted({uid for (uid,) in readers.union(translators) if uid})


def languages_with_words(user):
    language_ids = (
        db.session.query(Phrase.language_id)
        .join(Meaning, Meaning.origin_id == Phrase.id)
        .join(UserWord, UserWord.meaning_id == Meaning.id)
        .filter(UserWord.user_id == user.id)
        .distinct()
    )
    return Language.query.filter(Language.id.in_(language_ids)).all()


def _excluded_words_for_language(user, language):
    return (
        UserWord.query.options(joinedload(UserWord.meaning).joinedload(Meaning.origin))
        .join(Meaning, UserWord.meaning_id == Meaning.id)
        .join(Phrase, Meaning.origin_id == Phrase.id)
        .filter(UserWord.user_id == user.id)
        .filter(UserWord.known_from_reading == True)
        .filter(Phrase.language_id == language.id)
        .all()
    )


def describe(user_word, evidence):
    if evidence is None:
        return f"{user_word.meaning.origin.content!r}: no evidence"
    return (
        f"{user_word.meaning.origin.content!r} -> {user_word.meaning.translation.content!r}"
        f"  P={evidence.p_known:.2f}"
        f"  clean={evidence.clean_encounters} lookups={evidence.lookups}"
        f"  rank={user_word.meaning.origin.rank}"
    )


def _log_changes(user, language, changed):
    closed = opened = 0
    for user_word, evidence in changed:
        if user_word.known_from_reading:
            closed += 1
            verb = "gated  "
        else:
            opened += 1
            verb = "ungated"
        print(f"user {user.id} {language.code} {verb} {describe(user_word, evidence)}")
    return closed, opened


def _log_all_excluded(user, language):
    excluded = _excluded_words_for_language(user, language)
    print(f"user {user.id} {language.code}: {len(excluded)} words gated in total")
    for uw in sorted(excluded, key=lambda uw: -(uw.reading_log_odds or 0.0)):
        p_str = (
            f"{p_known(uw.reading_log_odds):.2f}"
            if uw.reading_log_odds is not None
            else "n/a"
        )
        print(
            f"    {uw.meaning.origin.content!r:20}"
            f" P={p_str} rank={uw.meaning.origin.rank}"
        )


def main(user_ids, dry_run, show_all):
    total_closed = total_opened = 0
    for user_id in user_ids:
        user = User.find_by_id(user_id)
        if user is None:
            print(f"user {user_id}: not found, skipping")
            continue

        for language in languages_with_words(user):
            changed = update_reading_evidence(db.session, user, language)
            closed, opened = _log_changes(user, language, changed)
            total_closed += closed
            total_opened += opened
            if show_all:
                _log_all_excluded(user, language)

        if dry_run:
            db.session.rollback()
        else:
            db.session.commit()

    print(
        f"{len(user_ids)} users; {total_closed} words gated, {total_opened} ungated"
        f" (gate at P(known) >= {GATE_P_KNOWN})" + (" -- DRY RUN" if dry_run else "")
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--days", type=int, default=2, help="learners active in the last N days")
    parser.add_argument("--user", type=int, help="only this user id")
    parser.add_argument("--dry-run", action="store_true", help="compute and print, write nothing")
    parser.add_argument("--show-all", action="store_true", help="list every gated word, not only changes")
    args = parser.parse_args()

    ids = [args.user] if args.user else active_user_ids(args.days)
    main(ids, args.dry_run, args.show_all)
