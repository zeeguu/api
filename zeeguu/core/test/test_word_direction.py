"""
Words only to understand (#1043): an A0 lesson word that only the other person
says is practiced in recognition only, stops at the top recognition level and
counts as learned there. See zeeguu/core/model/word_direction.py.

Offline: the lesson's model call is replaced by the words it would return.
"""

from datetime import datetime, timedelta

import pytest

from zeeguu.core.audio_lessons import lesson_words
from zeeguu.core.model import db
from zeeguu.core.model.audio_lesson_dialogue import AudioLessonDialogue
from zeeguu.core.model.language import Language
from zeeguu.core.model.meaning import Meaning
from zeeguu.core.model.user_word import UserWord
from zeeguu.core.model.word_direction import Direction, DirectionSource
from zeeguu.core.test.model_test_mixin import ModelTestMixIn
from zeeguu.core.test.rules.bookmark_rule import BookmarkRule
from zeeguu.core.test.rules.exercise_rule import ExerciseRule
from zeeguu.core.test.rules.exercise_session_rule import ExerciseSessionRule
from zeeguu.core.test.rules.outcome_rule import OutcomeRule
from zeeguu.core.test.rules.scheduler_rule import SchedulerRule
from zeeguu.core.test.rules.user_rule import UserRule
from zeeguu.core.word_scheduling import BasicSRSchedule
from zeeguu.core.word_scheduling.basicSR.four_levels_per_word import TOP_RECOGNITION_LEVEL

# Up to three words: a longer line is "too many words", added but not studied
# (A0 lesson words make no study choice for the learner).
# As `script` stores it: the roles already relabeled as voices. The learner is
# the Man; the Woman is the waiter.
CAFE = "\n".join(
    [
        "Teacher: The waiter tells you the price. First she asks a question.",
        "Woman: Hvad koster det? [slow]",
        "Woman: Hvad koster det? [1 seconds]",
        "Teacher: Now ask for a coffee.",
        "Man: En kaffe, tak. [slow]",
        "Man: En kaffe, tak. [2 seconds]",
        "Woman: Værsgo.",
    ]
)
# A later lesson where the learner asks it himself
LATER = "\n".join(
    [
        "Teacher: Ask the shopkeeper what it costs.",
        "Man: Hvad koster det? [slow]",
        "Woman: En kaffe, tak.",
    ]
)

WAITERS_LINE = ("Hvad koster det?", "What does it cost?", "Hvad koster det?")
KAFFE = ("kaffe", "coffee", "En kaffe, tak.")

ONE_DAY_LATER = timedelta(days=1, seconds=1)
PRODUCTION = "Flashcard_L2W_from_L1W"  # "How do you say ...?"
RECOGNITION = "Listen_L2W_choose_L1W"  # what A0 sessions use for every word


