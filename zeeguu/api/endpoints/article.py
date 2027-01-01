import flask
from flask import request
from zeeguu.core.model import Article, Language, User, Topic, UserArticle, UserContentBrokenReport
from zeeguu.core.llm_services.content_trust_service import REJECT_AT_REPORTS
from zeeguu.core.model.article_topic_user_feedback import ArticleTopicUserFeedback
from zeeguu.api.utils.json_result import json_result
from zeeguu.api.utils.abort_handling import make_error
from zeeguu.api.utils.input_limits import (
    abort_if_too_long,
    MAX_ARTICLE_CHARS_FOR_LLM,
    MAX_URL_CHARS,
)
from zeeguu.core.model.personal_copy import PersonalCopy
from zeeguu.core.model.shared_article import SharedArticle
from sqlalchemy.orm.exc import NoResultFound
from zeeguu.api.utils.route_wrappers import cross_domain, requires_session
from . import api, db_session
from zeeguu.core.model.article import HTML_TAG_CLEANR

# Characters of page text handed to langdetect in /is_article_language_supported.
LANGDETECT_MAX_CHARS = 10_000

import re
from langdetect import detect
import json
from zeeguu.logging import log
from zeeguu.core import cefr

import os
import math
import requests
from io import BytesIO
from urllib.parse import quote
from datetime import datetime
import traceback
from markupsafe import escape
from PIL import Image
from zeeguu.config import ZEEGUU_DATA_FOLDER
from zeeguu.core.audio_lessons import og_image

# Production origins for shared-article link previews (mirrors audio lessons):
# the share page lives on the web app; the card image is served by this API.
SHARE_WEB_ORIGIN = "https://zeeguu.org"
SHARE_API_ORIGIN = "https://api.zeeguu.org"


def _article_card_view(article):
    """The data the article OG card + text need, derived from article_info()."""
    info = article.article_info()
    metrics = info.get("metrics") or {}
    word_count = metrics.get("word_count")
    minutes = max(1, math.ceil(word_count / 200)) if word_count else None
    lang_code = info.get("language")
    language_name = (
        Language.LANGUAGE_NAMES.get(lang_code, lang_code.upper()) if lang_code else None
    )
    source = article.feed.title if article.feed else (article.authors or None)
    return {
        "article_id": article.id,
        "title": info.get("title"),
        "language_name": language_name,
        "cefr_level": metrics.get("cefr_level"),
        "minutes": minutes,
        "source": source,
        "image_url": info.get("img_url"),
    }


def _article_preview_texts(view):
    """(<title>, <description>) for the article's OG tags."""
    title = (view.get("title") or "Article").strip()
    parts = [p for p in [
        f"{view['language_name']} article" if view.get("language_name") else "Article",
        view.get("cefr_level"),
        f"{view['minutes']} min read" if view.get("minutes") else None,
        view.get("source"),
    ] if p]
    return title, " · ".join(parts) + ". Read on Zeeguu."


def _fetch_preview_image(url):
    """Download the article's hero image for compositing; None on any failure."""
    if not url:
        return None
    try:
        resp = requests.get(url, timeout=6, headers={"User-Agent": "ZeeguuLinkPreview/1.0"})
        resp.raise_for_status()
        return Image.open(BytesIO(resp.content))
    except Exception:
        return None


def cut_for_preview(text):
    """Text on one line, cut at a word near 200 characters."""
    text = " ".join(text.split())
    return text if len(text) <= 200 else text[:200].rsplit(" ", 1)[0] + "…"


def _og_image_tags(image_url, title):
    """The big-picture card, or without an image the compact one, all text."""
    if not image_url:
        return '<meta name="twitter:card" content="summary">'
    image = escape(image_url)
    return f"""<meta property="og:image" content="{image}">
<meta property="og:image:type" content="image/jpeg">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="{title}">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:image" content="{image}">"""


def og_preview_html(og_title, description, page_url, image_url=None):
    title = escape(og_title)
    desc = escape(description)
    url = escape(page_url)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<meta name="description" content="{desc}">
