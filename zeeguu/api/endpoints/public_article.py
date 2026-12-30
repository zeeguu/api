"""Account-less reading of a shared article.

Someone posts a Zeeguu article link in a group chat; recipients without the app
or an account land on a public read-only page (the article analogue of the
shared audio lesson page) instead of the login screen. They can read the whole
text and tap a handful of words for a translation before being invited to sign
up. See docs/future-work/public-shared-article-page.md for the design.

Nothing here creates an identity or persists anything on the reader's behalf:
identity is deferred to the moment they log in or sign up, so a visitor who
already has an account (just not in this browser) isn't parked in a throwaway
anonymous user.
"""

import os
import re
from string import punctuation

import flask
from flask import request

from zeeguu.api.utils.json_result import json_result
from zeeguu.api.utils.route_wrappers import cross_domain, requires_session
from limits import parse as parse_limit

from zeeguu.api.utils.rate_limiter import get_limiter
from zeeguu.core.model import Article, Language, User, UserArticle
from zeeguu.core.model.article_share_link import ArticleShareLink
from zeeguu.core.model.article_public_code import ArticlePublicCode
from zeeguu.core.model.level_adapted_article_text import LevelAdaptedArticleText
from zeeguu.core.model.public_translation import PublicTranslation
from zeeguu.core.model.translation_correction import TranslationCorrection
from zeeguu.core.model.translation_service import TranslationService
from zeeguu.core.translation_services.translator import get_best_translation
from zeeguu.logging import log
from . import api, db_session

punctuation_extended = "»«" + punctuation
IS_DEV_SKIP_TRANSLATION = int(os.environ.get("DEV_SKIP_TRANSLATION", 0)) == 1


# ---------------------------------------------------------------------------
@api.route("/article_link/<int:article_id>", methods=["POST"])
# ---------------------------------------------------------------------------
@cross_domain
@requires_session
def article_link(article_id):
    """The article's public code, for its link zeeguu.org/read/<code>.

    The reader shows that link in the address bar and the Share button copies
    it. Mints the code the first time. Needs a session: minting for any id on
    request would let a script turn the walkable id space into codes.
    """
    article = Article.find_by_id(article_id)
    if not article:
        return json_result({"error": "Article not found"}), 404
    code = ArticlePublicCode.for_article(db_session, article.id)
    db_session.commit()
    return json_result({"code": code.code})


# ---------------------------------------------------------------------------
@api.route("/article_link_info/<string:code>", methods=["GET"])
# ---------------------------------------------------------------------------
@cross_domain
def article_link_info(code):
    """Which article a link opens. The logged-in reader resolves /read/<code>
    with this."""
    article = ArticlePublicCode.find_article(code)
    if not article:
        return json_result({"error": "Unknown link"}), 404
    return json_result({"article_id": article.id})


# ---------------------------------------------------------------------------
@api.route("/article_link_card/<string:code>", methods=["GET"])
# ---------------------------------------------------------------------------
@cross_domain
@requires_session
def article_link_card(code):
    """A summary link (/read/<code>/summary) opened by a logged-in reader: the
    article as their feed card carries it -- the summary at their own level,
    tokenized with their past translations -- for the preview overlay."""
    article = ArticlePublicCode.find_article(code)
    if not article or article.broken:
        return json_result({"error": "Article not found"}), 404
    user = User.find_by_id(flask.g.user_id)
    return json_result(UserArticle.user_article_info(user, article, with_content=False, with_summary=True))


# ---------------------------------------------------------------------------
@api.route("/public_article/<string:code>", methods=["GET"])
# ---------------------------------------------------------------------------
@cross_domain
def public_article(code):
    """Public, read-only article content for the shared-article page.

    Addressed by the article's public code, never its numeric id: the code is
    random (62^10), so articles can't be walked and copied out, and a text is
    readable without an account exactly when someone who could read it passed
    its link on.
    """
    article = ArticlePublicCode.find_article(code)
    if not article or article.broken:
        return json_result({"error": "Article not found"}), 404

    info = article.article_info(with_content=True)
    # The reader's InteractiveText expects per-user bookmark lists; a visitor
    # has none. Uploader name is a classroom affordance, not for a public page.
    for fragment in info.get("tokenized_fragments", []):
        fragment["past_bookmarks"] = []
    if "tokenized_title_new" in info:
        info["tokenized_title_new"]["past_bookmarks"] = []
    info.pop("uploader_name", None)

    return json_result(info)


