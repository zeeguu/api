"""
The practice style as three choices, each between two things that can both
be on (at least one of each two):

    where      sentences: the word inside an example sentence
               words:     the word on its own (matching, flashcards)
    direction  understand: see the learned word, find its meaning
               produce:    see the meaning, find the learned word
    answer     tap:  choose from options, or flip a card and grade yourself
               type: write the answer

App builds from before the grid (up to app 1.3.x, Nov 2026) read and write
exercise_families + flashcard_self_grade instead, and refuse a family name
they do not know. to_families and from_families translate between the two.
Two things the families cannot say are lost on the way to the old app: the
direction of sentence exercises (it shows sentences both ways), and tapping
and typing both on with words alone (its flashcards are either flipped or
typed; it types them).

TRANSITION SCAFFOLDING, to remove once app builds up to 1.3.23 are no longer
in use (old builds stay installed long after a newer release ships, so check
usage, or force an update; don't remove just because 1.3.25 is out):
  - to_families, from_families and the family constants below
  - endpoints/user_preferences.py: _keep_practice_grid_and_families_in_step
  - model/user_preference.py: drop_practice_grid, the families fallback in
    practices_production, the from_families fallback in all_for_user
  - web: deriving the grid from exercise_families when practice_grid is absent
Before removing, backfill a practice_grid row for every user who has only
families, or they fall back to the default grid.
"""

from dataclasses import dataclass

SENTENCES = "sentences"
WORDS = "words"
UNDERSTAND = "understand"
PRODUCE = "produce"
TAP = "tap"
TYPE = "type"
CHOICES = (SENTENCES, WORDS, UNDERSTAND, PRODUCE, TAP, TYPE)

# The exercise families of the older builds (UserPreference.EXERCISE_FAMILY_CHOICES)
MULTIPLE_CHOICE = "multiple_choice"
TYPING = "typing"
FLASHCARDS_MEANING = "flashcards_meaning"
FLASHCARDS_WORD = "flashcards_word"
FAMILIES = (MULTIPLE_CHOICE, TYPING, FLASHCARDS_MEANING, FLASHCARDS_WORD)


@dataclass(frozen=True)
class PracticeGrid:
    sentences: bool = True  # exercises with the word in an example sentence
    words: bool = True  # the word on its own: matching and flashcards
    understand: bool = True  # learned language -> meaning
    produce: bool = True  # meaning -> learned language
    tap: bool = True  # options to choose from, cards to flip
    type: bool = True  # typed answers

    @classmethod
    def parse(cls, value):
        """The grid in a comma-separated list of CHOICES, or None when the
        list names an unknown choice or leaves both of a pair off."""
        if not isinstance(value, str):
            return None
        tokens = {token.strip() for token in value.split(",") if token.strip()}
        if not tokens or not tokens <= set(CHOICES):
            return None
        grid = cls(*(choice in tokens for choice in CHOICES))
        if not grid._has_one_of_each_pair():
            return None
        return grid

    def serialize(self):
        return ",".join(choice for choice in CHOICES if getattr(self, choice))

    def _has_one_of_each_pair(self):
        return (
            (self.sentences or self.words)
            and (self.understand or self.produce)
            and (self.tap or self.type)
        )

    def practices_production(self):
        """Whether a production exercise (ExerciseSource.PRODUCTION) can come
        up: cloze and spelling are typed sentences; the "How do you say ...?"
        card and recall are the word on its own, flipped or typed."""
        return self.produce and (self.type or self.words)

    def to_families(self):
        """(exercise_families, flashcard_self_grade) for the older builds: the
        closest they can show. Never empty: every grid has sentences or
        words, and each of those yields a family."""
        families = []
        if self.sentences and self.tap:
            families.append(MULTIPLE_CHOICE)
        if self.sentences and self.type:
            families.append(TYPING)
        if self.words and self.understand:
            families.append(FLASHCARDS_MEANING)
        if self.words and self.produce:
            families.append(FLASHCARDS_WORD)
        return ",".join(families), not self.type

    @classmethod
    def from_families(cls, families, self_grade):
        """The grid an older build's choice amounts to. Sentence exercises
        there went both ways, so with sentences on both directions are on."""
        chosen = set(families.split(",")) if families else set(FAMILIES)
        sentences = bool(chosen & {MULTIPLE_CHOICE, TYPING})
        words = bool(chosen & {FLASHCARDS_MEANING, FLASHCARDS_WORD})
        return cls(
            sentences=sentences,
            words=words,
            understand=sentences or FLASHCARDS_MEANING in chosen,
            produce=sentences or FLASHCARDS_WORD in chosen,
            tap=MULTIPLE_CHOICE in chosen or (words and self_grade),
            type=TYPING in chosen or (words and not self_grade),
        )
