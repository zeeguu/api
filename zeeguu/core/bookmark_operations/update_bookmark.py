"""
Bookmark update operations - extracted from translation.py for better maintainability.

This module handles the complex logic of updating bookmarks when users edit:
- The origin word
- The translation
- The context sentence

See docs/BOOKMARK_UPDATE_LOGIC.md for detailed documentation.
"""
from string import punctuation
from urllib.parse import unquote_plus

from zeeguu.logging import log
from zeeguu.core.model import Meaning, Text, BookmarkContext, UserWord, Bookmark, Exercise


class BookmarkValidationError(Exception):
    """Raised when bookmark validation fails (e.g., word not found in context)."""

    def __init__(self, error, detail, word, context, error_type=None):
        self.error = error
        self.detail = detail
        self.word = word
        self.context = context
        self.error_type = error_type
        super().__init__(detail)

    def as_dict(self):
        return {
            "error": self.error,
            "detail": self.detail,
            "word": self.word,
            "context": self.context,
        }
from zeeguu.core.model.study_choice import StudyChoice
from zeeguu.core.word_scheduling.basicSR.basicSR import BasicSRSchedule
from zeeguu.core.word_scheduling.basicSR.four_levels_per_word import FourLevelsPerWord


def parse_update_params(request_json, bookmark):
    """
    Extract and sanitize update parameters from request.

    Args:
        request_json: Flask request.json dict
        bookmark: Original bookmark being updated

    Returns:
        dict with keys: word_str, translation_str, context_str,
                       context_identifier, context_type,
                       origin_lang_code, translation_lang_code
    """
    punctuation_extended = "»«" + punctuation

    return {
        'word_str': unquote_plus(request_json["word"]).strip(punctuation_extended),
        'translation_str': request_json["translation"],
        'context_str': request_json.get("context", "").strip(),
        'context_identifier': request_json.get("context_identifier", None),
        'context_type': request_json.get("context_identifier", {}).get("context_type"),
        'origin_lang_code': bookmark.user_word.meaning.origin.language.code,
        'translation_lang_code': bookmark.user_word.meaning.translation.language.code,
    }


def find_or_create_meaning(db_session, word_str, origin_lang_code, translation_str, translation_lang_code, user=None):
    """
    Find or create Meaning for the new word/translation pair.

    Args:
        db_session: SQLAlchemy session
        word_str: Origin word
        origin_lang_code: Language code for origin word
        translation_str: Translation text
        translation_lang_code: Language code for translation

    Returns:
        Meaning object
    """
    meaning = Meaning.find_or_create(
        db_session,
        word_str,
        origin_lang_code,
        translation_str,
        translation_lang_code,
        user=user,
    )

    print(f"[UPDATE_BOOKMARK] Found/created Meaning {meaning.id}: '{word_str}' -> '{translation_str}'")
    return meaning


def find_or_create_context(db_session, context_str, context_type, bookmark):
    """
    Find or create Text and BookmarkContext for the new context.

    Preserves position information if context hasn't changed.

    Args:
        db_session: SQLAlchemy session
        context_str: New context sentence
        context_type: Type of context (e.g., 'ArticleFragment')
        bookmark: Original bookmark

    Returns:
        tuple: (Text, BookmarkContext)
    """
    prev_context = BookmarkContext.find_by_id(bookmark.context_id)
    prev_text = Text.find_by_id(bookmark.text_id)

    is_same_text = prev_text.content == context_str
    is_same_context = prev_context and prev_context.get_content() == context_str

    # Create Text (preserves metadata if same content)
    text = Text.find_or_create(
        db_session,
        context_str,
        bookmark.user_word.meaning.origin.language,
        bookmark.text.url,
        bookmark.text.article if is_same_text else None,
        prev_text.paragraph_i if is_same_text else None,
        prev_text.sentence_i if is_same_text else None,
        prev_text.token_i if is_same_text else None,
        prev_text.in_content if is_same_text else None,
        prev_text.left_ellipsis if is_same_text else None,
        prev_text.right_ellipsis if is_same_text else None,
    )

    # Create BookmarkContext (preserves position if same content)
    context = BookmarkContext.find_or_create(
        db_session,
        context_str,
        context_type,
        bookmark.user_word.meaning.origin.language,
        prev_context.sentence_i if is_same_context else None,
        prev_context.token_i if is_same_context else None,
        prev_context.left_ellipsis if is_same_context else None,
        prev_context.right_ellipsis if is_same_context else None,
    )

    print(f"[UPDATE_BOOKMARK] Found/created Text {text.id} and Context {context.id}")
    return text, context


