from datetime import datetime

import flask
from sqlalchemy.orm import joinedload

from zeeguu.api.utils.abort_handling import make_error
from zeeguu.api.utils.json_result import json_result
from zeeguu.api.utils.route_wrappers import cross_domain, requires_session
from zeeguu.core.model import User
from zeeguu.core.model.badge_category import BadgeCategory
from zeeguu.core.model.badge import Badge
from zeeguu.core.model.friendship import Friendship
from zeeguu.core.model.user_badge import UserBadge
from zeeguu.core.model.user_badge_progress import UserBadgeProgress
from . import api, db_session


# ---------------------------------------------------------------------------
@api.route("/badges/count_unseen", methods=["GET"])
# ---------------------------------------------------------------------------
@cross_domain
@requires_session
def count_unseen_badges():
    """
    Return the number of UserBadge entries that the current user has achieved but have not seen.
    """
    return json_result(UserBadge.count_user_not_shown(flask.g.user_id))


# ---------------------------------------------------------------------------
@api.route("/my_badges", methods=["GET"])
# ---------------------------------------------------------------------------
@cross_domain
@requires_session
def get_my_badges():
    """
        Retrieve all activity types and their corresponding badges for the current user.
        Each badge includes achievement status and whether it has been shown.

        Returns:
        [
            {
               "name": "Translated Words",
               "description": "Translate {threshold} words while reading.",
               "badges": [
                   {
                       "level": 1,
                       "name": "Word Explorer",
                       "threshold": 50,
                       "icon_name": "/badge1.svg",
                       "achieved": true,
                       "achieved_at": "2026-03-03T12:34:56",
                       "is_shown": false
                   }, ...]
               "current_value": 10
            }, ... ]
    """
    return json_result(_serialize_user_badges(flask.g.user_id, is_self=True))

# ---------------------------------------------------------------------------
@api.route("/friend_badges/<username>", methods=["GET"])
# ---------------------------------------------------------------------------
@cross_domain
@requires_session
def get_friend_badges(username):
    """
        Retrieve the badges the specified user has achieved, by activity type.
        Neither the other levels nor the user's progress are included, only how
        many levels there are (level_count).

        Returns:
        [
            {
               "name": "Translated Words",
               "description": "Translate {threshold} words while reading.",
               "badges": [
                   {
                       "level": 1,
                       "name": "Word Explorer",
                       "threshold": 50,
                       "icon_name": "/badge1.svg",
                       "achieved": true,
                       "achieved_at": "2026-03-03T12:34:56",
                       "is_shown": false
                   }, ...]
               "level_count": 5
            }, ... ]
    """
    friend = User.find_by_username(username)
    if friend is None:
        return []
    if friend.id != flask.g.user_id and not Friendship.are_friends(flask.g.user_id, friend.id):
        return make_error(403, "You can only view badges for yourself or your friends.")
    return json_result(_serialize_user_badges(friend.id, is_self=False))

# ---------------------------------------------------------------------------
@api.route("/badges/mark_all_seen", methods=["POST"])
# ---------------------------------------------------------------------------
@cross_domain
@requires_session
def mark_all_badges_as_seen():
    """
    Mark all unseen badges for the current user as seen.

    This updates all UserBadge records where:
        - user_id matches the current user
        - is_shown is False

    Returns:
    {
        "updated": true
    }
    """
    UserBadge.update_not_shown_for_user(db_session, flask.g.user_id)
    db_session.commit()

    return json_result({"updated": True})


def _serialize_user_badges(user_id: int, is_self: bool) -> list[dict]:
    badge_categories = BadgeCategory.query.options(joinedload(BadgeCategory.badges)).all()
    user_badges = UserBadge.find_all(user_id)
    achieved_map = {ub.badge_id: ub for ub in user_badges}
    sorted_categories = sorted(
        badge_categories,
        key=lambda bc: (_most_recent_achievement(bc, achieved_map), -bc.id),
        reverse=True,
    )

    if is_self:
        user_badge_progress_list = UserBadgeProgress.find_all(user_id)
        progress_map = {um.badge_category_id: um for um in user_badge_progress_list}
        return [
            _serialize_badge_category_for_self(bc, achieved_map, progress_map)
            for bc in sorted_categories
        ]

    friend_categories = [
        _serialize_badge_category_for_friend(bc, achieved_map)
        for bc in sorted_categories
    ]
    return [category for category in friend_categories if category is not None]


def _most_recent_achievement(badge_category: BadgeCategory, achieved_map: dict) -> datetime:
    return max(
        (
            achieved_map[b.id].achieved_at
            for b in badge_category.badges
            if b.id in achieved_map and achieved_map[b.id].achieved_at is not None
        ),
        default=datetime.min,
    )


def _serialize_badge_category_for_self(
    badge_category: BadgeCategory,
    achieved_map: dict,
    progress_map: dict,
) -> dict:
    badges = [
        _serialize_badge(badge, achieved_map.get(badge.id))
        for badge in sorted(badge_category.badges, key=lambda b: b.level)
    ]
    metric = progress_map.get(badge_category.id)
    return {
        "name": badge_category.name,
        "badges": badges,
        "current_value": metric.value if metric else 0,
    }


def _serialize_badge_category_for_friend(
    badge_category: BadgeCategory,
    achieved_map: dict,
) -> dict | None:
    badges = [
        _serialize_badge(badge, achieved_map.get(badge.id))
        for badge in sorted(badge_category.badges, key=lambda b: b.level)
        if badge.id in achieved_map
    ]
    if len(badges) == 0:
        return None
    return {
        "name": badge_category.name,
        "badges": badges,
        "level_count": len(badge_category.badges),
    }


def _serialize_badge(badge: Badge, user_badge: UserBadge | None) -> dict:
    return {
        "level": badge.level,
        "name": badge.name,
        "unachieved_description": badge.unachieved_description,
        "achieved_description": badge.achieved_description,
        "description": badge.achieved_description,  # legacy alias for old mobile clients
        "threshold": badge.threshold,
        "icon_name": badge.icon_name,
        "achieved": user_badge is not None,
        "achieved_at": (
            user_badge.achieved_at.isoformat()
            if user_badge and user_badge.achieved_at
            else None
        ),
        "is_shown": user_badge.is_shown if user_badge else False
    }
