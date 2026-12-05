from sqlalchemy import Column, Integer, String, Text, JSON, Enum, ForeignKey, DateTime
from sqlalchemy.orm import relationship

from zeeguu.core.model.db import db
from zeeguu.core.model.ai_generator import AIGenerator
from zeeguu.core.model.language import Language


class AudioLessonDialogue(db.Model):
    """
    Audio lesson based on a single flowing dialogue about a topic or situation.
    The dialogue is about topic immersion — not centered on specific vocabulary words.
    User words may be sprinkled in as hints but are not tracked here.

    MP3 files are stored on disk: {ZEEGUU_DATA_FOLDER}/audio/lessons/dialogue-{id}-{lang_code}.mp3
    """

    __tablename__ = "audio_lesson_dialogue"
    __table_args__ = {"mysql_collate": "utf8mb4_unicode_ci"}

    id = Column(Integer, primary_key=True)

    script = Column(Text, nullable=False)
    canonical_suggestion = Column(String(100), nullable=False)
    lesson_type = Column(String(20), nullable=False)  # "topic" or "situation"
    title = Column(String(200), nullable=True)  # specific description, e.g. "ordering pizza at a trattoria"

    language_id = Column(Integer, ForeignKey(Language.id), nullable=False)
    language = relationship(Language, foreign_keys=[language_id])

    teacher_language_id = Column(Integer, ForeignKey(Language.id), nullable=True)
    teacher_language = relationship(Language, foreign_keys=[teacher_language_id])

    difficulty_level = Column(
        Enum("A0", "A1", "A2", "B1", "B2", "C1", "C2", name="cefr_level")
    )

    # The regional variety this dialogue was voiced in. Same reasoning as on
    # audio_lesson_meaning, including the part about it being the learner's
    # dialect narrowed to what changes the voice rather than the dialect itself:
    # general dialogues are reused across users, so the accent has to be part of
    # what "already exists for this topic" means.
    variety = Column(String(2))

    duration_seconds = Column(Integer)
    is_general = Column(db.Boolean, default=False)

    # The script was written from the words this learner heard in their earlier
    # audio lessons (see audio_lessons.words_heard), so it continues *their*
    # lessons and is never reused for anyone else. Such a row is never general.
    builds_on_history = Column(db.Boolean, nullable=False, default=False)

    # Which model and prompt version actually produced this script. created_by is a
    # fixed literal and cannot answer that: the fallback chain may serve from a
    # different provider than the configured one, so it has to be recorded here.
    ai_generator_id = Column(Integer, ForeignKey(AIGenerator.id), nullable=True)
    ai_generator = relationship(AIGenerator, foreign_keys=[ai_generator_id])

    # A lesson that builds on history is written in two calls (see
    # script_generator._dialogue_for_beginner), which the fallback chain may
    # serve from different providers: ai_generator is the lesson call, this is
    # the call that wrote the dialogue -- where naturalness problems come from.
    dialogue_ai_generator_id = Column(Integer, ForeignKey(AIGenerator.id), nullable=True)
    dialogue_ai_generator = relationship(AIGenerator, foreign_keys=[dialogue_ai_generator_id])

    # When set, cache lookups skip this row and force regeneration. Existing
    # daily lesson segments that already reference it keep playing as before.
    deprecated_at = Column(DateTime, nullable=True)

    # A0 dialogues: the learner's tuning levels the lesson was written with
    # ({"pace", "repetition", "length"}, each -2..+2; lesson_tuning.py), the
    # length asked for ("minutes") and, from Dec 2026, how many exchanges of
    # the situation its dialogue was asked for ("exchanges"). The feedback
    # rows they come from can still change afterwards, so the study reads
    # what a lesson was made with here. NULL for other dialogues.
    tuning = Column(JSON, nullable=True)

    # A0 dialogues: the character the learner played ("man" / "woman") and the
    # dialogue the lesson is built around, as the dialogue call wrote it. Later
    # lessons rehearse it in that role (words_heard.earlier_dialogues). NULL
    # for other dialogues.
    learner_character = Column(String(5), nullable=True)
    dialogue_script = Column(Text, nullable=True)

    # A0 dialogues: the script as the model wrote it, with markers, once the
    # review was placed (lesson_script); `script` is its expansion. The
    # lessons reviewed are in audio_lesson_review.
    marked_script = Column(Text, nullable=True)

    def __init__(
        self,
        script,
        canonical_suggestion,
        lesson_type,
        language,
        difficulty_level=None,
        duration_seconds=None,
        teacher_language=None,
        is_general=False,
        title=None,
        ai_generator=None,
        variety=None,
        builds_on_history=False,
        dialogue_ai_generator=None,
    ):
        # Raised, not asserted: python -O drops asserts, and a general row is
        # served to other learners by find_unheard.
        if builds_on_history and is_general:
            raise ValueError("a lesson built on one learner's history cannot be general")
        self.builds_on_history = builds_on_history
        if dialogue_ai_generator:
            self.dialogue_ai_generator_id = dialogue_ai_generator.id
        self.script = script
        self.canonical_suggestion = canonical_suggestion
        self.lesson_type = lesson_type
        self.title = title
        self.language_id = language.id
        self.difficulty_level = difficulty_level
        self.variety = variety
        self.duration_seconds = duration_seconds
        self.is_general = is_general
        if teacher_language:
            self.teacher_language_id = teacher_language.id
        if ai_generator:
            self.ai_generator_id = ai_generator.id

    def __repr__(self):
        return f"<AudioLessonDialogue {self.id} '{self.canonical_suggestion}' ({self.lesson_type})>"

    @property
    def audio_file_path(self):
        lang_code = self.teacher_language.code if self.teacher_language else "en"
        return f"/audio/lessons/dialogue-{self.id}-{lang_code}.mp3"

    @classmethod
    def past_titles_for(cls, canonical_suggestion, lesson_type, language, teacher_language, difficulty_level, *, variety):
        """Get all existing titles for this topic combination."""
        results = cls.query.filter_by(
            canonical_suggestion=canonical_suggestion,
            lesson_type=lesson_type,
            language_id=language.id,
            teacher_language_id=teacher_language.id,
            difficulty_level=difficulty_level,
        ).filter(
            cls.variety == variety if variety else cls.variety.is_(None)
        ).filter(cls.title.isnot(None)).with_entities(cls.title).limit(10).all()
        return [r.title for r in results]

    @classmethod
    def find_unheard(cls, canonical_suggestion, lesson_type, language, teacher_language, difficulty_level, user, only_general=False, *, variety):
        """
        Find an existing dialogue the user hasn't heard yet.
        Returns None if all matching dialogues have been heard (or none exist).

        When only_general is True, niche dialogues are excluded — they were
        generated from another user's specific raw input and would not match
        what the current requester actually asked for.
        """
        from zeeguu.core.model.daily_audio_lesson_segment import DailyAudioLessonSegment
        from zeeguu.core.model.daily_audio_lesson import DailyAudioLesson

        # IDs of dialogues this user has already been served
        heard_ids = (
            db.session.query(DailyAudioLessonSegment.audio_lesson_dialogue_id)
            .join(DailyAudioLesson, DailyAudioLessonSegment.daily_audio_lesson_id == DailyAudioLesson.id)
            .filter(
                DailyAudioLesson.user_id == user.id,
                DailyAudioLessonSegment.audio_lesson_dialogue_id.isnot(None),
            )
        )

        query = cls.query.filter_by(
            canonical_suggestion=canonical_suggestion,
            lesson_type=lesson_type,
            language_id=language.id,
            teacher_language_id=teacher_language.id,
            difficulty_level=difficulty_level,
        ).filter(
            cls.id.notin_(heard_ids),
            cls.deprecated_at.is_(None),
            # IS NULL, not `= NULL`: see AudioLessonMeaning.find.
            cls.variety == variety if variety else cls.variety.is_(None),
        )

        if only_general:
            query = query.filter(cls.is_general.is_(True))

        return query.first()