def transfer_schedule(db_session, old_user_word, new_user_word):
    """
    Transfer spaced repetition schedule from old to new UserWord.

    Args:
        db_session: SQLAlchemy session
        old_user_word: Original UserWord
        new_user_word: New UserWord

    Returns:
        bool: True if schedule was transferred
    """
    print(f"[UPDATE_BOOKMARK] Looking for schedule for old UserWord {old_user_word.id}...")
    old_schedule = BasicSRSchedule.find_by_user_word(old_user_word)

    if not old_schedule:
        print(f"[UPDATE_BOOKMARK] No schedule found for old UserWord {old_user_word.id}")
        return False

    print(f"[UPDATE_BOOKMARK] Found old schedule (ID: {old_schedule.id}, next_practice: {old_schedule.next_practice_time})")

    # Check if new UserWord already has a schedule
    new_schedule = BasicSRSchedule.find_by_user_word(new_user_word)

    if not new_schedule:
        print(f"[UPDATE_BOOKMARK] Creating new schedule for UserWord {new_user_word.id}...")
        # Create new schedule with same state
        new_schedule = FourLevelsPerWord(user_word=new_user_word)
        new_schedule.next_practice_time = old_schedule.next_practice_time
        new_schedule.consecutive_correct_answers = old_schedule.consecutive_correct_answers
        new_schedule.cooling_interval = old_schedule.cooling_interval
        db_session.add(new_schedule)
        print(f"[UPDATE_BOOKMARK] ✓ Transferred schedule to UserWord {new_user_word.id}")
    else:
        print(f"[UPDATE_BOOKMARK] New UserWord already has schedule (ID: {new_schedule.id}), keeping existing")

    # Delete old schedule
    print(f"[UPDATE_BOOKMARK] Deleting old schedule {old_schedule.id}...")
    db_session.delete(old_schedule)
    print(f"[UPDATE_BOOKMARK] ✓ Deleted old schedule")

    return True


def transfer_exercises(db_session, old_user_word, new_user_word):
    """
    Transfer exercise history from old to new UserWord.

    Args:
        db_session: SQLAlchemy session
        old_user_word: Original UserWord
        new_user_word: New UserWord

    Returns:
        int: Number of exercises transferred
    """
    log(f"[UPDATE_BOOKMARK] Looking for exercises for old UserWord {old_user_word.id}...")
    old_exercises = Exercise.query.filter_by(user_word_id=old_user_word.id).all()

    if not old_exercises:
        log(f"[UPDATE_BOOKMARK] No exercises found for old UserWord {old_user_word.id}")
        return 0

    log(f"[UPDATE_BOOKMARK] Found {len(old_exercises)} exercises, transferring...")
    for ex in old_exercises:
        ex.user_word_id = new_user_word.id
        db_session.add(ex)

    log(f"[UPDATE_BOOKMARK] ✓ Transferred {len(old_exercises)} exercises to UserWord {new_user_word.id}")
    return len(old_exercises)


def _learner_already_had(user_word):
    """Whether the learner had this word before it became the target of a
    move: every caller moves the bookmark only after transferring, so a word
    just created for the move has no bookmark yet."""
    return bool(
        user_word.direction
        or user_word.bookmarks()
        or user_word.is_learned()
        or user_word.study_choice is not None
    )


def preserve_learning_progress(db_session, old_user_word, new_user_word):
    """
    Preserve user's learning progress when switching UserWords.

    Transfers:
    - Level (spaced repetition level 0-3)
    - The learner's own "use in exercises" opt-in, if they made one
    - Which way it is practiced (direction, word_direction.py), "to produce"
      winning if the new word already has one

    Being fit for study is not an opt-in: fit_for_study is computed from the
    pair, and the new pair gets its own. Treating it as one forced the
    validator's 'Waymo' -> 'Waymo' into study on 2026-10-22, because the
    machine's 'Waymo' -> 'op Waymo' had been fit; 574 fixed words in prod
    carried such a forced opt-in.

    Args:
        db_session: SQLAlchemy session
        old_user_word: Original UserWord
        new_user_word: New UserWord
    """
    old_fit_for_study = old_user_word.fit_for_study
    old_level = old_user_word.level

    # Before the fit check: a word waiting for a free slot is still "to
    # understand" once a validator fix or an edit moves it. To produce (or
    # NULL, which means the same) wins over to understand, either way: a word
    # the learner already had is never made to understand.
    if old_user_word.is_to_understand():
        if not _learner_already_had(new_user_word):
            new_user_word.set_direction(db_session, old_user_word.direction, old_user_word.direction_source)
    elif new_user_word.is_to_understand():
        new_user_word.direction = old_user_word.direction
        new_user_word.direction_source = old_user_word.direction_source
        db_session.add(new_user_word)

    if not old_fit_for_study:
        print(f"[UPDATE_BOOKMARK] Old word was not fit for study, no progress to preserve")
        return

    # Transfer level
    print(f"[UPDATE_BOOKMARK] Preserving level {old_level} from old UserWord")
    new_user_word.level = old_level

    if old_user_word.study_choice == StudyChoice.STUDY:
        print(f"[UPDATE_BOOKMARK] Carrying over the learner's opt-in to exercises")
        new_user_word.choose(db_session, StudyChoice.STUDY)


