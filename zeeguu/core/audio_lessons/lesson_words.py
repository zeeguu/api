"""
The words an A0 lesson taught the learner, scheduled for exercises once they
have heard it.

An A0 lesson teaches two kinds of words: those of the learner's own role, which
they learn to SAY (said slowly, then asked for with "How do you say ...?"), and
those of the other person, which they only learn to UNDERSTAND. Both go on
their study list, with the dialogue line they come from as their context, so
the exercises keep what the audio taught. A word only the other person says is
practiced only to understand (#1043, word_direction.py): recognition, never
production. See future-work/a0-audio-lessons.md in the docs repo.
"""

import json
from datetime import datetime, timedelta

from zeeguu.core.model.language import Language
from zeeguu.logging import log

_PROMPT = """Below is an audio lesson for an absolute beginner learning {target_language}. The Teacher speaks {source_language}.

The lesson taught the learner new words or short chunks of two kinds:
- to SAY: the Teacher explained each one, the learner's voice said it slowly (marked [slow]), and then the Teacher asked for it ("How do you say ...?");
- to UNDERSTAND: the Teacher said what the other person was going to say and what it means, and the other person said it slowly (marked [slow]); the learner does not repeat it.
List exactly those, of both kinds, each once, as the Teacher introduced them -- not the full sentences built from them later.

For each, give:
- "word": as it is said, in {target_language}, written exactly as in the script
- "translation": what it means, in {source_language}, as short as the Teacher put it
- "sentence": a line of the dialogue at the start of the lesson that contains the word exactly once, copied exactly without the speaker label and the [..] markers; if no dialogue line contains it, the word itself

Output only a JSON list: [{{"word": "...", "translation": "...", "sentence": "..."}}]

LESSON:
{script}"""


# How far back a lesson whose words could not be scheduled is tried again.
RETRY_WITHIN = timedelta(days=14)


class UnreadableAnswer(Exception):
    """The model's answer held no list of words: the lesson is tried again."""


def _first_json_list(text):
    """The first JSON list of objects in `text`: the answer may have prose, or a
    bracket like [slow], before it."""
    decoder = json.JSONDecoder()
    for start in (i for i, ch in enumerate(text or "") if ch == "["):
        try:
            value, _ = decoder.raw_decode(text[start:])
        except ValueError:
            continue
        # Not an empty list: "[]" in the prose is not the answer.
        if isinstance(value, list) and value and all(isinstance(item, dict) for item in value):
            return value
    return None


def _text(value):
    # A JSON null must not become the string "None".
    return value.strip() if isinstance(value, str) else ""


def words_taught(dialogue):
    """
    [(word, translation, sentence)] for an AudioLessonDialogue that builds on
    history. Raises UnreadableAnswer when the model's answer holds no list.
    """
    from zeeguu.core.llm_services.llm_service import get_llm_service

    prompt = _PROMPT.format(
        target_language=Language.LANGUAGE_NAMES.get(dialogue.language.code, dialogue.language.code),
        source_language=Language.LANGUAGE_NAMES.get(
            dialogue.teacher_language.code, dialogue.teacher_language.code
        ),
        script=dialogue.script,
    )
    answer = get_llm_service("unified").generate_text(prompt, max_tokens=2000, temperature=0.0)

    items = _first_json_list(answer)
    if items is None:
        raise UnreadableAnswer(f"dialogue {dialogue.id}: {(answer or '')[:200]!r}")

    words = []
    for item in items:
        word, translation = _text(item.get("word")), _text(item.get("translation"))
        if word and translation:
            words.append((word, translation, _text(item.get("sentence")) or word))
    return words


def _contains(line, words):
    n = len(words)
    return any(line[i : i + n] == words for i in range(len(line) - n + 1))


def direction_in(dialogue, word):
    """
    How the lesson taught `word`, from what each voice says in the script, not
    from the model's word: Direction.UNDERSTAND when the other person says it
    and the learner never does; Direction.PRODUCE otherwise, also when the script
    cannot tell (no learner voice recorded, the word in no line of either).
    """
    from zeeguu.core.audio_lessons.lesson_script.voices import other_voice
    from zeeguu.core.audio_lessons.words_heard import lines_said_by, words_of
    from zeeguu.core.model.word_direction import Direction

    learner = dialogue.learner_character
    words = words_of(word)
    if not learner or not words:
        return Direction.PRODUCE
    if any(_contains(line, words) for line in lines_said_by(dialogue.script, learner)):
        return Direction.PRODUCE
    if any(_contains(line, words) for line in lines_said_by(dialogue.script, other_voice(learner))):
        return Direction.UNDERSTAND
    return Direction.PRODUCE


