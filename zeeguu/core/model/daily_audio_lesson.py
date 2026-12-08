import uuid
from datetime import datetime
from collections import Counter
from sqlalchemy import Column, DateTime, Integer, JSON, ForeignKey, TIMESTAMP
from sqlalchemy.orm import relationship

from zeeguu.core.model.db import db
from zeeguu.core.model.user import User
from zeeguu.core.model.language import Language


def _word_with_translation(meaning):
    translation = meaning.translation.content if meaning.translation else None
    return f"{meaning.origin.content} ({translation})" if translation else meaning.origin.content


class DailyAudioLesson(db.Model):
    """
    Daily audio lesson that combines multiple meaning lessons for a user.
    MP3 files are stored on disk with filename pattern: {id}.mp3
    Tracks user interaction including completion status and pause/resume functionality.
    """

    __tablename__ = "daily_audio_lesson"
    __table_args__ = {"mysql_collate": "utf8mb4_unicode_ci"}

    id = Column(Integer, primary_key=True)

    user_id = Column(Integer, ForeignKey(User.id, ondelete="CASCADE"), nullable=False)
    user = relationship(User, backref="daily_audio_lessons")

    language_id = Column(Integer, ForeignKey(Language.id), nullable=True)
    language = relationship(Language)

    voice_config = Column(JSON)
    duration_seconds = Column(Integer)

    created_at = Column(TIMESTAMP, default=datetime.utcnow)
    created_by = Column(db.String(255), nullable=False)

    # User interaction tracking
    recommended_at = Column(TIMESTAMP, default=datetime.utcnow)
    last_completed_at = Column(TIMESTAMP)
    listened_count = Column(Integer, default=0)

    # Pause/resume tracking
    last_paused_at = Column(TIMESTAMP)
    # Where to RESUME from — the last position, which can move BACKWARDS when the
    # learner rewinds/scrubs back. Do not use this for engagement (see below).
    pause_position_seconds = Column(Integer, default=0)
    # Furthest position ever reached, monotonic (never decreases). This is the
    # honest "how much did they actually hear" measure. pause_position can drop
    # below it on a rewind, which is why engagement must read THIS, not that.
    max_position_seconds = Column(Integer, default=0)

    raw_suggestion = Column(db.String(128), nullable=True)
    canonical_suggestion = Column(db.String(128), nullable=True)
    lesson_type = Column(db.String(20), nullable=True)

    # A0 lessons: when the words the lesson taught were put on the learner's
    # study list (see audio_lessons/lesson_words.py). Set when that starts, so
    # two "complete" requests at once run it once; set back to NULL when it
    # fails, so it is tried again. NULL for every other lesson.
    words_scheduled_at = Column(DateTime, nullable=True)

    # A0 lessons: three situations the learner could move on to next, suggested
    # when the lesson was generated (audio_lessons/next_situations.py), so they
    # are there without waiting when the lesson ends. NULL for other lessons.
    next_situations = Column(JSON, nullable=True)

    # Lessons above A0 whose shared dialogue or word lessons are said at the
    # learner's own pace and repetition (lesson_tuning.LessonTuning, as a
    # dict): their marked scripts expanded again for them, said straight into
    # this lesson's audio (LessonBuilder.build_daily_lesson). NULL: the shared
    # audio as it is. Named when only dialogues had it; a rename would break
    # the side of a blue-green deploy still on old code.
    dialogue_tuning = Column(JSON, nullable=True)

    # NULL until the owner first generates a share link.
    share_uuid = Column(db.String(36), unique=True, nullable=True)

    # The learner's settings this lesson was made with (lesson_settings.
    # settings_for): type, subject, pace, vocabulary choices. Compared with the
    # settings now to tell whether a regeneration would make a different
    # lesson. NULL for lessons made before it was kept: then only the type and
    # subject (the columns above) are compared.
    made_with = Column(JSON, nullable=True)

    # Set when the learner regenerated today's lesson before hearing any of
    # it: the lesson stays in the table, so it still counts towards the day's
    # limit (lesson_settings.lessons_made_today), but is left out of today's
    # lesson and of history, since the learner never heard it. A lesson they
    # had started is not marked: it stays in history so they can finish it.
    replaced_at = Column(TIMESTAMP, nullable=True)

    # Relationship to segments (individual meaning lessons)
    segments = relationship(
        "DailyAudioLessonSegment",
        back_populates="daily_lesson",
        order_by="DailyAudioLessonSegment.sequence_order",
        cascade="all, delete-orphan",
    )

    def __init__(self, user, created_by, voice_config=None, duration_seconds=None, language=None, raw_suggestion=None, canonical_suggestion=None, lesson_type="three_words_lesson"):
        self.user = user
        self.created_by = created_by
        self.voice_config = voice_config
        self.duration_seconds = duration_seconds
        self.language = language or user.learned_language
        self.raw_suggestion = raw_suggestion
        self.canonical_suggestion = canonical_suggestion
        self.lesson_type = lesson_type
        self.listened_count = 0
        self.pause_position_seconds = 0
        self.max_position_seconds = 0
        # Mint the share id up front so the client can build a share URL without
        # a round-trip — that round-trip would consume the tap's user activation
        # and break the native share sheet on iOS (it'd fall back to clipboard).
        self.share_uuid = str(uuid.uuid4())

    def __repr__(self):
        return f"<DailyAudioLesson {self.id} for user {self.user_id}>"

    @property
    def audio_file_path(self):
        """Returns the expected path for the audio file based on lesson ID"""
        return f"/audio/daily_lessons/{self.id}.mp3"

    def add_intro_segment(self, daily_audio_lesson_wrapper, sequence_order=1):
        """Add intro segment to this daily lesson"""
        from zeeguu.core.model.daily_audio_lesson_segment import DailyAudioLessonSegment

        segment = DailyAudioLessonSegment(
            daily_lesson=self,
            segment_type="intro",
            daily_audio_lesson_wrapper=daily_audio_lesson_wrapper,
            sequence_order=sequence_order,
        )
        self.segments.append(segment)
        return segment

    def add_meaning_segment(self, audio_lesson_meaning, sequence_order):
        """Add a meaning lesson segment to this daily lesson"""
        from zeeguu.core.model.daily_audio_lesson_segment import DailyAudioLessonSegment
        from zeeguu.core.model import db

        segment = DailyAudioLessonSegment(
            daily_lesson=self,
            segment_type="meaning_lesson",
            audio_lesson_meaning=audio_lesson_meaning,
            sequence_order=sequence_order,
        )
        # Only add to session - the relationship will be handled automatically
        db.session.add(segment)
        return segment

    def add_dialogue_segment(self, audio_lesson_dialogue, sequence_order):
        """Add a dialogue lesson segment to this daily lesson"""
        from zeeguu.core.model.daily_audio_lesson_segment import DailyAudioLessonSegment
        from zeeguu.core.model import db

        segment = DailyAudioLessonSegment(
            daily_lesson=self,
            segment_type="dialogue_lesson",
            audio_lesson_dialogue=audio_lesson_dialogue,
            sequence_order=sequence_order,
        )
        db.session.add(segment)
        return segment

    def add_outro_segment(self, daily_audio_lesson_wrapper, sequence_order):
        """Add outro segment to this daily lesson"""
        from zeeguu.core.model.daily_audio_lesson_segment import DailyAudioLessonSegment

        segment = DailyAudioLessonSegment(
            daily_lesson=self,
            segment_type="outro",
            daily_audio_lesson_wrapper=daily_audio_lesson_wrapper,
            sequence_order=sequence_order,
        )
        self.segments.append(segment)
        return segment

    @property
    def meaning_count(self):
        """Number of meanings included in this daily lesson"""
        return sum(1 for s in self.segments if s.segment_type == "meaning_lesson")

    def mark_completed(self):
        """Mark this lesson as completed (sets/updates last_completed_at)."""
        self.last_completed_at = datetime.utcnow()
        # Only count as a listen if it hasn't been counted yet
        if self.listened_count == 0:
            self.listened_count = 1
        self.pause_position_seconds = 0
        # Finishing means the whole thing was reached.
        if self.duration_seconds:
            self.max_position_seconds = max(self.max_position_seconds or 0, self.duration_seconds)

    def pause_at(self, position_seconds):
        """Record pause position for later resume"""
        self.last_paused_at = datetime.now()
        # Clamp to duration (prevents MediaSession API errors).
        clamped = position_seconds
        if self.duration_seconds and position_seconds > self.duration_seconds:
            clamped = self.duration_seconds
        self.pause_position_seconds = clamped
        # High-water mark: only ever grows, so a rewind-then-pause can't erase
        # the fact that the learner already heard further. Engagement reads this.
        self.max_position_seconds = max(self.max_position_seconds or 0, clamped)

    @property
    def own_audio_file_paths(self):
        """The audio files that are this lesson's alone, to delete with it; not
        the shared dialogue's or meaning lessons' it plays."""
        return [self.audio_file_path]

    @property
    def takes_feedback(self):
        """Whether what the learner says about this lesson can change their next
        ones: an A0 lesson, or one whose dialogue or word lessons were written
        with markers, so that code sets their pace and repetition (lesson_script)."""
        return any(
            (
                s.audio_lesson_dialogue is not None
                and (s.audio_lesson_dialogue.builds_on_history or s.audio_lesson_dialogue.marked_script)
            )
            or (s.audio_lesson_meaning is not None and s.audio_lesson_meaning.marked_script)
            for s in self.segments
        )

    @property
    def builds_on_history(self):
        """An A0 lesson: its dialogue was written from the learner's own
        history (see audio_lessons/words_heard.py)."""
        return any(
            s.audio_lesson_dialogue is not None and s.audio_lesson_dialogue.builds_on_history
            for s in self.segments
        )

    @property
    def is_completed(self):
        """Check if lesson has been completed (sticky once true)."""
        return self.last_completed_at is not None

    @property
    def was_started(self):
        """Has the learner heard any of it?"""
        return bool(self.max_position_seconds or self.listened_count or self.is_completed)

    @property
    def is_paused(self):
        """True when there's a saved playhead mid-lesson — independent of
        completion, since a completed lesson can be replayed and paused."""
        return self.pause_position_seconds > 0

    # Fraction of a lesson the learner must reach for it to count as "engaged".
    # Below this, daily generation pauses so unheard lessons don't pile up.
    ENGAGEMENT_THRESHOLD = 0.5

    @property
    def is_engaged(self):
        """Did the learner get at least halfway through (or finish)?

        Measured against the FURTHEST position reached (max_position_seconds),
        not the resume pointer (pause_position_seconds) — the latter drops on a
        rewind, which used to make someone who heard 80% then scrubbed back read
        as "not engaged". Daily pre-generation pauses when the most recent lesson
        wasn't engaged with — see waiting_paused_for, the daily cron, and
        get_todays_lesson_for_user.
        """
        if self.is_completed:
            return True
        # max_position is the monotonic furthest-reached; fall back to the resume
        # pointer for rows written before the column existed.
        furthest = max(self.max_position_seconds or 0, self.pause_position_seconds or 0)
        if not self.duration_seconds:
            # No duration to measure against (data anomaly) — fall back to "did
            # they start it" rather than pausing the user forever.
            return bool(furthest) or bool(self.listened_count)
        return furthest >= self.ENGAGEMENT_THRESHOLD * self.duration_seconds

    def display_title(self):
        """
        Best-effort human-readable title for this lesson.

        Single source of truth used by every response that needs a label —
        regular lesson endpoints, the shared-link endpoint, and activity
        history rows. Picks the first available source: dialogue title →
        "Topic/Situation: X" from canonical_suggestion → comma-joined
        word origins, each with its translation in parentheses
        ("alligevel (anyway), i hvert fald (at least)"), so that wherever the
        title is shown alone (Past Lessons, a share card, the lock screen) it
        says what the words mean. Returns None for a lesson with no segments.
        """
        for segment in self.segments:
            if segment.segment_type == "dialogue_lesson" and segment.audio_lesson_dialogue:
                return segment.audio_lesson_dialogue.title
        if self.canonical_suggestion:
            prefix = "Situation" if self.lesson_type == "situation" else "Topic"
            return f"{prefix}: {self.canonical_suggestion}"
        words = [
            _word_with_translation(segment.audio_lesson_meaning.meaning)
            for segment in self.segments
            if segment.segment_type == "meaning_lesson" and segment.audio_lesson_meaning
        ]
        return ", ".join(words) if words else None

    def cefr_level(self):
        """
        CEFR level this lesson was generated for (e.g. "A1", "B2"), or None.

        Like display_title(), this is the single source of truth used by every
        lesson response. The level isn't stored on the lesson itself; it lives
        on each segment's content (AudioLessonDialogue / AudioLessonMeaning,
        column difficulty_level). Dialogue lessons (topic/situation) have a
        single segment, so it's unambiguous. Word lessons have one segment per
        word, and those can disagree: a meaning's audio row is cached and reused
        across users, so a word may carry the level it was first generated at
        rather than this user's level. We therefore return the most common level
        across segments, which tracks the user's generation level (ties resolve
        to the first segment encountered).
        """
        levels = []
        for segment in self.segments:
            if segment.segment_type == "dialogue_lesson" and segment.audio_lesson_dialogue:
                levels.append(segment.audio_lesson_dialogue.difficulty_level)
            elif segment.segment_type == "meaning_lesson" and segment.audio_lesson_meaning:
                levels.append(segment.audio_lesson_meaning.difficulty_level)
        levels = [level for level in levels if level]
        if not levels:
            return None
        return Counter(levels).most_common(1)[0][0]

    def ensure_share_uuid(self):
        if not self.share_uuid:
            self.share_uuid = str(uuid.uuid4())
        return self.share_uuid

    @classmethod
    def find_canonical_for_raw_suggestion(cls, user, raw_suggestion):
        """Find the canonical form previously used for this raw suggestion by this user."""
        result = (
            cls.query.filter_by(user_id=user.id, raw_suggestion=raw_suggestion)
            .filter(cls.canonical_suggestion.isnot(None))
            .order_by(cls.id.desc())
            .first()
        )
        return result.canonical_suggestion if result else None

    @classmethod
    def latest_for_language(cls, user, language_id):
        """Most recent lesson (any completion state) for this user + language."""
        return (
            cls.query.filter_by(user_id=user.id, language_id=language_id, replaced_at=None)
            .order_by(cls.id.desc())
            .first()
        )

    @classmethod
    def waiting_paused_for(cls, user, language_id):
        """The most recent lesson when daily generation is PAUSED on it — it
        exists but wasn't engaged with (< halfway). None when the latest was
        engaged (or there is none), meaning generation should proceed.

        Single source of truth for "is this user paused", shared by the
        today's-lesson endpoint, the nav-dot status, and the nightly cron.
        """
        latest = cls.latest_for_language(user, language_id)
        return latest if (latest and not latest.is_engaged) else None

