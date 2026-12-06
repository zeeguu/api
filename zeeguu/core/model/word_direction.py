"""
Which way a user word is practiced (#1043), and who decided it.

- PRODUCE: recognition and production, all four levels, as every word always
  was.
- UNDERSTAND: recognition only. The word stops at the top recognition level
  (four_levels_per_word.TOP_RECOGNITION_LEVEL) and counts as learned there:
  the level-4 exercises are the production ones (ExerciseSource.PRODUCTION).

user_word.direction NULL means PRODUCE: a word nobody decided about.

Who decided it:
- AUDIO_LESSON_A0: an A0 audio lesson. A word only in the other person's
  lines is to understand; a word the learner says, in any lesson, is to
  produce, and a later lesson never makes it "to understand" again.
- LLM_CHECK: a check when the word is added (not yet written).
A choice of the learner is not supported yet; when it is, it gets its own
source, and nothing else changes it afterwards (see UserWord.set_direction).
"""


class Direction:
    PRODUCE = "produce"
    UNDERSTAND = "understand"

    ALL = (PRODUCE, UNDERSTAND)


class DirectionSource:
    AUDIO_LESSON_A0 = "audio_lesson_a0"
    LLM_CHECK = "llm_check"

    ALL = (AUDIO_LESSON_A0, LLM_CHECK)
