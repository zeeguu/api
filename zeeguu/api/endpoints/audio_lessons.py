from datetime import datetime, timedelta

import flask
from markupsafe import escape

from zeeguu.api.utils.background import run_in_background
from zeeguu.api.utils.json_result import json_result
from zeeguu.api.utils.route_wrappers import cross_domain, requires_session
from zeeguu.config import ZEEGUU_DATA_FOLDER
from zeeguu.core.audio_lessons import (
    lesson_feedback,
    lesson_lifecycle,
    lesson_queries,
    og_image,
)
from zeeguu.core.audio_lessons.daily_lesson_generator import DailyLessonGenerator
from zeeguu.core.audio_lessons.script_generator import VALID_LESSON_TYPES, THREE_WORDS_LESSON
from zeeguu.core.audio_lessons.suggestion_validator import validate_suggestion
from zeeguu.core.constants import EVENT_AUDIO_LESSON_SUBJECT_SET
from zeeguu.core.model import db, User, UserWord, AudioLessonGenerationProgress, DailyAudioLesson
from zeeguu.core.model import UserActivityData
from zeeguu.logging import log
from . import api

# Production origins for shared-lesson link previews. The share page lives on
# the web app; the OG card image is served by this API. (The frontend likewise
# hardcodes zeeguu.org.)
SHARE_WEB_ORIGIN = "https://zeeguu.org"
SHARE_API_ORIGIN = "https://api.zeeguu.org"


def _resolve_subscription_language(user, lang_code):
    """Pick the language to act on for daily-audio subscription / today's-lesson
    endpoints. Prefer an explicit code from the client (avoids races where the
    user just switched language and the server's learned_language hasn't caught
    up); fall back to user.learned_language for clients that don't send it yet.
    Returns the Language object, or None if the code is unknown."""
    from sqlalchemy.orm.exc import NoResultFound
    from zeeguu.core.model import Language

    code = (lang_code or "").strip()
    if not code:
        return user.learned_language
    if code == "cn":
        code = "zh-CN"
    try:
        return Language.find(code)
    except NoResultFound:
        return None


def _generate_lesson_in_background(user_id, preparation):
    """
    Run lesson generation in a background thread (called via run_in_background).

    The `preparation` dict contains everything needed to generate the lesson,
    passed as IDs rather than ORM objects since this runs in a separate DB session.
    Example:
        {
            "selected_word_ids": [42, 73, 91],
            "unscheduled_word_ids": [91],
            "origin_language": "nl",
            "translation_language": "en",
            "cefr_level": "B1",
            "voice_variety": "BE",
            "progress_id": 5,
        }
    """
    progress = None
    try:
        # Re-fetch ORM objects by ID since we're in a new DB session
        user = User.find_by_id(user_id)
        progress = AudioLessonGenerationProgress.query.get(preparation["progress_id"])

        # Either could be None if deleted between request and background execution
        # (e.g., user deleted their account, or DB was cleaned up)
        if not user or not progress:
            log(f"[background_generate] User or progress record not found for user {user_id}")
            return

        selected_words = UserWord.query.filter(
            UserWord.id.in_(preparation["selected_word_ids"])
        ).all()
        # .in_() doesn't preserve order, so re-sort to match the original selection
        word_order = {wid: i for i, wid in enumerate(preparation["selected_word_ids"])}
        selected_words.sort(key=lambda w: word_order.get(w.id, 0))

        unscheduled_words = UserWord.query.filter(
            UserWord.id.in_(preparation["unscheduled_word_ids"])
        ).all() if preparation["unscheduled_word_ids"] else []

        generator = DailyLessonGenerator()
        generator.generate_daily_lesson(
            user=user,
            selected_words=selected_words,
            unscheduled_words=unscheduled_words,
            origin_language=preparation["origin_language"],
            translation_language=preparation["translation_language"],
            cefr_level=preparation["cefr_level"],
            voice_variety=preparation["voice_variety"],
            words_wanted=preparation.get("words_wanted"),
            progress=progress,
            raw_suggestion=preparation.get("raw_suggestion"),
            canonical_suggestion=preparation.get("canonical_suggestion"),
            lesson_type=preparation.get("lesson_type"),
            is_general=preparation.get("is_general", False),
        )
    except Exception as e:
        log(f"[background_generate] Error for user {user_id}: {e}")
        try:
            if not progress:
                progress = AudioLessonGenerationProgress.query.get(preparation["progress_id"])
            if progress:
                progress.mark_error(str(e))
                db.session.commit()
        except Exception:
            pass


