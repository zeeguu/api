"""
Daily lesson generator for creating audio lessons from user words.
"""

import os
import time
from datetime import datetime, timezone, timedelta
import traceback

from sqlalchemy import inspect
from sqlalchemy.orm import sessionmaker

from zeeguu.config import ZEEGUU_DATA_FOLDER
from zeeguu.core.audio_lessons.lesson_builder import LessonBuilder
from zeeguu.core.audio_lessons.lesson_script.expand import MarkupError
from zeeguu.core.audio_lessons.script_generator import (
    MEANING_LESSON_PROMPT_VERSION,
    LessonNotCorrect,
    NotAScript,
    builds_on_history as level_builds_on_history,
    generate_dialogue_script,
    generate_lesson_script,
    word_lesson_level,
)
from zeeguu.core.model.ai_generator import AIGenerator
from zeeguu.core.audio_lessons.voice_config import (
    distinguishing_variety,
    is_language_supported_for_audio,
)
from zeeguu.core.audio_lessons.voice_synthesizer import VoiceSynthesizer
from zeeguu.core.audio_lessons.word_selector import (
    MIN_LESSON_WORDS,
    select_words_for_audio_lesson,
)
from zeeguu.core.audio_lessons.words_heard import heard_lessons, history_lesson_count, latest_learner_character
from zeeguu.core.audio_lessons import (
    lesson_lifecycle,
    lesson_queries,
    lesson_tuning,
)
from zeeguu.core.audio_lessons.lesson_lifecycle import (  # noqa: F401
    _delete_challenges_and_reviews,
)
from zeeguu.core.audio_lessons.lesson_tuning import lesson_minutes_for, tuning_for
from zeeguu.core.model.audio_challenge import AudioChallenge
from zeeguu.core.model.audio_lesson_review import AudioLessonReview
from zeeguu.core.audio_lessons.next_situations import suggest_next_situations
from zeeguu.core.model import (
    db,
    User,
    Language,
    AudioLessonMeaning,
    DailyAudioLesson,
    AudioLessonGenerationProgress,
)
from zeeguu.core.model.audio_lesson_dialogue import AudioLessonDialogue
from zeeguu.core.model.audio_lesson_feedback import AudioLessonFeedback
from zeeguu.core.model.audio_lesson_refusal import AudioLessonRefusal
from zeeguu.core.model.daily_lesson_generation_log import DailyLessonGenerationLog
from zeeguu.core.model.db import db as flask_db  # the module `db` above has no engine
from zeeguu.core.model.user_language import UserLanguage
from zeeguu.core.model.user_preference import UserPreference
from zeeguu.core.word_scheduling.basicSR.four_levels_per_word import FourLevelsPerWord
from zeeguu.core.audio_lessons.lesson_script.voices import MAN, WOMAN
from zeeguu.logging import log


def _ai_generator_for(generated):
    """
    Record which model and which prompt actually produced a script.

    Both are only knowable here: the fallback chain can serve from a different
    provider than the one configured, and the prompt file is chosen per call.
    """
    return AIGenerator.find_or_create(
        db.session, generated.model_name, prompt_version=generated.prompt_version
    )


def _lookup_sentence(user_word):
    """The sentence the learner looked the word up in, or None. Never the
    "[Context deleted]" placeholder: the lesson check would judge the pair
    against it as if it were the sentence."""
    bookmark = user_word.preferred_bookmark
    if not bookmark or not (bookmark.context or bookmark.text):
        return None
    sentence = bookmark.get_context()
    return None if sentence == "[Context deleted]" else sentence


# Words selected beyond those a Vocabulary lesson teaches, to stand in for words
# the lesson check refuses. Without them, a refusal shrank the lesson: on
# 2026-12-02 a learner got a Vocabulary lesson of one word. Refusals are
# recorded (AudioLessonRefusal), so a refused word is not selected again.
SPARE_WORDS = 3


