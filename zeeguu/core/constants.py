JSON_TIME_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"
SIMPLE_DATE_FORMAT = "%Y-%m-%d"

# Event names for the UserActivityData table
EVENT_OPEN_ARTICLE = "OPEN ARTICLE"
EVENT_ARTICLE_FOCUSED = "ARTICLE FOCUSED"
EVENT_ARTICLE_CLOSED = "ARTICLE CLOSED"

EVENT_TRANSLATE_TEXT = "TRANSLATE TEXT"
EVENT_SPEAK_TEXT = "SPEAK TEXT"
EVENT_SEND_SUGGESTION = "SEND SUGGESTION"
EVENT_STAR_ARTICLE = "STAR ARTICLE"
EVENT_LIKE_ARTICLE = "LIKE ARTICLE"

EVENT_ARTICLE_LOST_FOCUS = "ARTICLE LOST FOCUS"
# The reader's clock stopping (no scroll, tap or key for its idle timeout)
# while the page still has focus, and starting again. Logged since Oct 2026.
EVENT_ARTICLE_IDLE = "ARTICLE IDLE"
EVENT_ARTICLE_ACTIVE = "ARTICLE ACTIVE"
EVENT_EXERCISE_FOCUSED = "EXERCISE FOCUSED"
EVENT_EXERCISE_LOST_FOCUS = "EXERCISE LOST FOCUS"
# As ARTICLE IDLE / ARTICLE ACTIVE, for exercises.
EVENT_EXERCISE_IDLE = "EXERCISE IDLE"
EVENT_EXERCISE_ACTIVE = "EXERCISE ACTIVE"
EVENT_USER_FEEDBACK = "USER FEEDBACK"
EVENT_USER_SCROLL = "SCROLL"
EVENT_USER_CLICKED_ARTICLE = "CLICKED ARTICLE"
EVENT_USER_CLICKED_VIDEO = "CLICKED VIDEO"

# Written by the API itself (UserActivityData.log_server_event), so every
# platform and app build has them from the deploy on; extra_data is JSON.
# See docs/study-feature-logging.md for what each one answers.
# A setting changed. value: the preference key; extra: {"from", "to"} and,
# when a class set it, "cohort_id".
EVENT_PREFERENCE_CHANGED = "PREFERENCE_CHANGED"
# The day's study time reached the daily goal (the streak counted the day).
# value: the language code; extra: {"goal_minutes", "streak"}.
EVENT_DAILY_GOAL_REACHED = "DAILY_GOAL_REACHED"
# The subject of the daily audio lessons set in their settings.
# value: the language code; extra: {"from": [type, subject], "to": [type, subject]}.
EVENT_AUDIO_LESSON_SUBJECT_SET = "AUDIO_LESSON_SUBJECT_SET"
# The Evergreen tab listed articles. value: "all", "topic:<title>" or
# "keyword:<text>"; extra: {"shown", "new_today", "keyword_matches"}.
EVENT_EVERGREEN_LISTED = "EVERGREEN_LISTED"
# A keyword (search subscription) added or removed, from any screen.
# value: the keyword; extra: {"search_id"}.
EVENT_KEYWORD_ADDED = "KEYWORD_ADDED"
EVENT_KEYWORD_REMOVED = "KEYWORD_REMOVED"
# A short text shared into Zeeguu (Inbox) kept, opened in the text reader,
# or translated whole. value: the short_text id.
EVENT_SHORT_TEXT_ADDED = "SHORT_TEXT_ADDED"
EVENT_SHORT_TEXT_OPENED = "SHORT_TEXT_OPENED"
EVENT_SHORT_TEXT_TRANSLATED = "SHORT_TEXT_TRANSLATED"
EVENT_SHORT_TEXT_SHARED = "SHORT_TEXT_SHARED"