@api.route("/generate_daily_lesson", methods=["POST"])
@cross_domain
@requires_session
def generate_daily_lesson():
    """
    Generate a daily audio lesson for the current user.
    Validates synchronously, then starts generation in a background thread.
    Returns 202 immediately; use the progress endpoint to track generation.

    Form data:
    - timezone_offset (optional): Client's timezone offset in minutes from UTC
    """
    user = User.find_by_id(flask.g.user_id)
    generator = DailyLessonGenerator()

    # Get timezone offset from form data (default to 0 for UTC)
    timezone_offset = flask.request.form.get("timezone_offset", 0, type=int)
    suggestion = flask.request.form.get("suggestion", "").strip()[:128].strip() or None
    lesson_type = flask.request.form.get("lesson_type", "").strip() or THREE_WORDS_LESSON
    if lesson_type not in VALID_LESSON_TYPES:
        return json_result({"error": f"Invalid lesson_type: {lesson_type}"}), 400

    # Validate and canonicalize the suggestion
    canonical_suggestion = None
    is_general_topic = False
    if suggestion and lesson_type in ("topic", "situation"):
        # Reuse canonical form if this user has typed the same thing before
        cached_canonical = DailyAudioLesson.find_canonical_for_raw_suggestion(user, suggestion)
        if cached_canonical:
            canonical_suggestion = cached_canonical
        else:
            is_valid, validation_result = validate_suggestion(suggestion, lesson_type, user.native_language.name)
            if not is_valid:
                return json_result({"error": f"Can't generate a lesson for this: {validation_result['reason']}"}), 400
            canonical_suggestion = validation_result["canonical"]
            is_general_topic = validation_result["is_general"]

    result = generator.prepare_lesson_generation(user, timezone_offset, canonical_suggestion, lesson_type)

    # Existing lesson found — return it directly
    if result.get("lesson_id"):
        return json_result(result), 200

    # Validation error — return it
    if result.get("error"):
        status_code = result.pop("status_code", 400)
        return json_result(result), status_code

    # Validation passed (has selected_word_ids) — kick off generation in background
    if "selected_word_ids" not in result:
        return json_result({"error": "Unexpected preparation result"}), 500

    # Generating is the way into daily lessons: whoever makes a lesson gets one
    # of the same kind every day, on or off before. There is no turning them
    # off from the app: a learner who stops listening gets no more (the
    # engagement pause), so off has nothing to save them from. Only when a new
    # lesson is made: an existing one comes back as it is, its subject maybe
    # not the one asked for, and a subscription saying otherwise would
    # supersede it.
    language = _resolve_subscription_language(user, flask.request.form.get("language"))
    if language is not None:
        _upsert_subscription(user, language, lesson_type, None if lesson_type == THREE_WORDS_LESSON else suggestion)
        db.session.commit()

    result["raw_suggestion"] = suggestion
    result["is_general"] = is_general_topic
    run_in_background(_generate_lesson_in_background, user.id, result)

    return json_result({"status": "generating", "message": "Lesson generation started"}), 202


@api.route("/get_daily_lesson", methods=["GET"])
@cross_domain
@requires_session
def get_daily_lesson():
    """
    Get an existing daily audio lesson for the current user.
    Returns the most recent lesson or a specific lesson by ID.

    Query parameters:
    - lesson_id (optional): specific lesson ID to retrieve
    """
    user = User.find_by_id(flask.g.user_id)
    lesson_id = flask.request.args.get("lesson_id")

    result = lesson_queries.get_daily_lesson_for_user(user, lesson_id)

    # Check if there's a specific status code to return
    status_code = result.pop("status_code", 200)

    return json_result(result), status_code


@api.route("/shared_audio_lesson/<string:share_uuid>", methods=["GET"])
@cross_domain
def get_shared_audio_lesson(share_uuid):
    """Public read-only view of a shared lesson. Keyed on share_uuid so
    integer lesson IDs can't be enumerated."""
    result = lesson_queries.get_shared_lesson_view(share_uuid)
    status_code = result.pop("status_code", 200)
    return json_result(result), status_code


@api.route("/create_lesson_share_link/<int:lesson_id>", methods=["POST"])
@cross_domain
@requires_session
def create_lesson_share_link(lesson_id):
    """Owner-only: mint (or return existing) share_uuid for this lesson."""
    lesson = DailyAudioLesson.query.filter_by(id=lesson_id, user_id=flask.g.user_id).first()
    if not lesson:
        return json_result({"error": "Lesson not found"}), 404

    lesson.ensure_share_uuid()
    db.session.commit()
    return json_result({"share_uuid": lesson.share_uuid})