class WordDirectionTest(ModelTestMixIn):
    def setUp(self):
        super().setUp()
        self.user = UserRule().user
        self.da = Language.find_or_create("da")
        self.en = Language.find_or_create("en")
        self.monkeypatch = pytest.MonkeyPatch()

    def tearDown(self):
        self.monkeypatch.undo()
        super().tearDown()

    def _dialogue(self, script, learner="man"):
        dialogue = AudioLessonDialogue(
            script, "café", "situation", self.da, teacher_language=self.en, builds_on_history=True
        )
        dialogue.learner_character = learner
        db.session.add(dialogue)
        db.session.commit()
        return dialogue

    def _lesson_teaches(self, dialogue, words):
        self.monkeypatch.setattr(lesson_words, "words_taught", lambda d: words)
        return lesson_words.schedule_words_from_lesson(db.session, self.user, dialogue)

    def _user_words(self):
        return {uw.meaning.origin.content: uw for uw in UserWord.query.filter_by(user=self.user).all()}

    # ---- which way the lesson taught it -------------------------------------

    def test_the_script_tells_who_says_a_word(self):
        cafe = self._dialogue(CAFE)
        assert lesson_words.direction_in(cafe, "Hvad koster det?") == Direction.UNDERSTAND
        assert lesson_words.direction_in(cafe, "værsgo") == Direction.UNDERSTAND
        assert lesson_words.direction_in(cafe, "kaffe") == Direction.PRODUCE
        assert lesson_words.direction_in(cafe, "en kaffe") == Direction.PRODUCE
        # in no line of either person: as every word was until now
        assert lesson_words.direction_in(cafe, "hej") == Direction.PRODUCE

    def test_without_a_learner_voice_every_word_is_to_produce(self):
        assert lesson_words.direction_in(self._dialogue(CAFE, learner=None), "værsgo") == Direction.PRODUCE

    def test_a_word_only_in_the_other_persons_lines_is_to_understand(self):
        assert self._lesson_teaches(self._dialogue(CAFE), [WAITERS_LINE, KAFFE]) == 2

        words = self._user_words()
        waiter = words["Hvad koster det?"]
        assert (waiter.direction, waiter.direction_source) == (Direction.UNDERSTAND, DirectionSource.AUDIO_LESSON_A0)
        assert BasicSRSchedule.find(waiter)
        assert (words["kaffe"].direction, words["kaffe"].direction_source) == (Direction.PRODUCE, DirectionSource.AUDIO_LESSON_A0)

    def test_only_words_to_produce_go_past_the_learners_limit(self):
        # Since #1044 a lesson's words are scheduled past "max words to
        # practice"; words only to understand wait for a free slot instead.
        from zeeguu.core.model.user_preference import UserPreference

        UserPreference.set(db.session, self.user, UserPreference.MAX_WORDS_TO_SCHEDULE, "1")
        db.session.commit()
        assert self._lesson_teaches(self._dialogue(CAFE), [KAFFE, WAITERS_LINE, ("værsgo", "here you are", "Værsgo.")]) == 1

        words = self._user_words()
        assert set(words) == {"kaffe", "Hvad koster det?", "værsgo"}
        assert BasicSRSchedule.find(words["kaffe"])
        for waiting in (words["Hvad koster det?"], words["værsgo"]):
            assert waiting.is_to_understand() and waiting.fit_for_study
            assert not BasicSRSchedule.find(waiting)
        # ... and come up when there is room, as looked-up words do
        BasicSRSchedule.clear_user_word_schedule(db.session, words["kaffe"])
        db.session.commit()
        assert {uw.meaning.origin.content for uw in BasicSRSchedule.user_words_not_scheduled(self.user, 5, self.da.id)} >= {
            "Hvad koster det?",
            "værsgo",
        }

    def test_below_the_limit_words_to_understand_are_scheduled_right_away(self):
        assert self._lesson_teaches(self._dialogue(CAFE), [WAITERS_LINE]) == 1
        assert BasicSRSchedule.find(self._user_words()["Hvad koster det?"])

    def test_a_later_lesson_where_the_learner_says_it_makes_it_to_produce(self):
        self._lesson_teaches(self._dialogue(CAFE), [WAITERS_LINE])
        assert self._user_words()["Hvad koster det?"].is_to_understand()

        self._lesson_teaches(self._dialogue(LATER), [WAITERS_LINE])
        assert self._user_words()["Hvad koster det?"].direction == Direction.PRODUCE

    def test_to_produce_is_never_taken_back_by_a_later_lesson(self):
        later = self._dialogue(LATER)
        self._lesson_teaches(later, [("kaffe", "coffee", "En kaffe, tak.")])  # the Woman says it there
        assert self._user_words()["kaffe"].is_to_understand()

        self._lesson_teaches(self._dialogue(CAFE), [KAFFE])  # the learner says it
        assert self._user_words()["kaffe"].direction == Direction.PRODUCE

        self._lesson_teaches(later, [KAFFE])  # only the Woman again
        assert self._user_words()["kaffe"].direction == Direction.PRODUCE

    def test_a_check_never_turns_to_produce_back_into_to_understand(self):
        self._lesson_teaches(self._dialogue(CAFE), [WAITERS_LINE, KAFFE])
        words = self._user_words()
        assert not words["kaffe"].set_direction(db.session, Direction.UNDERSTAND, DirectionSource.LLM_CHECK)
        assert (words["kaffe"].direction, words["kaffe"].direction_source) == (
            Direction.PRODUCE,
            DirectionSource.AUDIO_LESSON_A0,
        )
        # the other way round is allowed
        assert words["Hvad koster det?"].set_direction(db.session, Direction.PRODUCE, DirectionSource.LLM_CHECK)

    def test_a_word_the_learner_typed_in_is_not_made_to_understand_by_a_lesson(self):
        from zeeguu.core.bookmark_operations.add_word_to_study import add_word_to_study

        add_word_to_study(db.session, self.user, "værsgo", "here you are", "da", "en", "Værsgo.")
        self._lesson_teaches(self._dialogue(CAFE), [("værsgo", "here you are", "Værsgo.")])
        assert self._user_words()["værsgo"].direction is None

    def test_a_word_looked_up_in_an_article_is_not_made_to_understand_by_a_lesson(self):
        # Looked up, never scheduled nor chosen: the lesson schedules it, but a
        # word the learner already had is never made to understand.
        meaning = Meaning.find_or_create(db.session, WAITERS_LINE[0], "da", WAITERS_LINE[1], "en")
        UserWord.find_or_create(db.session, self.user, meaning)
        db.session.commit()

        assert self._lesson_teaches(self._dialogue(CAFE), [WAITERS_LINE]) == 1
        waiter = self._user_words()["Hvad koster det?"]
        assert BasicSRSchedule.find(waiter)
        assert waiter.direction is None and not waiter.is_to_understand()

    # ---- the direction moves with the word -----------------------------------

    def _pair(self, old_direction, new_direction):
        words = []
        for origin, direction in (("værsgo", old_direction), ("værsågod", new_direction)):
            user_word = UserWord.find_or_create(
                db.session, self.user, Meaning.find_or_create(db.session, origin, "da", "here you are", "en")
            )
            if direction:
                user_word.set_direction(db.session, direction, DirectionSource.AUDIO_LESSON_A0)
            words.append(user_word)
        db.session.commit()
        return words

    def test_a_word_moved_to_another_meaning_stays_to_understand(self):
        # The validator's fix (validation_service._migrate_user_word_to_meaning),
        # the learner's edit (update_bookmark) and scheduling a waiting word all
        # go through preserve_learning_progress.
        from zeeguu.core.bookmark_operations.update_bookmark import preserve_learning_progress

        old, new = self._pair(Direction.UNDERSTAND, None)
        old.fit_for_study = False  # waiting, never practiced: still carried over
        preserve_learning_progress(db.session, old, new)
        assert (new.direction, new.direction_source) == (Direction.UNDERSTAND, DirectionSource.AUDIO_LESSON_A0)

    def test_a_word_to_understand_moved_onto_one_the_learner_had_leaves_it_as_it_was(self):
        # The validator moves a lesson's "to understand" word onto a meaning
        # the learner looked up in an article (NULL direction): it stays NULL.
        from zeeguu.core.bookmark_operations.update_bookmark import preserve_learning_progress

        old, _ = self._pair(Direction.UNDERSTAND, None)
        looked_up = BookmarkRule(self.user).bookmark.user_word
        db.session.commit()
        assert looked_up.direction is None and looked_up.study_choice is None

        preserve_learning_progress(db.session, old, looked_up)
        assert (looked_up.direction, looked_up.direction_source) == (None, None)

    def test_moving_a_word_never_turns_to_produce_into_to_understand(self):
        from zeeguu.core.bookmark_operations.update_bookmark import preserve_learning_progress

        old, new = self._pair(Direction.UNDERSTAND, Direction.PRODUCE)
        preserve_learning_progress(db.session, old, new)
        assert new.direction == Direction.PRODUCE

        old, new = self._pair(None, Direction.UNDERSTAND)  # NULL is to produce
        preserve_learning_progress(db.session, old, new)
        assert not new.is_to_understand()

    # ---- above A0, nothing changes -----------------------------------------

    def test_words_not_from_a_lesson_have_no_direction_and_read_as_to_produce(self):
        from zeeguu.core.bookmark_operations.add_word_to_study import add_word_to_study

        _, typed, _ = add_word_to_study(
            db.session, self.user, "kaffe", "coffee", "da", "en", "En kaffe, tak.", direction=Direction.UNDERSTAND
        )
        assert typed.direction is None and not typed.is_to_understand()
        info = typed.as_dictionary(with_context_tokenized=False)
        assert info["direction"] == "produce" and info["direction_source"] is None

    def test_the_word_list_shows_to_understand(self):
        self._lesson_teaches(self._dialogue(CAFE), [WAITERS_LINE])
        info = self._user_words()["Hvad koster det?"].as_dictionary(with_context_tokenized=False)
        assert info["direction"] == Direction.UNDERSTAND
        assert info["direction_source"] == DirectionSource.AUDIO_LESSON_A0


