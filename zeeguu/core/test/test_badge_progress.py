from unittest import mock

from sqlalchemy.orm import Query

from zeeguu.core.badges.badge_progress import update_metric_and_award_badges
from zeeguu.core.model.badge import Badge
from zeeguu.core.model.badge_category import (
    ActivityMetric,
    AwardMechanism,
    BadgeCategory,
)
from zeeguu.core.model.db import db
from zeeguu.core.model.user_badge import UserBadge
from zeeguu.core.model.user_badge_progress import UserBadgeProgress
from zeeguu.core.test.model_test_mixin import ModelTestMixIn
from zeeguu.core.test.rules.user_rule import UserRule

session = db.session


class BadgeProgressRaceSafetyTest(ModelTestMixIn):
    def setUp(self):
        super().setUp()
        self.user = UserRule().user

        self.translated_category = BadgeCategory(
            metric=ActivityMetric.TRANSLATED_WORDS,
            name="Translated Words",
            award_mechanism=AwardMechanism.COUNTER,
        )
        self.streak_category = BadgeCategory(
            metric=ActivityMetric.STREAK_DAYS,
            name="Streak Days",
            award_mechanism=AwardMechanism.GAUGE,
        )
        session.add_all([self.translated_category, self.streak_category])
        session.flush()

        self.badge_1 = Badge(
            badge_category_id=self.translated_category.id,
            level=1,
            threshold=10,
            name="Word Explorer",
            unachieved_description="Translate 10 words.",
            achieved_description="Translated 10 words.",
        )
        self.badge_2 = Badge(
            badge_category_id=self.translated_category.id,
            level=2,
            threshold=100,
            name="Vocabulary Builder",
            unachieved_description="Translate 100 words.",
            achieved_description="Translated 100 words.",
        )
        self.streak_badge = Badge(
            badge_category_id=self.streak_category.id,
            level=1,
            threshold=7,
            name="Consistent Starter",
            unachieved_description="Maintain a 7-day streak.",
            achieved_description="Maintained a 7-day streak.",
        )
        session.add_all([self.badge_1, self.badge_2, self.streak_badge])
        session.commit()

    def test_counter_increment_awards_badge_once(self):
        session.add(
            UserBadgeProgress(
                user_id=self.user.id,
                badge_category_id=self.translated_category.id,
                value=9,
            )
        )
        session.commit()

        awarded = update_metric_and_award_badges(
            session, ActivityMetric.TRANSLATED_WORDS, self.user.id
        )
        session.commit()

        assert [ub.badge_id for ub in awarded] == [self.badge_1.id]

        awarded_again = update_metric_and_award_badges(
            session, ActivityMetric.TRANSLATED_WORDS, self.user.id
        )
        session.commit()

        assert awarded_again == []
        progress = UserBadgeProgress.query.filter_by(
            user_id=self.user.id,
            badge_category_id=self.translated_category.id,
        ).one()
        assert progress.value == 11

    def test_losing_user_badge_insert_race_survives_and_keeps_progress(self):
        """
        Reproduces the production IntegrityError on user_badge (user_id, badge_id):
        another request already committed badge_2, while this request's REPEATABLE
        READ snapshot misses it in both UserBadge.find and find_or_create_and_report's
        initial lookup.
        """
        session.add(
            UserBadgeProgress(
                user_id=self.user.id,
                badge_category_id=self.translated_category.id,
                value=100,
            )
        )
        session.add(UserBadge(user_id=self.user.id, badge_id=self.badge_1.id))
        session.add(UserBadge(user_id=self.user.id, badge_id=self.badge_2.id))
        session.commit()

        real_one_or_none = Query.one_or_none
        user_badge_lookups = []

        def stale_snapshot_misses_badge_2(query):
            # Simulate a stale REPEATABLE READ snapshot: the first lookup for
            # UserBadge inside find_or_create_and_report misses the winner's row;
            # the locking read on recovery sees it.
            if (
                query.column_descriptions
                and query.column_descriptions[0].get("entity") is UserBadge
            ):
                user_badge_lookups.append(query)
                if len(user_badge_lookups) == 1:
                    return None
            return real_one_or_none(query)

        # UserBadge.find also reads the stale snapshot and only sees badge_1.
        badge_1_row = UserBadge.query.filter_by(
            user_id=self.user.id, badge_id=self.badge_1.id
        ).one()

        with (
            mock.patch.object(UserBadge, "find", return_value=[badge_1_row]),
            mock.patch.object(Query, "one_or_none", stale_snapshot_misses_badge_2),
        ):
            awarded = update_metric_and_award_badges(
                session, ActivityMetric.TRANSLATED_WORDS, self.user.id
            )
        session.commit()

        assert awarded == []
        assert len(user_badge_lookups) == 2
        assert (
            UserBadge.query.filter_by(
                user_id=self.user.id, badge_id=self.badge_2.id
            ).count()
            == 1
        )
        progress = UserBadgeProgress.query.filter_by(
            user_id=self.user.id,
            badge_category_id=self.translated_category.id,
        ).one()
        assert progress.value == 101

    def test_losing_race_on_one_badge_still_awards_next_badge(self):
        """
        When crossing multiple thresholds at once, losing the race on badge_1
        must not prevent badge_2 from being awarded.
        """
        session.add(UserBadge(user_id=self.user.id, badge_id=self.badge_1.id))
        session.commit()

        real_one_or_none = Query.one_or_none
        user_badge_lookups = []

        def miss_first_user_badge_lookup(query):
            if (
                query.column_descriptions
                and query.column_descriptions[0].get("entity") is UserBadge
            ):
                user_badge_lookups.append(query)
                if len(user_badge_lookups) == 1:
                    return None
            return real_one_or_none(query)

        with (
            mock.patch.object(UserBadge, "find", return_value=[]),
            mock.patch.object(Query, "one_or_none", miss_first_user_badge_lookup),
        ):
            awarded = update_metric_and_award_badges(
                session, ActivityMetric.TRANSLATED_WORDS, self.user.id, value=100
            )
        session.commit()

        assert [ub.badge_id for ub in awarded] == [self.badge_2.id]
        assert len(user_badge_lookups) == 3
        assert UserBadge.query.filter_by(user_id=self.user.id).count() == 2

    def test_progress_create_or_increment_recovers_from_insert_race(self):
        # Winner already inserted value=1 before this transaction's lookup.
        session.add(
            UserBadgeProgress(
                user_id=self.user.id,
                badge_category_id=self.translated_category.id,
                value=1,
            )
        )
        session.commit()

        real_one_or_none = Query.one_or_none
        lookups = []

        def first_lookup_misses(query):
            lookups.append(query)
            if len(lookups) == 1:
                return None
            return real_one_or_none(query)

        with mock.patch.object(Query, "one_or_none", first_lookup_misses):
            progress = UserBadgeProgress.create_or_increment(
                session, self.user.id, self.translated_category.id, increment=1
            )
        session.commit()

        assert progress.value == 2
        assert len(lookups) == 2
        assert (
            UserBadgeProgress.query.filter_by(
                user_id=self.user.id,
                badge_category_id=self.translated_category.id,
            ).count()
            == 1
        )

    def test_progress_create_or_update_recovers_from_insert_race(self):
        session.add(
            UserBadgeProgress(
                user_id=self.user.id,
                badge_category_id=self.streak_category.id,
                value=5,
            )
        )
        session.commit()

        real_one_or_none = Query.one_or_none
        lookups = []

        def first_lookup_misses(query):
            if (
                query.column_descriptions
                and query.column_descriptions[0].get("entity") is UserBadgeProgress
            ):
                lookups.append(query)
                if len(lookups) == 1:
                    return None
            return real_one_or_none(query)

        with mock.patch.object(Query, "one_or_none", first_lookup_misses):
            awarded = update_metric_and_award_badges(
                session, ActivityMetric.STREAK_DAYS, self.user.id, value=7
            )
        session.commit()

        assert [ub.badge_id for ub in awarded] == [self.streak_badge.id]
        assert len(lookups) == 2
        progress = UserBadgeProgress.query.filter_by(
            user_id=self.user.id,
            badge_category_id=self.streak_category.id,
        ).one()
        assert progress.value == 7

    def test_two_increments_in_same_transaction_do_not_lose_update(self):
        UserBadgeProgress.create_or_increment(
            session, self.user.id, self.translated_category.id, increment=1
        )
        progress = UserBadgeProgress.create_or_increment(
            session, self.user.id, self.translated_category.id, increment=1
        )
        session.commit()

        assert progress.value == 2
