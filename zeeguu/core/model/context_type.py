from sqlalchemy.orm.exc import NoResultFound

from zeeguu.core.model.db import db


class ContextType(db.Model):
    """
    The values are never updated, so we can cache them after being fetched the first
    time, avoiding the select.

    Maybe we could use this? https://docs.sqlalchemy.org/en/20/core/type_api.html#sqlalchemy.types.ExternalType.cache_ok
    """

    ARTICLE_FRAGMENT = "ArticleFragment"
    ARTICLE_TITLE = "ArticleTitle"
    ARTICLE_SUMMARY = "ArticleSummary"
    LEVEL_ADAPTED_ARTICLE_SUMMARY = "LevelAdaptedArticleSummary"
    LEVEL_ADAPTED_ARTICLE_TITLE = "LevelAdaptedArticleTitle"
    VIDEO_TITLE = "VideoTitle"
    VIDEO_CAPTION = "VideoCaption"
    WEB_FRAGMENT = "WebFragment"
    USER_EDITED_TEXT = "UserEditedText"
    ORPHAN_CONTEXT = "OrphanContext"
    EXAMPLE_SENTENCE = "ExampleSentence"
    # A short text the learner brought: a chat message, a mail paragraph
    SHORT_TEXT = "ShortText"
    # The dialogue of an audio lesson
    LESSON_DIALOGUE = "LessonDialogue"

    ALL_TYPES = [
        ARTICLE_FRAGMENT,
        ARTICLE_TITLE,
        ARTICLE_SUMMARY,
        LEVEL_ADAPTED_ARTICLE_SUMMARY,
        LEVEL_ADAPTED_ARTICLE_TITLE,
        VIDEO_TITLE,
        VIDEO_CAPTION,
        WEB_FRAGMENT,
        USER_EDITED_TEXT,
        ORPHAN_CONTEXT,
        EXAMPLE_SENTENCE,
        SHORT_TEXT,
        LESSON_DIALOGUE,
    ]

    # Named for the index production already has, so nobody generates a second one.
    __table_args__ = (
        db.UniqueConstraint("type", name="unique_context_type"),
        {"mysql_collate": "utf8_bin"},
    )

    id = db.Column(db.Integer, primary_key=True)
    type = db.Column(db.String(45))

    def __init__(
        self,
        type,
    ):
        self.type = type

    def __repr__(self):
        return f"<ContextType {self.type}>"

    @classmethod
    def find_by_id(cls, context_type_id: int):
        return cls.query.filter(cls.id == context_type_id).one()

    @classmethod
    def find_by_type(cls, type: str):
        return cls.query.filter(cls.type == type).one()

    @classmethod
    def find_or_create(cls, session, type: str, commit=False):
        try:
            return cls.query.filter(cls.type == type).one()
        except NoResultFound:
            new_source_type = cls(type=type)
            session.add(new_source_type)
            if commit:
                session.commit()
            return new_source_type

    @classmethod
    def get_table_corresponding_to_type(cls, type: str):
        from zeeguu.core.model.article_fragment_context import ArticleFragmentContext
        from zeeguu.core.model.article_title_context import ArticleTitleContext
        from zeeguu.core.model.article_summary_context import ArticleSummaryContext
        from zeeguu.core.model.level_adapted_article_summary_context import (
            LevelAdaptedArticleSummaryContext,
        )
        from zeeguu.core.model.level_adapted_article_title_context import (
            LevelAdaptedArticleTitleContext,
        )
        from zeeguu.core.model.video_title_context import VideoTitleContext
        from zeeguu.core.model.video_caption_context import VideoCaptionContext
        from zeeguu.core.model.example_sentence_context import ExampleSentenceContext

        match type:
            case cls.ARTICLE_FRAGMENT:
                return ArticleFragmentContext
            case cls.ARTICLE_TITLE:
                return ArticleTitleContext
            case cls.ARTICLE_SUMMARY:
                return ArticleSummaryContext
            case cls.LEVEL_ADAPTED_ARTICLE_SUMMARY:
                return LevelAdaptedArticleSummaryContext
            case cls.LEVEL_ADAPTED_ARTICLE_TITLE:
                return LevelAdaptedArticleTitleContext
            case cls.VIDEO_TITLE:
                return VideoTitleContext
            case cls.VIDEO_CAPTION:
                return VideoCaptionContext
            case cls.EXAMPLE_SENTENCE:
                return ExampleSentenceContext
            case _:
                return None