def _preview_texts(view):
    """Build the (page/OG title, description) for a shared lesson's link preview."""
    title = og_image.clean_lesson_title((view.get("title") or "Audio lesson").strip())
    language = view.get("language_name")
    cefr = view.get("cefr_level")
    lesson_type = view.get("lesson_type")
    words = [w.get("origin") for w in (view.get("words") or []) if w.get("origin")]

    seconds = view.get("duration_seconds")
    minutes = f"{max(1, round(seconds / 60))}-min" if seconds else None

    # OG title: the lesson name, with light context appended.
    context = f"{language} audio lesson" if language else "audio lesson"
    og_title = f"{title} — {context}"

    # Description.
    lead = " ".join(p for p in [minutes, language] if p)  # e.g. "4-min German"
    opening = f"A {lead} audio lesson" if lead else "An audio lesson"
    if cefr:
        opening += f" at level {cefr}"
    if lesson_type in ("topic", "situation"):
        body = "Listen to a real conversation and pick up the words."
    elif words:
        body = f"Learn {len(words)} new words by listening."
    else:
        body = "Learn by listening."
    description = f"{opening}. {body} With Zeeguu."
    return og_title, description


def _preview_html(view, share_uuid):
    og_title, description = _preview_texts(view)
    page_url = f"{SHARE_WEB_ORIGIN}/shared-lesson/{share_uuid}"
    image_url = f"{SHARE_API_ORIGIN}/shared_lesson_image/{share_uuid}.png"
    title = escape(og_title)
    desc = escape(description)
    url = escape(page_url)
    image = escape(image_url)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<meta name="description" content="{desc}">