class UnderstandSchedulingTest(ModelTestMixIn):
    """The learner practices production (the default practice style), so a
    word to produce is learned only by a production answer at level 4."""

    def setUp(self):
        super().setUp()
        self.user = UserRule().user
        self.user.is_dev = True  # fast progression: a clean answer moves up a level
        db.session.add(self.user)
        db.session.commit()

    def _word(self, direction=None):
        bookmark = BookmarkRule(self.user).bookmark
        bookmark.user_word.preferred_bookmark = bookmark
        bookmark.user_word.meaning.validated = Meaning.VALID
        if direction:
            bookmark.user_word.set_direction(db.session, direction, DirectionSource.AUDIO_LESSON_A0)
        db.session.commit()
        return bookmark

    def _answer(self, bookmark, date, source=RECOGNITION):
        exercise_session = ExerciseSessionRule(self.user).exerciseSession
        exercise = ExerciseRule(exercise_session, OutcomeRule().correct, date).exercise
        bookmark.user_word.report_exercise_outcome(
            db.session, source, exercise.outcome.outcome, exercise.solving_speed, exercise_session.id, "", time=date
        )
        return bookmark.user_word

    def test_a_word_to_understand_is_learned_at_the_top_recognition_level(self):
        from zeeguu.core.model.user_preference import UserPreference

        assert UserPreference.practices_production(self.user)
        bookmark = self._word(Direction.UNDERSTAND)
        day = datetime.now()
        levels = []
        for _ in range(TOP_RECOGNITION_LEVEL - 1):
            levels.append(self._answer(bookmark, day).level)
            day += ONE_DAY_LATER
        assert levels[-1] == TOP_RECOGNITION_LEVEL

        schedule = SchedulerRule(bookmark.user_word.get_scheduler(), bookmark.user_word, db.session).schedule
        assert schedule.is_about_to_be_learned()
        info = bookmark.user_word.as_dictionary(schedule=schedule, with_context_tokenized=False)
        assert info["is_about_to_be_learned"] is True
        assert info["learning_needs_production"] is False  # a recognition answer learns it

        user_word = self._answer(bookmark, day)
        assert user_word.is_learned()
        # it never got to level 4, the only level with production exercises
        assert max(levels + [user_word.level]) == TOP_RECOGNITION_LEVEL

    def test_a_word_to_understand_learns_slowly_too_without_fast_progression(self):
        self.user.is_dev = False
        db.session.add(self.user)
        db.session.commit()
        bookmark = self._word(Direction.UNDERSTAND)
        day = datetime.now()
        for _ in range(3 * TOP_RECOGNITION_LEVEL + 3):
            user_word = self._answer(bookmark, day)
            if user_word.is_learned():
                break
            assert user_word.level <= TOP_RECOGNITION_LEVEL
            day += timedelta(days=2, seconds=1)
        assert user_word.is_learned()

    def test_a_word_to_produce_still_goes_through_level_4(self):
        bookmark = self._word()  # no direction: as every word until now
        day = datetime.now()
        for _ in range(3):
            user_word = self._answer(bookmark, day)
            day += ONE_DAY_LATER
        assert user_word.level == 4

        user_word = self._answer(bookmark, day)  # recognizing it does not learn it
        assert not user_word.is_learned() and user_word.level == 4
        user_word = self._answer(bookmark, day + ONE_DAY_LATER, source=PRODUCTION)
        assert user_word.is_learned()


