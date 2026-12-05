"""
Which way a user word is practiced (#1043), and who decided it.

- SAY: recognition and production, all four levels, as every word always was.
- UNDERSTAND: recognition only. The word stops at the top recognition level
  (UNDERSTAND_TOP_LEVEL) and counts as learned there: the level-4 exercises
  are the production ones (ExerciseSource.PRODUCTION).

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


# The top level with no production exercise: the web's level-4 exercises are
# exactly ExerciseSource.PRODUCTION; levels 1-3 show or play the learned word
# (or offer it among options) and never ask the learner to come up with it.
UNDERSTAND_TOP_LEVEL = 3
