from datetime import datetime, timedelta

from fixtures import client
from zeeguu.core.model import db
from zeeguu.core.model.user_exercise_session import UserExerciseSession
from zeeguu.core.test.rules.user_rule import UserRule

MONTH_START = datetime(2025, 3, 1)
MONTH_END = datetime(2025, 4, 1)


def _session(user, day, minutes):
    start = MONTH_START + timedelta(days=day, hours=10)
    db.session.add(
        UserExerciseSession(user.id, start, current_time=start + timedelta(minutes=minutes))
    )


def test_engaged_users_have_thirty_minutes_or_three_days(client):
    from zeeguu.api.endpoints.user_stats import _compute_active_users_for_month

    with client.application.app_context():
        one_long_visit = UserRule().user
        _session(one_long_visit, day=2, minutes=35)

        one_medium_visit = UserRule().user
        _session(one_medium_visit, day=2, minutes=15)

        three_short_days = UserRule().user
        for day in (1, 5, 9):
            _session(three_short_days, day=day, minutes=1)

        two_short_days = UserRule().user
        _session(two_short_days, day=3, minutes=2)
        _session(two_short_days, day=4, minutes=2)

        one_quick_look = UserRule().user
        _session(one_quick_look, day=6, minutes=1)

        db.session.commit()

        counts = _compute_active_users_for_month(MONTH_START, MONTH_END)
        assert counts.active == 5
        assert counts.engaged == 2


def test_page_shows_engaged_and_all_users(client):
    client.get("/stats/monthly_active_users?months=2")
    # second load serves the months the first one cached
    response = client.get("/stats/monthly_active_users?months=2")
    assert response.status_code == 200
    page = response.data.decode()
    assert "Engaged Users" in page
    assert "bar-engaged" in page