class LearnedReceptivelyOrProductivelyTest(UnderstandSchedulingTest):
    """learned_time_receptive: passed level 3. learned_time_productive: passed
    level 4 with a production answer. learned_time: done studying, at the
    top level for this word and learner."""

    def _learn(self, bookmark, source=RECOGNITION, answers=10):
        day = datetime.now()
        for _ in range(answers):
            user_word = self._answer(bookmark, day, source)
            if user_word.is_learned():
                break
            day += ONE_DAY_LATER
        return user_word, day

    def test_a_word_to_produce_is_learned_receptively_then_productively(self):
        bookmark = self._word()
        day = datetime.now()
        for _ in range(3):
            user_word = self._answer(bookmark, day)
            day += ONE_DAY_LATER
        assert user_word.level == 4
        assert user_word.learned_time_receptive is not None  # passed level 3
        assert user_word.learned_time_productive is None and not user_word.is_learned()
        receptive = user_word.learned_time_receptive

        user_word = self._answer(bookmark, day, source=PRODUCTION)
        assert user_word.is_learned()
        assert user_word.learned_time_productive == user_word.learned_time
        assert user_word.learned_time_receptive == receptive  # kept

    def test_a_word_to_understand_is_learned_receptively(self):
        user_word, _ = self._learn(self._word(Direction.UNDERSTAND))
        assert user_word.is_learned() and user_word.level == TOP_RECOGNITION_LEVEL
        assert user_word.learned_time_receptive == user_word.learned_time
        assert user_word.learned_time_productive is None

    def test_a_learner_who_practices_recognition_only_learns_at_level_3(self):
        from zeeguu.core.model.user_preference import UserPreference

        UserPreference.set(db.session, self.user, UserPreference.PRACTICE_GRID, "sentences,words,understand,tap,type")
        db.session.commit()
        assert not UserPreference.practices_production(self.user, self.user.learned_language)

        user_word, _ = self._learn(self._word())
        assert user_word.is_learned() and user_word.level == TOP_RECOGNITION_LEVEL
        assert user_word.learned_time_receptive == user_word.learned_time
        assert user_word.learned_time_productive is None

    def test_an_a0_learner_learns_words_by_listening(self):
        # A0 sessions give every word Listen_L2W_choose_L1W, whatever the
        # practice style: words used to reach level 4 and never be learned.
        from zeeguu.core.model.user_language import UserLanguage
        from zeeguu.core.model.user_preference import UserPreference

        user_language = UserLanguage.find_or_create(db.session, self.user, self.user.learned_language)
        user_language.cefr_level = 0
        db.session.add(user_language)
        db.session.commit()
        assert not UserPreference.practices_production(self.user)

        user_word, _ = self._learn(self._word())
        assert user_word.is_learned() and user_word.level == TOP_RECOGNITION_LEVEL
        assert user_word.learned_time_receptive == user_word.learned_time

    def test_an_a0_word_stuck_at_level_4_is_learned_by_the_next_listening_answer(self):
        from zeeguu.core.model.user_language import UserLanguage
        from zeeguu.core.word_scheduling.basicSR.four_levels_per_word import FourLevelsPerWord

        user_language = UserLanguage.find_or_create(db.session, self.user, self.user.learned_language)
        user_language.cefr_level = 0
        db.session.add(user_language)
        bookmark = self._word()
        schedule = FourLevelsPerWord.find_or_create(db.session, bookmark.user_word)
        bookmark.user_word.level = 4
        schedule.cooling_interval = FourLevelsPerWord.MAX_INTERVAL
        schedule.next_practice_time = datetime.now()
        db.session.add_all([bookmark.user_word, schedule])
        db.session.commit()

        user_word = self._answer(bookmark, datetime.now() + ONE_DAY_LATER)
        assert user_word.is_learned()
        assert user_word.learned_time_receptive == user_word.learned_time

    def test_a0_is_per_language(self):
        # A0 in Danish, B2 in French: French words still need production,
        # whichever language is active; Danish words are learned by listening.
        from zeeguu.core.model.user_language import UserLanguage
        from zeeguu.core.model.user_preference import UserPreference
        from zeeguu.core.word_scheduling.basicSR.four_levels_per_word import MAX_LEVEL, FourLevelsPerWord

        da, fr = Language.find_or_create("da"), Language.find_or_create("fr")
        for language, level in ((da, 0), (fr, 4)):
            user_language = UserLanguage.find_or_create(db.session, self.user, language)
            user_language.cefr_level = level
            db.session.add(user_language)
        self.user.learned_language = fr
        french = self._word()
        self.user.learned_language = da
        danish = self._word()
        db.session.add(self.user)
        db.session.commit()
        assert french.user_word.meaning.origin.language == fr
        assert danish.user_word.meaning.origin.language == da

        for active in (da, fr, da):
            self.user.learned_language = active
            assert UserPreference.practices_production(self.user, fr)
            assert not UserPreference.practices_production(self.user, da)
            assert FourLevelsPerWord(french.user_word).top_level() == MAX_LEVEL
            assert FourLevelsPerWord(danish.user_word).top_level() == TOP_RECOGNITION_LEVEL

        self.user.learned_language = da  # Danish active, French word practiced
        day = datetime.now()
        for _ in range(4):
            user_word = self._answer(french, day)
            day += ONE_DAY_LATER
        assert user_word.level == 4 and not user_word.is_learned()  # waits for production