# ---------------------------------------------------------------------------
@api.route("/public_article_summary/<string:code>", methods=["GET"])
# ---------------------------------------------------------------------------
@cross_domain
def public_article_summary(code):
    """The article's AI summary on a page of its own (zeeguu.org/read/<code>/summary):
    what a feed card shows, for sharing a summary with a friend or for looking
    back at one from History without opening the reader.

    ?level=B1 picks the summary for that level, as the feed would for a learner
    at that level; without it, the article's own summary. The response says
    which level it is (shown_level) and how to address its words for
    /public_translate (title_part, summary_part).
    """
    article = ArticlePublicCode.find_article(code)
    if not article or article.broken:
        return json_result({"error": "Article not found"}), 404

    info = article.article_info(with_content=False)
    info.pop("uploader_name", None)

    level_row = _summary_level_row(article, request.args.get("level"))
    title_tokens, summary_tokens = _summary_tokens(article, level_row)
    if level_row:
        info["summary"] = level_row.summary.strip()
        if level_row.title and title_tokens is not None:
            info["title"] = level_row.title.strip()

    title_part, summary_part = _summary_part_names(level_row, title_tokens)
    info.update(
        is_ai_summary=True,
        shown_level=level_row.cefr_level if level_row else article.cefr_level,
        title_part=title_part,
        summary_part=summary_part,
        interactiveTitle=_public_token_payload(title_tokens),
        interactiveSummary=_public_token_payload(summary_tokens),
        levels=_summary_levels(article),
    )
    return json_result(info)


def _summary_levels(article):
    """The summaries this page can switch between, easiest first: one per stored
    level below the article's own, then the article's own ("original"). Each
    `level` is what ?level= takes to show it; the original's is None when the
    article has no single CEFR level. Only stored text: a visitor switching
    levels never sets off a new summary."""
    from zeeguu.core import cefr

    own = article.cefr_level if cefr.is_level(article.cefr_level) else None
    stored = {
        level
        for (level,) in LevelAdaptedArticleText.query.with_entities(LevelAdaptedArticleText.cefr_level).filter(
            LevelAdaptedArticleText.article_id == article.id,
            LevelAdaptedArticleText.summary.isnot(None),
            LevelAdaptedArticleText.tokenized_summary.isnot(None),
        )
    }
    below = [l for l in (cefr.below(own) if own else cefr.LEVELS) if l in stored]
    return [{"level": l, "original": False} for l in below] + [{"level": own, "original": True}]


def _summary_level_row(article, level):
    """The per-level summary a learner at `level` sees on the feed card, or None
    for the article's own (no level asked for, unknown level, or at/above the
    article's level)."""
    if not level:
        return None
    row = LevelAdaptedArticleText.best_for_user_level(article.id, level, article.cefr_level)
    if not row or not row.summary or not row.get_tokenized_summary():
        return None
    return row


def _summary_tokens(article, level_row):
    """(title tokens, summary tokens) for the summary page, the same tokens the
    feed card is rendered from. The title tokens are None when a level row has
    no headline of its own; the article's title is shown then."""
    from zeeguu.core.model.article_tokenization_cache import ArticleTokenizationCache
    from zeeguu.core.model.user_article import UserArticle

    if level_row:
        return level_row.get_tokenized_title(), level_row.get_tokenized_summary()
    cache = ArticleTokenizationCache.get_for_article(db_session, article.id)
    summary = UserArticle._summary_tokens(article, cache) if article.summary else None
    return UserArticle._title_tokens(article, cache), summary


