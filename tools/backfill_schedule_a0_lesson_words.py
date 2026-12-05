#!/usr/bin/env python
"""
Schedule the words A0 lessons taught that were left waiting at the learner's
"max words to practice" (20 by default): from about 28 Nov 2026 every A0
learner's 20 slots were full, so their lesson words were added but never came
up in exercises. add_word_to_study now schedules lesson words past the limit;
this does the same for the ones added before.

A one-off. A word is taken when an "audio_lesson" interaction put it on the
list, it is chosen for study, fit for study, not learned, and has no schedule.
FourLevelsPerWord.find_or_create still has the last word: it validates the
translation first (an LLM call for a word not yet validated) and declines
unfit words and duplicate meanings.

Usage (dry run lists the words; --apply schedules them):
    python -m tools.backfill_schedule_a0_lesson_words [--apply]
"""

import argparse
from collections import defaultdict

from zeeguu.api.app import create_app_for_scripts
from zeeguu.core.model import db

app = create_app_for_scripts()
app.app_context().push()

from zeeguu.core.model.study_choice import StudyChoice
from zeeguu.core.model.user_word import UserWord
from zeeguu.core.model.user_word_interaction_history import UserWordInteractionHistory
from zeeguu.core.word_scheduling import BasicSRSchedule
from zeeguu.core.word_scheduling.basicSR.four_levels_per_word import FourLevelsPerWord


def waiting_lesson_words():
    taught_by_a_lesson = (
        db.session.query(UserWordInteractionHistory.user_word_id)
        .filter(UserWordInteractionHistory.interaction_type == UserWordInteractionHistory.AUDIO_LESSON)
        .distinct()
    )
    return (
        UserWord.query.outerjoin(BasicSRSchedule, BasicSRSchedule.user_word_id == UserWord.id)
        .filter(UserWord.id.in_(taught_by_a_lesson))
        .filter(BasicSRSchedule.id == None)
        .filter(UserWord.study_choice == StudyChoice.STUDY)
        .filter(UserWord.fit_for_study == 1)
        .filter(UserWord.learned_time == None)
        .order_by(UserWord.user_id, UserWord.id)
        .all()
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="schedule the words (default: dry run)")
    args = parser.parse_args()

    words = waiting_lesson_words()
    per_user = defaultdict(list)
    for user_word in words:
        per_user[user_word.user_id].append(user_word)

    for user_id, user_words in per_user.items():
        print(f"user {user_id}: {len(user_words)} waiting: "
              + ", ".join(uw.meaning.origin.content for uw in user_words))
    print(f"{len(words)} words for {len(per_user)} users")

    if not args.apply:
        print("dry run; --apply to schedule them")
        return

    scheduled = declined = 0
    for user_word in words:
        try:
            if FourLevelsPerWord.find_or_create(db.session, user_word) is None:
                declined += 1
                print(f"  declined: user {user_word.user_id} '{user_word.meaning.origin.content}'")
            else:
                scheduled += 1
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            declined += 1
            print(f"  failed: user {user_word.user_id} '{user_word.meaning.origin.content}': {e}")
    print(f"scheduled {scheduled}, declined or failed {declined}")


if __name__ == "__main__":
    main()