def _context_for(word, sentence, language):
    """The dialogue line if the word is in it exactly once, else the word on its
    own, else None. Decided before anything is created: what add_word_to_study
    creates is committed and cannot be taken back."""
    from zeeguu.core.bookmark_operations.add_word_to_study import (
        WordNotInContext,
        word_position_in,
    )

    for context in dict.fromkeys([sentence, word]):
        try:
            word_position_in(word, context, language)
            return context
        except WordNotInContext:
            continue
    return None


def schedule_words_from_lesson(db_session, user, dialogue):
    """
    Put the words the lesson taught on the learner's study list, each to
    produce or only to understand (direction_in). Words they already have are left as
    they are, except that one the learner now says becomes "to produce". Returns
    how many were scheduled.
    """
    from zeeguu.core.bookmark_operations.add_word_to_study import add_word_to_study

    added = 0
    for word, translation, sentence in words_taught(dialogue):
        context = _context_for(word, sentence, dialogue.language)
        if context is None:
            log(f"[lesson_words] dialogue {dialogue.id}: '{word}' not found in '{sentence}', skipped")
            continue
        try:
            result = add_word_to_study(
                db_session,
                user,
                word,
                translation,
                dialogue.language.code,
                dialogue.teacher_language.code,
                context,
                from_audio_lesson=True,
                direction=direction_in(dialogue, word),
            )
            if result[2] is not None:
                added += 1
        except Exception as e:
            db_session.rollback()
            log(f"[lesson_words] dialogue {dialogue.id}: '{word}' not added: {e}")
    db_session.commit()
    log(f"[lesson_words] dialogue {dialogue.id}: {added} words scheduled for user {user.id}")
    return added


def _builds_on_history(lesson):
    return any(
        segment.audio_lesson_dialogue is not None and segment.audio_lesson_dialogue.builds_on_history
        for segment in lesson.segments
    )


def _claim(lesson):
    """Mark the lesson's words as being scheduled, in one UPDATE: of two runs
    at once (two "complete" requests), only one gets it."""
    from zeeguu.core.model import db
    from zeeguu.core.model.daily_audio_lesson import DailyAudioLesson

    claimed = db.session.execute(
        DailyAudioLesson.__table__.update()
        .where(DailyAudioLesson.id == lesson.id, DailyAudioLesson.words_scheduled_at.is_(None))
        .values(words_scheduled_at=datetime.utcnow())
    ).rowcount
    db.session.commit()
    return claimed == 1


def _release(lesson):
    from zeeguu.core.model import db
    from zeeguu.core.model.daily_audio_lesson import DailyAudioLesson

    db.session.rollback()
    db.session.execute(
        DailyAudioLesson.__table__.update()
        .where(DailyAudioLesson.id == lesson.id)
        .values(words_scheduled_at=None)
    )
    db.session.commit()


def _schedule_words_of(user, lesson):
    from zeeguu.core.model import db

    if not _claim(lesson):
        return
    try:
        for segment in lesson.segments:
            dialogue = segment.audio_lesson_dialogue
            if dialogue is not None and dialogue.builds_on_history and dialogue.teacher_language:
                schedule_words_from_lesson(db.session, user, dialogue)
    except Exception as e:
        # Tried again with the learner's next A0 lesson. Words already added
        # stay; the next run leaves them alone.
        _release(lesson)
        log(f"[lesson_words] lesson {lesson.id}: not scheduled, to be tried again: {e}")


def _not_yet_scheduled(user, language, since):
    """The learner's completed A0 lessons whose words are not on their list yet."""
    from zeeguu.core.model.daily_audio_lesson import DailyAudioLesson

    lessons = (
        DailyAudioLesson.query.filter(
            DailyAudioLesson.user_id == user.id,
            DailyAudioLesson.language_id == language.id,
            DailyAudioLesson.last_completed_at.isnot(None),
            DailyAudioLesson.last_completed_at >= since,
            DailyAudioLesson.words_scheduled_at.is_(None),
        )
        .order_by(DailyAudioLesson.last_completed_at)
        .all()
    )
    return [lesson for lesson in lessons if _builds_on_history(lesson)]


def schedule_words_after_lesson(user_id, lesson_id):
    """
    For run_in_background, each time an A0 lesson is completed: the model call
    takes seconds, and the learner's "complete" request does not wait for it.
    Takes ids: it runs in its own session.

    Each lesson's words are scheduled once (words_scheduled_at). Earlier lessons
    whose run failed are tried again here, oldest first.
    """
    from zeeguu.core.model import User
    from zeeguu.core.model.daily_audio_lesson import DailyAudioLesson

    user = User.find_by_id(user_id)
    lesson = DailyAudioLesson.query.get(lesson_id)
    if not user or not lesson or not _builds_on_history(lesson):
        return
    for each in _not_yet_scheduled(user, lesson.language, datetime.utcnow() - RETRY_WITHIN):
        _schedule_words_of(user, each)
