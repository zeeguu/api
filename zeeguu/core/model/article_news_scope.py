"""
Where a news story matters: one town or region, the whole country, or the
world. Set by the crawl-time LLM (NEWS_SCOPE field of the assessment prompt).

One row per article; no row = not assessed (crawled before the field, or the
LLM skipped it). A side table rather than an article column, because adding a
column to the article table rebuilds it on MySQL 5.7.

Not an ArticleClassification: those are optional flags a learner can filter
out (disturbing content), while scope is one required value used for ranking.
The News feed ranks local stories lower.
"""

from datetime import datetime

from sqlalchemy import Column, DateTime, Enum, ForeignKey, Integer

from zeeguu.core.model.db import db

SCOPES = ("local", "national", "international")


class ArticleNewsScope(db.Model):
    __tablename__ = "article_news_scope"
    __table_args__ = {"mysql_collate": "utf8_bin"}

    article_id = Column(
        Integer, ForeignKey("article.id", ondelete="CASCADE"), primary_key=True
    )
    scope = Column(Enum(*SCOPES), nullable=False)
    detected_at = Column(DateTime, default=datetime.utcnow)

    @classmethod
    def set(cls, session, article, scope):
        """Record the article's scope, replacing an earlier one."""
        session.merge(
            cls(article_id=article.id, scope=scope, detected_at=datetime.utcnow())
        )
        session.commit()

    @classmethod
    def of(cls, article):
        """'local', 'national', 'international', or None if not assessed."""
        row = cls.query.get(article.id)
        return row.scope if row else None