<meta property="og:type" content="article">
<meta property="og:site_name" content="Zeeguu">
<meta property="og:title" content="{title}">
<meta property="og:description" content="{desc}">
<meta property="og:url" content="{url}">
{_og_image_tags(image_url, title)}
<meta name="twitter:title" content="{title}">
<meta name="twitter:description" content="{desc}">
<link rel="canonical" href="{url}">
<meta http-equiv="refresh" content="0; url={url}">
</head>
<body>
<p>Opening on Zeeguu… <a href="{url}">Continue</a>.</p>
</body>
</html>
"""


def _ensure_article_card(view):
    """Render + cache the article card if it's not already on disk; return its
    path, or None on a transient image-fetch failure (caller serves an uncached
    fallback). The remote photo is downloaded only on a cache miss."""
    article_id = view.get("article_id")
    if not article_id:
        return None
    path = og_image.cached_article_card_path(ZEEGUU_DATA_FOLDER, article_id)
    if os.path.exists(path):
        return path
    url = view.get("image_url")
    photo = _fetch_preview_image(url)
    if url and photo is None:
        return None  # transient fetch failure — don't poison the cache
    return og_image.ensure_cached_article_card(view, ZEEGUU_DATA_FOLDER, photo)


@api.route("/shared_article_preview/<int:article_id>", methods=["GET"])
@cross_domain
def shared_article_preview(article_id):
    """Preview-bot-facing HTML with Open Graph tags for a shared article link.
    nginx routes link-preview bots (WhatsApp, Slack, …) on
    zeeguu.org/read/article?id=<id> here;
    real users get the SPA. Public — article content is already public.

    We warm the card image here so that when the bot fetches og:image moments
    later it's a fast cache hit — otherwise the cold render (which downloads the
    article's photo) can race the bot's image-fetch timeout."""
    article = Article.find_by_id(article_id)
    page_url = f"{SHARE_WEB_ORIGIN}/read/article?id={article_id}"
    if not article:
        return flask.Response("Not found", status=404)  # not a redirect: nginx sends the bot back here
    return _article_preview_response(article, page_url)


@api.route("/shared_article_preview/read/<string:code>", methods=["GET"])
@cross_domain
def shared_article_preview_by_code(code):
    """The same preview-bot-facing OG HTML for an article link
    (zeeguu.org/read/<code>); nginx routes preview bots on /read/<code> here."""
    from zeeguu.core.model.article_public_code import ArticlePublicCode

    page_url = f"{SHARE_WEB_ORIGIN}/read/{code}"
    article = ArticlePublicCode.find_article(code)
    if not article:
        return flask.Response("Not found", status=404)  # not a redirect: nginx sends the bot back here
    return _article_preview_response(article, page_url)


@api.route("/shared_article_preview/read/<string:code>/summary", methods=["GET"])
@cross_domain
def shared_summary_preview_by_code(code):
    """Preview-bot-facing OG HTML for a summary link
    (zeeguu.org/read/<code>/summary?level=…): the article's card, with the
    summary the link opens as the description."""
    from zeeguu.core.model.article_public_code import ArticlePublicCode
    from zeeguu.api.endpoints.public_article import _summary_level_row

    level = request.args.get("level")
    page_url = f"{SHARE_WEB_ORIGIN}/read/{code}/summary"
    if level:
        page_url += f"?level={quote(level)}"
    article = ArticlePublicCode.find_article(code)
    if not article:
        return flask.Response("Not found", status=404)  # not a redirect: nginx sends the bot back here
    level_row = _summary_level_row(article, level)
    summary = (level_row.summary if level_row else article.summary) or ""
    return _article_preview_response(article, page_url, summary=summary)


def _summary_preview_description(summary):
    """The summary itself, for og:description."""
    text = cut_for_preview(summary)
    return f"AI summary: {text}" if text else "AI summary. Read on Zeeguu."


def _article_preview_response(article, page_url, summary=None):
    article_id = article.id
    view = _article_card_view(article)
    og_title, description = _article_preview_texts(view)
    if summary is not None:
        description = _summary_preview_description(summary)
    image_url = f"{SHARE_API_ORIGIN}/shared_article_image/{article_id}.jpg"
    try:
        _ensure_article_card(view)  # best-effort cache warm
    except Exception as e:
        log(f"[shared_article_preview] card warm failed for {article_id}: {e}")
    response = flask.Response(
        og_preview_html(og_title, description, page_url, image_url), mimetype="text/html")
    response.headers["Cache-Control"] = "public, max-age=3600"
    return response


@api.route("/shared_article_image/<int:article_id>.jpg", methods=["GET"])
@cross_domain
def shared_article_image(article_id):
    """1200x630 OG card (JPEG) for a shared article — its own photo under a
    scrim, or the branded fallback. Rendered once and cached on disk."""
    article = Article.find_by_id(article_id)
    if not article:
        return flask.Response("Not found", status=404)
    view = _article_card_view(article)
    path = _ensure_article_card(view)
    if path is None:
        # Transient image-fetch failure: serve the fallback now but DON'T cache
        # it, so the photo card appears once the fetch later succeeds. Short TTL.
        buffer = BytesIO()
        og_image.render_article_card(view, None).save(buffer, format="JPEG", quality=85)
        buffer.seek(0)
        response = flask.send_file(buffer, mimetype="image/jpeg")
        response.headers["Cache-Control"] = "public, max-age=300"
        return response
    response = flask.send_file(path, mimetype="image/jpeg")
    response.headers["Cache-Control"] = "public, max-age=86400"
    return response


# ---------------------------------------------------------------------------
@api.route("/find_or_create_article", methods=("POST",))
# ---------------------------------------------------------------------------
@cross_domain
@requires_session
def find_or_create_article():
    """

        returns the article at that URL or creates an article and returns it
        - url of the article: str

    :return: article id as json (e.g. {article_id: 123})

    """

    url = request.form.get("url", "")
    html_content = request.form.get("htmlContent", "")

    # Check if extension has pre-extracted all the data
    pre_extracted = request.form.get("preExtracted", "") == "true"
    text_content = request.form.get("textContent", "") if pre_extracted else None
    title = request.form.get("title", "") if pre_extracted else None
    author = request.form.get("author", "") if pre_extracted else None
    image_url = request.form.get("imageUrl", "") if pre_extracted else None

    print("-- url: " + url)
    print("-- pre_extracted: " + str(pre_extracted))
    user = User.find_by_id(flask.g.user_id)
    print("-- user: " + str(user.id))

    if not url:
        print("-- missing url: aborting")
        flask.abort(400)

    try:
        article = Article.find_or_create(
            db_session,
            url,
            html_content=html_content,
            text_content=text_content,
            title=title,
            author=author,
            image_url=image_url
        )
        print("-- article found or created: " + str(article.id))

        # Assess CEFR level for user-initiated article reading
        if not article.cefr_assessment or not article.cefr_assessment.llm_cefr_level:
            article.assess_cefr_level(db_session)
            print("-- article CEFR level assessed")

        uai = UserArticle.user_article_info(user, article, with_content=True)
        print("-- returning user article info: ", json.dumps(uai)[:50])
        return json_result(uai)
    except NoResultFound as e:
        print(f"Exception: '{e}'")
        flask.abort(406, "Language not supported")
    except Exception as e:
        from zeeguu.core.content_retriever.crawler_exceptions import (
            FailedToParseWithReadabilityServer,
            SkippedForLowQuality,
        )
        from zeeguu.logging import print_and_log_to_sentry

        # Check if it's a parsing failure
        if isinstance(e, (FailedToParseWithReadabilityServer, SkippedForLowQuality)):
            print(f"Failed to parse article: {e}")
            flask.abort(422, "Could not parse article content")

        print_and_log_to_sentry(e)

        traceback.print_exc()

        flask.abort(500)


# ---------------------------------------------------------------------------
@api.route("/detect_article_info", methods=("POST",))
# ---------------------------------------------------------------------------
@cross_domain
@requires_session
def detect_article_info():
    """
    Lightweight endpoint: downloads a URL, detects language and title.
    Does NOT create an article in the DB.
    Used by the share flow to show the language choice modal fast.

    Expects: url (str)
    Returns: {language, title, url}
    """
    url = request.form.get("url", "")
    if not url:
        flask.abort(400, "URL required")

    from zeeguu.core.model.url import Url

    canonical_url = Url.extract_canonical_url(url)

    # Check if article already exists — if so, return instantly
    existing = Article.find(canonical_url)
    if existing:
        return json_result({
            "id": existing.id,
            "language": existing.language.code,
            "title": existing.title,
            "url": canonical_url,
            "img_url": existing.img_url.as_string() if existing.img_url else None,
            "cefr_level": existing.cefr_level,
            "exists": True,
        })

    # Download and detect language without creating article
    try:
        from zeeguu.core.content_retriever import readability_download_and_parse

        np_article = readability_download_and_parse(canonical_url)
        lang = np_article.meta_lang
        title = np_article.title

        # Estimate CEFR for the language modal. The helper tries ML first
        # (per-language Random Forest) and falls back to fk_to_cefr; on
        # error, cefr_level stays None and the modal omits the level.
        cefr_level = None
        try:
            from zeeguu.core.language.cefr_estimator import estimate_cefr_for_text
            cefr_level = estimate_cefr_for_text(np_article.text or "", lang)
        except Exception as cefr_err:
            log(f"detect_article_info CEFR estimation failed: {cefr_err}")

        return json_result({
            "language": lang,
            "title": title,
            "url": canonical_url,
            "img_url": np_article.top_image or None,
            "cefr_level": cefr_level,
            "exists": False,
        })
    except Exception as e:
        from newspaper import ArticleException
        from zeeguu.core.content_retriever.crawler_exceptions import (
            FailedToParseWithReadabilityServer,
            SkippedForLowQuality,
        )

        log(f"detect_article_info failed for {url}: {e}")
        # A page that cannot be downloaded or parsed is the user's 422. Anything
        # else is our bug: still a 422 for the share flow, but reported.
        if not isinstance(
            e, (ArticleException, FailedToParseWithReadabilityServer, SkippedForLowQuality)
        ):
            from zeeguu.logging import print_and_log_to_sentry

            print_and_log_to_sentry(e)
        flask.abort(422, "Could not parse article")


# ---------------------------------------------------------------------------
@api.route("/make_personal_copy", methods=("POST",))
# ---------------------------------------------------------------------------
@cross_domain
@requires_session
def make_personal_copy():
    article_id = request.form.get("article_id", "")
    article = Article.find_by_id(article_id)
    user = User.find_by_id(flask.g.user_id)

    if not PersonalCopy.exists_for(user, article):
        PersonalCopy.make_for(user, article, db_session)

    return "OK" if PersonalCopy.exists_for(user, article) else "Something went wrong!"


# ---------------------------------------------------------------------------
@api.route("/remove_personal_copy", methods=("POST",))
# ---------------------------------------------------------------------------
@cross_domain
@requires_session
def remove_personal_copy():
    article_id = request.form.get("article_id", "")
    article = Article.find_by_id(article_id)
    user = User.find_by_id(flask.g.user_id)

    if PersonalCopy.exists_for(user, article):
        PersonalCopy.remove_for(user, article, db_session)

    return (
        "OK" if not PersonalCopy.exists_for(user, article) else "Something went wrong!"
    )


# ---------------------------------------------------------------------------
@api.route("/is_article_language_supported", methods=("POST",))
# ---------------------------------------------------------------------------
@cross_domain
@requires_session
def is_article_language_supported():
    """
    Expects:
        - htmlContent: str

    :return: YES|NO: str (for backward compatibility)
            or JSON with detected language info

    """

    htmlContent = request.form.get("htmlContent", "")
    return_detailed = request.form.get("detailed", "false").lower() == "true"

    text = re.sub(HTML_TAG_CLEANR, "", htmlContent)
    try:
        # The client posts the whole page. A sample is plenty to tell the
        # language, and langdetect's time grows with the input.
        lang = detect(text[:LANGDETECT_MAX_CHARS])

        if return_detailed:
            # Return detailed info for new translation feature
            user = User.find_by_id(flask.g.user_id)
            learned_language = (
                user.learned_language.code if user.learned_language else None
            )

            return json_result(
                {
                    "supported": lang
                    in Language.CODES_OF_LANGUAGES_THAT_CAN_BE_LEARNED,
                    "detected_language": lang,
                    "learned_language": learned_language,
                    "needs_translation": lang != learned_language
                    and lang in Language.CODES_OF_LANGUAGES_THAT_CAN_BE_LEARNED,
                }
            )
        else:
            # Backward compatibility
            if lang in Language.CODES_OF_LANGUAGES_THAT_CAN_BE_LEARNED:
                return "YES"
            else:
                return "NO"
    except:
        if return_detailed:
            return json_result(
                {
                    "supported": False,
                    "detected_language": None,
                    "learned_language": None,
                    "needs_translation": False,
                }
            )
        else:
            return "NO"


def _original_of(article):
    """
    The article this one was derived from, through its simplified and translated
    versions. A translation of an upload stays itself: the article at the
    upload's url may be only the paywall teaser the upload was made to get past.
    """
    if article.parent_article:
        return _original_of(article.parent_article)
    if article.source_upload_id:
        return article
    original = Article.find_by_id(SharedArticle.resolve_original_article_id(article))
    # A translation's url can start from a simplified version: older ones were
    # made from the open article, whichever version that was.
    return article if original.id == article.id else _original_of(original)


def _version_at_level(original, level):
    for version in original.available_simplified_versions:
        if version.cefr_level == level:
            return version
    return original


def _resolve_target_cefr_level(user, target_language, target_language_str):
    """The CEFR level the user reads at in target_language, A1 when unset."""
    # The adapted article is stored as an article, at A1..C2
    # (article.cefr_level): A0 reads the easiest, A1.
    user_level = cefr.readable(user.level(target_language)) or "A1"
    log(f"User {user.id} reading level for {target_language_str}: {user_level}")
    return user_level


def _resolve_translation_source(article_id, url, target_language):
    """
    Resolve source content for translation from a stored Article or an external URL.

    Returns a dict with either:
      - {"native_source_article": Article} when switching back to the article's own language
      - {"article_content", "article_title", "source_language", "cache_base_url",
         "source_article", "downloaded"}
    """
    from zeeguu.core.content_retriever import download_and_parse
    from zeeguu.core.model.article import Article

    if article_id:
        requested_article = Article.find_by_id(article_id)
        if not requested_article:
            flask.abort(404, "Article not found")
        # Translate from the original, not from a simplified or translated
        # version of it: the translation is simplified to the target level
        # anyway, and keying the cache on the original's url gives every version
        # the same translation.
        source_article = _original_of(requested_article)
        # Back in the language the article was written in: the reader gets the
        # real text, not a translation of a translation. Only from another
        # language: asking for an article's own language adapts its level.
        if (
            source_article.language_id == target_language.id
            and requested_article.language_id != target_language.id
        ):
            return {"native_source_article": source_article}
        return {
            "article_content": source_article.content,
            "article_title": source_article.title,
            "source_language": source_article.language.code,
            "cache_base_url": source_article.url.as_string(),
            "source_article": source_article,
            "downloaded": None,
        }

    try:
        downloaded = download_and_parse(url)
        article_content = downloaded.text
        text = re.sub(HTML_TAG_CLEANR, "", article_content)
        source_language = detect(text)
    except Exception as e:
        log(f"Failed to fetch article for translation ({url}): {e}")
        flask.abort(502, "Could not retrieve the article to translate")

    return {
        "article_content": article_content,
        "article_title": downloaded.title,
        "source_language": source_language,
        "cache_base_url": url,
        "source_article": None,
        "downloaded": downloaded,
    }


def _find_cached_translation(user, translated_url_key, url):
    """Return user_article_info for an already-cached translation, or None."""
    from zeeguu.core.model.article import Article
    from zeeguu.core.model.url import Url

    try:
        existing_url = Url.find(translated_url_key)
        if not existing_url:
            return None
        existing_article = Article.find_usable_translation(
            db_session, translated_url_key
        )
        if not existing_article:
            return None
        log(f"Found existing translated article for {url}")
        uai = UserArticle.user_article_info(user, existing_article, with_content=True)
        uai["is_translated"] = True
        # Extract source language from url#translated-from-SOURCE-to-TARGET-LEVEL
        try:
            fragment = translated_url_key.split("#")[1]
            parts = fragment.split("-")
            uai["source_language"] = parts[2] if len(parts) > 2 else "unknown"
        except Exception:
            uai["source_language"] = "unknown"
        return uai
    except Exception:
        # No existing translation found, continue with creating a new one
        return None


def _build_translated_summary(result):
    """Use LLM-generated summary if available, otherwise derive a plain-text snippet."""
    if "summary" in result and result["summary"]:
        return result["summary"]

    from bs4 import BeautifulSoup

    clean_content = BeautifulSoup(result["content"], "html.parser").get_text()
    return clean_content[:200] + "..." if len(clean_content) > 200 else clean_content


def _resolve_translated_image(downloaded, source_article):
    """
    Carry over the main image: extract from a freshly downloaded article, or
    reuse the stored article's image on the article_id path.
    Resolved before saving: Url.find_or_create commits, and must not run inside
    save_translated_article's savepoint.
    """
    from zeeguu.core.model.url import Url

    if downloaded is not None:
        from zeeguu.core.content_retriever.article_downloader import (
            extract_article_image,
        )

        main_img_url = extract_article_image(downloaded)
        if main_img_url and main_img_url != "":
            return Url.find_or_create(db_session, main_img_url)
    elif source_article and source_article.img_url:
        return source_article.img_url
    return None


# ---------------------------------------------------------------------------
@api.route("/translate_and_adapt_article", methods=["POST"])
# ---------------------------------------------------------------------------
@cross_domain
@requires_session
def translate_and_adapt_article():
    """
    Translate an article to the user's learned language and adapt it to their level.

    Expects (one of):
        - article_id: int - id of an article already in Zeeguu (preferred; uses
          the stored content, no re-download)
        - url: str - URL of an external article to fetch and translate
        - target_language: str (optional) - defaults to user's learned language

    Returns:
        JSON with translated article data and fragments
    """
    from zeeguu.core.llm_services.simplification_and_classification import (
        translate_and_adapt,
    )
    from zeeguu.core.model.article import Article
    from zeeguu.core.model.url import Url

    url = request.form.get("url")
    article_id = request.form.get("article_id")
    if not url and not article_id:
        flask.abort(400, "url or article_id required")
    abort_if_too_long("url", url, MAX_URL_CHARS)

    user = User.find_by_id(flask.g.user_id)
    target_language_str = request.form.get("target_language", user.learned_language.code)
    target_language = Language.find(target_language_str)

    # The level the user reads at in the target language, not in the language
    # they learn now: switching language with an article open translates it
    # into the new language (Danish B2 -> French A2).
    user_level = _resolve_target_cefr_level(user, target_language, target_language_str)

    # Resolve the source article. Prefer an article we already have in the DB:
    # re-downloading is fragile (the URL may be a Zeeguu reader link, paywalled,
    # or a JS page readability can't parse) and we already hold parsed content.
    # `downloaded` stays None on the article_id path so we know to reuse the
    # stored image instead of re-extracting one.
    source_info = _resolve_translation_source(article_id, url, target_language)
    if "native_source_article" in source_info:
        article = _version_at_level(source_info["native_source_article"], user_level)
        return json_result(
            UserArticle.user_article_info(user, article, with_content=True)
        )

    article_content = source_info["article_content"]
    article_title = source_info["article_title"]
    source_language = source_info["source_language"]
    cache_base_url = source_info["cache_base_url"]
    source_article = source_info["source_article"]
    downloaded = source_info["downloaded"]

    # Create a unique identifier for this translated article
    # Based on source language, target language and CEFR level so translations can be shared between users
    # Format: url#translated-from-SOURCE-to-TARGET-LEVEL
    translated_url_key = (
        f"{cache_base_url}#translated-from-{source_language}-to-{target_language_str}-{user_level}"
    )

    cached_uai = _find_cached_translation(user, translated_url_key, url)
    if cached_uai:
        return json_result(cached_uai)

    if article_content and len(article_content) > MAX_ARTICLE_CHARS_FOR_LLM:
        # The translation has to come back in one reply, and a text this long
        # cannot; refuse before paying for the input tokens. 422 and JSON, as
        # article_upload does for the same case.
        return make_error(
            422,
            "This article is too long to translate in one piece.",
        )

    # Translate and adapt the resolved content (title/content/source_language
    # were set when resolving the source article above).
    try:
        log(f"Article content length: {len(article_content)} characters")
        log(f"Article title: {article_title}")
        log(f"First 200 chars: {article_content[:200]}...")

        if not article_content or article_content.strip() == "":
            flask.abort(400, "Could not extract article content")

        result = translate_and_adapt(
            title=article_title,
            content=article_content,
            source_language=source_language,
            target_language=target_language_str,
            target_level=user_level,
        )

        if not result:
            flask.abort(500, "Translation failed")

        # Create and save the translated article to DB for caching
        from zeeguu.core.model.source import Source
        from zeeguu.core.model.source_type import SourceType
        from zeeguu.api.endpoints.helpers.translated_article import (
            save_translated_article,
        )

        translated_url = Url.find_or_create(db_session, translated_url_key)
        source_type = SourceType.find_by_type(SourceType.ARTICLE)
        source = Source.find_or_create(
            db_session,
            result["content"],  # Use translated content
            source_type,
            target_language,
            0,
        )
        clean_summary = _build_translated_summary(result)
        img_url = _resolve_translated_image(downloaded, source_article)

        def make_translated_article():
            # Create article with proper source (like find_or_create does)
            article = Article(
                translated_url,  # url (unique for translation)
                result["title"],  # title
                None,  # authors
                source,  # source (this is the key!)
                result.get("summary", clean_summary),  # summary (clean text)
                datetime.now(),  # published_time
                None,  # feed
                target_language,  # language
                result["content"],  # htmlContent (keep HTML for parsing)
                None,  # uploader
            )
            # Set the CEFR level to match the user's level for display
            article.cefr_level = user_level
            article.img_url = img_url
            # A further translation of an upload's translation is upload-based
            # too: _original_of must not follow its url to a paywall teaser.
            if source_article:
                article.source_upload_id = source_article.source_upload_id
            return article

        # Save to DB for caching, with its fragments
        article = save_translated_article(
            db_session, translated_url, make_translated_article
        )

        # Use the same user_article_info flow as find_or_create_article
        uai = UserArticle.user_article_info(user, article, with_content=True)
        uai["is_translated"] = True
        uai["source_language"] = source_language
        return json_result(uai)

    except Exception as e:
        log(f"Translation failed for {cache_base_url}: {str(e)}")
        flask.abort(500, f"Translation failed: {str(e)}")


# ---------------------------------------------------------------------------
@api.route("/simplify_article/<article_id>", methods=["POST"])
# ---------------------------------------------------------------------------
@cross_domain
@requires_session
def simplify_article(article_id):
    """
    User-triggered article simplification.
    Creates a simplified version at the user's CEFR level.

    Returns:
        JSON with status and available levels
    """

    article = Article.find_by_id(article_id)
    if not article:
        flask.abort(404, "Article not found")

    # Get the current user's CEFR level

    user = User.find_by_id(flask.g.user_id)
    # Simplified versions are articles, at A1..C2 (article.cefr_level): A0
    # reads the easiest, A1. A2 when no level is set.
    user_level = cefr.readable(user.level(user.learned_language)) or "A2"

    # Check if already simplified (check for user's specific level)
    existing_simplified = [
        v for v in article.available_simplified_versions if v.cefr_level == user_level
    ]
    if existing_simplified:
        # Tapping Simplify expresses interest in keeping this article — save it
        # so it shows up as "Open" (not "Open Externally") on the user's feed.
        if not PersonalCopy.exists_for(user, existing_simplified[0]):
            PersonalCopy.make_for(user, existing_simplified[0], db_session)
        # Return all existing levels (original + simplified)
        all_levels = []
        # Add original
        from zeeguu.core.language.fk_to_cefr import fk_to_cefr

        original_cefr = article.cefr_level or fk_to_cefr(article.get_fk_difficulty())
        all_levels.append(
            {"id": article.id, "cefr_level": original_cefr, "is_original": True}
        )
        # Add simplified versions
        for v in article.available_simplified_versions:
            all_levels.append(
                {"id": v.id, "cefr_level": v.cefr_level, "is_original": False}
            )
        return json_result({"status": "already_done", "levels": all_levels})

    # Simplify now (user is waiting) - only create user's level
    try:
        from zeeguu.core.llm_services.simplification_and_classification import (
            create_user_specific_simplified_version,
        )

        simplified_article = create_user_specific_simplified_version(
            db_session, article, user_level
        )

        if simplified_article:
            # Tapping Simplify expresses interest in keeping this article — save
            # it so it shows up as "Open" (not "Open Externally") on the feed.
            if not PersonalCopy.exists_for(user, simplified_article):
                PersonalCopy.make_for(user, simplified_article, db_session)
            # Return all available levels (original + new simplified)
            all_levels = []
            # Add original
            from zeeguu.core.language.fk_to_cefr import fk_to_cefr

            original_cefr = article.cefr_level or fk_to_cefr(
                article.get_fk_difficulty()
            )
            all_levels.append(
                {"id": article.id, "cefr_level": original_cefr, "is_original": True}
            )
            # Add all simplified versions (including the new one)
            for v in article.available_simplified_versions:
                all_levels.append(
                    {"id": v.id, "cefr_level": v.cefr_level, "is_original": False}
                )

            return json_result({"status": "success", "levels": all_levels})
        else:
            return json_result(
                {"status": "error", "message": "Failed to create simplified version"}
            )

    except Exception as e:
        log(f"Simplification failed for article {article_id}: {str(e)}")
        return json_result({"status": "failed", "error": str(e)[:200]})


@api.route("/remove_ml_suggestion", methods=["POST"])
@cross_domain
@requires_session
def remove_ml_suggestion():
    """
    Saves a user feedback to remove a ML prediction
    of the new topics. Can indicate that the prediciton
    isn't correct.
    """
    user = User.find_by_id(flask.g.user_id)
    article_id = request.form.get("article_id", "")
    topic = request.form.get("topic", "")
    article = Article.find_by_id(article_id)
    topic = Topic.find(topic)
    try:
        ArticleTopicUserFeedback.find_or_create(
            db_session,
            article,
            user,
            topic,
            ArticleTopicUserFeedback.DO_NOT_SHOW_FEEDBACK,
        )
        return "OK"
    except Exception as e:
        from zeeguu.logging import print_and_log_to_sentry

        print_and_log_to_sentry(e)
        return "Something went wrong!"


@api.route("/report_broken_article", methods=["POST"])
@cross_domain
@requires_session
def report_broken_article():
    """
    User reports an article as broken.

    When USER_REPORT_THRESHOLD (3) users report an article,
    it's automatically marked as broken with USER_REPORTED code.

    Parameters:
        - article_id: int (required)
        - reason: str (optional) - why user thinks it's broken

    Returns:
        JSON with status and total report count
    """
    user = User.find_by_id(flask.g.user_id)
    article_id = request.form.get("article_id")
    reason = request.form.get("reason", "")

    if not article_id:
        flask.abort(400, "article_id is required")

    article = Article.find_by_id(article_id)
    if not article:
        flask.abort(404, "Article not found")

    try:
        # Create report (automatically marks as broken if threshold reached)
        report, was_marked = UserContentBrokenReport.report_article(
            db_session, user, article, reason
        )

        # Get total report count
        total_reports = UserContentBrokenReport.count_for_artifact(db_session, article)

        return json_result({
            "status": "success",
            "total_reports": total_reports,
            "marked_as_broken": was_marked,
            "threshold": REJECT_AT_REPORTS,
            "is_teacher": user.isTeacher()
        })

    except Exception as e:
        from zeeguu.logging import print_and_log_to_sentry
        print_and_log_to_sentry(e)
        flask.abort(500, f"Failed to report article: {str(e)}")


@api.route("/article_broken_reports/<article_id>", methods=["GET"])
@cross_domain
@requires_session
def get_article_broken_reports(article_id):
    """
    Get all broken reports for an article.
    Only accessible by admin/teacher users.

    Returns:
        JSON with list of reports
    """
    user = User.find_by_id(flask.g.user_id)

    # TODO: Add admin/teacher check here if needed
    # if not user.is_admin and not user.is_teacher:
    #     flask.abort(403, "Unauthorized")

    article = Article.find_by_id(article_id)
    if not article:
        flask.abort(404, "Article not found")

    reports = UserContentBrokenReport.all_for_artifact(db_session, article)

    return json_result({
        "article_id": article_id,
        "total_reports": len(reports),
        "reports": [
            {
                "user_id": r.user_id,
                "report_time": r.report_time.isoformat(),
                "reason": r.reason
            }
            for r in reports
        ]
    })


@api.route("/clear_article_cache/<article_id>", methods=["POST"])
@cross_domain
@requires_session
def clear_article_cache(article_id):
    """
    [DEV ONLY] Clear tokenization cache and bookmarks for an article.

    Used for testing MWE detection changes without stale cached data.
    Deletes:
    - Tokenization cache (forces re-tokenization on next load)
    - All user bookmarks for this article (token indices would be stale)

    Returns:
        JSON with deletion counts
    """
    from zeeguu.core.model import Bookmark, UserWord
    from zeeguu.core.model.article_tokenization_cache import ArticleTokenizationCache

    user = User.find_by_id(flask.g.user_id)
    article = Article.find_by_id(article_id)

    if not article:
        flask.abort(404, "Article not found")

    # Delete tokenization cache
    cache_deleted = ArticleTokenizationCache.delete_for_article(db_session, article_id)

    # Delete user's bookmarks for this article
    bookmarks = (
        db_session.query(Bookmark)
        .join(Article, Bookmark.source_id == Article.source_id)
        .join(UserWord, Bookmark.user_word_id == UserWord.id)
        .filter(Article.id == article_id)
        .filter(UserWord.user_id == user.id)
        .all()
    )

    bookmark_count = len(bookmarks)

    # First pass: clear all preferred_bookmark_id references
    for bookmark in bookmarks:
        user_word = bookmark.user_word
        if user_word and user_word.preferred_bookmark_id == bookmark.id:
            user_word.preferred_bookmark_id = None
    db_session.flush()  # Commit the nullifications before deleting

    # Second pass: delete bookmarks
    for bookmark in bookmarks:
        db_session.delete(bookmark)
    db_session.commit()

    log(f"[DEV] Cleared cache and {bookmark_count} bookmarks for article {article_id}")

    return json_result({
        "article_id": article_id,
        "cache_deleted": cache_deleted,
        "bookmarks_deleted": bookmark_count,
    })
