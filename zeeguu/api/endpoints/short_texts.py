"""
Short texts a learner brings to read word by word: a WhatsApp message, a
paragraph from a mail, pasted or shared from another app.

Stored once as a ShortText (deduplicated through Source, tokens and whole-text
translations kept) and listed per learner in UserShortText; see
zeeguu/core/model/short_text.py. Taps go
through /translate_word like any other, with the text's source_id and the
ShortText context type, so a reopened text shows the words tapped before.
"""

import flask
from flask import request
from langdetect import detect_langs
from langdetect.lang_detect_exception import LangDetectException

from zeeguu.api.utils.abort_handling import make_error
from zeeguu.api.utils.json_result import json_result
from zeeguu.api.utils.route_wrappers import cross_domain, requires_session
from zeeguu.core.constants import (
    EVENT_SHORT_TEXT_ADDED,
    EVENT_SHORT_TEXT_OPENED,
    EVENT_SHORT_TEXT_TRANSLATED,
)
from zeeguu.core.llm_services import text_from_image as image_reading
from zeeguu.core.model import Bookmark, ShortText, User, UserActivityData, UserShortText
from zeeguu.core.model.short_text import ShortTextTranslation
from zeeguu.logging import log
from zeeguu.core.model.language import Language

from . import api, db_session


def log_short_text_event(user, event, short_text, extra=None):
    """user_short_text keeps when a text was first and last opened, and loses
    both when the learner removes it. Never the text itself: it can be a
    private message."""
    UserActivityData.log_server_event(
        db_session,
        user,
        event,
        short_text.id,
        {
            "language": short_text.language.code,
            "words": len(short_text.content.split()),
            **{k: v for k, v in (extra or {}).items() if v is not None},
        },
    )


# A chat message, or a few forwarded together. Longer than this is an article
# pasted into a chat, and the reader for those is the article flow.
MAX_SHORT_TEXT_CHARS = 5000

# Whole-text translation only for a message-sized text: it is a way out when
# a few lines won't come together, not a substitute for reading. Longer than
# this, the learner reads it word by word.
MAX_WORDS_FOR_WHOLE_TEXT_TRANSLATION = 60

# Below this, langdetect's guess is too often wrong to override the language
# the learner is learning: "Ok", "Tak!", a name and an emoji.
_MIN_CONFIDENCE_TO_OVERRIDE = 0.9

# If the learned language is among langdetect's candidates at all, keep it.
# Close languages split the vote: a Danish message often comes back as mostly
# Norwegian with some Danish, and the Danish learner meant Danish.
_LEARNED_LANGUAGE_CANDIDATE_FLOOR = 0.1


def _text_or_error():
    text = (request.form.get("text") or "").strip()
    if not text:
        return None, make_error(400, "text required")
    if len(text) > MAX_SHORT_TEXT_CHARS:
        return None, make_error(
            413,
            "This text is too long to read as a short text. "
            "Share a link to it instead, or a shorter part.",
        )
    return text, None


def _readable_language(code):
    """The Language for a code Zeeguu can read, else None."""
    if code not in Language.CODES_OF_LANGUAGES_THAT_CAN_BE_LEARNED:
        return None
    return Language.find_or_create(code)


def guess_language(text, learned_language):
    """
    The language of a short text. The learner's own learned language unless
    langdetect is confident it is another language Zeeguu can read. Chat
    messages are short, and a wrong confident switch is worse than staying in
    the language the learner most likely brought it for.
    """
    try:
        candidates = detect_langs(text)
    except LangDetectException:
        return learned_language
    if not candidates:
        return learned_language

    if learned_language and any(
        c.lang == learned_language.code and c.prob >= _LEARNED_LANGUAGE_CANDIDATE_FLOOR
        for c in candidates
    ):
        return learned_language
    best = candidates[0]
    if best.prob < _MIN_CONFIDENCE_TO_OVERRIDE:
        return learned_language
    return _readable_language(best.lang) or learned_language


def tokenize_for_reader(text, language):
    """
    The text as InteractiveText reads it: one paragraph per line, sentences
    numbered across the whole text. Chat messages break lines with a single
    newline (a list of times, "Husk:" and what to bring), which the tokenizer
    would merge; and bookmarks are found again by (sentence, token), so the
    sentence numbers must not restart on each line.
    """
    from zeeguu.core.tokenization import TOKENIZER_MODEL, get_tokenizer

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    tokenizer = get_tokenizer(language, TOKENIZER_MODEL)
    if hasattr(tokenizer, "tokenize_batch"):
        tokenized_lines = tokenizer.tokenize_batch(lines, flatten=False)
    else:
        tokenized_lines = [tokenizer.tokenize_text(line, flatten=False) for line in lines]

    paragraphs = []
    sentences_before = 0
    for line_i, tokenized_line in enumerate(tokenized_lines):
        sentences = [sentence for paragraph in tokenized_line for sentence in paragraph]
        for sentence_i, sentence in enumerate(sentences):
            for token in sentence:
                token["sent_i"] = sentences_before + sentence_i
                token["paragraph_i"] = line_i
        sentences_before += len(sentences)
        paragraphs.append(sentences)

    return _with_mwes(paragraphs, language)


