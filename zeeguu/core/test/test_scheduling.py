from zeeguu.core.test.model_test_mixin import ModelTestMixIn
from zeeguu.core.test.rules.bookmark_rule import BookmarkRule
from zeeguu.core.test.rules.exercise_rule import ExerciseRule
from zeeguu.core.test.rules.exercise_session_rule import ExerciseSessionRule
from zeeguu.core.test.rules.outcome_rule import OutcomeRule
from zeeguu.core.test.rules.user_rule import UserRule
from zeeguu.core.test.rules.scheduler_rule import SchedulerRule
from zeeguu.core.model.user import User

from zeeguu.core.model.db import db
from datetime import datetime, timedelta

from zeeguu.core.word_scheduling import ONE_DAY

db_session = db.session

ONE_DAY_LATER = timedelta(days=1, seconds=1)
ONE_SECOND_LATER = timedelta(days=0, seconds=1)
TWO_DAYS_LATER = timedelta(days=2, seconds=1)
FOUR_DAYS_LATER = timedelta(days=4, seconds=1)
EIGHT_DAYS_LATER = timedelta(days=8, seconds=1)

ONE_DAY_COOLING = ONE_DAY
TWO_DAYS_COOLING = 2 * ONE_DAY
FOUR_DAYS_COOLING = 4 * ONE_DAY
EIGHT_DAYS_COOLING = 8 * ONE_DAY


def _noon_today():
    # A fixed time of day: the scheduler ignores an answer if the word is not
    # due by the end of that calendar day (there_was_no_need_for_practice_on_date),
    # and a level-up sets the next practice 30 minutes ahead. Starting from
    # datetime.now() made these tests fail whenever CI ran after 23:30.
    return datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)


PRODUCTION_SOURCE = "Flashcard_L2W_from_L1W"