def _summary_part_names(level_row, title_tokens):
    """How /public_translate addresses this page's words: summary_title and
    summary for the article's own text, with ":<row id>" for a level's."""
    if not level_row:
        return "summary_title", "summary"
    title = f"summary_title:{level_row.id}" if title_tokens is not None else "summary_title"
    return title, f"summary:{level_row.id}"


def _public_token_payload(tokens):
    # The shape InteractiveText renders; a visitor has no bookmarks.
    if tokens is None:
        return None
    return {"tokens": tokens, "past_bookmarks": []}


# ---------------------------------------------------------------------------
@api.route("/public_translate/<string:code>/<to_lang_code>", methods=["POST"])
# ---------------------------------------------------------------------------
@cross_domain
def public_translate(code, to_lang_code):
    """Translate the word at a position in a public article. Persists nothing
    for the visitor (there is no user to own a bookmark).

    The caller sends a position, never text: {part, paragraph_i, sent_i,
    token_i, total_tokens, partner_token_i?}. The server reads the word and
    its sentence from the stored article, so this can't be used as a free
    translation service for arbitrary text, and each answer is cached per
    position (PublicTranslation): repeat taps in a shared article cost nothing.
    Only cache misses count against the global daily ceiling, so someone
    draining it has to walk distinct positions in real articles.
    """
    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    position = _position_from(body)
    if position is None:
        return json_result({"error": "Bad position"}), 400

    article = ArticlePublicCode.find_article(code)
    to_language = Language.query.filter_by(code=to_lang_code).first()
    if not article or article.broken or not to_language or to_language.id == article.language_id:
        return json_result({"error": "Not found"}), 404

    located = _word_and_sentence(article, position)
    if located is None:
        return json_result({"error": "Bad position"}), 400
    return translation_at_position({"article_id": article.id}, position, located, article.language, to_language)


def translation_at_position(owner, position, located, language, to_language):
    """The response for one word of a public text: a correction, the cached
    translation, or a new one, which counts against the day's ceiling. `owner`
    is whose text it is, as PublicTranslation takes it; `located` the word and
    its sentence."""
    word, sentence = located

    # A reader's accepted correction of this word in this sentence beats the
    # machine translation, also one cached here before the correction was made
    correction = TranslationCorrection.best_for(word, sentence, language.id, to_language.id)
    if correction:
        return json_result({"translation": correction.translation, "source": TranslationService.CORRECTION, "alternatives": None})

    cached = PublicTranslation.find(owner, position, to_language.id)
    if cached:
        return json_result(cached.as_response())

    if not _charge_global_miss():
        return json_result({"error": "Too many translations today"}), 429

    if IS_DEV_SKIP_TRANSLATION:
        result = {"translation": f"T-({to_language.code})-'{word}'", "source": "DEV_SKIP"}
    else:
        is_separated = position["partner_token_i"] >= 0
        result = get_best_translation(
            word, sentence, language.code, to_language.code, is_separated, sentence if is_separated else None
        )
    if not result or not result.get("translation"):
        log(f"[PUBLIC-TRANSLATE] no translation for a word in {owner}")
        return json_result({"error": "No translation found"}), 404

    row = PublicTranslation.store(db_session, owner, position, to_language.id, result)
    db_session.commit()
    return json_result(row.as_response())


_POSITION_FIELDS = ("paragraph_i", "sent_i", "token_i", "total_tokens")
# Words of the summary page: "summary" / "summary_title" for the article's own
# text, "summary:<id>" / "summary_title:<id>" for a LevelAdaptedArticleText.
SUMMARY_PART = re.compile(r"^(summary|summary_title)(?::([1-9][0-9]{0,9}))?$")
MAX_SPAN_TOKENS = 8  # a fused phrase, never a whole sentence


def _position_from(body):
    part = body.get("part")
    is_summary_part = isinstance(part, str) and SUMMARY_PART.match(part)
    if part != "title" and not is_summary_part and not (isinstance(part, int) and part > 0):
        return None
    span = span_from(body)
    return span and {"part": str(part), **span}