<meta property="og:type" content="website">
<meta property="og:site_name" content="Zeeguu">
<meta property="og:title" content="{title}">
<meta property="og:description" content="{desc}">
<meta property="og:url" content="{url}">
<meta property="og:image" content="{image}">
<meta property="og:image:type" content="image/png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="{title}">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{title}">
<meta name="twitter:description" content="{desc}">
<meta name="twitter:image" content="{image}">
<link rel="canonical" href="{url}">
<meta http-equiv="refresh" content="0; url={url}">
</head>
<body>
<p>Opening this audio lesson on Zeeguu… <a href="{url}">Continue</a>.</p>
</body>
</html>
"""


@api.route("/shared_lesson_preview/<string:share_uuid>", methods=["GET"])
@cross_domain
def shared_lesson_preview(share_uuid):
    """Preview-bot-facing HTML with Open Graph tags for a shared lesson link.

    nginx routes link-preview bots (WhatsApp, Slack, …) hitting zeeguu.org/shared-lesson/<uuid>
    here; real users get the SPA. A missing lesson (or a human who lands here) is
    redirected to the app."""
    view = lesson_queries.get_shared_lesson_view(share_uuid)
    if view.get("error"):
        return flask.redirect(f"{SHARE_WEB_ORIGIN}/shared-lesson/{share_uuid}", code=302)
    response = flask.Response(_preview_html(view, share_uuid), mimetype="text/html")
    response.headers["Cache-Control"] = "public, max-age=3600"
    return response


@api.route("/shared_lesson_image/<string:share_uuid>.png", methods=["GET"])
@cross_domain
def shared_lesson_image(share_uuid):
    """1200x630 Open Graph card for a shared lesson, rendered once and cached."""
    view = lesson_queries.get_shared_lesson_view(share_uuid)
    if view.get("error"):
        return flask.Response("Not found", status=404)
    path = og_image.ensure_cached_card(view, ZEEGUU_DATA_FOLDER)
    if not path:
        return flask.Response("Not found", status=404)
    response = flask.send_file(path, mimetype="image/png")
    response.headers["Cache-Control"] = "public, max-age=86400"
    return response


@api.route("/get_todays_lesson", methods=["GET"])
@cross_domain
@requires_session
def get_todays_lesson():
    """
    Get today's daily audio lesson for the current user.
    Returns the lesson created today if it exists.

    Query parameters:
    - timezone_offset (optional): Client's timezone offset in minutes from UTC
    - language (optional): explicit learned-language code (e.g. "da"). When
      absent, falls back to user.learned_language — but a fresh client should
      send the code it's currently displaying, to avoid races on language switch.
    """
    user = User.find_by_id(flask.g.user_id)

    # Get timezone offset from query parameter (default to 0 for UTC)
    timezone_offset = flask.request.args.get("timezone_offset", 0, type=int)
    language = _resolve_subscription_language(user, flask.request.args.get("language"))
    if language is None:
        return json_result({"error": "Unknown language"}), 400

    # include_paused: when there's no lesson today but the last one wasn't
    # engaged with (< halfway), surface it flagged `paused` so the app shows the
    # waiting lesson rather than triggering a new generation.
    result = lesson_queries.get_todays_lesson_for_user(
        user, timezone_offset, include_paused=True, language=language
    )

    # Check if there's a specific status code to return
    status_code = result.pop("status_code", 200)

    return json_result(result), status_code


@api.route("/delete_todays_lesson", methods=["DELETE"])
@cross_domain
@requires_session
def delete_todays_lesson():
    """
    Delete one of the current user's daily audio lessons.
    Removes both the database record and the audio file.
    Rate-limited per account (see RATE_LIMITS) since every delete invites a
    regeneration, which costs LLM and TTS calls.

    Query parameters:
    - lesson_id (optional): the lesson to delete; must belong to the user.
      Clients should send it: the lesson on screen may be a paused one from an
      earlier day, which the today-only fallback below does not find.
    - timezone_offset (optional): Client's timezone offset in minutes from UTC,
      used only when lesson_id is absent
    """
    user = User.find_by_id(flask.g.user_id)

    lesson_id = flask.request.args.get("lesson_id", type=int)
    if lesson_id is not None:
        result = lesson_lifecycle.delete_lesson_for_user(user, lesson_id)
    else:
        # Get timezone offset from query parameter (default to 0 for UTC)
        timezone_offset = flask.request.args.get("timezone_offset", 0, type=int)
        result = lesson_lifecycle.delete_todays_lesson_for_user(user, timezone_offset)

    # Check if there's a specific status code to return
    status_code = result.pop("status_code", 200)

    return json_result(result), status_code


@api.route("/past_daily_lessons", methods=["GET"])
@cross_domain
@requires_session
def get_past_daily_lessons():
    """
    Get past daily audio lessons for the current user with pagination.

    Query parameters:
    - limit (optional): Maximum number of lessons to return (default 20, max 100)
    - offset (optional): Number of lessons to skip for pagination (default 0)
    - timezone_offset (optional): Client's timezone offset in minutes from UTC
    """
    user = User.find_by_id(flask.g.user_id)

    # Get pagination parameters
    try:
        limit = min(int(flask.request.args.get("limit", 20)), 100)  # Max 100
        offset = int(flask.request.args.get("offset", 0))
        timezone_offset = int(flask.request.args.get("timezone_offset", 0))
    except ValueError:
        return json_result({"error": "Invalid parameters"}), 400

    result = lesson_queries.get_past_daily_lessons_for_user(
        user, limit, offset, timezone_offset
    )

    # Check if there's a specific status code to return
    status_code = result.pop("status_code", 200)

    return json_result(result), status_code


@api.route("/check_daily_lesson_feasibility", methods=["GET"])
@cross_domain
@requires_session
def check_daily_lesson_feasibility():
    """
    Check if it's feasible to generate a daily audio lesson for the current user.
    This checks prerequisites without actually generating a lesson.

    Returns:
    {
        "feasible": true/false,
        "available_words": 5,
        "required_words": 1,
        "learned_language": "de",
        "message": "Ready to generate lesson" | "Not enough words available"
    }
    """
    user = User.find_by_id(flask.g.user_id)

    # Import the word selector to check available words
    from zeeguu.core.audio_lessons.word_selector import select_words_for_audio_lesson
    
    from zeeguu.core.audio_lessons.word_selector import MIN_LESSON_WORDS
    from zeeguu.core.model.user_preference import UserPreference

    # Check how many words are available for lesson generation
    selected_words, _ = select_words_for_audio_lesson(
        user,
        UserPreference.get_audio_lesson_words(user),
        return_unscheduled_info=True,
        log_enabled=False,
    )

    available_words = len(selected_words)
    required_words = MIN_LESSON_WORDS
    feasible = available_words >= required_words
    
    if feasible:
        message = f"Ready to generate lesson with {available_words} words available"
    else:
        message = f"Not enough words available. Need at least {required_words} words, but only {available_words} available"
    
    return json_result({
        "feasible": feasible,
        "available_words": available_words,
        "required_words": required_words,
        "learned_language": user.learned_language.code if user.learned_language else None,
        "message": message
    })


@api.route("/update_lesson_state/<int:lesson_id>", methods=["POST"])
@cross_domain
@requires_session
def update_lesson_state(lesson_id):
    """
    Update the state of a daily audio lesson.

    JSON payload:
    {
        "action": "play|pause|resume|complete",
        "position_seconds": 123  // required for pause action
    }
    """
    user = User.find_by_id(flask.g.user_id)

    # Get JSON data from request
    try:
        state_data = flask.request.get_json()
        if not state_data or "action" not in state_data:
            return (
                json_result(
                    {"error": "Missing required 'action' field in JSON payload"}
                ),
                400,
            )
    except Exception:
        return json_result({"error": "Invalid JSON payload"}), 400

    result = lesson_lifecycle.update_lesson_state_for_user(user, lesson_id, state_data)

    # Check if there's a specific status code to return
    status_code = result.pop("status_code", 200)

    return json_result(result), status_code


@api.route("/lesson_dialogue/<int:lesson_id>", methods=["GET"])
@cross_domain
@requires_session
def lesson_dialogue(lesson_id):
    """
    The dialogue of one of the learner's daily lessons, for the dialogue
    reader: the lesson's title, language, source_id, speakers (one per line),
    tokens (one paragraph per line) and the learner's past bookmarks in it.
    Made the first time anyone asks for it, then shared by everyone who heard
    that dialogue.

    Only a topic or situation lesson's: app versions from before
    /lesson_dialogues ask here. 404 when the lesson is not the learner's or
    has no dialogue.
    """
    user = User.find_by_id(flask.g.user_id)
    lesson = DailyAudioLesson.query.filter_by(id=lesson_id, user_id=user.id).one_or_none()
    lesson_dialogue = next(
        (s.audio_lesson_dialogue for s in lesson.segments if s.audio_lesson_dialogue),
        None,
    ) if lesson else None
    dialogue = _readable_dialogue(user, lesson_dialogue) if lesson_dialogue else None
    if not dialogue:
        return json_result({"error": "No dialogue in this lesson"}), 404
    db.session.commit()
    return json_result(dialogue)


@api.route("/lesson_dialogues/<int:lesson_id>", methods=["GET"])
@cross_domain
@requires_session
def lesson_dialogues(lesson_id):
    """
    The dialogues of one of the learner's daily lessons, in the order they
    are heard: a topic or situation lesson's one, or one per word of a
    Vocabulary lesson, each with its `word` and `translation`. Each as
    /lesson_dialogue returns it: {"dialogues": [...]}.

    404 when the lesson is not the learner's or has no dialogue to read.
    """
    user = User.find_by_id(flask.g.user_id)
    lesson = DailyAudioLesson.query.filter_by(id=lesson_id, user_id=user.id).one_or_none()
    dialogues = []
    for segment in lesson.segments if lesson else []:
        part = segment.audio_lesson_dialogue or segment.audio_lesson_meaning
        if not part:
            continue
        # One word whose dialogue cannot be made (the tokenizer down, say)
        # does not cost the learner the others: each is kept as it is made.
        try:
            dialogue = _readable_dialogue(user, part)
            db.session.commit()
        except Exception as e:
            from sentry_sdk import capture_exception

            db.session.rollback()
            log(f"Lesson {lesson_id}: the dialogue of {part!r} could not be read: {e}")
            capture_exception(e)
            continue
        if dialogue:
            dialogues.append(dialogue)
    if not dialogues:
        return json_result({"error": "No dialogue in this lesson"}), 404
    return json_result({"dialogues": dialogues})


def _readable_dialogue(user, part):
    """
    The dialogue of `part` (an AudioLessonDialogue, or an AudioLessonMeaning:
    a word lesson), as the reader shows it, made the first time anyone asks
    for it; None when its script has no dialogue to read. Not committed.
    """
    from zeeguu.api.endpoints.short_texts import tokenize_for_reader
    from zeeguu.core.audio_lessons.script_parser import dialogue_lines
    from zeeguu.core.model import AudioLessonMeaning, Bookmark, LessonDialogueText
    from zeeguu.core.model.lesson_dialogue_text import NotOneParagraphPerLine

    word_lesson = isinstance(part, AudioLessonMeaning)
    what = f"Word lesson {part.id}" if word_lesson else f"Dialogue lesson {part.id}"
    text = LessonDialogueText.for_part(part)
    if not text:
        # An A0 lesson stores the dialogue as it was written (since 20 Nov
        # 2026), only Man and Woman lines (script_generator._dialogue_for_beginner
        # checks that); for the others it is found in the voiced script: a
        # word lesson plays its dialogue in one go before the drills too.
        lines = dialogue_lines((None if word_lesson else part.dialogue_script) or part.script)
        if not lines:
            log(f"{what}: no dialogue to read in its script")
            return None
        try:
            text = LessonDialogueText.find_or_create(db.session, part, lines)
        except NotOneParagraphPerLine as e:
            log(f"{what}: {e}")
            return None

    dialogue = {
        "title": part.meaning.origin.content if word_lesson else (part.title or part.canonical_suggestion),
        "language": text.language.code,
        "source_id": text.source_id,
        "speakers": text.speakers,
        "tokenized_paragraphs": text.tokens(db.session, tokenize_for_reader),
        "past_bookmarks": [
            each.to_json(True) for each in Bookmark.find_all_for_user_and_source(user, text.source)
        ],
    }
    if word_lesson:
        dialogue["word"] = part.meaning.origin.content
        dialogue["translation"] = part.meaning.translation.content
    return dialogue


@api.route("/audio_lesson_feedback/<int:lesson_id>", methods=["POST"])
@cross_domain
@requires_session
def audio_lesson_feedback(lesson_id):
    """
    What the learner thought of a lesson, one aspect per call.

    JSON payload: {"aspect": ..., "value": ...}
        pace:       slower | just_right | faster
        repetition: more | just_right | less
        length:     longer | just_right | shorter
        situation:  stay | one of the lesson's next_situations

    Returns {"lesson_id", "feedback": {aspect: value}}.

    The web no longer asks these after a lesson (web#1445, Dec 2026): the pace
    is set on its own page, the next situation in the Daily lessons dialog.
    Installed apps bundle an older web that still asks and sends all four, so
    this stays until those versions are gone.
    """
    user = User.find_by_id(flask.g.user_id)
    data = flask.request.get_json(silent=True) or {}
    aspect, value = data.get("aspect"), data.get("value")
    if not isinstance(aspect, str) or not isinstance(value, str):
        return json_result({"error": "Missing 'aspect' or 'value'"}), 400

    result = lesson_feedback.record_lesson_feedback(user, lesson_id, aspect, value)
    status_code = result.pop("status_code", 200)
    return json_result(result), status_code


@api.route("/audio_lesson_situations", methods=["GET"])
@cross_domain
@requires_session
def audio_lesson_situations():
    """
    The topics and situations the learner has had lessons in, in one language
    (?language=da; default: the learned language), most recent first. The
    settings dialog offers them, each with how many lessons they had in it.

    Returns [{raw_suggestion, canonical_suggestion, lesson_type, lessons,
    last_lesson_at}].
    """
    from zeeguu.core.audio_lessons.next_situations import lessons_per_situation

    user = User.find_by_id(flask.g.user_id)
    language = _resolve_subscription_language(user, flask.request.args.get("language"))
    if language is None:
        return json_result({"error": "Unknown language"}), 400
    return json_result(lessons_per_situation(user, language))


@api.route("/hide_audio_lesson_subject", methods=["POST"])
@cross_domain
@requires_session
def hide_audio_lesson_subject():
    """Remove a situation or topic from the learner's past ones:
    /audio_lesson_situations leaves it out from now on. Its lessons stay in
    Past Lessons. Only from its own list: removing the topic "Travel" leaves
    the situation "Travel".

    JSON: {raw_suggestion, lesson_type (situation | topic),
    language (optional; default: the learned language)}
    """
    return _set_subject_hidden(hidden=True, type_required=True)


@api.route("/unhide_audio_lesson_subject", methods=["POST"])
@cross_domain
@requires_session
def unhide_audio_lesson_subject():
    """Undo hide_audio_lesson_subject. Same JSON."""
    return _set_subject_hidden(hidden=False, type_required=True)


# Before hide_audio_lesson_subject, for the apps already installed: without a
# lesson_type they hide (or bring back) the wording as both a situation and a
# topic, as they did when hiding was by wording alone.
@api.route("/hide_audio_lesson_situation", methods=["POST"])
@cross_domain
@requires_session
def hide_audio_lesson_situation():
    """Deprecated: hide_audio_lesson_subject. lesson_type is optional."""
    return _set_subject_hidden(hidden=True, type_required=False)


@api.route("/unhide_audio_lesson_situation", methods=["POST"])
@cross_domain
@requires_session
def unhide_audio_lesson_situation():
    """Deprecated: unhide_audio_lesson_subject. lesson_type is optional."""
    return _set_subject_hidden(hidden=False, type_required=False)


def _set_subject_hidden(hidden, type_required):
    from zeeguu.core.model import HiddenAudioLessonSubject
    from zeeguu.core.model.hidden_audio_lesson_subject import HIDEABLE_LESSON_TYPES

    user = User.find_by_id(flask.g.user_id)
    data = flask.request.get_json(silent=True) or {}
    raw_suggestion = data.get("raw_suggestion")
    if not isinstance(raw_suggestion, str) or not raw_suggestion.strip():
        return json_result({"error": "Missing 'raw_suggestion'"}), 400
    lesson_type = data.get("lesson_type")
    if lesson_type is None and not type_required:
        lesson_types = HIDEABLE_LESSON_TYPES
    elif lesson_type in HIDEABLE_LESSON_TYPES:
        lesson_types = (lesson_type,)
    else:
        return json_result({"error": f"'lesson_type' must be one of {', '.join(HIDEABLE_LESSON_TYPES)}"}), 400
    language = _resolve_subscription_language(user, data.get("language"))
    if language is None:
        return json_result({"error": "Unknown language"}), 400

    # Not stripped: it is matched against daily_audio_lesson.raw_suggestion as stored
    raw_suggestion = raw_suggestion[:128]
    for each in lesson_types:
        if hidden:
            HiddenAudioLessonSubject.hide(db.session, user, language, each, raw_suggestion)
        else:
            HiddenAudioLessonSubject.unhide(db.session, user, language, each, raw_suggestion)
    db.session.commit()
    return json_result({"raw_suggestion": raw_suggestion, "hidden": hidden}), 200


@api.route("/audio_lesson_generation_progress", methods=["GET"])
@cross_domain
@requires_session
def get_audio_lesson_generation_progress():
    """
    Get the current progress of audio lesson generation for the current user.
    Used for displaying real-time progress in the UI during lesson generation.

    Returns:
    {
        "status": "pending|generating_script|synthesizing_audio|combining_audio|done|error",
        "current_step": 5,
        "total_steps": 20,
        "current_word": 2,
        "total_words": 3,
        "message": "Word 2/3: Synthesizing teacher (5/20)",
        "started_at": "2024-01-15T10:30:00"
    }

    Returns null if no generation is in progress.
    """
    user = User.find_by_id(flask.g.user_id)

    progress = AudioLessonGenerationProgress.find_active_for_user(user)

    if not progress:
        return json_result({"progress": None})

    # Detect stuck generations (e.g., server restarted mid-generation)
    if progress.updated_at and datetime.utcnow() - progress.updated_at > timedelta(minutes=2):
        progress.mark_error("Generation appears to have stopped. Please try again.")
        db.session.commit()

    return json_result({"progress": progress.to_dict()})


@api.route("/set_daily_subscription_enabled", methods=["POST"])
@cross_domain
@requires_session
def set_daily_subscription_enabled():
    """Turn the daily audio subscription off/on for the current learned language.
    Config (type/subject/schedule) is remembered while off, so turning back on
    is one tap.

    Form data:
    - enabled: "true" | "false"
    - language (optional): explicit learned-language code; falls back to
      user.learned_language. Send the code the UI is showing to avoid races.
    """
    from zeeguu.core.model import DailyAudioSubscription

    user = User.find_by_id(flask.g.user_id)
    enabled = flask.request.form.get("enabled", "true").strip().lower() in ("1", "true", "yes")
    language = _resolve_subscription_language(user, flask.request.form.get("language"))
    if language is None:
        return json_result({"error": "Unknown language"}), 400

    sub = DailyAudioSubscription.find(user, language)
    if sub is None:
        # Turning off something not subscribed is the desired end state — no-op.
        # Turning on requires a subscription (we don't know the type to create).
        if not enabled:
            return json_result({"subscription_status": "not_subscribed"}), 200
        return json_result({"error": "Configure a daily lesson first"}), 404

    sub.set_enabled(enabled)
    db.session.commit()
    return json_result({"subscription_status": "active" if enabled else "off"}), 200


def _subscription_to_dict(sub):
    if sub is None:
        return {
            "lesson_type": None,
            "raw_suggestion": None,
            "enabled": False,
            "schedule_kind": None,
            "weekday_mask": None,
        }
    return {
        "lesson_type": sub.lesson_type,
        "raw_suggestion": sub.raw_suggestion,
        "enabled": sub.enabled,
        "schedule_kind": sub.schedule_kind,
        "weekday_mask": sub.weekday_mask,
    }


@api.route("/daily_subscription", methods=["GET"])
@cross_domain
@requires_session
def get_daily_subscription():
    """Current daily-audio subscription config. Source of truth for the configure
    dialog; replaces the legacy daily_audio_lesson_*_<lang> preference reads.

    Query parameters:
    - language (optional): explicit learned-language code; falls back to
      user.learned_language. Send the code the UI is showing to avoid races.

    Returns nulls/false when not subscribed."""
    from zeeguu.core.model import DailyAudioSubscription

    user = User.find_by_id(flask.g.user_id)
    language = _resolve_subscription_language(user, flask.request.args.get("language"))
    if language is None:
        return json_result({"error": "Unknown language"}), 400
    sub = DailyAudioSubscription.find(user, language)
    return json_result(_subscription_to_dict(sub)), 200


@api.route("/configure_daily_subscription", methods=["POST"])
@cross_domain
@requires_session
def configure_daily_subscription():
    """Upsert the daily-audio subscription. Replaces the legacy
    /save_user_preferences write path for daily-audio config.

    Form data:
    - lesson_type: three_words_lesson | topic | situation
    - suggestion:  verbatim subject (topic/situation), trimmed to 128 chars
    - language (optional): explicit learned-language code; falls back to
      user.learned_language. Send the code the UI is showing to avoid writing
      the new config to the wrong language after a fast switch.
    """
    user = User.find_by_id(flask.g.user_id)
    lesson_type = flask.request.form.get("lesson_type", "").strip() or THREE_WORDS_LESSON
    if lesson_type not in VALID_LESSON_TYPES:
        return json_result({"error": f"Invalid lesson_type: {lesson_type}"}), 400
    raw_suggestion = (flask.request.form.get("suggestion", "") or "").strip()[:128] or None
    language = _resolve_subscription_language(user, flask.request.form.get("language"))
    if language is None:
        return json_result({"error": "Unknown language"}), 400

    sub = _upsert_subscription(user, language, lesson_type, raw_suggestion)
    db.session.commit()
    return json_result(_subscription_to_dict(sub)), 200


def _upsert_subscription(user, language, lesson_type, raw_suggestion):
    """Daily lessons of this type and subject, on, for (user, language);
    created when there were none. The caller commits."""
    from zeeguu.core.model import DailyAudioSubscription, HiddenAudioLessonSubject

    sub = DailyAudioSubscription.find(user, language)
    before = [sub.lesson_type, sub.raw_suggestion] if sub else None
    if sub is None:
        sub = DailyAudioSubscription(user, language, lesson_type, raw_suggestion)
        db.session.add(sub)
    else:
        sub.configure(lesson_type, raw_suggestion)
    if raw_suggestion:
        # Chosen again (typed, or picked): back among the past ones of its type
        HiddenAudioLessonSubject.unhide(db.session, user, language, lesson_type, raw_suggestion)
    # The subscription keeps only the current subject; the study asks when
    # learners picked theirs (the situation list in the lesson settings).
    # A pick after a lesson is in audio_lesson_feedback instead.
    after = [lesson_type, raw_suggestion]
    if after != before:
        UserActivityData.log_server_event(
            db.session,
            user,
            EVENT_AUDIO_LESSON_SUBJECT_SET,
            language.code,
            {"from": before, "to": after},
        )
    return sub


@api.route("/audio_lesson_settings", methods=["GET"])
@cross_domain
@requires_session
def audio_lesson_settings():
    """
    The settings of how the learner's audio lessons are said, for the
    settings page: each with the step in effect and the steps to choose
    from, labeled in seconds and times at the learner's level (A0 lessons
    count differently). Saved with /save_user_preferences, under the same keys
    (audio_lesson_answer_time, audio_lesson_repetition).

    Returns {"a0", "answer_time": {"value", "choices": [{value, label}]},
    "repetition": {...}}.
    """
    from zeeguu.core.audio_lessons import lesson_tuning

    user = User.find_by_id(flask.g.user_id)
    language = user.learned_language
    if language is None:
        return json_result({"error": "No learned language: no audio lessons to set"}), 400
    a0 = lesson_tuning.learner_is_a0(user)
    choices = lesson_tuning.setting_choices(a0)
    return json_result(
        {
            "a0": a0,
            "answer_time": {
                "value": str(lesson_tuning.answer_time_for(user, language)),
                "choices": choices["answer_time"],
            },
            "repetition": {
                "value": str(lesson_tuning.repetition_for(user, language, a0)),
                "choices": choices["repetition"],
            },
        }
    )