def _with_mwes(paragraphs, language):
    # The multi-word expressions the article reader groups (e.g. Danish
    # particle verbs), detected the way article fragments are. Fails open:
    # tapping still works word by word without them.
    from zeeguu.core.mwe import enrich_tokens_with_mwe

    try:
        return enrich_tokens_with_mwe(paragraphs, language.code)
    except Exception as e:
        log(f"[SHORT-TEXT] MWE detection failed, reading without: {e}")
        return paragraphs


def translate_whole_text(text, from_lang_code, to_lang_code):
    """The whole text in the learner's language, or None."""
    from zeeguu.core.translation_services.translator import translate_without_context

    best = translate_without_context(text, from_lang_code, to_lang_code)
    return best["translation"] if best else None


def can_translate_whole(text):
    return len(text.split()) <= MAX_WORDS_FOR_WHOLE_TEXT_TRANSLATION


def users_short_text_or_404(user, short_text_id):
    # Only learners who have a text can read it: it is often someone else's
    # message. Others need a link from one of them (public_short_text.py).
    row = UserShortText.find(user, short_text_id)
    if not row:
        flask.abort(404, "Text not found")
    return row


# ---------------------------------------------------------------------------
@api.route("/short_texts", methods=["POST"])
# ---------------------------------------------------------------------------
@cross_domain
@requires_session
def short_text_add():
    """
    form: text; optionally language (a code), when the learner corrected the
    guess, and instead_of (an id), the text read in the wrong language, which
    leaves the learner's list.

    Returns {id}; the reader then opens it with GET /short_texts/<id>.
    """
    text, error = _text_or_error()
    if error:
        return error

    user = User.find_by_id(flask.g.user_id)
    requested = request.form.get("language")
    if requested:
        language = _readable_language(requested)
        if not language:
            return make_error(406, f"Zeeguu can't read texts in '{requested}' yet.")
    else:
        language = guess_language(text, user.learned_language)
        if not language:
            # No learned language to fall back on, and no confident guess
            return make_error(406, "Couldn't tell the language of this text.")

    short_text = ShortText.find_or_create(db_session, text, language)
    row = UserShortText.add(db_session, user, short_text)

    instead_of = request.form.get("instead_of", type=int)
    if instead_of and instead_of != short_text.id:
        replaced = UserShortText.find(user, instead_of)
        if replaced:
            replaced.replace_with(db_session, row)

    log_short_text_event(user, EVENT_SHORT_TEXT_ADDED, short_text, {"instead_of": instead_of})
    db_session.commit()
    return json_result({"id": short_text.id})


DEFAULT_SHORT_TEXTS_LIMIT = 20
MAX_SHORT_TEXTS_LIMIT = 100


# ---------------------------------------------------------------------------
@api.route("/short_texts", methods=["GET"])
# ---------------------------------------------------------------------------
@cross_domain
@requires_session
def short_text_list():
    """The learner's short texts, most recently opened first."""
    user = User.find_by_id(flask.g.user_id)
    limit = request.args.get("limit", DEFAULT_SHORT_TEXTS_LIMIT, type=int)
    limit = max(1, min(limit, MAX_SHORT_TEXTS_LIMIT))
    offset = max(0, request.args.get("offset", 0, type=int))
    rows = UserShortText.for_user(user, limit=limit, offset=offset)
    bookmarks_by_source = Bookmark.find_all_for_user_by_source(
        user, [row.short_text.source_id for row in rows]
    )
    return json_result(
        [
            row.as_list_item(bookmarks_by_source.get(row.short_text.source_id))
            for row in rows
        ]
    )


# ---------------------------------------------------------------------------
@api.route("/short_texts/<int:short_text_id>/touch", methods=["POST"])
# ---------------------------------------------------------------------------
@cross_domain
@requires_session
def short_text_touch(short_text_id):
    """Record reopening a text whose content the client already has."""
    user = User.find_by_id(flask.g.user_id)
    row = users_short_text_or_404(user, short_text_id)
    UserShortText.add(db_session, user, row.short_text)  # back to the top of the list
    log_short_text_event(user, EVENT_SHORT_TEXT_OPENED, row.short_text)
    db_session.commit()
    return "OK"


