"""
When a learner was active and for how long, in one language: the sessions of
session_history without their details. Enough to add up time per week over
months, which session_history (every word of every session) is too heavy for.

Which sessions count follows session_history, so the two add up to the same
time; test_activity_time checks that.
"""

from sqlalchemy import or_

from zeeguu.core.model.article import Article
from zeeguu.core.model.bookmark import Bookmark
from zeeguu.core.model.daily_audio_lesson import DailyAudioLesson
from zeeguu.core.model.exercise import Exercise
from zeeguu.core.model.meaning import Meaning
from zeeguu.core.model.phrase import Phrase
from zeeguu.core.model.user_browsing_session import UserBrowsingSession
from zeeguu.core.model.user_exercise_session import UserExerciseSession
from zeeguu.core.model.user_listening_session import UserListeningSession
from zeeguu.core.model.user_reading_session import UserReadingSession
from zeeguu.core.model.user_word import UserWord


def _in_language(user_word_id_column, language_id):
    """A word's language is its meaning's origin phrase's."""
    return (
        UserWord.query.with_entities(UserWord.id)
        .join(Meaning, Meaning.id == UserWord.meaning_id)
        .join(Phrase, Phrase.id == Meaning.origin_id)
        .filter(UserWord.id == user_word_id_column)
        .filter(Phrase.language_id == language_id)
        .exists()
    )


def _in_range(query, session_class, user_id, from_date, to_date):
    return (
        query.filter(session_class.user_id == user_id)
        .filter(session_class.start_time >= from_date)
        .filter(session_class.start_time <= to_date)
        .filter(session_class.duration > 0)
    )


def _rows(session_type, query):
    return [
        {
            "session_type": session_type,
            # naive UTC on the server, as in session_history
            "start_time": start_time.isoformat() + "Z",
            "duration": duration,
        }
        for start_time, duration in query.all()
    ]


def activity_time(user_id, language_id, from_date, to_date):
    """
    [{session_type, start_time, duration (ms)}] for every session in
    [from_date, to_date] in the given language, in no particular order.
    """

    def sessions(session_class):
        return _in_range(
            session_class.query.with_entities(session_class.start_time, session_class.duration),
            session_class,
            user_id,
            from_date,
            to_date,
        )

    reading = (
        sessions(UserReadingSession)
        .join(Article, Article.id == UserReadingSession.article_id)
        .filter(Article.language_id == language_id)
    )

    # Only sessions with exercises in this language
    exercise = sessions(UserExerciseSession).filter(
        Exercise.query.filter(Exercise.session_id == UserExerciseSession.id)
        .filter(_in_language(Exercise.user_word_id, language_id))
        .exists()
    )

    # language_id is the learned language when the session started. Older
    # sessions have none; they count only if a word was translated in this
    # language during them.
    browsing = sessions(UserBrowsingSession).filter(
        or_(
            UserBrowsingSession.language_id == language_id,
            (UserBrowsingSession.language_id == None)
            & Bookmark.query.filter(Bookmark.browsing_session_id == UserBrowsingSession.id)
            .filter(_in_language(Bookmark.user_word_id, language_id))
            .exists(),
        )
    )

    audio = (
        sessions(UserListeningSession)
        .join(DailyAudioLesson, DailyAudioLesson.id == UserListeningSession.daily_audio_lesson_id)
        .filter(DailyAudioLesson.language_id == language_id)
    )

    return (
        _rows("reading", reading)
        + _rows("exercise", exercise)
        + _rows("browsing", browsing)
        + _rows("audio", audio)
    )
