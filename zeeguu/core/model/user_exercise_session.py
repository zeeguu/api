import sqlalchemy
import zeeguu.core
from sqlalchemy import func

from datetime import datetime, timedelta
from zeeguu.core.model.user import User
from zeeguu.core.model.language import Language

from zeeguu.core.model.db import db

VERY_FAR_IN_THE_PAST = "2000-01-01T00:00:00"
VERY_FAR_IN_THE_FUTURE = "9999-12-31T23:59:59"


class UserExerciseSession(db.Model):
    """
    This class keeps track of the user's exercise sessions.

    So we can study how much time and when the user has done exercises.
    """

    __table_args__ = dict(mysql_collate="utf8_bin")
    __tablename__ = "user_exercise_session"

    id = db.Column(db.Integer, primary_key=True)

    user_id = db.Column(db.Integer, db.ForeignKey(User.id))
    user = db.relationship(User)

    start_time = db.Column(db.DateTime)
    duration = db.Column(db.Integer)  # Duration time in miliseconds
    last_action_time = db.Column(db.DateTime)

    is_active = db.Column(db.Boolean)
    platform = db.Column(db.SmallInteger)

    # Snapshot of user.learned_language_id at session start; see activity_sessions._session_language.
    language_id = db.Column(db.Integer, db.ForeignKey(Language.id), nullable=True)
    language = db.relationship(Language)

    # External OAuth/MCP client name (e.g. "Claude", "ChatGPT") for sessions
    # recorded via /mcp, kept directly on the session so history survives
    # disconnecting the app.
    client_name = db.Column(db.String(64), nullable=True)

    def __init__(
        self,
        user_id,
        start_time,
        current_time=None,
        platform=None,
        language_id=None,
        client_name=None,
    ):
        self.user_id = user_id
        self.is_active = False
        self.platform = platform
        self.language_id = language_id
        self.client_name = client_name

        # When we want to emulate an event happening in a particular moment in the past or in the future,
        #   we can provide the current_time variable to override the datetime.now()
        if current_time is None:
            current_time = datetime.now()

        self.start_time = start_time
        self.last_action_time = current_time

        duration = self.last_action_time - self.start_time
        self.duration = duration.total_seconds() * 1000

    # How long after its last answer an exercise session can still count:
    # time to read the feedback. Past that, a session whose clock kept running
    # with nothing answered (a page left open, something resting on a key)
    # counts no further (Oct 2026: 85 idle minutes counted after 11 answers).
    TIME_AFTER_LAST_ANSWER_MS = 60 * 1000

    @staticmethod
    def capped_duration(duration_ms, start_time, last_answer_time):
        """duration_ms, but no more than up to the last answer plus
        TIME_AFTER_LAST_ANSWER_MS; unchanged before the first answer."""
        if last_answer_time is None:
            return duration_ms
        cap = (last_answer_time - start_time).total_seconds() * 1000
        cap += UserExerciseSession.TIME_AFTER_LAST_ANSWER_MS
        return int(max(0, min(duration_ms, cap)))

    def last_answer_time(self):
        from zeeguu.core.model.exercise import Exercise

        return (
            db.session.query(func.max(Exercise.time))
            .filter(Exercise.session_id == self.id)
            .scalar()
        )

    def exercises_in_session_string(self):
        from zeeguu.core.sql.learner.exercises_history import exercises_in_session

        exercise_details_list = exercises_in_session(self.id)

        res = ""
        for each in exercise_details_list:
            res += f"{each['time']} {int(each['solving_speed'] / 1000):>6} {each['outcome']:>6} {each['content']:<15} {each['source']}   \n"

        return res

    @classmethod
    def find_by_user_id(
        cls,
        user_id,
        from_date: str = VERY_FAR_IN_THE_PAST,
        to_date: str = VERY_FAR_IN_THE_FUTURE,
    ):
        """

        Get exercise sessions by user

        return: object or None if not found
        """
        query = cls.query
        query = query.filter(cls.user_id == user_id)
        query = query.filter(cls.start_time >= from_date)
        query = query.filter(cls.start_time <= to_date)

        query = query.order_by("start_time")

        sessions = query.all()
        return sessions

    @classmethod
    def find_by_id(cls, id):
        query = cls.query
        query = query.filter(cls.id == id)
        return query.one()

    @classmethod
    def find_by_cohort(
        cls,
        cohort_id,
        from_date: str = VERY_FAR_IN_THE_PAST,
        to_date: str = VERY_FAR_IN_THE_FUTURE,
    ):
        """
        Get exercise sessions by cohort
        return: object or None if not found
        """
        from .user_cohort_map import UserCohortMap

        query = (
            cls.query.join(User)
            .join(UserCohortMap)
            .filter(UserCohortMap.cohort_id == cohort_id)
        )
        query = query.filter(cls.start_time >= from_date)
        query = query.filter(cls.start_time <= to_date)

        query = query.order_by("start_time")

        sessions = query.all()
        return sessions