# these are not saved since 2021-04. why?
EVENT_OPEN_ALTERMENU = "OPEN ALTERMENU"
EVENT_CLOSE_ALTERMENU = "CLOSE ALTERMENU"
EVENT_UNDO_TEXT_TRANSLATION = "UNDO TEXT TRANSLATION"
EVENT_CHANGE_ORIENTATION = "CHANGE ORIENTATION"
EVENT_UNFOLLOW_FEED = "UNFOLLOW FEED"
EVENT_ARTICLES_REQUESTED_FROM_ZEEGUU = "ARTICLES REQUESTED FROM ZEEGUU"

# not used since een longer
STARRED_ARTICLE_ACTION = "OPEN STARRED ARTICLE"

# never used?
WORDS_REVIEW = "WORDS REVIEW"


OPENING_ACTIONS = [
    EVENT_OPEN_ARTICLE,
    STARRED_ARTICLE_ACTION,
    EVENT_ARTICLE_FOCUSED,
]

LEGACY_OPENING = ["UMR - " + e for e in OPENING_ACTIONS]


INTERACTION_ACTIONS = [
    EVENT_TRANSLATE_TEXT,
    EVENT_SPEAK_TEXT,
    EVENT_OPEN_ALTERMENU,
    EVENT_CLOSE_ALTERMENU,
    EVENT_UNDO_TEXT_TRANSLATION,
    EVENT_SEND_SUGGESTION,
    EVENT_CHANGE_ORIENTATION,
    EVENT_USER_SCROLL,
    EVENT_STAR_ARTICLE,
    EVENT_LIKE_ARTICLE,
    EVENT_USER_FEEDBACK,
]

LEGACY_INTERACTION = ["UMR - " + e for e in INTERACTION_ACTIONS]


CLOSING_ACTIONS = [EVENT_ARTICLE_CLOSED, EVENT_ARTICLES_REQUESTED_FROM_ZEEGUU]

LEGACY_CLOSING = ["UMR - " + e for e in CLOSING_ACTIONS]

ALL_ARTICLE_INTERACTION_ACTIONS = (
    OPENING_ACTIONS + INTERACTION_ACTIONS + [EVENT_ARTICLE_CLOSED]
)

# Parameter that controls after how much time (in minutes) the session is expired
READING_SESSION_TIMEOUT = 2
WATCHING_SESSION_TIMEOUT = 2


# Event types for word_knowledge/WordInteractionHistory
WIH_READ_CLICKED = 0
WIH_READ_NOT_CLICKED_IN_SENTENCE = 1
WIH_READ_NOT_CLICKED_OUT_SENTENCE = 2
WIH_CORRECT_EX_RECOGNIZE = 3
WIH_CORRECT_EX_TRANSLATE = 4
WIH_CORRECT_EX_CHOICE = 5
WIH_CORRECT_EX_MATCH = 6
WIH_WRONG_EX_RECOGNIZE = 7
WIH_WRONG_EX_TRANSLATE = 8
WIH_WRONG_EX_CHOICE = 9
WIH_WRONG_EX_MATCH = 10

# time delta in which consecutive bookmarks are merged together
TIMEDELTA = 120

# Platform identifiers for tracking where accounts were created and activity happens
# Keep in sync with frontend: js/web/src/utils/misc/browserDetection.js
PLATFORM_UNKNOWN = 0
PLATFORM_WEB_DESKTOP = 1
PLATFORM_WEB_MOBILE = 2
PLATFORM_IOS_APP = 3
PLATFORM_ANDROID_APP = 4
PLATFORM_EXTENSION = 5
PLATFORM_MCP = 6

PLATFORM_NAMES = {
    PLATFORM_UNKNOWN: "unknown",
    PLATFORM_WEB_DESKTOP: "web_desktop",
    PLATFORM_WEB_MOBILE: "web_mobile",
    PLATFORM_IOS_APP: "ios_app",
    PLATFORM_ANDROID_APP: "android_app",
    PLATFORM_EXTENSION: "extension",
    PLATFORM_MCP: "mcp",
}
