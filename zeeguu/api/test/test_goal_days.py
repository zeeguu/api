import datetime

from fixtures import LoggedInClient, logged_in_client as client
from zeeguu.core.model import User, UserLanguage
from zeeguu.core.model.db import db
from zeeguu.core.util.time import server_now, user_local_today


def _never_practiced(client, goal_minutes=2):
    client.post("/save_user_preferences", data={"daily_goal_minutes": str(goal_minutes)})
    user = User.find(client.email)
    ul = UserLanguage.find_or_create(db.session, user, user.learned_language)
    ul.last_practiced = None
    ul.daily_streak = 0
    ul.max_streak = 0
    ul.max_streak_date = None
    db.session.commit()
    return user


def _browse(client, seconds):
    session_id = client.post("/browsing_session_start")["id"]
    client.post("/browsing_session_update", data=dict(id=session_id, duration=seconds * 1000))


def _goal_days(client):
    return client.get("/goal_days?days=30")


def test_a_day_without_the_goal_is_not_listed(client: LoggedInClient):
    _never_practiced(client)
    _browse(client, 30)

    assert _goal_days(client)["days"] == []


def test_the_day_keeps_the_goal_it_was_reached_with(client: LoggedInClient):
    _never_practiced(client, goal_minutes=2)
    _browse(client, 130)

    client.post("/save_user_preferences", data={"daily_goal_minutes": "20"})
    result = _goal_days(client)
    today = user_local_today(User.find(client.email))

    assert result["days"] == [{"date": today.isoformat(), "goal_minutes": 2}]
    assert result["daily_streak"] == 1
    assert result["max_streak"] == 1


def test_days_before_the_events_come_from_the_streaks(client: LoggedInClient):
    user = _never_practiced(client)
    ul = UserLanguage.find_or_create(db.session, user, user.learned_language)
    ul.last_practiced = server_now() - datetime.timedelta(days=1)
    ul.daily_streak = 2
    ul.max_streak = 3
    ul.max_streak_date = server_now() - datetime.timedelta(days=10)
    db.session.commit()

    today = user_local_today(user)
    expected = [today - datetime.timedelta(days=d) for d in (12, 11, 10, 2, 1)]

    result = _goal_days(client)

    assert [day["date"] for day in result["days"]] == [d.isoformat() for d in expected]
    assert all(day["goal_minutes"] is None for day in result["days"])
    assert result["max_streak_end"] == expected[2].isoformat()
