"""
The dialogue of an audio lesson, as a text a learner reads line by line:
the dialogue of a topic or situation lesson, or of one word lesson (each word
of a Vocabulary lesson has a dialogue of its own).

A Source of its own type (LessonDialogue), like a ShortText: taps carry its
source_id and the LessonDialogue context type, so a reopened dialogue shows the
words tapped before, and the bookmarks go to exercises like any other. One
paragraph per spoken line; `speakers` says who says each, in the same order,
so the speakers never become words of the text.

Made the first time a learner asks to read the dialogue, then shared by
everyone who heard that lesson.

Deleting the lesson dialogue deletes this row but not its Source, on purpose:
the learners' bookmarks keep pointing at it.
"""

import json
import unicodedata
from datetime import datetime

from sqlalchemy import JSON, Column, DateTime, ForeignKey, Integer, UnicodeText, UniqueConstraint
from sqlalchemy.dialects.mysql import MEDIUMTEXT
from sqlalchemy.orm import relationship

from zeeguu.core.model.audio_lesson_dialogue import AudioLessonDialogue
from zeeguu.core.model.audio_lesson_meaning import AudioLessonMeaning
from zeeguu.core.model.db import db
from zeeguu.core.model.race_safe import find_or_create
from zeeguu.core.model.source import Source
from zeeguu.core.model.source_text import SourceText
from zeeguu.core.model.source_type import SourceType


class LessonDialogueText(db.Model):
    __tablename__ = "lesson_dialogue_text"
    # Named as in the migration, so a create_all database has the same keys.
    __table_args__ = (
        UniqueConstraint("source_id", name="lesson_dialogue_text_source_unique"),
        UniqueConstraint("audio_lesson_dialogue_id", name="lesson_dialogue_text_lesson_unique"),
        UniqueConstraint("audio_lesson_meaning_id", name="lesson_dialogue_text_meaning_unique"),
        {"mysql_collate": "utf8mb4_bin"},
    )

    id = Column(Integer, primary_key=True)

    source_id = Column(Integer, ForeignKey(Source.id), nullable=False)
    source = relationship(Source)

    # Whose dialogue it is: a dialogue lesson's, or a word lesson's (one of
    # the two is set)
    audio_lesson_dialogue_id = Column(
        Integer,
        ForeignKey(AudioLessonDialogue.id, ondelete="CASCADE"),
        nullable=True,
    )
    audio_lesson_dialogue = relationship(AudioLessonDialogue)

    audio_lesson_meaning_id = Column(
        Integer,
        ForeignKey(AudioLessonMeaning.id, ondelete="CASCADE"),
        nullable=True,
    )
    audio_lesson_meaning = relationship(AudioLessonMeaning)

    # Who says each line ("Man", "Woman"), in order.
    speakers = Column(JSON, nullable=False)

    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    # The reader's tokens as JSON, computed on the first read (see tokens).
    # MEDIUMTEXT on MySQL, as in the migration
    tokenized_paragraphs = Column(UnicodeText().with_variant(MEDIUMTEXT(charset="utf8mb4"), "mysql"))

    @property
    def content(self):
        return self.source.get_content()

    @property
    def language(self):
        return self.source.language

    def tokens(self, session, tokenize):
        """The cached tokens, computed with `tokenize(content, language)` the first time."""
        if self.tokenized_paragraphs is None:
            self.tokenized_paragraphs = json.dumps(tokenize(self.content, self.language))
            session.add(self)
        return json.loads(self.tokenized_paragraphs)

    @classmethod
    def find_or_create(cls, session, part, lines):
        """
        The text of `part` (an AudioLessonDialogue or an AudioLessonMeaning),
        made from `lines` (DialogueLine, see script_parser.dialogue_lines) if
        there is none yet. Not committed.

        The content has one line per spoken line, which the reader's tokenizer
        reads as one paragraph each. Raises NotOneParagraphPerLine for a line
        that is empty or would split (any break str.splitlines sees, as
        tokenize_for_reader splits with it), since the speakers would then
        name the wrong lines.
        """
        texts = [_nfc(line.text.strip()) for line in lines]
        if not texts or any(len(text.splitlines()) != 1 for text in texts):
            raise NotOneParagraphPerLine("Every line needs a text on one line")

        def make():
            # A Source per dialogue, never shared: source_id is unique here,
            # and two dialogues could have the same text.
            source = Source(
                SourceText.find_or_create(session, "\n".join(texts), commit=False),
                SourceType.find_by_type(SourceType.LESSON_DIALOGUE),
                _language(part),
            )
            session.add(source)
            session.flush()
            return cls(source_id=source.id, speakers=[line.speaker for line in lines], **_key(part))

        return find_or_create(session, cls, _key(part), make)

    @classmethod
    def for_part(cls, part):
        """The text of a dialogue lesson's or a word lesson's dialogue, if made."""
        return cls.query.filter_by(**_key(part)).one_or_none()

    @property
    def part(self):
        return self.audio_lesson_dialogue or self.audio_lesson_meaning


def _key(part):
    if isinstance(part, AudioLessonMeaning):
        return {"audio_lesson_meaning_id": part.id}
    return {"audio_lesson_dialogue_id": part.id}


def _language(part):
    # A word lesson has no language of its own: its word's
    if isinstance(part, AudioLessonMeaning):
        return part.meaning.origin.language
    return part.language


class NotOneParagraphPerLine(ValueError):
    pass


def lesson_dialogue_level(source_id):
    """The level the dialogue with this source was written at, as a text
    level (A1..C2: an A0 dialogue counts as A1, the lowest), or None."""
    text = LessonDialogueText.query.filter_by(source_id=source_id).one_or_none()
    level = text.part.difficulty_level if text and text.part else None
    return "A1" if level == "A0" else level


def _nfc(text):
    # LLMs sometimes return decomposed letters (NFD), which render badly.
    return unicodedata.normalize("NFC", text) if text else text
