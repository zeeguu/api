"""
Scroll-span estimation for reading sessions.

Turns raw `SCROLL` events stored in `user_activity_data` into a `(start_frac,
end_frac)` slice of an article (both in 0..1), filtering out fast skim jumps
and accounting for viewport height (`viewportRatio`) so resuming mid-article
credits only the portion actually scrolled through.
"""

from collections import defaultdict
from datetime import timedelta
import json

SCROLL_EVENT = "SCROLL"
# Grace window after a session's end when matching its final SCROLL upload.
SCROLL_MATCH_GRACE = timedelta(seconds=60)

# Thresholds matching behavioral_modeling.scroll_last_reading_percentage:
# a jump faster than 50%/s or wider than 80% in one step is skimming, not reading.
MAX_SCROLL_PCT_PER_SEC = 50.0
MAX_SCROLL_JUMP_PCT = 80.0
BOTTOM_GRACE_PCT = 95.0


def _viewport_ratio(value):
    """Extract viewportRatio (0..1) from a SCROLL event's `value` JSON, or None."""
    if not value:
        return None
    try:
        data = json.loads(value)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    if "viewportRatio" in data:
        try:
            return max(0.0, min(1.0, float(data["viewportRatio"])))
        except (ValueError, TypeError):
            return None
    scroll_h = data.get("scrollHeight")
    client_h = data.get("clientHeight")
    bottom_h = data.get("bottomRowHeight", 0)
    if scroll_h and client_h and scroll_h > bottom_h:
        return max(0.0, min(1.0, float(client_h) / float(scroll_h - bottom_h)))
    return None


def _parse_scroll_points(extra_data):
    """Parse strictly-increasing `(second, percent)` pairs from `extra_data`.

    Returns `None` when `extra_data` is missing or not a JSON list, and `[]`
    when the frontend explicitly logged an empty scroll array (no scrolling).
    """
    if not extra_data:
        return None
    try:
        raw = json.loads(extra_data)
    except (ValueError, TypeError):
        return None
    if not isinstance(raw, list):
        return None

    points = []
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        try:
            t, pct = float(item[0]), max(0.0, min(100.0, float(item[1])))
        except (ValueError, TypeError):
            continue
        if points and t <= points[-1][0]:
            points[-1] = (t, pct)
        else:
            points.append((t, pct))
    return points


def scroll_span(value, extra_data):
    """Return `(start_frac, end_frac)` reached via non-skimming scroll steps,
    or None if the trace is unreadable.

    Returns `(0.0, 0.0)` when a multi-point trace contains only fast jumps or
    when a multi-screen article had zero scroll events (`extra_data == "[]"`).
    A short single-screen article (`viewportRatio >= 0.95`) with `[]` returns
    `(0.0, 1.0)` since there is nothing to scroll.
    """
    points = _parse_scroll_points(extra_data)
    if points is None:
        return None

    viewport = _viewport_ratio(value)
    if not points:
        if viewport is not None and viewport >= BOTTOM_GRACE_PCT / 100.0:
            return (0.0, 1.0)
        return (0.0, 0.0)

    if len(points) == 1:
        min_bottom = max_bottom = points[0][1]
    else:
        min_bottom = None
        max_bottom = 0.0
        for (t0, x0), (t1, x1) in zip(points, points[1:]):
            jump = abs(x1 - x0)
            if jump / (t1 - t0) < MAX_SCROLL_PCT_PER_SEC and jump < MAX_SCROLL_JUMP_PCT:
                lo, hi = min(x0, x1), max(x0, x1)
                min_bottom = lo if min_bottom is None else min(min_bottom, lo)
                max_bottom = max(max_bottom, hi)
        if min_bottom is None:
            return (0.0, 0.0)

    if max_bottom >= BOTTOM_GRACE_PCT:
        max_bottom = 100.0
    end_frac = max_bottom / 100.0
    if end_frac <= 0.0:
        return (0.0, 0.0)

    if viewport is None:
        return (0.0, end_frac)
    start_frac = max(0.0, (min_bottom / 100.0) - viewport)
    if start_frac >= end_frac:
        start_frac = 0.0
    return (start_frac, end_frac)


def scroll_events_by_source(user, source_ids):
    """Return {source_id: [(time, value, extra_data), ...]} sorted by time."""
    from zeeguu.core.model.db import db
    from zeeguu.core.model.user_activitiy_data import UserActivityData

    if not source_ids:
        return {}
    by_source = defaultdict(list)
    ids = list(source_ids)
    for i in range(0, len(ids), 200):
        rows = (
            db.session.query(
                UserActivityData.source_id,
                UserActivityData.time,
                UserActivityData.value,
                UserActivityData.extra_data,
            )
            .filter(UserActivityData.user_id == user.id)
            .filter(UserActivityData.event == SCROLL_EVENT)
            .filter(UserActivityData.source_id.in_(ids[i : i + 200]))
            .filter(UserActivityData.time.isnot(None))
            .order_by(UserActivityData.time.asc())
            .all()
        )
        for source_id, time, value, extra_data in rows:
            by_source[source_id].append((time, value, extra_data))
    return by_source


def session_scroll_span(scrolls, start_time, last_action_time, duration_ms):
    """Find the latest SCROLL upload inside a reading session and return its
    `(start_frac, end_frac)`, or None when the session has no scroll data."""
    if not scrolls:
        return None
    end_by_duration = start_time + timedelta(milliseconds=duration_ms or 0)
    session_end = max(last_action_time or start_time, end_by_duration) + SCROLL_MATCH_GRACE
    latest = None
    for scroll_time, value, extra_data in scrolls:
        if start_time <= scroll_time <= session_end:
            latest = (value, extra_data)
    if latest is None:
        return None
    return scroll_span(latest[0], latest[1])