class LevelLookupsTest(UnderstandSchedulingTest):
    """A word list asks for the learner's level once per language, also when
    the learner has none."""

    def _count_level_lookups(self):
        from zeeguu.core.model.user import User

        calls = []
        original = User.level
        self.monkeypatch = pytest.MonkeyPatch()
        self.monkeypatch.setattr(User, "level", lambda user, language: calls.append(language) or original(user, language))
        return calls

    def tearDown(self):
        if getattr(self, "monkeypatch", None):
            self.monkeypatch.undo()
        super().tearDown()

    def test_no_level_is_not_looked_up_again(self):
        from zeeguu.core.model.user_preference import UserPreference

        assert self.user.level(self.user.learned_language) is None
        calls = self._count_level_lookups()
        assert UserPreference.practices_production(self.user, self.user.learned_language, None)
        assert calls == []
        UserPreference.practices_production(self.user, self.user.learned_language)  # not given: looked up
        assert len(calls) == 1

    def test_a_word_list_looks_the_level_up_once_and_each_word_its_top_level_once(self):
        from zeeguu.core.word_scheduling.basicSR.four_levels_per_word import FourLevelsPerWord

        words = [self._word().user_word for _ in range(3)]
        schedules = [FourLevelsPerWord.find_or_create(db.session, w) for w in words]
        db.session.commit()
        calls = self._count_level_lookups()
        top_levels = []
        original = FourLevelsPerWord.top_level
        self.monkeypatch.setattr(
            FourLevelsPerWord, "top_level", lambda schedule, *a: top_levels.append(schedule) or original(schedule, *a)
        )

        levels = {}
        for word, schedule in zip(words, schedules):
            word.as_dictionary(schedule=schedule, with_context_tokenized=False, learner_level=word.learner_level(levels))
        assert len(calls) == 1  # no level, asked for once
        assert len(top_levels) == len(words)


