"""Endpoints for ArticleUpload — lightweight per-user ingestion entity."""
from zeeguu.core import cefr
from datetime import datetime

import flask
from flask import request

from zeeguu.core.model import Article, ArticleUpload, User
from zeeguu.core.model.article import UnsupportedLanguage
from zeeguu.core.model.personal_copy import PersonalCopy
from zeeguu.core.model.user_article import UserArticle
from zeeguu.api.utils.json_result import json_result
from zeeguu.api.utils.abort_handling import make_error
from zeeguu.api.utils.input_limits import MAX_ARTICLE_CHARS_FOR_LLM
from zeeguu.api.utils.route_wrappers import cross_domain, requires_session

from . import api, db_session

_DEFAULT_CEFR_LEVEL = "A2"


def _find_upload_or_404(upload_id, user):
    upload = ArticleUpload.find_by_id(upload_id)
    if not upload:
        flask.abort(404, "Upload not found")
    if upload.user_id != user.id:
        flask.abort(403, "Upload belongs to another user")
    return upload


def _promote_upload_or_abort(upload):
    from zeeguu.core.content_retriever.crawler_exceptions import (
        FailedToParseWithReadabilityServer,
        SkippedForLowQuality,
    )

    try:
        return Article.find_or_create(
            db_session,
            upload.url.as_string(),
            html_content=upload.raw_html,
            text_content=upload.text_content,
            title=upload.title,
            author=upload.author,
            image_url=upload.image_url,
            source_upload_id=upload.id,
        )
    except (FailedToParseWithReadabilityServer, SkippedForLowQuality):
        flask.abort(422, "Could not parse article content")


_NO_TEXT_MESSAGE = "Couldn't find any article text on this page."


def _extracted_nothing(text_content):
    # The client extracted text, and it is only whitespace: a portal or
    # front page (e.g. Wikipedia.nl gave four newlines). Not a language
    # problem, though langdetect fails on it and the article path then
    # reported "language not supported". None means no client extraction
    # at all, which the readability path handles.
    return text_content is not None and not text_content.strip()


def _too_long_for_llm(upload):
    # An upload that cannot come back whole from one LLM reply. Checked before
    # the call, so that we don't pay for the input tokens of a reply that
    # would be truncated and thrown away.
    content = upload.text_content or upload.raw_html or ""
    return len(content) > MAX_ARTICLE_CHARS_FOR_LLM


def _clean_or_alert(upload):
    # Fail open: an upload the cleanup could not read is kept as it came, and someone is told.
    from zeeguu.core.content_cleaning.upload_cleanup import cleanup_upload

    try:
        cleanup_upload(db_session, upload)
    except Exception as e:
        db_session.rollback()
        from sentry_sdk import capture_exception
        from zeeguu.core.emailer.zeeguu_mailer import ZeeguuMailer

        capture_exception(e)
        try:
            ZeeguuMailer.send_alert(
                f"Upload cleanup failed for upload {upload.id}",
                [f"{type(e).__name__}: {e}", "The upload was kept as it came."],
            )
        except Exception:
            pass


def _user_cefr_level(user):
    # The upload is simplified into an article, stored at A1..C2
    # (article.cefr_level), and the simplification prompts write whole
    # articles, which have no meaningful A0 version: A0 gets A1, the easiest.
    return cefr.readable(user.level(user.learned_language)) or _DEFAULT_CEFR_LEVEL


def _ensure_personal_copy(user, article):
    if not PersonalCopy.exists_for(user, article):
        PersonalCopy.make_for(user, article, db_session)


@api.route("/article_upload/create", methods=["POST"])
@cross_domain
@requires_session
def article_upload_create():
    from zeeguu.core.model.url import Url

    url = request.form.get("url", "").strip()
    if not url:
        flask.abort(400, "url required")

    raw_html = request.form.get("raw_html") or None
    text_content = request.form.get("text_content") or None
    title = request.form.get("title") or None
    image_url = request.form.get("image_url") or None
    author = request.form.get("author") or None

    if not raw_html and not text_content:
        flask.abort(400, "raw_html or text_content required")
    if _extracted_nothing(text_content):
        return make_error(422, _NO_TEXT_MESSAGE)

    user = User.find_by_id(flask.g.user_id)

    # Short-circuit re-sends of the same URL.
    url_obj = Url.find_or_create(db_session, url, title=title or "")
    existing = ArticleUpload.query.filter_by(user_id=user.id, url_id=url_obj.id).first()
    if existing:
        return json_result(existing.as_dictionary())

    upload = ArticleUpload.find_or_create(
        db_session,
        user=user,
        url_string=url,
        raw_html=raw_html,
        text_content=text_content,
        title=title,
        image_url=image_url,
        author=author,
    )
    _clean_or_alert(upload)
    return json_result(upload.as_dictionary())


@api.route("/article_upload/<int:upload_id>", methods=["GET"])
@cross_domain
@requires_session
def article_upload_get(upload_id):
    from zeeguu.core.language.cefr_estimator import estimate_cefr_for_text

    user = User.find_by_id(flask.g.user_id)
    upload = _find_upload_or_404(upload_id, user)
    payload = upload.as_dictionary()

    # Mirror /detect_article_info: the share-flow modal renders the level
    # when present. Estimation is a few-ms ML+FK pass over a 5KB sample.
    try:
        lang_code = upload.language.code if upload.language else None
        payload["cefr_level"] = estimate_cefr_for_text(
            upload.text_content or upload.raw_html or "", lang_code
        )
    except Exception:
        payload["cefr_level"] = None

    return json_result(payload)


