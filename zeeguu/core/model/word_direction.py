"""
Which way a user word is practiced (#1043), and who decided it.

- SAY: recognition and production, all four levels, as every word always was.
- UNDERSTAND: recognition only. The word stops at the top recognition level
  (four_levels_per_word.TOP_RECOGNITION_LEVEL) and counts as learned there:
  the level-4 exercises are the production ones (ExerciseSource.PRODUCTION).

user_word.direction NULL means SAY: a word nobody decided about.

Who decided it, strongest last:
- LESSON: an A0 audio lesson. A word only in the other person's lines is to
  understand; a word the learner says, in any lesson, is to say, and a later
  lesson never makes it "to understand" again.
- CHECK: an automatic check when the word is added (not yet written).
- LEARNER: the learner switched it (not yet in the apps). Lessons and checks
  never change it afterwards.
"""


class Direction:
    SAY = "say"
    UNDERSTAND = "understand"

    ALL = (SAY, UNDERSTAND)


class DirectionSource:
    LESSON = "lesson"
    CHECK = "check"
    LEARNER = "learner"

    ALL = (LESSON, CHECK, LEARNER)

