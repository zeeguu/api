from unittest import TestCase

import zeeguu.core
from zeeguu.core.model.article_news_scope import ArticleNewsScope
from zeeguu.core.test.model_test_mixin import ModelTestMixIn
from zeeguu.core.test.rules.article_rule import ArticleRule

session = zeeguu.core.model.db.session


class ArticleNewsScopeTest(ModelTestMixIn, TestCase):
    def setUp(self):
        super().setUp()
        self.article = ArticleRule().article

    def test_not_assessed_is_none(self):
        assert ArticleNewsScope.of(self.article) is None

    def test_one_scope_per_article_the_latest_wins(self):
        ArticleNewsScope.set(session, self.article, "local")
        ArticleNewsScope.set(session, self.article, "national")

        assert ArticleNewsScope.of(self.article) == "national"
        assert ArticleNewsScope.query.filter_by(article_id=self.article.id).count() == 1