def transfer_learning_progress(db_session, old_user_word, new_user_word, bookmark):
    """
    Transfer all learning data from old to new UserWord.

    Main orchestrator for transfer operations.

    Args:
        db_session: SQLAlchemy session
        old_user_word: Original UserWord
        new_user_word: New UserWord
        bookmark: Bookmark being updated
    """
    print(f"[UPDATE_BOOKMARK] UserWord changed from {old_user_word.id} to {new_user_word.id}, transferring data...")

    # Transfer schedule
    transfer_schedule(db_session, old_user_word, new_user_word)

    # Preserve learning progress (level, preferences)
    preserve_learning_progress(db_session, old_user_word, new_user_word)

    # Transfer exercises
    transfer_exercises(db_session, old_user_word, new_user_word)

    # Note: preferred_bookmark_id will be set after bookmark reassignment in main endpoint


def cleanup_old_user_word(db_session, old_user_word, moved_bookmark):
    """
    Clean up old UserWord after moving bookmark to new UserWord.

    Handles two cases:
    1. Old UserWord has no more bookmarks → delete it
    2. Old UserWord still has bookmarks → update preferred_bookmark

    Args:
        db_session: SQLAlchemy session
        old_user_word: Original UserWord that lost a bookmark
        moved_bookmark: Bookmark that was moved away
    """
    # Clear preferred_bookmark if it pointed to the moved bookmark
    if old_user_word.preferred_bookmark_id == moved_bookmark.id:
        log(f"[UPDATE_BOOKMARK] Clearing old UserWord's preferred_bookmark_id...")
        old_user_word.preferred_bookmark_id = None
        db_session.add(old_user_word)
        db_session.flush()

    # Check how many bookmarks remain
    log(f"[UPDATE_BOOKMARK] Checking remaining bookmarks for old UserWord {old_user_word.id}...")
    remaining_bookmarks = Bookmark.query.filter_by(user_word_id=old_user_word.id).count()
    log(f"[UPDATE_BOOKMARK] Remaining bookmarks: {remaining_bookmarks}")

    if remaining_bookmarks == 0:
        # Delete orphaned UserWord and its dependent records
        # Must delete interaction history first due to foreign key constraint
        # Fixes ZEEGUU-WEB-B2: IntegrityError when deleting UserWord with interaction history
        from zeeguu.core.model.user_word_interaction_history import UserWordInteractionHistory

        log(f"[UPDATE_BOOKMARK] Deleting interaction history for orphaned UserWord {old_user_word.id}...")
        UserWordInteractionHistory.query.filter_by(user_word_id=old_user_word.id).delete()

        log(f"[UPDATE_BOOKMARK] Deleting orphaned UserWord {old_user_word.id}...")
        db_session.delete(old_user_word)
        log(f"[UPDATE_BOOKMARK] ✓ Deleted orphaned UserWord {old_user_word.id}")
    elif remaining_bookmarks > 0 and old_user_word.preferred_bookmark_id is None:
        # Set new preferred bookmark
        log(f"[UPDATE_BOOKMARK] Setting new preferred bookmark for old UserWord {old_user_word.id}...")
        other_bookmarks = (
            Bookmark.query.filter_by(user_word_id=old_user_word.id)
            .order_by(Bookmark.id.asc())
            .all()
        )
        if other_bookmarks:
            old_user_word.preferred_bookmark_id = other_bookmarks[0].id
            db_session.add(old_user_word)
            log(f"[UPDATE_BOOKMARK] ✓ Updated preferred_bookmark to {other_bookmarks[0].id}")