@api.route("/article_upload/<int:upload_id>/promote_to_article", methods=["POST"])
@cross_domain
@requires_session
def article_upload_promote(upload_id):
    user = User.find_by_id(flask.g.user_id)
    upload = _find_upload_or_404(upload_id, user)

    if _extracted_nothing(upload.text_content):
        return make_error(422, _NO_TEXT_MESSAGE)

    try:
        article = _promote_upload_or_abort(upload)
    except UnsupportedLanguage as e:
        # Returned, not raised: an upload in a language we don't teach is the
        # user's choice, not a server error, so it should not show up as an
        # exception. 422 + JSON {message} so the client can display it.
        detected = f" (detected: {e.lang})" if e.lang else ""
        return make_error(422, f"This article's language is not supported{detected}.")
    if not article.cefr_assessment or not article.cefr_assessment.llm_cefr_level:
        article.assess_cefr_level(db_session)

    _ensure_personal_copy(user, article)

    return json_result(UserArticle.user_article_info(user, article, with_content=True))


@api.route("/article_upload/<int:upload_id>/simplify", methods=["POST"])
@cross_domain
@requires_session
def article_upload_simplify(upload_id):
    from zeeguu.core.llm_services.simplification_and_classification import (
        create_simplified_version_from_upload,
    )

    user = User.find_by_id(flask.g.user_id)
    upload = _find_upload_or_404(upload_id, user)

    user_level = _user_cefr_level(user)

    existing = Article.query.filter_by(
        source_upload_id=upload.id, cefr_level=user_level
    ).first()
    if not existing and _too_long_for_llm(upload):
        return make_error(
            422,
            "This article is too long to simplify in one piece — try a "
            "shorter piece or a single chapter.",
        )
    simplified = existing or create_simplified_version_from_upload(
        db_session, upload, user_level
    )
    if simplified is None:
        # make_error (JSON {message}) rather than flask.abort (HTML) so the web
        # client can display the reason. Truncation on a long piece is the usual
        # cause, so 422 with an actionable hint, not an opaque 500.
        return make_error(
            422,
            "Could not simplify this article. It may be too long to process in "
            "one piece — try a shorter piece or a single chapter.",
        )

    _ensure_personal_copy(user, simplified)

    return json_result(
        UserArticle.user_article_info(user, simplified, with_content=True)
    )


@api.route("/article_upload/<int:upload_id>/translate_and_adapt", methods=["POST"])
@cross_domain
@requires_session
def article_upload_translate_and_adapt(upload_id):
    from zeeguu.core.llm_services.simplification_and_classification import (
        translate_and_adapt,
    )
    from zeeguu.core.model import Language
    from zeeguu.core.model.url import Url
    from zeeguu.core.model.source import Source
    from zeeguu.core.model.source_type import SourceType
    from zeeguu.api.endpoints.helpers.translated_article import (
        save_translated_article,
    )

    user = User.find_by_id(flask.g.user_id)
    upload = _find_upload_or_404(upload_id, user)

    user_level = _user_cefr_level(user)
    target_language = user.learned_language.code
    source_language = upload.language.code if upload.language else "unknown"

    translated_url_key = (
        f"{upload.url.as_string()}"
        f"#translated-from-{source_language}-to-{target_language}-{user_level}"
    )

    existing_article = Article.find_usable_translation(db_session, translated_url_key)
    if existing_article:
        _ensure_personal_copy(user, existing_article)
        uai = UserArticle.user_article_info(user, existing_article, with_content=True)
        uai["is_translated"] = True
        uai["source_language"] = source_language
        return json_result(uai)

    if _too_long_for_llm(upload):
        return make_error(
            422,
            "This article is too long to translate in one piece — try "
            "importing a single chapter.",
        )

    content = upload.markdown()
    title = upload.title or ""

    result = translate_and_adapt(
        title=title,
        content=content,
        source_language=source_language,
        target_language=target_language,
        target_level=user_level,
    )
    if not result:
        # translate_and_adapt returns None when the LLM output is truncated at
        # the token cap as well as on genuine API errors. The most common cause
        # for a user-submitted piece is that it's simply too long to translate
        # in one pass, so give an actionable hint rather than a bare "failed".
        # make_error (JSON {message}) rather than flask.abort (HTML) so the web
        # client can display it. 422 (not 500) — oversized content is a content
        # issue, not a server fault, and shouldn't page on-call.
        return make_error(
            422,
            "Could not translate this article. It may be too long to process in "
            "one piece — try importing a single chapter.",
        )

    translated_url = Url.find_or_create(db_session, translated_url_key)
    target_lang_obj = Language.find(target_language)
    source_type = SourceType.find_by_type(SourceType.ARTICLE)
    source_obj = Source.find_or_create(
        db_session, result["content"], source_type, target_lang_obj, 0
    )

    clean_summary = result.get("summary") or (result["content"][:200] + "...")
    img_url = Url.find_or_create(db_session, upload.image_url) if upload.image_url else None

    def make_translated_article():
        article = Article(
            translated_url,
            result["title"],
            None,
            source_obj,
            clean_summary,
            datetime.now(),
            None,
            target_lang_obj,
            result["content"],
            None,
        )
        article.cefr_level = user_level
        article.source_upload_id = upload.id
        article.img_url = img_url
        return article

    translated_article = save_translated_article(
        db_session, translated_url, make_translated_article
    )

    _ensure_personal_copy(user, translated_article)

    uai = UserArticle.user_article_info(user, translated_article, with_content=True)
    uai["is_translated"] = True
    uai["source_language"] = source_language
    return json_result(uai)