class SchedulerTest(ModelTestMixIn):
    """
    Scheduler tests using class-level setup to share user.
    Each test creates its own bookmarks as needed.
    """

    @classmethod
    def setUpClass(cls):
        """Create shared user once for all tests."""
        from zeeguu.core.test.conftest import get_shared_app, get_mock, init_fixtures_once

        cls.app = get_shared_app()
        get_mock()

        with cls.app.app_context():
            init_fixtures_once()

            cls.user_rule = UserRule()
            # an account from before the fast-progression A/B, so these tests
            # see the scheduler every learner had before (and the control arm)
            cls.user_rule.user.created_at = datetime(2026, 1, 1)
            db_session.add(cls.user_rule.user)
            db_session.commit()
            cls._user_id = cls.user_rule.user.id

    @classmethod
    def tearDownClass(cls):
        """Clean up after all tests in this class."""
        from zeeguu.core.test.conftest import cleanup_tables

        with cls.app.app_context():
            db_session.close()
            cleanup_tables()

    def setUp(self):
        """Per-test setup - get fresh user reference."""
        from faker import Faker
        self.faker = Faker()
        self.four_levels_user = User.find_by_id(self._user_id)

    def tearDown(self):
        """Per-test teardown - don't clean tables, done in tearDownClass."""
        pass

    def run(self, result=None):
        """Run test within app context."""
        with self.app.app_context():
            super(ModelTestMixIn, self).run(result)

    # ================================================================================================================
    # Note: Helper functions are at the bottom of the class definition
    # ================================================================================================================

    def test_level_schedule_is_created(self):
        """
        Testing if FourLevelsSchedule creates the schedule once the bookmark is practiced.
        """

        bookmark = BookmarkRule(self.four_levels_user).bookmark

        schedule = self._new_schedule_after_exercise(
            bookmark, OutcomeRule().correct, _noon_today()
        )
        self.assert_schedule(schedule, 0, 1, ONE_DAY_COOLING, 1)

        bookmark_2 = BookmarkRule(self.four_levels_user).bookmark

        schedule = self._new_schedule_after_exercise(
            bookmark_2, OutcomeRule().wrong, _noon_today()
        )
        self.assert_schedule(schedule, 0, 1, 0, 0)

    def test_level_full_cycle(self):
        """
        Test the full progression through all the 4 levels with 2 intervals each.
        All values are hardset and asserted to ensure we catch any changes to the
        scheduler.
        """

        bookmark = BookmarkRule(self.four_levels_user).bookmark

        first_date = _noon_today()
        schedule = self._new_schedule_after_exercise(
            bookmark, OutcomeRule().correct, first_date
        )
        self.assert_schedule(schedule, 0, 1, ONE_DAY, 1)

        second_date = first_date + ONE_DAY_LATER
        schedule = self._new_schedule_after_exercise(
            bookmark, OutcomeRule().correct, second_date
        )
        self.assert_schedule(schedule, 0, 1, TWO_DAYS_COOLING, 2)

        third_date = second_date + TWO_DAYS_LATER
        schedule = self._new_schedule_after_exercise(
            bookmark, OutcomeRule().correct, third_date
        )
        self.assert_schedule(schedule, 0, 2, 0, 3)

        fourth_date = third_date + ONE_SECOND_LATER
        schedule = self._new_schedule_after_exercise(
            bookmark, OutcomeRule().correct, fourth_date
        )
        self.assert_schedule(schedule, 0, 2, ONE_DAY, 4)

        fifth_date = fourth_date + ONE_DAY_LATER
        schedule = self._new_schedule_after_exercise(
            bookmark, OutcomeRule().correct, fifth_date
        )
        self.assert_schedule(schedule, 0, 2, TWO_DAYS_COOLING, 5)

        sixth_date = fifth_date + TWO_DAYS_LATER
        schedule = self._new_schedule_after_exercise(
            bookmark, OutcomeRule().correct, sixth_date
        )
        self.assert_schedule(schedule, 0, 3, 0, 6)

        seventh_date = sixth_date + ONE_SECOND_LATER
        schedule = self._new_schedule_after_exercise(
            bookmark, OutcomeRule().correct, seventh_date
        )
        self.assert_schedule(schedule, 0, 3, ONE_DAY_COOLING, 7)

        eighth_date = seventh_date + ONE_DAY_LATER
        schedule = self._new_schedule_after_exercise(
            bookmark, OutcomeRule().correct, eighth_date
        )
        self.assert_schedule(schedule, 0, 3, TWO_DAYS_COOLING, 8)

        nineth_date = eighth_date + TWO_DAYS_LATER
        schedule = self._new_schedule_after_exercise(
            bookmark, OutcomeRule().correct, nineth_date
        )
        self.assert_schedule(schedule, 0, 4, 0, 9)

        tenth_date = nineth_date + ONE_SECOND_LATER
        schedule = self._new_schedule_after_exercise(
            bookmark, OutcomeRule().correct, tenth_date
        )
        self.assert_schedule(schedule, 0, 4, ONE_DAY_COOLING, 10)

        eleventh_date = tenth_date + ONE_DAY_LATER
        schedule = self._new_schedule_after_exercise(
            bookmark, OutcomeRule().correct, eleventh_date
        )
        self.assert_schedule(schedule, 0, 4, TWO_DAYS_COOLING, 11)

        twelth_date = eleventh_date + TWO_DAYS_LATER
        # learning the word takes a production answer ("How do you say ...?")
        schedule = self._new_schedule_after_exercise(
            bookmark, OutcomeRule().correct, twelth_date, source=PRODUCTION_SOURCE
        )

        # Should be learned!
        assert bookmark.user_word.learned_time is not None

    def test_level_two_correct_exercises_in_a_day(self):
        """
        When a user does the same bookmark with a positive outcome in a day,
        the scheduler should not update.
        """

        bookmark = BookmarkRule(self.four_levels_user).bookmark

        schedule = self._new_schedule_after_exercise(
            bookmark, OutcomeRule().correct, _noon_today()
        )
        self.assert_schedule(schedule, 0, 1, ONE_DAY_COOLING, 1)

        schedule = self._new_schedule_after_exercise(
            bookmark, OutcomeRule().correct, _noon_today()
        )

        self.assert_schedule(schedule, 0, 1, ONE_DAY_COOLING, 1)

    def test_level_wrong(self):
        """
        If a user gets the bookmark wrong they should go one interval down in the
        LevelSR.
        """

        bookmark = BookmarkRule(self.four_levels_user).bookmark

        first_date = _noon_today()
        schedule = self._new_schedule_after_exercise(
            bookmark, OutcomeRule().correct, first_date
        )
        self.assert_schedule(schedule, 0, 1, ONE_DAY_COOLING, 1)

        second_date = first_date + ONE_DAY_LATER
        schedule = self._new_schedule_after_exercise(
            bookmark, OutcomeRule().correct, second_date
        )
        self.assert_schedule(schedule, 0, 1, TWO_DAYS_COOLING, 2)

        third_date = second_date + TWO_DAYS_LATER
        schedule = self._new_schedule_after_exercise(
            bookmark, OutcomeRule().wrong, third_date
        )

        self.assert_schedule(schedule, 0, 1, ONE_DAY_COOLING, 0)
        fourth_date = third_date + ONE_DAY_LATER
        schedule = self._new_schedule_after_exercise(
            bookmark, OutcomeRule().correct, fourth_date
        )

        self.assert_schedule(schedule, 0, 1, TWO_DAYS_COOLING, 1)

    def test_level_doesnt_go_back_to_lower_level(self):
        """
        Test if when a user moves to a new level, they don't go down a level if
        they commit a mistake.
        """

        random_bookmark = BookmarkRule(self.four_levels_user).bookmark

        first_date = _noon_today()
        schedule = self._new_schedule_after_exercise(
            random_bookmark, OutcomeRule().correct, first_date
        )
        self.assert_schedule(schedule, 0, 1, ONE_DAY_COOLING, 1)

        second_date = first_date + ONE_DAY_LATER
        schedule = self._new_schedule_after_exercise(
            random_bookmark, OutcomeRule().correct, second_date
        )

        self.assert_schedule(schedule, 0, 1, TWO_DAYS_COOLING, 2)

        third_date = second_date + TWO_DAYS_LATER
        schedule = self._new_schedule_after_exercise(
            random_bookmark, OutcomeRule().correct, third_date
        )

        self.assert_schedule(schedule, 0, 2, 0, 3)

        fourth_date = third_date + ONE_SECOND_LATER
        schedule = self._new_schedule_after_exercise(
            random_bookmark, OutcomeRule().wrong, fourth_date
        )

        self.assert_schedule(schedule, 0, 2, 0, 0)

    def test_due_words_are_ordered_by_rank_then_cooling_interval(self):
        """
        Regression test for a dropped `order_by`.

        SQLAlchemy query methods return a NEW query; they do not mutate in
        place. `scheduled_words_due_today` / `scheduled_words_due_now` used to
        call `query.order_by(...)` and throw the result away, so due words came
        back in whatever order the database happened to produce.

        The intended order is: most frequent word first (lowest Phrase.rank,
        with unranked words last), then by descending cooling_interval so the
        words closest to being learned come first.
        """
        from zeeguu.core.word_scheduling.basicSR.basicSR import BasicSRSchedule

        # (rank, cooling_interval), deliberately created in an order that is
        # NOT the expected output order.
        specs = [
            (5000, ONE_DAY_COOLING),
            (10, ONE_DAY_COOLING),
            (None, ONE_DAY_COOLING),
            (10, TWO_DAYS_COOLING),
        ]

        created = []
        for rank, cooling_interval in specs:
            created.append(self._scheduled_due_word(rank, cooling_interval))
        db_session.commit()

        expected = [
            created[3].id,  # rank 10, warmest
            created[1].id,  # rank 10
            created[0].id,  # rank 5000
            created[2].id,  # unranked -> last
        ]

        for due_words in (
            BasicSRSchedule.scheduled_words_due_today(self.four_levels_user),
            BasicSRSchedule.scheduled_words_due_now(self.four_levels_user),
        ):
            actual = [uw.id for uw in due_words if uw.id in set(expected)]
            self.assertEqual(expected, actual)

    # ================================================================================================================
    # A few helper functions
    # ================================================================================================================
    def _scheduled_due_word(self, rank, cooling_interval):
        """Create a bookmark whose word is scheduled and already due, with a
        given Phrase.rank and cooling_interval. Returns the UserWord."""
        from zeeguu.core.word_scheduling.basicSR.four_levels_per_word import (
            FourLevelsPerWord,
        )

        bookmark = BookmarkRule(self.four_levels_user).bookmark
        user_word = bookmark.user_word
        user_word.fit_for_study = 1
        user_word.learned_time = None
        user_word.meaning.origin.rank = rank
        db_session.add(user_word)

        schedule = FourLevelsPerWord.find_or_create(db_session, user_word)
        schedule.cooling_interval = cooling_interval
        schedule.next_practice_time = datetime.now() - timedelta(days=1)
        db_session.add(schedule)

        return user_word

    def assert_schedule(
        self,
        schedule,
        expected_cycle,
        expected_level,
        expected_cooling,
        expected_consecutive_corrects,
    ):
        # Note: expected cycle is legacy and not being used
        # tests whether the bookmark schedule is in the expected cycle, level, cooling interval, etc.
        # ML: I've switched from assert to assertEqual because otherwise my IDE was complaining that there
        # was no reason for this to be a method, because it was not using at all the reference to 'self'
        # Alternative was to extract it as a function at the top of the file, but it felt more like a method
        self.assertEqual(schedule.user_word.level, expected_level)
        self.assertEqual(schedule.cooling_interval, expected_cooling)
        self.assertEqual(
            schedule.consecutive_correct_answers, expected_consecutive_corrects
        )

    def _simulate_progression_up_to_productive_cycle(self, bookmark):

        first_date = _noon_today()

        self._new_schedule_after_exercise(
            bookmark,
            OutcomeRule().correct,
            first_date,
        )

        second_date = first_date + ONE_DAY_LATER

        self._new_schedule_after_exercise(
            bookmark,
            OutcomeRule().correct,
            second_date,
        )

        third_date = second_date + TWO_DAYS_LATER
        self._new_schedule_after_exercise(
            bookmark,
            OutcomeRule().correct,
            third_date,
        )

        fourth_date = third_date + FOUR_DAYS_LATER
        self._new_schedule_after_exercise(
            bookmark,
            OutcomeRule().correct,
            fourth_date,
        )

        fifth_date = fourth_date + EIGHT_DAYS_LATER
        schedule = self._new_schedule_after_exercise(
            bookmark,
            OutcomeRule().correct,
            fifth_date,
        )
        return fifth_date, schedule

    def _new_schedule_after_exercise(
        self, bookmark, outcome, date: datetime = None, source: str = None
    ):
        exercise_session = ExerciseSessionRule(self.four_levels_user).exerciseSession
        exercise = ExerciseRule(exercise_session, outcome, date).exercise
        bookmark.user_word.report_exercise_outcome(
            db_session,
            source or exercise.source.source,
            exercise.outcome.outcome,
            exercise.solving_speed,
            exercise_session.id,
            "",
            time=date,
        )

        schedule = SchedulerRule(
            bookmark.user_word.get_scheduler(), bookmark.user_word, db_session
        ).schedule
        return schedule
