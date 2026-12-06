"""
Add a word or expression to a learner's study list, with a context sentence, and
schedule it for exercises right away.

Used by /add_custom_word (a learner typing a word in), /add_word_to_learning
(a learning card the LLM prepared for a word the learner chose) and the A0
audio lessons (the words a lesson taught the learner).

The find_or_create helpers below commit the session themselves, so nothing here
can be undone afterwards: everything that can refuse a word is checked before
anything is created.
"""

from zeeguu.core.model.study_choice import StudyChoice
from zeeguu.core.model.context_identifier import ContextIdentifier
from zeeguu.core.model.context_type import ContextType
from zeeguu.core.word_scheduling import BasicSRSchedule
from zeeguu.core.word_scheduling.basicSR.four_levels_per_word import FourLevelsPerWord


class WordNotInContext(Exception):
    """The word does not appear exactly once in the context sentence, so the
    exercises could not tell which occurrence to point at."""

    def __init__(self, error_type, message):
        super().__init__(message)
        self.error_type = error_type  # "not_found" | "multiple_occurrences" | "tokenization_failed"
        self.message = message


def word_position_in(word, context, from_lang):
    """The word's position in `context`; WordNotInContext unless it is there exactly once."""
    from zeeguu.core.tokenization.word_position_finder import validate_single_occurrence

    validation = validate_single_occurrence(word, context, from_lang)
    if not validation["valid"]:
        raise WordNotInContext(validation["error_type"], validation["error_message"])
    return validation["position_data"]


def _no_free_slot(user, language):
    from zeeguu.core.model import UserPreference

    return BasicSRSchedule.scheduled_user_words_count(
        user, language
    ) >= UserPreference.get_max_words_to_schedule(user)