class UserLevelTest(ModelTestMixIn):
    def test_level_says_a0_where_texts_read_it_as_a1(self):
        from zeeguu.core.model.user_language import UserLanguage

        user = UserRule().user
        da, fr = Language.find_or_create("da"), Language.find_or_create("fr")
        user_language = UserLanguage.find_or_create(db.session, user, da)
        user_language.cefr_level = 0
        db.session.add(user_language)
        db.session.commit()

        assert user.level(da) == "A0"
        assert user.level(fr) is None  # no level set for it

        # Example sentences are written and picked at A0
        from zeeguu.core.exercises.example_contexts import learner_example_level, max_exercise_sentence_words

        assert learner_example_level(user, da) == "A0"
        assert max_exercise_sentence_words("A0") == max_exercise_sentence_words("A1")

        # Articles stay at A1..C2: what an A0 learner reads, gets simplified
        # to, or is shared at, is A1
        from zeeguu.api.endpoints.article import _resolve_target_cefr_level
        from zeeguu.api.endpoints.article_upload import _user_cefr_level
        from zeeguu.core.model.shared_article import SharedArticle
        from zeeguu.core.model.user_article import reading_level

        user.learned_language = da
        assert reading_level(user) == "A1"
        assert _resolve_target_cefr_level(user, da, "da") == "A1"
        assert _user_cefr_level(user) == "A1"
        assert SharedArticle.compute_delivery_language(user) == (da, "A1")


class A0ExamplesTest(ModelTestMixIn):
    def test_an_a0_learner_gets_a0_examples_only_and_their_lesson_lines_stay_good(self):
        from zeeguu.core.exercises.example_contexts import _rank, only_usable_examples
        from zeeguu.core.model.example_sentence import ExampleSentence

        assert _rank("A0") < _rank("A1")
        query = only_usable_examples(ExampleSentence.query, "A0")
        sql = str(query.statement.compile(compile_kwargs={"literal_binds": True}))
        assert "'A0'" in sql and "'A1'" not in sql
        sql_a1 = str(only_usable_examples(ExampleSentence.query, "A1").statement.compile(compile_kwargs={"literal_binds": True}))
        assert "'A0'" in sql_a1 and "'A1'" in sql_a1 and "'A2'" not in sql_a1
