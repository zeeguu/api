from .article_fragment import ArticleFragment
from .article_url_keyword_map import ArticleUrlKeywordMap
from .article_topic_map import ArticleTopicMap
from .user_cohort_map import UserCohortMap
from .language import Language
from .url import Url
from .domain_name import DomainName

from .article import Article
from .article_upload import ArticleUpload
from .article_upload_cleanup import ArticleUploadBlock, ArticleUploadCleanup
from .article_cefr_assessment import ArticleCefrAssessment
from .article_tokenization_cache import ArticleTokenizationCache
from .caption_tokenization_cache import CaptionTokenizationCache
from .text import Text
from .phrase import Phrase
from .user import User
from .meaning import Meaning
from .meaning_alternative import MeaningAlternative
from .translation_service import TranslationService
from .user_word import UserWord
from .bookmark import Bookmark
from .short_text import ShortText, ShortTextTranslation, UserShortText

from .user_preference import UserPreference
from .session import Session
from .oauth_app_session import OAuthAppSession
from .oauth_authorization_code import OAuthAuthorizationCode
from .unique_code import UniqueCode
from .onboarding_message import OnboardingMessage
from .user_onboarding_message import UserOnboardingMessage


from .article_broken_code_map import ArticleBrokenMap, LowQualityTypes
from .article_classification import ArticleClassification, ClassificationType, DetectionMethod
from .article_news_scope import ArticleNewsScope
from .user_article_broken_report import UserArticleBrokenReport
from .bookmark_context import BookmarkContext
from .article_fragment_context import ArticleFragmentContext
from .article_title_context import ArticleTitleContext
from .article_summary_context import ArticleSummaryContext
from .level_adapted_article_text import LevelAdaptedArticleText
from .level_adapted_article_summary_context import LevelAdaptedArticleSummaryContext
from .level_adapted_article_title_context import LevelAdaptedArticleTitleContext
from .content_trust import ContentTrust, ContentTrustUserSignal
from .user_content_broken_report import UserContentBrokenReport
from .example_sentence import ExampleSentence
from .example_sentence_context import ExampleSentenceContext
from .example_sentence_misfit import ExampleSentenceMisfit
from .example_generation_attempt import ExampleGenerationAttempt
from .llm_ledger import LLMFailure, LLMDailyCallStats


from .cohort import Cohort

from .user_language import UserLanguage

from .user_article import UserArticle
from .starred_article import StarredArticle
from .article_difficulty_feedback import ArticleDifficultyFeedback

from .feed import Feed
from .url_keyword import UrlKeyword

from .search import Search
from .search_filter import SearchFilter
from .search_subscription import SearchSubscription

# exercises
from .exercise import Exercise
from .exercise_outcome import ExerciseOutcome
from .exercise_source import ExerciseSource
from .word_report import WordReport
from .exercise_wrong_answer import ExerciseWrongAnswer

# user logging
from .user_activitiy_data import UserActivityData
from .user_word_interaction_history import UserWordInteractionHistory

# teachers and cohorts


from .teacher_cohort_map import TeacherCohortMap
from .teacher import Teacher
from .cohort_article_map import CohortArticleMap

# New topic features
from .topic import Topic
from .topic_subscription import TopicSubscription
from .topic_filter import TopicFilter

from .user_reading_session import UserReadingSession
from .user_exercise_session import UserExerciseSession
from .user_browsing_session import UserBrowsingSession
from .user_mwe_override import UserMweOverride


# bookmark scheduling
from ..word_scheduling.basicSR.basicSR import BasicSRSchedule

from .personal_copy import PersonalCopy

from .difficulty_lingo_rank import DifficultyLingoRank

from .yt_channel import YTChannel
from .video import Video
from .caption import Caption
from .video_tag import VideoTag
from .video_tag_map import VideoTagMap
from .video_caption_context import VideoCaptionContext
from .video_title_context import VideoTitleContext
from .video_topic_map import VideoTopicMap
from .user_video import UserVideo
from .user_watching_session import UserWatchingSession

# audio lessons
from .audio_lesson_meaning import AudioLessonMeaning
from .audio_lesson_refusal import AudioLessonRefusal
from .audio_lesson_dialogue import AudioLessonDialogue
from .lesson_dialogue_text import LessonDialogueText
from .daily_audio_lesson_wrapper import DailyAudioLessonWrapper
from .daily_audio_lesson import DailyAudioLesson
from .daily_audio_lesson_segment import DailyAudioLessonSegment
from .daily_audio_subscription import DailyAudioSubscription
from .daily_lesson_generation_log import DailyLessonGenerationLog
from .hidden_audio_lesson_subject import HiddenAudioLessonSubject
from .audio_lesson_feedback import AudioLessonFeedback
from .audio_challenge import AudioChallenge
from .audio_lesson_review import AudioLessonReview
from .user_listening_session import UserListeningSession
from .audio_lesson_generation_progress import AudioLessonGenerationProgress

# grammar correction tracking
from .grammar_correction_log import GrammarCorrectionLog, CorrectionFieldType

# translation validation
from .validation_log import ValidationLog

# stats caching
from .monthly_active_users_cache import MonthlyActiveUsersCache
from .monthly_activity_stats_cache import MonthlyActivityStatsCache
from .platform_totals_cache import PlatformTotalsCache

# translation history
from .translation_search import TranslationSearch
from .selection_explanation import SelectionExplanation

# badges
from .badge_category import BadgeCategory
from .badge import Badge
from .user_badge_progress import UserBadgeProgress
from .user_badge import UserBadge

# user avatar
from .user_avatar import UserAvatar

# friends
from .friend_request import FriendRequest
from .friendship import Friendship
from .shared_article import SharedArticle
from .article_share_link import ArticleShareLink
from .public_translation import PublicTranslation
from .translation_correction import TranslationCorrection
from .article_public_code import ArticlePublicCode

from .onboarding_funnel_event import OnboardingFunnelEvent


from .skipped_url import SkippedUrl
from .evergreen_impression import EvergreenImpression
