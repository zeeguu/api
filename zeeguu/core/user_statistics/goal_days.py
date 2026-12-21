"""
The days a learner reached their daily goal in one language, for the day
calendar on Activity -> History.

From GOAL_DAYS_KNOWN_FROM on, each such day has a DAILY_GOAL_REACHED event
that keeps the goal of that day, so a later change of goal does not rewrite
the past. Before it there are no events, but two runs are still known
exactly: the current streak (daily_streak days ending on last_practiced) and
the longest one (max_streak days ending on max_streak_date). Their goal is not
known; any other day before GOAL_DAYS_KNOWN_FROM is unknown, not missed.
"""

import datetime
import json

from zeeguu.core.constants import EVENT_DAILY_GOAL_REACHED
from zeeguu.core.model.user_activitiy_data import UserActivityData
from zeeguu.core.util.time import to_user_local_date

# The events were deployed during 2026-11-24, so that day is only partly
# covered: from the next one on, a day without an event was missed.
GOAL_DAYS_KNOWN_FROM = datetime.date(2026, 11, 25)


def _run(last_day, length):
    """The `length` days ending on `last_day`."""
    if not last_day or not length:
        return []
    return [last_day - datetime.timedelta(days=i) for i in range(length)]


def _goal_minutes(extra_data):
    try:
        return json.loads(extra_data).get("goal_minutes")
    except (TypeError, ValueError, AttributeError):
        return None


def goal_days(user, user_language, from_date, to_date):
    """
    {days: [{date, goal_minutes}], known_from, daily_streak, max_streak,
    max_streak_end} for the goal days in [from_date, to_date] (naive server
    times) in user_language's language. Dates are the user's local ones;
    goal_minutes is null for a day known only from a streak.
    """
    events = (
        UserActivityData.query.with_entities(UserActivityData.time, UserActivityData.extra_data)
        .filter(UserActivityData.user_id == user.id)
        .filter(UserActivityData.event == EVENT_DAILY_GOAL_REACHED)
        .filter(UserActivityData.time >= from_date)
        .filter(UserActivityData.time <= to_date)
        .filter(UserActivityData.value == user_language.language.code)
        .all()
    )
    goals = {}
    for time, extra_data in events:
        goals[to_user_local_date(user, time)] = _goal_minutes(extra_data)

    last_practiced = user_language.local_last_practiced
    max_streak_end = to_user_local_date(user, user_language.max_streak_date)
    first, last = to_user_local_date(user, from_date), to_user_local_date(user, to_date)
    for day in _run(last_practiced, user_language.daily_streak) + _run(
        max_streak_end, user_language.max_streak
    ):
        if first <= day <= last:
            goals.setdefault(day, None)

    return {
        "days": [
            {"date": day.isoformat(), "goal_minutes": goals[day]} for day in sorted(goals)
        ],
        "known_from": GOAL_DAYS_KNOWN_FROM.isoformat(),
        "daily_streak": user_language.current_daily_streak,
        "max_streak": user_language.max_streak or 0,
        "max_streak_end": max_streak_end and max_streak_end.isoformat(),
    }
