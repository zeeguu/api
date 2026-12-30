"""Sharing a short text by link: zeeguu.org/text/<code>.

The counterpart of public_article.py for the texts learners bring themselves.
These are often private messages, so a text is readable by others only through
a link its learner asked for (POST /short_texts/<id>/link), and only until
they remove the text from their list. The page, and the preview chats show of
the link, have the text and nothing about who shared it or which words they
looked up.
"""

import flask
from flask import request

from zeeguu.api.utils.json_result import json_result
from zeeguu.api.utils.route_wrappers import cross_domain, requires_session
from zeeguu.core.constants import EVENT_SHORT_TEXT_ADDED, EVENT_SHORT_TEXT_SHARED
from zeeguu.core.model import Language, User, UserShortText

from . import api, db_session
from .article import SHARE_WEB_ORIGIN, cut_for_preview, og_preview_html
from .public_article import span_from, translation_at_position, word_and_sentence_in
from .short_texts import log_short_text_event, tokenize_for_reader, users_short_text_or_404

# How the page addresses the text's words, where an article has "title" or a fragment id
TEXT_PART = "text"


def _unknown_link():
    return json_result({"error": "Text not found"}), 404


# ---------------------------------------------------------------------------
@api.route("/short_texts/<int:short_text_id>/link", methods=["POST"])
# ---------------------------------------------------------------------------
@cross_domain
@requires_session
def short_text_link(short_text_id):
    """The code of the learner's link to this text; made the first time."""
    user = User.find_by_id(flask.g.user_id)
    row = users_short_text_or_404(user, short_text_id)
    if not row.share_code:
        row.make_share_code(db_session)
        log_short_text_event(user, EVENT_SHORT_TEXT_SHARED, row.short_text)
    db_session.commit()
    return json_result({"code": row.share_code})


# ---------------------------------------------------------------------------
@api.route("/public_short_text/<string:code>", methods=["GET"])
# ---------------------------------------------------------------------------
@cross_domain
def public_short_text(code):
    """A shared text for a reader without an account."""
    short_text = UserShortText.find_shared_text(code)
    if not short_text:
        return _unknown_link()
    tokens = short_text.tokens(db_session, tokenize_for_reader)
    db_session.commit()
    return json_result(
        {
            "language": short_text.language.code,
            "part": TEXT_PART,
            "tokenized_paragraphs": tokens,
        }
    )


# ---------------------------------------------------------------------------
@api.route("/shared_text_preview/<string:code>", methods=["GET"])
# ---------------------------------------------------------------------------
@cross_domain
def shared_text_preview(code):
    """Preview-bot-facing OG HTML for zeeguu.org/text/<code>; nginx routes
    link-preview bots here. The preview is the text itself, as its title:
    the one line every chat app shows."""
    page_url = f"{SHARE_WEB_ORIGIN}/text/{code}"
    short_text = UserShortText.find_shared_text(code)
    if not short_text:
        return flask.Response("Not found", status=404)  # not a redirect: nginx sends the bot back here
    preview = cut_for_preview(short_text.content)
    is_cut = len(preview) < len(" ".join(short_text.content.split()))
    hint = "Tap for the full interactive text" if is_cut else "Tap for the interactive text"
    response = flask.Response(og_preview_html(preview, hint, page_url), mimetype="text/html")
    # Not kept by anyone in between: the learner can remove the text
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Robots-Tag"] = "noindex"
    return response


# ---------------------------------------------------------------------------
@api.route("/public_translate_short_text/<string:code>/<to_lang_code>", methods=["POST"])
# ---------------------------------------------------------------------------
@cross_domain
def public_translate_short_text(code, to_lang_code):
    """/public_translate for a shared text: the word at a position, never text
    the caller sends; cached per position, within the same daily ceiling."""
    body = request.get_json(silent=True)
    span = span_from(body) if isinstance(body, dict) and body.get("part") == TEXT_PART else None
    if span is None:
        return json_result({"error": "Bad position"}), 400
    position = {"part": TEXT_PART, **span}

    short_text = UserShortText.find_shared_text(code)
    to_language = Language.query.filter_by(code=to_lang_code).first()
    if not short_text or not to_language or to_language.id == short_text.language.id:
        return _unknown_link()

    located = word_and_sentence_in(short_text.tokens(db_session, tokenize_for_reader), position)
    if located is None:
        return json_result({"error": "Bad position"}), 400
    return translation_at_position(
        {"short_text_id": short_text.id}, position, located, short_text.language, to_language
    )


# ---------------------------------------------------------------------------
@api.route("/short_text_from_link/<string:code>", methods=["POST"])
# ---------------------------------------------------------------------------
@cross_domain
@requires_session
def short_text_from_link(code):
    """A learner opens a shared text: it joins their own list, so the words
    they tap are theirs. Returns {id}, as adding a text does."""
    short_text = UserShortText.find_shared_text(code)
    if not short_text:
        return _unknown_link()
    user = User.find_by_id(flask.g.user_id)
    if not UserShortText.find(user, short_text.id):
        UserShortText.add(db_session, user, short_text)
        log_short_text_event(user, EVENT_SHORT_TEXT_ADDED, short_text, {"from_link": True})
        db_session.commit()
    return json_result({"id": short_text.id})
