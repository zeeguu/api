"""
Tests for broken-article reporting via ContentTrust & UserContentBrokenReport.

Tests verify:
- Regular user reports (threshold = 2)
- Teacher reports (immediate marking)
- Duplicate prevention
- Report retrieval & per-user reported article IDs
"""

from unittest import TestCase

from zeeguu.core.test.model_test_mixin import ModelTestMixIn
from zeeguu.core.test.rules.article_rule import ArticleRule
from zeeguu.core.test.rules.user_rule import UserRule

from zeeguu.core.model import Article, ContentTrust, Teacher, UserContentBrokenReport, db
from zeeguu.core.model.article_broken_code_map import ArticleBrokenMap, LowQualityTypes


class ArticleBrokenReportTest(ModelTestMixIn, TestCase):
    def setUp(self):
        super().setUp()
        self.article = ArticleRule().article
        self.user1 = UserRule().user
        self.user2 = UserRule().user
        self.user3 = UserRule().user
        db.session.add(Teacher(self.user3))
        db.session.commit()

    def test_single_regular_user_report_does_not_mark_as_broken(self):
        trust, marked = UserContentBrokenReport.report_article(
            db.session, self.user1, self.article, "Article has paywall"
        )

        self.assertEqual(trust.report_count, 1)
        self.assertEqual(UserContentBrokenReport.count_for_artifact(db.session, self.article), 1)
        self.assertFalse(marked)
        self.assertEqual(self.article.broken, 0)
        self.assertEqual(trust.state, ContentTrust.UNVERIFIED)

    def test_two_regular_users_mark_as_broken(self):
        _, marked1 = UserContentBrokenReport.report_article(
            db.session, self.user1, self.article, "Article has paywall"
        )
        self.assertFalse(marked1)

        _, marked2 = UserContentBrokenReport.report_article(
            db.session, self.user2, self.article, "Content is incomplete"
        )

        self.assertEqual(UserContentBrokenReport.count_for_artifact(db.session, self.article), 2)
        self.assertTrue(marked2)
        self.assertEqual(self.article.broken, 100)
        self.assertEqual(ContentTrust.find(db.session, self.article).state, ContentTrust.REJECTED)

        broken_mark = ArticleBrokenMap.query.filter(
            ArticleBrokenMap.article_id == self.article.id,
            ArticleBrokenMap.broken_code == LowQualityTypes.USER_REPORTED,
        ).first()
        self.assertIsNotNone(broken_mark)

    def test_teacher_marks_immediately(self):
        _, marked = UserContentBrokenReport.report_article(
            db.session, self.user3, self.article, "Teacher found issue"
        )

        self.assertEqual(UserContentBrokenReport.count_for_artifact(db.session, self.article), 1)
        self.assertTrue(marked)
        self.assertEqual(self.article.broken, 100)
        self.assertEqual(ContentTrust.find(db.session, self.article).state, ContentTrust.REJECTED)

        broken_mark = ArticleBrokenMap.query.filter(
            ArticleBrokenMap.article_id == self.article.id,
            ArticleBrokenMap.broken_code == LowQualityTypes.USER_REPORTED,
        ).first()
        self.assertIsNotNone(broken_mark)

    def test_duplicate_report_prevention(self):
        trust1, _ = UserContentBrokenReport.report_article(
            db.session, self.user1, self.article, "First report"
        )
        trust2, marked2 = UserContentBrokenReport.report_article(
            db.session, self.user1, self.article, "Duplicate report"
        )

        self.assertEqual(trust1.id, trust2.id)
        self.assertEqual(trust2.report_count, 1)
        self.assertEqual(len(UserContentBrokenReport.all_for_artifact(db.session, self.article)), 1)
        self.assertFalse(marked2)

    def test_retrieve_all_reports_for_article(self):
        UserContentBrokenReport.report_article(db.session, self.user1, self.article, "Reason 1")
        UserContentBrokenReport.report_article(db.session, self.user2, self.article, "Reason 2")

        reports = UserContentBrokenReport.all_for_artifact(db.session, self.article)
        self.assertEqual(len(reports), 2)
        self.assertEqual({r.reason for r in reports}, {"Reason 1", "Reason 2"})

    def test_reported_ids_for_user_returns_only_articles(self):
        article2 = ArticleRule().article
        UserContentBrokenReport.report_article(db.session, self.user1, self.article, "Report 1")
        UserContentBrokenReport.report_article(db.session, self.user1, article2, "Report 2")

        article_ids = UserContentBrokenReport.reported_ids_for_user(db.session, self.user1, Article)
        self.assertEqual(set(article_ids), {self.article.id, article2.id})

    def test_count_and_all_for_unreported_article(self):
        self.assertEqual(UserContentBrokenReport.count_for_artifact(db.session, self.article), 0)
        self.assertEqual(UserContentBrokenReport.all_for_artifact(db.session, self.article), [])