class DailyLessonGenerator:
    """Generates daily audio lessons for users."""

    def __init__(self):
        self._voice_synthesizer = None
        self._lesson_builder = None

    @property
    def voice_synthesizer(self):
        if self._voice_synthesizer is None:
            self._voice_synthesizer = VoiceSynthesizer()
        return self._voice_synthesizer

    @property
    def lesson_builder(self):
        if self._lesson_builder is None:
            self._lesson_builder = LessonBuilder()
        return self._lesson_builder

    def prepare_lesson_generation(
        self,
        user,
        timezone_offset=0,
        canonical_suggestion=None,
        lesson_type="three_words_lesson",
        raw_suggestion=None,
        nightly=False,
    ):
        """
        Validate and prepare for lesson generation (synchronous, fast).
        Returns either an error/existing-lesson dict, or a preparation dict
        with all info needed to generate in the background.

        Args:
            user: The User object to generate a lesson for
            timezone_offset: Client's timezone offset in minutes from UTC
            canonical_suggestion: Canonicalized topic/situation (max 100 chars)
            lesson_type: Optional type ("topic" or "situation")
            raw_suggestion: The subject as the learner typed or chose it, which
                the lesson's settings are compared on (lesson_regeneration)
            nightly: Asked for by the nightly job, not by the learner (only
                what the log calls the day's first lesson)

        What it does with today's lesson (lesson_regeneration): none yet, it
        prepares one; one made with the settings asked for, it returns it;
        one made with other settings, it prepares a new one in its place
        while the day's regeneration is left, else returns the one there is.
        None left after the day's lesson was deleted: no lesson (429).

        Returns:
            Dictionary with either error info, existing lesson, or preparation data
        """
        from zeeguu.core.audio_lessons import lesson_regeneration

        language = user.learned_language
        wanted = lesson_regeneration.settings_for(
            user, language, lesson_type, raw_suggestion or canonical_suggestion
        )
        replaced = None  # today's lesson, when this is a regeneration
        log(
            f"[prepare_lesson_generation] Starting for user {user.id} ({user.name}), timezone_offset={timezone_offset}"
        )

        # Check if a lesson already exists for today
        existing_lesson = lesson_queries.get_todays_lesson_for_user(
            user, timezone_offset, data_folder=ZEEGUU_DATA_FOLDER
        )
        if existing_lesson.get("lesson_id"):
            lesson = DailyAudioLesson.query.get(existing_lesson["lesson_id"])
            if not lesson_regeneration.settings_changed(lesson, wanted):
                return existing_lesson
            if not lesson_regeneration.has_regeneration_left(user, timezone_offset):
                return existing_lesson
            replaced = lesson
            log(f"[prepare_lesson_generation] Settings changed: regenerating lesson {lesson.id}")
        elif existing_lesson.get("error") and existing_lesson.get("status_code") == 404:
            # Stale lesson record with missing audio file — delete it so we can regenerate
            log(
                f"[generate_daily_lesson_for_user] Found stale lesson with missing audio, deleting..."
            )
            lesson_lifecycle.delete_todays_lesson_for_user(
                user, timezone_offset, data_folder=ZEEGUU_DATA_FOLDER
            )

        generation_kind = lesson_regeneration.generation_kind(
            user, language, timezone_offset, nightly=nightly
        )
        if (
            generation_kind == DailyLessonGenerationLog.REGENERATION
            and not lesson_regeneration.has_regeneration_left(user, timezone_offset)
        ):
            # Today's lesson was made and deleted (More > Delete), and the
            # day's regeneration is used
            message = "You've had today's lessons. A new one comes tomorrow."
            # message: what the app's rate-limit notice shows (buildRateLimitError)
            return {"error": message, "message": message, "status_code": 429}

        # Select words for the lesson (only required for vocabulary lessons)
        is_dialogue = canonical_suggestion and lesson_type in ("topic", "situation")
        selected_words, unscheduled_words = [], []
        words_wanted = UserPreference.get_audio_lesson_words(user)
        if not is_dialogue:
            selected_words, unscheduled_words = self.select_words_for_lesson(
                user, words_wanted, return_unscheduled_info=True
            )
            log(
                f"[prepare_lesson_generation] Selected {len(selected_words)} words for a lesson of {words_wanted}"
            )
            if len(selected_words) < MIN_LESSON_WORDS:
                return {
                    "error": "No words available for an audio lesson. Words from audio lessons in the last 14 days are not picked again.",
                    "available_words": len(selected_words),
                    "status_code": 400,
                }

        # Get user's languages and CEFR level
        origin_language = user.learned_language.code
        translation_language = user.native_language.code
        from zeeguu.core.audio_lessons.script_generator import audio_lesson_level

        cefr_level = audio_lesson_level(user)

        # The learner's dialect, narrowed to a variety that actually changes the
        # voice so that choosing the one already in effect does not fork the shared
        # cache into a second identical copy. Resolved here, next to the other two
        # languages, so the background thread is handed a value rather than a user
        # to look it up on.
        voice_variety = distinguishing_variety(
            origin_language, UserLanguage.dialect_for(user, user.learned_language)
        )

        # Check if language is supported for audio generation
        if not is_language_supported_for_audio(origin_language):
            return {
                "error": f"Audio lessons are not yet available for {user.learned_language.name}",
                "status_code": 400,
            }

        # Check if native language is supported for teacher voice
        if not is_language_supported_for_audio(translation_language):
            return {
                "error": f"Audio lessons are not yet available for speakers of {user.native_language.name}",
                "status_code": 400,
            }

        # Check if a generation is already in progress for this user
        active_progress = AudioLessonGenerationProgress.find_active_for_user(user)
        if active_progress:
            return {
                "error": "A lesson is already being generated. Please wait for it to complete.",
                "in_progress": True,
                "status_code": 409,
            }

        # Create progress tracking record
        # Dialogue lessons (topic/situation) generate one segment; auto generates per-word
        is_dialogue = canonical_suggestion and lesson_type in ("topic", "situation")
        progress_total = 1 if is_dialogue else min(words_wanted, len(selected_words))
        progress = AudioLessonGenerationProgress.create_for_user(
            user=user, total_segments=progress_total, language=user.learned_language
        )
        db.session.commit()  # Commit so frontend can see it immediately

        # Last, once nothing above can refuse the regeneration
        if replaced is not None:
            lesson_regeneration.delete_if_unheard(user, replaced, data_folder=ZEEGUU_DATA_FOLDER)

        # Return preparation data for background generation
        return {
            "selected_word_ids": [w.id for w in selected_words],
            "words_wanted": words_wanted,
            "unscheduled_word_ids": [w.id for w in unscheduled_words],
            "origin_language": origin_language,
            "translation_language": translation_language,
            "cefr_level": cefr_level,
            "voice_variety": voice_variety,
            "progress_id": progress.id,
            "canonical_suggestion": canonical_suggestion,
            "lesson_type": lesson_type,
            "made_with": wanted,
            "generation_kind": generation_kind,
        }

    def select_words_for_lesson(
        self, user: User, num_words: int = 3, return_unscheduled_info: bool = False
    ):
        """
        Select words for a daily audio lesson: the num_words it should teach,
        in the learner's word priority, then SPARE_WORDS more to stand in for
        any the lesson check refuses (generate_daily_lesson).
        """
        return select_words_for_audio_lesson(
            user,
            num_words,
            return_unscheduled_info=return_unscheduled_info,
            priority=UserPreference.get_audio_lesson_word_priority(user),
            spares=SPARE_WORDS,
        )

    def fix_refused_pair(self, user_word, refusal):
        """
        The lesson check found this word's pair wrong and the pair-only verdict
        confirmed it: apply that verdict the way the translation validator
        applies its own, moving the learner to the corrected pair with their
        progress (2026-10-19). Call it after your
        own transaction has ended: it commits. A failure is reported, not
        raised: the lesson has already left the word out.
        """
        from zeeguu.core.llm_services.validation_service import UserWordValidationService

        try:
            UserWordValidationService.fix_with_verdict(db.session, user_word, refusal.pair_verdict)
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            log(f"[lesson check] could not apply the pair fix for user_word {user_word.id}: {e}")
            from sentry_sdk import capture_exception

            capture_exception(e)

    def generate_audio_lesson_meaning(
        self,
        user_word,
        origin_language,
        translation_language,
        cefr_level,
        *,
        progress=None,
        voice_variety,
    ):
        """
        Generate an AudioLessonMeaning for a specific user word.
        Only used in auto mode (no topic/situation).
        """
        cefr_level = word_lesson_level(cefr_level)
        meaning = user_word.meaning
        teacher_lang = Language.find_or_create(translation_language)

        existing_lesson = AudioLessonMeaning.find(
            meaning=meaning, teacher_language=teacher_lang, variety=voice_variety
        )
        if existing_lesson:
            fs_path = ZEEGUU_DATA_FOLDER + existing_lesson.audio_file_path
            if os.path.exists(fs_path):
                return existing_lesson
            log(
                f"[generate_audio_lesson_meaning] DB row {existing_lesson.id} exists but audio file missing at {fs_path}; re-synthesizing from stored script"
            )
            self.voice_synthesizer.generate_lesson_audio(
                audio_lesson_meaning_id=existing_lesson.id,
                teacher_language_code=translation_language,
                script=existing_lesson.script,
                language_code=origin_language,
                cefr_level=cefr_level,
                variety=voice_variety,
            )
            return existing_lesson

        # Update progress: generating script
        if progress:
            progress.update_generating_script()
            db.session.commit()

        context = _lookup_sentence(user_word)
        try:
            generated = generate_lesson_script(
                origin_word=meaning.origin.content,
                translation_word=meaning.translation.content,
                origin_language=origin_language,
                translation_language=translation_language,
                cefr_level=cefr_level,
                context=context,
            )
        except (LessonNotCorrect, NotAScript) as e:
            # Recorded in a session of its own: callers roll theirs back on
            # errors, and without a record the precompute cron would generate
            # and refuse this word again every night. Also for a wrong pair,
            # whose fix (fix_refused_pair, applied by the caller after its own
            # transaction) does not always stop the meaning being picked: a
            # fix that changes the word leaves it as it was. A failure to
            # record must not replace the refusal, or the learner loses the
            # whole lesson instead of this one word.
            separate_session = sessionmaker(bind=flask_db.engine)()
            try:
                AudioLessonRefusal.record(
                    separate_session,
                    meaning.id,
                    teacher_lang.id,
                    MEANING_LESSON_PROMPT_VERSION,
                    AudioLessonRefusal.NOT_CORRECT
                    if isinstance(e, LessonNotCorrect)
                    else AudioLessonRefusal.NOT_A_SCRIPT,
                    str(e),
                )
                separate_session.commit()
            except Exception as recording_error:
                separate_session.rollback()
                log(f"[lesson check] could not record the refusal of '{meaning.origin.content}': {recording_error}")
                from sentry_sdk import capture_exception

                capture_exception(recording_error)
            finally:
                separate_session.close()
            raise

        # Update progress: script done
        if progress:
            progress.update_script_done()
            db.session.commit()

        script = generated.script
        audio_lesson_meaning = AudioLessonMeaning(
            meaning=meaning,
            script=script,
            difficulty_level=cefr_level,
            teacher_language=teacher_lang,
            ai_generator=_ai_generator_for(generated),
            variety=voice_variety,
        )
        # As for a dialogue: the marked script it was expanded from (v7)
        audio_lesson_meaning.marked_script = generated.marked
        db.session.add(audio_lesson_meaning)
        db.session.flush()  # Get the ID

        # Create progress callback for voice synthesizer
        def on_audio_progress(current, total, voice_type):
            if progress:
                progress.update_segment(current, total, voice_type)
                db.session.commit()

        # Generate MP3 from script
        mp3_path = self.voice_synthesizer.generate_lesson_audio(
            audio_lesson_meaning_id=audio_lesson_meaning.id,
            teacher_language_code=translation_language,
            script=script,
            language_code=origin_language,
            cefr_level=cefr_level,
            on_progress=on_audio_progress if progress else None,
            variety=voice_variety,
        )

        # Update progress: combining
        if progress:
            progress.update_combining()
            db.session.commit()

        # Calculate duration
        duration_seconds = self.voice_synthesizer.get_audio_duration(mp3_path)
        audio_lesson_meaning.duration_seconds = duration_seconds

        return audio_lesson_meaning

    def generate_audio_lesson_dialogue(
        self,
        user,
        origin_language,
        translation_language,
        cefr_level,
        canonical_suggestion,
        lesson_type,
        *,
        progress=None,
        is_general=False,
        raw_suggestion=None,
        voice_variety,
    ):
        """
        Generate an AudioLessonDialogue — one flowing conversation about a topic/situation.
        Reuses an existing dialogue the user hasn't heard yet, or generates a new one.

        canonical_suggestion is used as a cache key for dedup/reuse across users.
        raw_suggestion is the user's original input and is what actually drives
        content generation, so specific details are not lost to canonicalization.
        """
        learned_lang = Language.find_or_create(origin_language)
        teacher_lang = Language.find_or_create(translation_language)

        # An A0 learner knows only what their earlier lessons taught them, so
        # their lesson is written from that (words_heard) and is theirs alone:
        # nothing is reused from or for anyone else.
        builds_on_history = level_builds_on_history(cefr_level)
        heard = None
        learner_character = None
        past_titles = None
        tuning = None
        lesson_minutes = None

        if builds_on_history:
            heard = heard_lessons(user, learned_lang)
            # The character the learner chose. Unset (or the old "either"):
            # the one of their latest lesson, heard or not, so nobody changes
            # gender from one lesson to the next; in many languages the words
            # they say depend on it. Only a first lesson with nothing chosen
            # has to pick.
            learner_character = (
                UserPreference.get_audio_lesson_character(user)
                or latest_learner_character(user, learned_lang)
                or (MAN if history_lesson_count(user, learned_lang) % 2 == 0 else WOMAN)
            )
            # What the learner said about their earlier lessons: pace,
            # repetition, length (lesson_tuning.py).
            tuning = tuning_for(user, learned_lang)
            lesson_minutes = lesson_minutes_for(user, learned_lang)
            is_general = False
        else:
            # Try to find an existing dialogue the user hasn't heard yet.
            # Only general dialogues are reused across users; niche dialogues are
            # too specific to be safely served to anyone but the original requester.
            existing = AudioLessonDialogue.find_unheard(
                canonical_suggestion=canonical_suggestion,
                lesson_type=lesson_type,
                language=learned_lang,
                teacher_language=teacher_lang,
                difficulty_level=cefr_level,
                user=user,
                only_general=True,
                variety=voice_variety,
            )
            if existing:
                return existing

            # Collect past titles for this topic to avoid repetition
            past_titles = AudioLessonDialogue.past_titles_for(
                canonical_suggestion=canonical_suggestion,
                lesson_type=lesson_type,
                language=learned_lang,
                teacher_language=teacher_lang,
                difficulty_level=cefr_level,
                variety=voice_variety,
            )

        # Update progress
        if progress:
            progress.start_segment(1, segment_name=canonical_suggestion)
            progress.update_generating_script()
            db.session.commit()

        # Drive content from the raw user input so specific details are preserved.
        # Fall back to canonical only if no raw input was provided.
        content_suggestion = raw_suggestion or canonical_suggestion
        title, generated = generate_dialogue_script(
            origin_language=origin_language,
            translation_language=translation_language,
            suggestion=content_suggestion,
            lesson_type=lesson_type,
            cefr_level=cefr_level,
            past_titles=past_titles,
            heard=heard,
            learner_character=learner_character,
            tuning=tuning,
            lesson_minutes=lesson_minutes,
        )

        if progress:
            progress.update_script_done()
            db.session.commit()

        # Create the dialogue record
        script = generated.script
        dialogue = AudioLessonDialogue(
            script=script,
            canonical_suggestion=canonical_suggestion,
            lesson_type=lesson_type,
            language=learned_lang,
            difficulty_level=cefr_level,
            teacher_language=teacher_lang,
            is_general=is_general,
            title=title,
            ai_generator=_ai_generator_for(generated),
            variety=voice_variety,
            builds_on_history=builds_on_history,
            dialogue_ai_generator=(
                _ai_generator_for(generated.dialogue) if generated.dialogue else None
            ),
        )
        # The script as the model wrote it, with markers: A0 lessons, and those
        # above A0 on a marked prompt. Expanded again from it, a shared lesson
        # can be said at another learner's pace without asking the model again.
        dialogue.marked_script = generated.marked
        if builds_on_history:
            dialogue.learner_character = learner_character
            dialogue.dialogue_script = generated.dialogue.script if generated.dialogue else None
        if tuning is not None:
            # "minutes" is the length asked for; "length" stays for the study,
            # which reads the lessons written before length was a setting.
            # "exchanges" is how far its situation was asked to go
            # (lesson_tuning.exchanges_for), so lessons can be compared by it.
            dialogue.tuning = {
                **lesson_tuning.as_dict(tuning),
                "minutes": lesson_minutes,
                "exchanges": generated.exchanges,
            }
        db.session.add(dialogue)
        db.session.flush()  # Get the ID
        # Its challenges, for later lessons to review; and what it reviews, so the
        # next lessons space their reviews (lesson_review.py).
        for position, challenge in enumerate(generated.challenges or ()):
            db.session.add(AudioChallenge(dialogue.id, position, challenge))
        for challenge_id in generated.reviewed or ():
            db.session.add(AudioLessonReview(dialogue.id, challenge_id))

        # Progress callback
        def on_audio_progress(current, total, voice_type):
            if progress:
                progress.update_segment(current, total, voice_type)
                db.session.commit()

        # Generate audio
        mp3_path = self.voice_synthesizer.generate_dialogue_audio(
            dialogue_id=dialogue.id,
            teacher_language_code=translation_language,
            script=script,
            language_code=origin_language,
            cefr_level=cefr_level,
            on_progress=on_audio_progress if progress else None,
            variety=voice_variety,
        )

        if progress:
            progress.update_combining()
            db.session.commit()

        dialogue.duration_seconds = self.voice_synthesizer.get_audio_duration(mp3_path)

        return dialogue

    def _say_at_learners_pace(self, user, daily_lesson, language, parts):
        """
        A lesson's shared parts above A0 (its dialogue, or its word lessons),
        to be said at the pace and repetition the learner asked for: recorded
        on the lesson (dialogue_tuning), and build_daily_lesson says their
        marked scripts expanded with it, straight into the lesson's audio, all
        at one pace. language: the lesson's learned language, as its parts
        were written in (the learner may have switched since it was asked
        for). A learner whose tuning is the default keeps the shared audio,
        and so does a lesson with a part without a marked script (a word
        lesson from before markers, reused), which could only be said as it
        is: one pace for the whole lesson.
        """
        if not parts or not all(part.marked_script for part in parts):
            return
        tuning = tuning_for(user, language)
        if lesson_tuning.shared_lesson_values(tuning) == lesson_tuning.shared_lesson_values():
            return
        daily_lesson.dialogue_tuning = lesson_tuning.as_dict(tuning)

    @staticmethod
    def _fail(progress, message, daily_lesson):
        """
        End a failed generation: no lesson is left behind, and the error is
        recorded.

        A half-built lesson (no audio, often no segments) that stays in the
        database is worse than none: the learner's app finds a lesson for
        today it cannot play (404, loading forever), and the nightly job
        counts them as paused on it (9 Dec 2026, "German politics"; 6 such
        lessons in prod). It got there two ways: the error was committed
        before the rollback, and commits made along the way (each word's
        progress, the word lessons saved to the shared cache) saved the
        pending lesson with them. So: roll back, then delete the lesson if a
        commit had already saved it (its segments go with it), then record
        the error. Its dialogue and word lessons stay: they are a cache the
        next attempt reuses. The progress row survives the rollback: it was
        committed when generation started.
        """
        db.session.rollback()
        if daily_lesson is not None and inspect(daily_lesson).persistent:
            db.session.delete(daily_lesson)
        if progress:
            progress.mark_error(message)
        db.session.commit()

    def generate_daily_lesson(
        self,
        user: User,
        selected_words: list,
        unscheduled_words: list,
        origin_language: str,
        translation_language: str,
        cefr_level: str,
        progress: AudioLessonGenerationProgress = None,
        raw_suggestion: str = None,
        canonical_suggestion: str = None,
        lesson_type: str = None,
        is_general: bool = False,
        *,
        voice_variety: str,
        words_wanted: int = None,
        made_with: dict = None,
        generation_kind: str = DailyLessonGenerationLog.REQUESTED,
    ) -> dict:
        """
        Generate a daily audio lesson for the given user with specific words.

        Args:
            user: The user to generate lesson for (for lesson ownership)
            selected_words: The UserWords to teach, in order, then the spares
                that stand in for words the lesson check refuses
            unscheduled_words: Those of selected_words not yet scheduled; they
                are scheduled only if the lesson teaches them
            words_wanted: How many of selected_words to teach; None for all
            origin_language: Language code for the words being learned (e.g. 'es', 'da')
            translation_language: Language code for translations (e.g. 'en')
            cefr_level: CEFR level for the lesson (e.g. 'A1', 'B2')
            voice_variety: ISO 3166-1 alpha-2 country of the variety to read the
                lesson in (e.g. 'BE' for Flemish), or None to read it in the
                language's default locale. Required rather than defaulted, so a
                caller that has not thought about accents cannot pass for one
                whose learner asked for no particular accent
            canonical_suggestion: Optional short topic hint for the LLM
            lesson_type: Optional type ("topic" or "situation")
            made_with: The learner's settings the lesson is made with
                (lesson_regeneration.settings_for); worked out here when not given
            generation_kind: What the log of lessons made records this one as
                (DailyLessonGenerationLog.kind, from prepare_lesson_generation)

        Returns:
            Dictionary with lesson details or error information
        """
        from zeeguu.core.audio_lessons import lesson_regeneration
        start_time = time.time()
        # Words whose pair the check found wrong: fixed after this lesson's
        # transaction has ended, whichever way it ends (fix_refused_pair)
        pairs_to_fix = []
        daily_lesson = None  # for _fail, when generation fails before it exists

        try:
            log(
                f"[generate_daily_lesson] Starting lesson generation for user {user.id} with {len(selected_words)} words"
            )

            # Create daily lesson
            daily_lesson = DailyAudioLesson(
                user=user,
                created_by="generate_daily_lesson_v1",
                language=user.learned_language,
                raw_suggestion=raw_suggestion,
                canonical_suggestion=canonical_suggestion,
                lesson_type=lesson_type,
            )
            daily_lesson.made_with = made_with or lesson_regeneration.settings_for(
                user, user.learned_language, lesson_type, raw_suggestion or canonical_suggestion
            )
            db.session.add(daily_lesson)
            log(f"[generate_daily_lesson] Created daily lesson object")

            if words_wanted is None:
                words_wanted = len(selected_words)

            # Words the correctness check would not let us teach (auto mode only)
            refused = []
            taught = []  # the words the lesson teaches (auto mode)
            meaning_lessons = []  # the word lessons it plays (auto mode)

            # Branch: topic/situation → single dialogue; auto → per-word meaning lessons
            if canonical_suggestion and lesson_type in ("topic", "situation"):
                # Generate one flowing dialogue incorporating all words
                try:
                    audio_lesson_dialogue = self.generate_audio_lesson_dialogue(
                        user, origin_language, translation_language,
                        cefr_level, canonical_suggestion, lesson_type,
                        progress=progress,
                        is_general=is_general,
                        raw_suggestion=raw_suggestion,
                        voice_variety=voice_variety,
                    )
                except Exception as e:
                    log(f"[generate_daily_lesson] Failed to generate dialogue: {str(e)}")
                    self._fail(progress, f"Failed to generate dialogue: {str(e)}", daily_lesson)
                    return {"error": f"Failed to generate dialogue: {str(e)}"}

                daily_lesson.add_dialogue_segment(
                    audio_lesson_dialogue=audio_lesson_dialogue, sequence_order=1
                )
                takes_feedback = audio_lesson_dialogue.builds_on_history or audio_lesson_dialogue.marked_script
                if takes_feedback and (audio_lesson_dialogue.builds_on_history or lesson_type == "situation"):
                    # Offered when the lesson ends, next to "stay here". Not for
                    # a dialogue from before markers (reused from the cache): its
                    # lesson takes no feedback, and they would never be shown.
                    daily_lesson.next_situations = suggest_next_situations(
                        user, daily_lesson.language, canonical_suggestion, cefr_level
                    )
                if not audio_lesson_dialogue.builds_on_history:
                    self._say_at_learners_pace(
                        user, daily_lesson, audio_lesson_dialogue.language, [audio_lesson_dialogue]
                    )
            else:
                # Auto mode: generate individual meaning lessons per word
                # In order, until words_wanted are taught: a refused word's
                # place goes to the next one, a spare when the lesson's own
                # words run out.
                for user_word in selected_words:
                    if len(taught) == words_wanted:
                        break
                    meaning = user_word.meaning
                    log(
                        f"[generate_daily_lesson] Processing word {len(taught)+1}/{words_wanted}: {meaning.origin.content}"
                    )

                    # Update progress for this word
                    if progress:
                        progress.start_segment(len(taught) + 1, segment_name=meaning.origin.content)
                        db.session.commit()

                    # Generate individual audio lesson meaning
                    try:
                        audio_lesson_meaning = self.generate_audio_lesson_meaning(
                            user_word, origin_language, translation_language, cefr_level,
                            progress=progress,
                            voice_variety=voice_variety,
                        )
                    except (LessonNotCorrect, NotAScript, MarkupError) as e:
                        # A word we cannot teach correctly is left out, not the
                        # learner's whole lesson: on 2026-10-18 the check refused
                        # half of a 30-lesson sample, mostly for pairs that are
                        # wrong in our data (connu → experienced, dem → De wandeling).
                        # Same for a word the model will not write a lesson for,
                        # and one whose script came back twice without its
                        # [answer] markers: a format slip, so not recorded as a
                        # refusal (generate_audio_lesson_meaning), and tried again
                        # another day.
                        log(f"[generate_daily_lesson] Leaving out '{meaning.origin.content}': {e}")
                        refused.append(user_word)
                        if isinstance(e, LessonNotCorrect) and e.about_the_data:
                            pairs_to_fix.append((user_word, e))
                        continue
                    except Exception as e:
                        log(
                            f"[generate_daily_lesson] Failed to generate audio lesson meaning for {meaning.origin.content}: {str(e)}"
                        )
                        self._fail(progress, f"Failed on word '{meaning.origin.content}': {str(e)}", daily_lesson)
                        return {
                            "error": f"Failed to generate audio lesson meaning: {str(e)}",
                            "word": meaning.origin.content,
                        }

                    meaning_lessons.append(audio_lesson_meaning)
                    taught.append(user_word)
                    daily_lesson.add_meaning_segment(
                        audio_lesson_meaning=audio_lesson_meaning,
                        sequence_order=len(taught),
                    )

                # Not for an A0 learner: their settings count in A0 steps,
                # which word lessons (written at A1) do not have, so these
                # play as they are (lesson_feedback._level_said_at)
                if not lesson_tuning.learner_is_a0(user):
                    self._say_at_learners_pace(
                        user, daily_lesson, Language.find_or_create(origin_language), meaning_lessons
                    )

                if not taught:
                    words = ", ".join(w.meaning.origin.content for w in refused)
                    message = f"No word could be taught correctly: {words}"
                    log(f"[generate_daily_lesson] {message}")
                    self._fail(progress, message, daily_lesson)
                    return {"error": message}

            # Build the final concatenated MP3 for the daily lesson
            try:
                daily_mp3_path = self.lesson_builder.build_daily_lesson(
                    daily_lesson, self.voice_synthesizer, variety=voice_variety
                )

                # Calculate total duration
                total_duration = self.voice_synthesizer.get_audio_duration(
                    daily_mp3_path
                )
                daily_lesson.duration_seconds = total_duration

            except Exception as e:
                log(f"[generate_daily_lesson] Failed to build daily lesson: {str(e)}")
                self._fail(progress, f"Failed to build daily lesson: {str(e)}", daily_lesson)
                return {"error": f"Failed to build daily lesson: {str(e)}"}

            # In the lesson's transaction: a failed generation is not logged
            db.session.flush()
            lesson_regeneration.log_generation(user, daily_lesson, generation_kind)

            # Words not yet scheduled are scheduled once the lesson teaches
            # them, and only then: a spare left unused stays as it was. The
            # word selector already checked there is room in the schedule.
            # Last, once the lesson is built: find_or_create commits by
            # itself, so a schedule made before a failed build outlived the
            # lesson, and the learner practiced a word no lesson taught.
            unscheduled_ids = {w.id for w in unscheduled_words}
            for user_word in taught:
                if user_word.id in unscheduled_ids:
                    FourLevelsPerWord.find_or_create(db.session, user_word)
                    log(
                        f"[generate_daily_lesson] Scheduled unscheduled word: {user_word.meaning.origin.content}"
                    )

            # Mark progress as done
            if progress:
                progress.mark_done()

            db.session.commit()

            end_time = time.time()
            generation_time = end_time - start_time
            log(f"Daily lesson generation completed in {generation_time:.2f} seconds")

            return {
                "lesson_id": daily_lesson.id,
                "audio_url": f"/audio/daily_lessons/{daily_lesson.id}.mp3",
                "duration_seconds": daily_lesson.duration_seconds,
                "generation_time_seconds": round(generation_time, 2),
                "words": [w.as_dictionary() for w in taught],
            }

        except Exception as e:
            self._fail(progress, str(e), daily_lesson)
            log(
                f"[generate_daily_lesson] Unexpected error in daily lesson generation: {str(e)}"
            )

            log(f"[generate_daily_lesson] Traceback: {traceback.format_exc()}")
            return {"error": f"Unexpected error: {str(e)}"}

        finally:
            for user_word, refusal in pairs_to_fix:
                self.fix_refused_pair(user_word, refusal)
