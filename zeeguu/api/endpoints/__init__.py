import flask
import zeeguu.core

api = flask.Blueprint("endpoints", __name__)
from zeeguu.core.model.db import db

db_session = db.session

print("loading endpoints...")

# These files have to be imported after this line;
# They enrich the endpoints object
from . import feature_toggles
from . import exercises
from . import exercise_sessions
from . import sessions
from . import system_languages
from . import translation
from . import activity_tracking
from . import bookmarks_and_words
from . import user
from . import user_statistics
from . import user_preferences
from . import user_article
from . import user_articles
from . import user_languages
from .teacher_dashboard import *
from . import topics
from . import search
from . import article
from . import article_upload
from . import accounts
from . import speech
from . import own_texts
from . import user_notifications
from . import user_onboarding_message
from .student import *
from .nlp import *
from .reading_sessions import *
from .browsing_sessions import *
from .listening_sessions import *
from . import user_video
from . import user_watching_session
from . import video_upload
from . import audio_lessons
from . import article_simplification
from . import generated_examples
from . import cefr_assessment
from . import article_cefr_recompute
from . import crawl_stats
from . import user_stats
from . import session_history
from . import daily_streak
from . import verbal_flashcards
from . import badges
from . import friends
from . import public_article
from . import onboarding_funnel
from . import leaderboards
from . import status
from . import short_texts
from . import public_short_text
