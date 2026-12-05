#!/usr/bin/env python
"""
Put the words A0 lessons taught on the footing the lessons now give them, in
two steps, per learner:

1. The study choice the lessons made for the learner is taken back. Up to
   api#1047, add_word_to_study chose StudyChoice.STUDY for a lesson's words,
   which lifted the quality checks, and whole sentences went into practice.
   Each such word is judged again; one that now fails a check (too many
   words, too short, ...) leaves practice.

2. The fit lesson words left waiting at the learner's "max words to practice"
   are scheduled, newest first, up to that limit and no further. From about
   28 Nov 2026 every A0 learner's 20 slots were full, so their lesson words
   were added but never came up in exercises. The rest keep waiting; the
   usual scheduling takes them as words are learned.

A word counts as the lesson's when an "audio_lesson" interaction put it on
the list and the learner never typed it in (is_user_added, "manual_addition").
A "+" the learner pressed on a lesson word is not recorded, so it is taken
back as well; rare, and the learner can press it again.

FourLevelsPerWord.find_or_create still has the last word in step 2: it
validates the translation first (an LLM call for a word not yet validated)
and declines duplicate meanings.

Usage (dry run lists what would change; --apply changes it):
    python -m tools.backfill_schedule_a0_lesson_words [--apply]
"""

import argparse
from collections import defaultdict

from zeeguu.api.app import create_app_for_scripts
from zeeguu.core.model import db

app = create_app_for_scripts()
app.app_context().push()

from zeeguu.core.bookmark_quality.fit_for_study import fit_given, unfit_reason
from zeeguu.core.model import UserPreference
from zeeguu.core.model.study_choice import StudyChoice
from zeeguu.core.model.user_word import UserWord
from zeeguu.core.model.user_word_interaction_history import UserWordInteractionHistory
from zeeguu.core.word_scheduling import BasicSRSchedule
from zeeguu.core.word_scheduling.basicSR.four_levels_per_word import FourLevelsPerWord


def _with_interaction(interaction_type):
    return (
        db.session.query(UserWordInteractionHistory.user_word_id)
        .filter(UserWordInteractionHistory.interaction_type == interaction_type)
        .distinct()
    )


def lesson_words():
    """The user words a lesson put on the list and the learner never typed
    in, by user, newest first."""
    words = (
        UserWord.query.filter(UserWord.id.in_(_with_interaction(UserWordInteractionHistory.AUDIO_LESSON)))
        .filter(~UserWord.id.in_(_with_interaction(UserWordInteractionHistory.MANUAL_ADDITION)))
        .filter(UserWord.is_user_added.isnot(True))
        .order_by(UserWord.user_id, UserWord.id.desc())
        .all()
    )
    per_user = defaultdict(list)
    for user_word in words:
        per_user[user_word.user].append(user_word)
    return per_user


def fit_without_the_lessons_choice(user_word):
    """Pure: what fit_for_study becomes once the lesson's STUDY is taken back."""
    if user_word.study_choice != StudyChoice.STUDY:
        return user_word.fit_for_study
    return fit_given(None, unfit_reason(user_word))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="change the words (default: dry run)")
    args = parser.parse_args()

    totals = defaultdict(int)
    for user, words in lesson_words().items():
        limit = UserPreference.get_max_words_to_schedule(user)
        in_practice = BasicSRSchedule.scheduled_user_words_count(user, user.learned_language)

        # Step 1: take back the lesson's choice.
        leaving = []
        for user_word in words:
            if user_word.study_choice != StudyChoice.STUDY:
                continue
            fit_now = fit_without_the_lessons_choice(user_word)
            if not fit_now:
                leaving.append(user_word)
                if BasicSRSchedule.find(user_word):
                    in_practice -= 1
            if args.apply:
                user_word.study_choice = None
                user_word.update_fit_for_study(db.session)  # clears the schedule of a word now unfit
                db.session.commit()
            totals["choice taken back"] += 1
        totals["now unfit"] += len(leaving)

        # Step 2: schedule waiting fit words, newest first, up to the limit.
        waiting = [
            uw for uw in words
            if uw.meaning.origin.language_id == user.learned_language_id  # the limit counts that language
            and fit_without_the_lessons_choice(uw)
            and not uw.is_learned()
            and uw.study_choice not in (StudyChoice.SKIP, StudyChoice.KNOWN)
            and not BasicSRSchedule.find(uw)
        ]
        room = max(limit - in_practice, 0)
        to_schedule = waiting[:room]

        print(
            f"user {user.id}: limit {limit}, {in_practice} in practice after step 1; "
            f"{len(leaving)} now unfit, {len(waiting)} waiting, {len(to_schedule)} to schedule"
        )
        if leaving:
            print("  unfit: " + ", ".join(uw.meaning.origin.content for uw in leaving))
        if to_schedule:
            print("  schedule: " + ", ".join(uw.meaning.origin.content for uw in to_schedule))

        if not args.apply:
            continue
        for user_word in to_schedule:
            try:
                if FourLevelsPerWord.find_or_create(db.session, user_word) is None:
                    totals["declined"] += 1
                    print(f"  declined: '{user_word.meaning.origin.content}'")
                else:
                    totals["scheduled"] += 1
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                totals["failed"] += 1
                print(f"  failed: '{user_word.meaning.origin.content}': {e}")

    print(dict(totals))
    if not args.apply:
        print("dry run; --apply to change them")


if __name__ == "__main__":
    main()