# ---------------------------------------------------------------------------
@api.route("/short_texts/<int:short_text_id>", methods=["GET"])
# ---------------------------------------------------------------------------
@cross_domain
@requires_session
def short_text_get(short_text_id):
    """
    The text for the reader: language, source_id, tokens (one paragraph per
    line) and the learner's past bookmarks in it.
    """
    user = User.find_by_id(flask.g.user_id)
    row = users_short_text_or_404(user, short_text_id)
    UserShortText.add(db_session, user, row.short_text)  # back to the top of the list
    log_short_text_event(user, EVENT_SHORT_TEXT_OPENED, row.short_text)
    db_session.commit()

    short_text = row.short_text
    tokens = short_text.tokens(db_session, tokenize_for_reader)
    db_session.commit()
    return json_result(
        {
            "id": short_text.id,
            "text": short_text.content,
            "language": short_text.language.code,
            "source_id": short_text.source_id,
            # Whether the reader offers "Translate the whole text"
            "can_translate_whole": can_translate_whole(short_text.content),
            "tokenized_paragraphs": tokens,
            "past_bookmarks": [
                each.to_json(True)
                for each in Bookmark.find_all_for_user_and_source(user, short_text.source)
            ],
        }
    )


# ---------------------------------------------------------------------------
@api.route("/short_texts/<int:short_text_id>", methods=["DELETE"])
# ---------------------------------------------------------------------------
@cross_domain
@requires_session
def short_text_forget(short_text_id):
    """
    Takes the text off the learner's list, and deletes it once no learner has
    it. Words learned from it stay.
    """
    user = User.find_by_id(flask.g.user_id)
    users_short_text_or_404(user, short_text_id).forget(db_session)
    db_session.commit()
    return "OK"


# ---------------------------------------------------------------------------
@api.route("/short_texts/<int:short_text_id>/translate/<to_lang_code>", methods=["POST"])
# ---------------------------------------------------------------------------
@cross_domain
@requires_session
def short_text_translate(short_text_id, to_lang_code):
    """
    The whole text translated, for when single words aren't enough; only for
    texts of up to MAX_WORDS_FOR_WHOLE_TEXT_TRANSLATION words, and only when
    the learner asks. Kept per language: the translators bill every call.
    """
    if to_lang_code not in Language.LANGUAGE_NAMES:
        return make_error(406, f"Unknown language '{to_lang_code}'.")
    user = User.find_by_id(flask.g.user_id)
    short_text = users_short_text_or_404(user, short_text_id).short_text
    if not can_translate_whole(short_text.content):
        return make_error(
            422,
            f"Only texts of up to {MAX_WORDS_FOR_WHOLE_TEXT_TRANSLATION} words are translated whole.",
        )

    translation = ShortTextTranslation.find_or_translate(
        db_session,
        short_text,
        Language.find_or_create(to_lang_code),
        # Looked up at call time, so a test can stand in for the translator
        lambda *args: translate_whole_text(*args),
    )
    if translation is None:
        return make_error(502, "Could not translate this text right now.")
    log_short_text_event(user, EVENT_SHORT_TEXT_TRANSLATED, short_text, {"to": to_lang_code})
    db_session.commit()
    return json_result({"translation": translation})


# Anthropic takes 5 MB per image, counted after base64 (4 bytes for every 3),
# so the raw photo may be at most 3/4 of that. The web client sends a photo
# shrunk to well under this (about 1600px on its long side).
MAX_IMAGE_BYTES = 5 * 1000 * 1000 * 3 // 4

# The first bytes of each type the models take: the declared Content-Type is
# only what the client says, and a mislabelled photo would be refused by the
# model, which the learner would see as "try again".
_IMAGE_SIGNATURES = (
    ("image/jpeg", lambda b: b.startswith(b"\xff\xd8\xff")),
    ("image/png", lambda b: b.startswith(b"\x89PNG\r\n\x1a\n")),
    ("image/gif", lambda b: b[:6] in (b"GIF87a", b"GIF89a")),
    ("image/webp", lambda b: b[:4] == b"RIFF" and b[8:12] == b"WEBP"),
)


def _image_type(data):
    """The image type `data` actually is, or None."""
    return next((t for t, matches in _IMAGE_SIGNATURES if matches(data)), None)


@api.route("/text_from_image", methods=["POST"])
@cross_domain
@requires_session
def text_from_image():
    """
    The text on a photo (multipart field "image"), as {"text": ...}, for the
    learner to look at in the Translate box before reading it. Nothing is
    stored: neither the photo nor the text, which is kept only if the learner
    then reads it as a short text.
    """
    image = request.files.get("image")
    if not image:
        return make_error(400, "image required")
    data = image.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        return make_error(413, "This photo is too large. Try a smaller one.")
    media_type = _image_type(data)
    if not media_type:
        return make_error(415, "Send a JPEG, PNG, WebP or GIF photo.")

    text = image_reading.text_from_image(data, media_type)
    if text is None:
        return make_error(502, "Could not read the photo. Please try again.")
    # The rest of the way is a short text, with the same cap
    return json_result({"text": text[:MAX_SHORT_TEXT_CHARS]})