def validate_and_update_position(bookmark, word_str, context_str):
    """
    Validate word appears in context and update position anchors.

    Args:
        bookmark: Bookmark to update
        word_str: Origin word to validate
        context_str: Context sentence

    Raises:
        BookmarkValidationError: If validation fails
    """
    from zeeguu.core.tokenization.word_position_finder import validate_single_occurrence

    language = bookmark.user_word.meaning.origin.language

    print(f"[UPDATE_BOOKMARK] Validating word position in new context...")
    validation_result = validate_single_occurrence(word_str, context_str, language)

    if not validation_result["valid"]:
        log(f"ERROR: Word validation failed for '{word_str}' in context: {validation_result['error_type']}")

        error_type = validation_result["error_type"]
        if error_type == "multiple_occurrences":
            raise BookmarkValidationError(
                error="Ambiguous word placement",
                detail=validation_result["error_message"],
                word=word_str,
                context=context_str,
                error_type=error_type,
            )
        else:
            raise BookmarkValidationError(
                error=(
                    "Word not found in context"
                    if error_type == "not_found"
                    else "Processing failed"
                ),
                detail=validation_result["error_message"],
                word=word_str,
                context=context_str,
                error_type=error_type,
            )

    # Update position anchors
    position_data = validation_result["position_data"]
    bookmark.sentence_i = position_data["sentence_i"]
    bookmark.token_i = position_data["token_i"]
    bookmark.total_tokens = position_data["total_tokens"]
    print(f"[UPDATE_BOOKMARK] ✓ Updated position: sentence_i={bookmark.sentence_i}, token_i={bookmark.token_i}")

    # Update context type if context changed
    prev_context = BookmarkContext.find_by_id(bookmark.context_id)
    if prev_context and prev_context.get_content() != context_str:
        from zeeguu.core.model.context_type import ContextType
        bookmark.context.context_type = ContextType.find_by_type(ContextType.USER_EDITED_TEXT)
        print(f"[UPDATE_BOOKMARK] ✓ Updated context type to USER_EDITED_TEXT")


def context_or_word_changed(word_str, context_str, bookmark, original_user_word, old_context_id=None, old_text_id=None):
    """
    Check if context or word has changed from original bookmark.

    Args:
        word_str: New origin word
        context_str: New context sentence
        bookmark: Original bookmark (may have been reassigned already)
        original_user_word: The UserWord before any updates (to compare against)
        old_context_id: Original context_id (if bookmark was already reassigned)
        old_text_id: Original text_id (if bookmark was already reassigned)

    Returns:
        bool: True if context or word changed
    """
    # Use provided IDs if available (bookmark may have been reassigned already)
    prev_context = BookmarkContext.find_by_id(old_context_id or bookmark.context_id)
    prev_text = Text.find_by_id(old_text_id or bookmark.text_id)

    is_same_text = prev_text.content == context_str
    is_same_context = prev_context and prev_context.get_content() == context_str
    is_same_word = original_user_word.meaning.origin.content == word_str

    # Return True if ANY of these changed (word OR context)
    word_changed = not is_same_word
    context_changed = not is_same_text or not is_same_context

    print(f"[UPDATE_BOOKMARK] context_or_word_changed check:")
    print(f"  original_word: '{original_user_word.meaning.origin.content}' -> new_word: '{word_str}'")
    print(f"  is_same_word: {is_same_word}, word_changed: {word_changed}")
    print(f"  is_same_context: {is_same_context}, context_changed: {context_changed}")
    print(f"  result: {word_changed or context_changed}")

    return word_changed or context_changed


def format_response(bookmark, new_user_word):
    """
    Format updated bookmark as dictionary for response.

    Args:
        bookmark: Updated bookmark
        new_user_word: UserWord bookmark now belongs to

    Returns:
        dict: Bookmark data ready for JSON serialization
    """
    updated_bookmark = bookmark.as_dictionary(
        with_exercise_info=True,
        with_context_tokenized=True,
        with_context=True
    )

    # Add warning if word won't appear in study list
    if not new_user_word.fit_for_study:
        updated_bookmark["_message"] = (
            "This word may not appear in your study list due to quality filters. "
            "You can still find it in the article where you saved it."
        )
        log(f"[UPDATE_BOOKMARK] ⚠️  UserWord {new_user_word.id} is not fit for study")

    print(f"[UPDATE_BOOKMARK] ✓ Update completed successfully for bookmark {bookmark.id}")
    print(f"[UPDATE_BOOKMARK] Returning: word='{updated_bookmark.get('from')}', translation='{updated_bookmark.get('to')}'")

    return updated_bookmark