def add_word_to_study(
    db_session,
    user,
    word,
    translation,
    from_lang_code,
    to_lang_code,
    context="",
    from_audio_lesson=False,
    translation_service=None,
    direction=None,
):
    """
    Returns (bookmark, user_word, schedule). schedule is None when scheduling
    refused the word -- the translation failed validation, or the learner
    already studies an equivalent meaning; user_word is then not forced into
    study. Raises WordNotInContext, before anything is created.

    from_audio_lesson: the word comes from an A0 lesson, not from the learner
    typing it in. It is recorded as such (not is_user_added, an "audio_lesson"
    interaction), and it only adds a word the learner has never studied,
    learned or decided about -- lessons repeat earlier words on purpose, and
    must neither set them back to level 1 nor undo a "don't use in exercises"
    or "I know this". Returns (None, user_word, None) for a word left alone. A
    word looked up once and never touched since is taken. Unlike a typed-in
    word it makes no study choice for the learner, so the quality checks
    apply: a whole sentence or a two-letter word is added but not studied.
    Like a typed-in word, a word the lesson had the learner say (to produce)
    is scheduled even past the learner's "max words to practice": the lesson just taught
    it, and the exercises after it should have it. A word only to understand
    is not: at the limit it is added, and waits for a free slot.

    translation_service: who produced the translation (a TranslationService
    name); by default the learner (MANUAL) or the audio lesson.

    direction: with from_audio_lesson, how the lesson taught it: Direction.PRODUCE
    (the learner says it) or Direction.UNDERSTAND (only the other person
    does). "To understand" is given only to a word the lesson creates, never
    to one the learner already had, looked up or typed in; "to
    produce" also to a word left alone, so a word an earlier lesson made "to
    understand" is to produce once a lesson has the learner say it. See
    word_direction.py.
    """
    from zeeguu.core.model import Bookmark, Language, Meaning, TranslationService
    from zeeguu.core.model.word_direction import Direction, DirectionSource
    from zeeguu.core.model.user_word import UserWord
    from zeeguu.core.model.user_word_interaction_history import UserWordInteractionHistory

    from_lang = Language.find(from_lang_code)
    if not context:
        context = word
    position = word_position_in(word, context, from_lang)

    meaning = Meaning.find_or_create(
        db_session, word, from_lang_code, translation, to_lang_code, user=user
    )
    existing = None
    if from_audio_lesson:
        existing = UserWord.query.filter_by(user=user, meaning=meaning).first()
        if existing is not None and (
            BasicSRSchedule.find(existing)
            or existing.is_learned()
            or existing.study_choice is not None
        ):
            if direction == Direction.PRODUCE:
                existing.set_direction(db_session, Direction.PRODUCE, DirectionSource.AUDIO_LESSON_A0)
            return None, existing, None

    user_word = UserWord.find_or_create(
        db_session, user, meaning, is_user_added=not from_audio_lesson
    )
    UserWordInteractionHistory.log(
        db_session,
        user_word,
        UserWordInteractionHistory.AUDIO_LESSON
        if from_audio_lesson
        else UserWordInteractionHistory.MANUAL_ADDITION,
    )

    # Bookmark.find_or_create looks this row up and fails without it.
    ContextType.find_or_create(db_session, ContextType.USER_EDITED_TEXT, commit=False)

    bookmark = Bookmark.find_or_create(
        db_session,
        user,
        word,
        from_lang_code,
        translation,
        to_lang_code,
        context,
        None,  # article_id
        None,  # source_id
        sentence_i=position["sentence_i"],
        token_i=position["token_i"],
        total_tokens=position["total_tokens"],
        c_sentence_i=position["c_sentence_i"],
        c_token_i=position["c_token_i"],
        context_identifier=ContextIdentifier(context_type=ContextType.USER_EDITED_TEXT),
        # The closest existing value; the interaction history above says
        # whether it was typed in or taught by an audio lesson.
        translation_source="user_added",
        user_word=user_word,
        translation_service=translation_service
        or (TranslationService.AUDIO_LESSON if from_audio_lesson else TranslationService.MANUAL),
    )

    user_word.preferred_bookmark = bookmark
    # Set only now, with the bookmark in place: a word left half-made by a
    # failure above keeps no choice, and the next lesson tries it again.
    if from_audio_lesson:
        # The lesson is not the learner: it makes no choice for them, so the
        # quality checks ("too many words", "too short", ...) apply as to a
        # looked-up word.
        user_word.update_fit_for_study(db_session)
    else:
        # Typed in on purpose: the learner's choice lifts the quality checks.
        user_word.choose(db_session, StudyChoice.STUDY)
    if from_audio_lesson and direction == Direction.UNDERSTAND and existing is not None:
        # The learner had it already (looked up, never studied): a lesson
        # makes "to understand" only the words it adds.
        direction = None
    if from_audio_lesson and direction:
        user_word.set_direction(db_session, direction, DirectionSource.AUDIO_LESSON_A0)

    if from_audio_lesson and user_word.is_to_understand() and _no_free_slot(user, from_lang):
        # Only the words the lesson had the learner say (to produce) go past
        # the limit; one only to understand waits for a free slot, like a
        # looked-up word (BasicSRSchedule.user_words_not_scheduled).
        db_session.add(user_word)
        return bookmark, user_word, None

    schedule = FourLevelsPerWord.find_or_create(db_session, user_word)
    if schedule is None:
        return bookmark, user_word, None

    # Validation may have settled on another user_word for a corrected meaning;
    # preserve_learning_progress carried the direction over, and the
    # learner saying it in this lesson still makes it to produce.
    if schedule.user_word is not user_word and direction == Direction.PRODUCE:
        schedule.user_word.set_direction(db_session, Direction.PRODUCE, DirectionSource.AUDIO_LESSON_A0)
    user_word = schedule.user_word
    if not from_audio_lesson:
        # Typed in again: start it over, as /add_custom_word always has.
        user_word.level = 1
    db_session.add(user_word)
    return bookmark, user_word, schedule