def span_from(body):
    """The words a request points at within a part, or None if malformed."""
    position = {}
    for field in _POSITION_FIELDS:
        value = body.get(field)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            return None
        position[field] = value
    if not 1 <= position["total_tokens"] <= MAX_SPAN_TOKENS:
        return None
    partner = body.get("partner_token_i", -1)
    if partner is None:
        partner = -1
    if not isinstance(partner, int) or isinstance(partner, bool) or partner < -1:
        return None
    position["partner_token_i"] = partner
    return position


def _word_and_sentence(article, position):
    """(word text, sentence text) at a position, read from the article's own
    tokenization -- the same tokens the page was rendered from. None if the
    position doesn't exist."""
    summary_part = SUMMARY_PART.match(position["part"])
    if summary_part:
        paragraphs = _summary_part_tokens(article, *summary_part.groups())
        if paragraphs is None:
            return None
        return word_and_sentence_in(paragraphs, position)

    content = article.get_tokenized_content()
    if position["part"] == "title":
        paragraphs = content.get("tokenized_title_new", {}).get("tokens", [])
    else:
        fragment_id = int(position["part"])
        fragment = next(
            (f for f in content.get("tokenized_fragments", [])
             if f["context_identifier"].get("article_fragment_id") == fragment_id),
            None,
        )
        if fragment is None:
            return None
        paragraphs = fragment["tokens"]
    return word_and_sentence_in(paragraphs, position)


def _summary_part_tokens(article, kind, level_row_id):
    """The token stream a summary-page position points into; None if that part
    doesn't exist for this article."""
    level_row = None
    if level_row_id:
        level_row = LevelAdaptedArticleText.find_by_id(int(level_row_id))
        if not level_row or level_row.article_id != article.id:
            return None
    title_tokens, summary_tokens = _summary_tokens(article, level_row)
    return summary_tokens if kind == "summary" else title_tokens


def word_and_sentence_in(paragraphs, position):
    sentence = [
        token
        for paragraph in paragraphs
        for sent in paragraph
        for token in sent
        if _paragraph_i(token) == position["paragraph_i"] and token.get("sent_i") == position["sent_i"]
    ]
    if not sentence:
        return None
    by_index = {token["token_i"]: token for token in sentence}

    wanted = list(range(position["token_i"], position["token_i"] + position["total_tokens"]))
    if position["partner_token_i"] >= 0:
        wanted = sorted(set(wanted) | {position["partner_token_i"]})
    if any(i not in by_index for i in wanted):
        return None

    word = _join_tokens([by_index[i] for i in wanted]).strip(punctuation_extended + " ")
    if not word:
        return None
    return word, _join_tokens(sentence)


def _paragraph_i(token):
    # Article fragments name it paragraph_i; stored summary tokens, par_i.
    return token.get("paragraph_i", token.get("par_i"))


def _join_tokens(tokens):
    return "".join(t["text"] + (" " if t.get("has_space") else "") for t in tokens).strip()


# Only cache misses spend money, so only they count against the day's ceiling;
# once a shared article's words are cached, draining the budget is impossible
# through it. Charged by hand (not via RATE_LIMITS) because a decorator limit
# is checked before the view runs and would block cache hits too.
GLOBAL_MISS_LIMIT = parse_limit("3000 per day")


def _charge_global_miss():
    limiter = get_limiter()
    if limiter is None or not limiter.enabled:
        return True
    return limiter.limiter.hit(GLOBAL_MISS_LIMIT, "public_translate_misses")


# ---------------------------------------------------------------------------
@api.route("/article_share_link_info/<string:code>", methods=["GET"])
# ---------------------------------------------------------------------------
@cross_domain
def article_share_link_info(code):
    """Legacy: links handed out on 2026-09-23 looked like
    /read/article?id=<id>&s=<code>, one code per (user, article). Translate
    one into today's form, {code}, so the web app can redirect to
    /read/<code>. The share code must belong to that article."""
    article_id = request.args.get("article_id", type=int)
    link = ArticleShareLink.find_for_article(code, article_id)
    if not link:
        return json_result({"error": "Unknown share link"}), 404
    article_code = ArticlePublicCode.for_article(db_session, link.article_id)
    db_session.commit()
    return json_result({"code": article_code.code})
