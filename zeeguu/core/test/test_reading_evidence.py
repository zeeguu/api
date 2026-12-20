"""
Reading evidence and the practice gate (ADR 032): a word the learner keeps
reading without a look-up stops being offered in exercises, for users with the
reading_gate feature. The model is the EuroCALL 2026 paper's, §4.2.
"""
from datetime import datetime, timedelta
import json
from unittest import TestCase

from zeeguu.core.audio_lessons.word_selector import select_words_for_audio_lesson
from zeeguu.core.model import Bookmark, UserPreference
from zeeguu.core.model.context_type import ContextType
from zeeguu.core.model.db import db
from zeeguu.core.model.level_adapted_article_text import LevelAdaptedArticleText
from zeeguu.core.model.study_choice import StudyChoice
from zeeguu.core.model.user import User
from zeeguu.core.model.user_activitiy_data import UserActivityData
from zeeguu.core.model.user_reading_session import UserReadingSession
from zeeguu.core.test.model_test_mixin import ModelTestMixIn
from zeeguu.core.test.rules.article_rule import ArticleRule
from zeeguu.core.test.rules.bookmark_rule import BookmarkRule
from zeeguu.core.test.rules.user_rule import UserRule
from zeeguu.core.word_scheduling.basicSR.basicSR import BasicSRSchedule
from zeeguu.core.word_scheduling.basicSR.four_levels_per_word import FourLevelsPerWord
from zeeguu.core.vocabulary_estimation import (
    GATE_LOG_ODDS,
    PREVIEW_CLOSED_EVENT,
    SCROLL_EVENT,
    TextRead,
    WordLookup,
    is_known_from_reading,
    lemmatizer_for,
    replay,
    update_reading_evidence,
)

db_session = db.session
T0 = datetime(2026, 1, 1)


def at(minutes):
    return T0 + timedelta(minutes=minutes)


class ReplayTest(TestCase):
    """The paper's update rule, without a database."""

    def test_clean_encounters_follow_the_papers_curve(self):
        # §4.2: one clean encounter gives 0.62, three 0.79, five 0.89
        for n, expected in [(1, 0.62), (3, 0.79), (5, 0.89)]:
            events = [TextRead(at(i), frozenset({"hund"})) for i in range(n)]
            self.assertAlmostEqual(replay(events)["hund"].p_known, expected, places=2)

    def test_a_lookup_applies_minus_beta(self):
        events = [WordLookup(at(0), "hund")]
        evidence = replay(events)["hund"]
        self.assertAlmostEqual(evidence.log_odds, -1.0)
        self.assertEqual(evidence.clean_encounters, 0)
        self.assertEqual(evidence.lookups, 1)

    def test_on_equal_times_the_article_comes_before_a_lookup(self):
        events = [
            WordLookup(at(0), "hund"),
            TextRead(at(0), frozenset({"hund"})),
        ]
        self.assertAlmostEqual(replay(events)["hund"].log_odds, 0.9 * 0.5 - 1.0)

    def test_eight_clean_articles_reopen_a_word_after_one_lookup(self):
        lookup = [WordLookup(at(0), "hund")]
        seven = lookup + [TextRead(at(i), frozenset({"hund"})) for i in range(1, 8)]
        eight = seven + [TextRead(at(8), frozenset({"hund"}))]
        self.assertLess(replay(seven)["hund"].log_odds, GATE_LOG_ODDS)
        self.assertGreaterEqual(replay(eight)["hund"].log_odds, GATE_LOG_ODDS)

    def test_a_well_read_word_needs_two_new_lookups_to_reopen(self):
        # "Conservative, not stubborn" (paper §8): one stray click on a well-read
        # word (15 or 30 clean reads) is likely a misclick; a second one is not.
        for clean_reads in (15, 30):
            events = [TextRead(at(i), frozenset({"aber"})) for i in range(clean_reads)]
            events.append(WordLookup(at(clean_reads), "aber"))
            self.assertGreaterEqual(replay(events)["aber"].log_odds, GATE_LOG_ODDS)
            events.append(WordLookup(at(clean_reads + 1), "aber"))
            self.assertLess(replay(events)["aber"].log_odds, GATE_LOG_ODDS)

    def test_lemmatizer_merges_inflections_and_avoids_snowball_collisions(self):
        da = lemmatizer_for("da")
        # True inflections still merge:
        self.assertEqual(da("Hunden"), da("hund"))
        self.assertEqual(da("er"), da("være"))
        self.assertEqual(da("forskere"), da("forskerne"))
        self.assertEqual(da("OGSÅ"), da("også"))

        # Snowball over-stemming collisions stay separate:
        self.assertNotEqual(da("mod"), da("Modige"))
        self.assertNotEqual(da("være"), da("værre"))
        self.assertNotEqual(da("men"), da("mens"))
        self.assertNotEqual(da("men"), da("mener"))
        self.assertNotEqual(da("lever"), da("leveren"))
        self.assertNotEqual(da("bygger"), da("byger"))
        self.assertNotEqual(da("bygger"), da("byg"))
        self.assertNotEqual(da("plads"), da("plade"))

        # German nouns keep capitalization signal (not confused with verb 'hausen'):
        de = lemmatizer_for("de")
        self.assertEqual(de("Haus"), de("Häuser"))
        self.assertEqual(de("Haus"), "haus")

        # Languages Snowball lacked (pl, el, bg), apostrophes, empty & unknown fallback:
        self.assertEqual(lemmatizer_for("pl")("psów"), "pies")
        self.assertEqual(lemmatizer_for("el")("σπίτια"), "σπίτι")
        self.assertEqual(lemmatizer_for("bg")("книгите"), "книга")
        self.assertEqual(lemmatizer_for("fr")("l'"), "l")
        self.assertEqual(lemmatizer_for("fr")("'"), "")
        self.assertEqual(lemmatizer_for("xx")("Word"), "word")

    def test_log_odds_changed_ignores_mysql_float32_rounding(self):
        from zeeguu.core.vocabulary_estimation.reading_gate import _log_odds_changed

        self.assertFalse(_log_odds_changed(None, None))
        self.assertTrue(_log_odds_changed(None, 0.5))
        self.assertTrue(_log_odds_changed(0.5, None))
        self.assertFalse(_log_odds_changed(2.4198201, 2.4198200702667236))
        self.assertTrue(_log_odds_changed(2.41, 2.42))


class ReadingGateTest(ModelTestMixIn):

    @classmethod
    def setUpClass(cls):
        from zeeguu.core.test.conftest import get_shared_app, get_mock, init_fixtures_once

        cls.app = get_shared_app()
        get_mock()

        with cls.app.app_context():
            init_fixtures_once()

            gated_user = UserRule().user
            gated_user.is_dev = True  # the toggle starts out on for dev accounts
            db_session.add(gated_user)
            db_session.commit()
            cls._gated_user_id = gated_user.id
            cls._normal_user_id = UserRule().user.id

    @classmethod
    def tearDownClass(cls):
        from zeeguu.core.test.conftest import cleanup_tables

        with cls.app.app_context():
            db_session.close()
            cleanup_tables()

    def setUp(self):
        self.gated_user = User.find_by_id(self._gated_user_id)
        self.normal_user = User.find_by_id(self._normal_user_id)

    def tearDown(self):
        pass  # tables are cleaned once, in tearDownClass

    def run(self, result=None):
        with self.app.app_context():
            super(ModelTestMixIn, self).run(result)

    def _new_dev_user(self):
        user = UserRule().user
        user.is_dev = True
        db_session.add(user)
        db_session.commit()
        return user

    def _word(
        self,
        user,
        origin,
        looked_up_at,
        reading_session=None,
        translation_source="reading",
        is_mwe=False,
    ):
        bookmark = BookmarkRule(user).bookmark
        bookmark.time = looked_up_at
        bookmark.user_word.meaning.origin.content = origin
        bookmark.translation_source = translation_source
        bookmark.is_mwe = is_mwe
        if reading_session is not None:
            bookmark.reading_session_id = reading_session.id
        db_session.add(bookmark)
        db_session.commit()
        return bookmark.user_word

    def _extra_lookup(
        self,
        user_word,
        looked_up_at,
        reading_session=None,
        translation_source="reading",
        context_type_name=None,
        new_context=False,
    ):
        template = user_word.preferred_bookmark or user_word.bookmarks()[0]
        bookmark = Bookmark(
            user_word,
            template.source,
            template.text,
            looked_up_at,
            context=template.context,
            translation_source=translation_source,
            reading_session_id=reading_session.id if reading_session else None,
        )
        if context_type_name is not None or new_context:
            from zeeguu.core.model.bookmark_context import BookmarkContext

            ct = (
                ContextType.find_or_create(db_session, context_type_name, commit=False)
                if context_type_name is not None
                else template.context.context_type
            )
            ctx = BookmarkContext(
                template.context.text, ct, user_word.meaning.origin.language, 0, 0
            )
            db_session.add(ctx)
            db_session.flush()
            bookmark.context = ctx
        db_session.add(bookmark)
        db_session.commit()
        return bookmark

    def _read_session(self, user, content, start, duration_ms=60_000):
        article = ArticleRule().article
        article.content = content
        article.word_count = len(content.split())
        article.language = user.learned_language
        session = UserReadingSession(user.id, article.id, start)
        session.duration = duration_ms
        db_session.add_all([article, session])
        db_session.commit()
        return article, session

    def _read(self, user, content, start, duration_ms=60_000):
        article, _ = self._read_session(user, content, start, duration_ms=duration_ms)
        return article

    def _preview(
        self,
        user,
        summary,
        closed_at,
        title="Nyhed",
        visible_ms=15_000,
        summary_words=None,
        article=None,
    ):
        if article is None:
            article = ArticleRule().article
            article.title = title
            article.summary = summary
            article.language = user.learned_language
            db_session.add(article)
            db_session.flush()
        extra = json.dumps(
            {
                "article_id": article.id,
                "outcome": "dismissed",
                "visible_ms": visible_ms,
                "title_words": len((title or "").split()),
                "summary_words": (
                    summary_words
                    if summary_words is not None
                    else len((summary or "").split())
                ),
            }
        )
        event = UserActivityData(user, closed_at, PREVIEW_CLOSED_EVENT, "", extra)
        db_session.add(event)
        db_session.commit()
        return article

    def _scroll(self, user, article, at_time, points, viewport_ratio=0.25):
        value = json.dumps({"viewportRatio": viewport_ratio})
        extra = json.dumps(points)
        event = UserActivityData(
            user, at_time, SCROLL_EVENT, value, extra, source_id=article.source_id
        )
        db_session.add(event)
        db_session.commit()
        return event

    def _update(self, user):
        changed = update_reading_evidence(db_session, user, user.learned_language)
        db_session.commit()
        return changed

    def test_toggle_is_on_only_for_dev_accounts(self):
        self.assertTrue(self.gated_user.has_feature("reading_gate"))
        self.assertFalse(self.normal_user.has_feature("reading_gate"))

    def test_word_read_cleanly_after_its_lookup_is_gated(self):
        user = self.gated_user
        word = self._word(user, "skovsnegl", looked_up_at=at(0))
        for i in range(1, 9):
            self._read(user, f"en skovsnegl i haven nummer {i}", at(i * 60))

        changed = self._update(user)

        self.assertTrue(is_known_from_reading(word))
        self.assertGreaterEqual(word.reading_log_odds, GATE_LOG_ODDS)
        self.assertIn(word, [uw for uw, _ in changed])

    def test_multi_word_phrases_are_never_gated(self):
        user = self._new_dev_user()
        phrase = self._word(user, "til gengæld", looked_up_at=at(0))
        with_number = self._word(user, "omkring 350", looked_up_at=at(0))
        for i in range(1, 10):
            self._read(
                user,
                f"til gengæld var omkring 350 dage gode nummer {i}",
                at(i * 60),
            )

        changed = self._update(user)

        self.assertEqual(changed, [])
        self.assertFalse(is_known_from_reading(phrase))
        self.assertIsNone(phrase.reading_log_odds)
        self.assertFalse(is_known_from_reading(with_number))
        self.assertIsNone(with_number.reading_log_odds)

    def test_every_meaning_of_a_fluently_read_form_is_gated(self):
        # det = it / this / the: reading shows the form, not the meaning.
        # Three meanings are three look-ups, so it takes more reading.
        user = self.gated_user
        meanings = [self._word(user, "hejre", looked_up_at=at(0))]
        for _ in range(2):
            bookmark = BookmarkRule(user).bookmark
            bookmark.time = at(0)
            other = bookmark.user_word
            other.meaning.origin = meanings[0].meaning.origin  # same form, other translation
            db_session.add_all([bookmark, other])
            meanings.append(other)
        db_session.commit()
        for i in range(1, 21):
            self._read(user, f"en hejre ved søen nummer {i}", at(i * 60))

        self._update(user)

        self.assertTrue(all(is_known_from_reading(uw) for uw in meanings))

    def test_too_little_reading_leaves_the_gate_open(self):
        user = self.gated_user
        word = self._word(user, "regnorm", looked_up_at=at(0))
        for i in range(1, 4):
            self._read(user, "en regnorm i haven", at(i * 60))

        self._update(user)

        self.assertFalse(is_known_from_reading(word))
        self.assertIsNotNone(word.reading_log_odds)

    def test_skimmed_articles_are_not_evidence(self):
        user = self.gated_user
        word = self._word(user, "pindsvin", looked_up_at=at(0))
        for i in range(1, 12):
            self._read(user, "et pindsvin i haven", at(i * 60), duration_ms=5_000)

        self._update(user)

        self.assertFalse(is_known_from_reading(word))
        self.assertAlmostEqual(word.reading_log_odds, -1.0)  # the look-up alone

    def test_fragmented_short_sessions_on_same_article_do_not_sum_to_read(self):
        user = self.gated_user
        word = self._word(user, "muldvarp", looked_up_at=at(0))
        for i in range(1, 10):
            article = self._read(
                user, f"en muldvarp i haven nummer {i}", at(i * 60), duration_ms=10_000
            )
            # Four more 10s visits to the same article total 50s, but no single
            # visit clears MIN_READ_MS (30s).
            for visit in range(1, 5):
                extra = UserReadingSession(user.id, article.id, at(i * 60 + visit))
                extra.duration = 10_000
                db_session.add(extra)
            db_session.commit()

        self._update(user)

        self.assertFalse(is_known_from_reading(word))
        self.assertAlmostEqual(word.reading_log_odds, -1.0)

    def test_lookup_in_read_article_nets_single_minus_beta_without_double_decay(self):
        user = self._new_dev_user()
        article, session = self._read_session(user, "en ravn flyver over skoven", at(0))
        word = self._word(user, "ravn", looked_up_at=at(1), reading_session=session)

        self._update(user)

        self.assertFalse(is_known_from_reading(word))
        # Single -BETA (-1.0): the article neither credits +ALPHA nor double-decays.
        self.assertAlmostEqual(word.reading_log_odds, -1.0, places=4)

        # A second lookup in a second session on the same article applies one
        # more -BETA, never subtracting -(ALPHA + BETA).
        second_session = UserReadingSession(user.id, article.id, at(60))
        second_session.duration = 60_000
        db_session.add(second_session)
        db_session.commit()
        self._extra_lookup(word, at(61), reading_session=second_session)

        self._update(user)
        self.assertAlmostEqual(word.reading_log_odds, 0.9 * (-1.0) - 1.0, places=4)

    def test_repeated_lookups_in_different_sentences_of_same_article_each_count(self):
        user = self._new_dev_user()
        _article, session = self._read_session(
            user, "en stær sang i haven og senere kom en anden stær", at(0)
        )
        word = self._word(user, "stær", looked_up_at=at(1), reading_session=session)

        # Duplicate click on the same sentence in the same session counts once.
        self._extra_lookup(word, at(2), reading_session=session, new_context=False)
        self._update(user)
        self.assertAlmostEqual(word.reading_log_odds, -1.0, places=4)

        # Looking up the same word again in a different sentence of the same
        # article counts as a second lookup.
        self._extra_lookup(word, at(3), reading_session=session, new_context=True)
        self._update(user)
        self.assertAlmostEqual(word.reading_log_odds, 0.9 * (-1.0) - 1.0, places=4)

    def test_plausibly_read_previews_gate_a_word(self):
        user = self._new_dev_user()
        word = self._word(user, "svale", looked_up_at=at(0))
        for i in range(1, 9):
            self._preview(user, f"en svale over taget nummer {i}", at(i * 60))

        changed = self._update(user)

        self.assertTrue(is_known_from_reading(word))
        self.assertGreaterEqual(word.reading_log_odds, GATE_LOG_ODDS)
        self.assertIn(word, [uw for uw, _ in changed])

    def test_brief_preview_dismissals_are_not_evidence(self):
        user = self._new_dev_user()
        word = self._word(user, "spidsmus", looked_up_at=at(0))
        for i in range(1, 12):
            self._preview(
                user, f"en spidsmus i haven nummer {i}", at(i * 60), visible_ms=2_000
            )

        self._update(user)

        self.assertFalse(is_known_from_reading(word))
        self.assertAlmostEqual(word.reading_log_odds, -1.0, places=4)

    def test_preview_lookup_excludes_word_from_its_own_preview_credit(self):
        user = self._new_dev_user()
        article = self._preview(user, "en due sidder på bænken", at(60))
        word = self._word(
            user, "due", looked_up_at=at(59), translation_source="article_preview"
        )
        bm = word.bookmarks()[0]
        bm.text.article_id = article.id
        db_session.add(bm.text)
        db_session.commit()

        self._update(user)

        # Looked up in the preview -> -1.0 only, no +0.5 from that same preview.
        self.assertAlmostEqual(word.reading_log_odds, -1.0, places=4)

    def test_preview_and_full_article_are_separate_events(self):
        user = self._new_dev_user()
        shared = self._word(
            user, "hare", looked_up_at=at(0), translation_source="user_added"
        )
        preview_only = self._word(
            user, "grævling", looked_up_at=at(0), translation_source="user_added"
        )
        article = self._read(user, "en hare løber over marken", at(60))
        article.summary = "en hare og en grævling i skoven"
        db_session.add(article)
        db_session.commit()
        self._preview(user, article.summary, at(55), article=article)

        self._update(user)

        # Preview read + full article read = two separate TextRead events.
        self.assertAlmostEqual(shared.reading_log_odds, 0.9 * 0.5 + 0.5, places=4)
        self.assertAlmostEqual(preview_only.reading_log_odds, 0.5, places=4)

    def test_rereading_same_article_cleanly_in_later_session_counts(self):
        user = self._new_dev_user()
        article, session1 = self._read_session(user, "en ræv i skoven", at(0))
        word = self._word(user, "ræv", looked_up_at=at(1), reading_session=session1)

        # Session 1 looked up "ræv": -1.0 and excluded from session 1.
        self._update(user)
        self.assertAlmostEqual(word.reading_log_odds, -1.0, places=4)

        # Session 2 rereads the same article cleanly without a look-up: +0.5.
        session2 = UserReadingSession(user.id, article.id, at(120))
        session2.duration = 60_000
        db_session.add(session2)
        db_session.commit()

        self._update(user)
        self.assertAlmostEqual(word.reading_log_odds, 0.9 * (-1.0) + 0.5, places=4)

    def test_partial_article_read_credits_only_the_scrolled_slice(self):
        user = self._new_dev_user()
        top_word = self._word(
            user, "lærke", looked_up_at=at(0), translation_source="user_added"
        )
        bottom_word = self._word(
            user, "stork", looked_up_at=at(0), translation_source="user_added"
        )
        # 600-word article: full article needs 120s at 300 wpm, first 50% needs 60s.
        first_half = "en lærke " + " ".join(["ord"] * 298)
        second_half = " ".join(["tekst"] * 298) + " en stork"
        article, session = self._read_session(
            user, f"{first_half} {second_half}", at(10), duration_ms=70_000
        )
        session.last_action_time = at(11)
        db_session.add(session)
        db_session.commit()
        self._scroll(
            user, article, at(11), [[0, 25], [30, 40], [65, 50]], viewport_ratio=0.25
        )

        self._update(user)

        self.assertAlmostEqual(top_word.reading_log_odds, 0.5, places=4)
        self.assertIsNone(bottom_word.reading_log_odds)

    def test_second_session_scrolling_second_half_credits_second_half(self):
        user = self._new_dev_user()
        top_word = self._word(
            user, "mejse", looked_up_at=at(0), translation_source="user_added"
        )
        bottom_word = self._word(
            user, "finke", looked_up_at=at(0), translation_source="user_added"
        )
        first_half = "en mejse " + " ".join(["ord"] * 298)
        second_half = " ".join(["tekst"] * 298) + " en finke"
        article, s1 = self._read_session(
            user, f"{first_half} {second_half}", at(10), duration_ms=70_000
        )
        s1.last_action_time = at(11)
        db_session.add(s1)
        self._scroll(
            user, article, at(11), [[0, 25], [30, 40], [65, 50]], viewport_ratio=0.25
        )

        # Later session resumes at 50% (viewport bottom 75% - 25% = 50%) -> 100%.
        s2 = UserReadingSession(user.id, article.id, at(120))
        s2.duration = 70_000
        s2.last_action_time = at(121)
        db_session.add(s2)
        db_session.commit()
        self._scroll(
            user, article, at(121), [[0, 75], [30, 88], [65, 100]], viewport_ratio=0.25
        )

        self._update(user)

        # Each half credited once -- session 2 did not re-credit the top half.
        self.assertAlmostEqual(top_word.reading_log_odds, 0.5, places=4)
        self.assertAlmostEqual(bottom_word.reading_log_odds, 0.5, places=4)

    def test_fast_scroll_skim_is_not_credited(self):
        user = self._new_dev_user()
        top_word = self._word(
            user, "bogfinke", looked_up_at=at(0), translation_source="user_added"
        )
        bottom_word = self._word(
            user, "stillits", looked_up_at=at(0), translation_source="user_added"
        )
        first_half = "en bogfinke " + " ".join(["ord"] * 98)
        second_half = " ".join(["tekst"] * 98) + " en stillits"
        article, s1 = self._read_session(
            user, f"{first_half} {second_half}", at(10), duration_ms=60_000
        )
        s1.last_action_time = at(11)
        db_session.add(s1)
        # Pure fast jump to bottom in 1 second -> no clean credit at all.
        self._scroll(user, article, at(11), [[0, 10], [1, 100]], viewport_ratio=0.20)

        self._update(user)

        self.assertIsNone(top_word.reading_log_odds)
        self.assertIsNone(bottom_word.reading_log_odds)

        # Reading the first 45% slowly, then fast-scrolling to 100% credits
        # only the first half.
        s2 = UserReadingSession(user.id, article.id, at(120))
        s2.duration = 60_000
        s2.last_action_time = at(121)
        db_session.add(s2)
        db_session.commit()
        self._scroll(
            user, article, at(121), [[0, 20], [25, 45], [26, 100]], viewport_ratio=0.20
        )

        self._update(user)

        self.assertAlmostEqual(top_word.reading_log_odds, 0.5, places=4)
        self.assertIsNone(bottom_word.reading_log_odds)

    def test_unscrolled_long_article_is_not_credited_but_single_screen_article_is(self):
        user = self._new_dev_user()
        long_word = self._word(
            user, "hejre", looked_up_at=at(0), translation_source="user_added"
        )
        short_word = self._word(
            user, "spurv", looked_up_at=at(0), translation_source="user_added"
        )

        # Multi-screen article with empty scroll array [] -> never scrolled, no credit.
        long_article, s1 = self._read_session(
            user, "en hejre " + " ".join(["ord"] * 120), at(10), duration_ms=60_000
        )
        s1.last_action_time = at(11)
        db_session.add(s1)
        self._scroll(user, long_article, at(11), [], viewport_ratio=0.25)

        # Short single-screen article (viewportRatio = 1.0) with [] -> no scrollbar, credited.
        short_article, s2 = self._read_session(
            user, "en lille spurv i haven", at(30), duration_ms=40_000
        )
        s2.last_action_time = at(31)
        db_session.add(s2)
        self._scroll(user, short_article, at(31), [], viewport_ratio=1.0)

        self._update(user)

        self.assertIsNone(long_word.reading_log_odds)
        self.assertAlmostEqual(short_word.reading_log_odds, 0.5, places=4)

    def test_legacy_article_lookup_without_reading_session_id_still_excludes_credit(self):
        user = self._new_dev_user()
        article, session = self._read_session(user, "en skade i træet", at(10))
        session.last_action_time = at(11)
        db_session.add(session)
        # Pre-Dec-2025 bookmark: reading_session_id is NULL, Text.article_id is set.
        word = self._word(user, "skade", looked_up_at=at(10) + timedelta(seconds=30))
        bm = word.bookmarks()[0]
        bm.text.article_id = article.id
        db_session.add(bm.text)
        db_session.commit()

        self._update(user)

        # -1.0 only: no phantom +0.5 from the article where it was looked up.
        self.assertAlmostEqual(word.reading_log_odds, -1.0, places=4)

    def test_preview_uses_level_adapted_summary_matching_summary_words(self):
        user = self._new_dev_user()
        word = self._word(
            user, "vibe", looked_up_at=at(0), translation_source="user_added"
        )
        article = ArticleRule().article
        article.title = "Fugle"
        article.summary = "et to tre fire fem seks syv otte ni ti"
        article.cefr_level = "B2"
        article.language = user.learned_language
        db_session.add(article)
        db_session.flush()

        adapted = LevelAdaptedArticleText(
            article, "A2", "en vibe flyver over engene nu", title="Fugle"
        )
        db_session.add(adapted)
        db_session.commit()

        # Preview logged 6 summary words -> matches the A2 summary containing "vibe".
        self._preview(
            user, adapted.summary, at(60), summary_words=6, article=article
        )

        self._update(user)

        self.assertAlmostEqual(word.reading_log_odds, 0.5, places=4)

    def test_mwe_lookup_excludes_component_from_clean_reads_in_that_article(self):
        user = self._new_dev_user()
        # Start with a word that has no lookup yet (user_added), so its score
        # starts at None.
        word = self._word(user, "svane", looked_up_at=at(0), translation_source="user_added")
        _article, session = self._read_session(user, "en stor svane ved søen", at(60))
        # Learner selected the multi-word phrase in this article.
        self._word(user, "stor svane", looked_up_at=at(61), reading_session=session)

        self._update(user)

        # Neither clean credit nor lookup penalty for "svane" from that article.
        self.assertIsNone(word.reading_log_odds)
        self.assertFalse(is_known_from_reading(word))

    def test_non_lookup_sources_and_example_sentences_do_not_penalize(self):
        user = self._new_dev_user()
        word = self._word(user, "hjort", looked_up_at=at(0), translation_source="user_added")
        self._extra_lookup(word, at(1), translation_source="generated_example")
        self._extra_lookup(
            word,
            at(2),
            translation_source="reading",
            context_type_name=ContextType.EXAMPLE_SENTENCE,
        )
        self._read(user, "en hjort i skoven", at(60))

        self._update(user)

        # Only the single clean read counted (+0.5); none of the non-lookups penalized.
        self.assertAlmostEqual(word.reading_log_odds, 0.5, places=4)

    def test_a_word_the_learner_opted_into_is_never_gated(self):
        user = self.gated_user
        word = self._word(user, "mariehone", looked_up_at=at(0))
        word.study_choice = StudyChoice.STUDY
        db_session.add(word)
        db_session.commit()
        for i in range(1, 12):
            self._read(user, "en mariehone i haven", at(i * 60))

        self._update(user)

        self.assertFalse(is_known_from_reading(word))
        self.assertGreaterEqual(word.reading_log_odds, GATE_LOG_ODDS)

    def test_opting_in_after_gating_immediately_ungates_word(self):
        user = self._new_dev_user()
        word = self._word(user, "egern", looked_up_at=at(0))
        for i in range(1, 10):
            self._read(user, f"et egern i træet nummer {i}", at(i * 60))
        self._update(user)
        self.assertTrue(is_known_from_reading(word))
        self.assertNotIn(word, BasicSRSchedule.user_words_not_scheduled(user, None))

        # Learner clicks "+" to study it: immediately un-gated without waiting
        # for the nightly recompute (score is preserved; study_choice overrides).
        word.choose(db_session, StudyChoice.STUDY)
        db_session.commit()

        self.assertFalse(is_known_from_reading(word))
        self.assertIn(word, BasicSRSchedule.user_words_not_scheduled(user, None))

        # Stays un-gated on the next recompute too.
        self._update(user)
        self.assertFalse(is_known_from_reading(word))

    def test_well_read_word_reopens_after_two_read_article_lookups(self):
        user = self._new_dev_user()
        word = self._word(user, "krage", looked_up_at=at(0), translation_source="user_added")
        FourLevelsPerWord.find_or_create(db_session, word)
        word.level = 3
        db_session.add(word)
        db_session.commit()

        for i in range(1, 16):
            self._read(user, f"en krage på taget nummer {i}", at(i * 60))
        self._update(user)
        self.assertTrue(is_known_from_reading(word))
        self.assertNotIn(word, BasicSRSchedule.user_words_to_study(user))

        # 1st stray lookup in a read article: stays gated (no double-decay bug).
        _, s1 = self._read_session(user, "en krage sad på grenen", at(20 * 60))
        self._extra_lookup(word, at(20 * 60 + 1), reading_session=s1)
        self._update(user)
        self.assertTrue(is_known_from_reading(word))

        # 2nd lookup in another read article: reopens with its schedule and level intact.
        _, s2 = self._read_session(user, "en krage fløj væk", at(21 * 60))
        self._extra_lookup(word, at(21 * 60 + 1), reading_session=s2)
        changed = self._update(user)

        self.assertFalse(is_known_from_reading(word))
        self.assertIn(word, [uw for uw, _ in changed])
        self.assertEqual(word.level, 3)
        self.assertIn(word, BasicSRSchedule.user_words_to_study(user))

    def test_gated_words_leave_exercises_only_for_users_with_the_feature(self):
        gated = self._word(self.gated_user, "solsort", looked_up_at=at(0))
        not_gated = self._word(self.normal_user, "musvit", looked_up_at=at(0))
        for uw in (gated, not_gated):
            uw.reading_log_odds = GATE_LOG_ODDS + 1.0
            db_session.add(uw)
        db_session.commit()

        self.assertNotIn(gated, BasicSRSchedule.user_words_to_study(self.gated_user))
        self.assertNotIn(gated, BasicSRSchedule.user_words_not_scheduled(self.gated_user, None))
        self.assertIn(not_gated, BasicSRSchedule.user_words_to_study(self.normal_user))

    def test_gating_filters_scheduled_word_without_deleting_schedule(self):
        # Gated user: scheduled word leaves exercises, slot count, and
        # next_practice_time, while its schedule row and level stay intact.
        user = self._new_dev_user()
        gated = self._word(user, "ugle", looked_up_at=at(0))
        FourLevelsPerWord.find_or_create(db_session, gated)
        gated.level = 2
        db_session.add(gated)
        db_session.commit()
        for i in range(1, 9):
            self._read(user, f"en ugle i skoven nummer {i}", at(i * 60))

        # Dry-run rollback writes nothing.
        update_reading_evidence(db_session, user, user.learned_language)
        db_session.rollback()
        self.assertFalse(is_known_from_reading(gated))

        # Real run filters the word out while preserving its schedule and level.
        self._update(user)
        self.assertTrue(is_known_from_reading(gated))
        self.assertIsNotNone(BasicSRSchedule.find_by_user_word(gated))
        self.assertEqual(gated.level, 2)
        self.assertEqual(BasicSRSchedule.scheduled_user_words_count(user), 0)
        self.assertIsNone(BasicSRSchedule.next_practice_time_for_user(user))
        self.assertNotIn(gated, BasicSRSchedule.scheduled_user_words(user))
        self.assertNotIn(gated, BasicSRSchedule.user_words_to_study(user))

        # Turning the feature off restores the word immediately with its schedule intact.
        user.is_dev = False
        db_session.add(user)
        db_session.commit()
        self.assertEqual(BasicSRSchedule.scheduled_user_words_count(user), 1)
        self.assertIn(gated, BasicSRSchedule.user_words_to_study(user))

    def test_audio_lessons_skip_gated_scheduled_and_unscheduled_words(self):
        user = self._new_dev_user()
        gated_unscheduled = self._word(user, "måge", looked_up_at=at(0))
        gated_unscheduled.fit_for_study = True
        gated_unscheduled.reading_log_odds = GATE_LOG_ODDS + 1.0

        gated_scheduled = self._word(user, "terner", looked_up_at=at(0))
        gated_scheduled.fit_for_study = True
        gated_scheduled.reading_log_odds = GATE_LOG_ODDS + 1.0
        FourLevelsPerWord.find_or_create(db_session, gated_scheduled)

        eligible = self._word(user, "spætte", looked_up_at=at(0))
        eligible.fit_for_study = True
        db_session.add_all([gated_unscheduled, gated_scheduled, eligible])
        db_session.commit()

        selected = select_words_for_audio_lesson(
            user, num_words=3, language=user.learned_language, log_enabled=False
        )
        self.assertEqual(selected, [eligible])

    def test_gated_frequent_word_does_not_evict_scheduled_word_under_frequency_priority(self):
        user = self._new_dev_user()

        UserPreference.find_or_create(
            db_session, user, UserPreference.MAX_WORDS_TO_SCHEDULE, "2"
        )
        strategy = UserPreference.find_or_create(
            db_session, user, UserPreference.WORD_SCHEDULING_STRATEGY
        )
        strategy.value = UserPreference.FREQUENCY_PRIORITY
        db_session.add(strategy)
        db_session.commit()

        def make_word(origin, rank, scheduled_at_level=None, gated=False):
            uw = self._word(user, origin, looked_up_at=at(0))
            uw.fit_for_study = 1
            uw.meaning.origin.rank = rank
            uw.reading_log_odds = GATE_LOG_ODDS + 1.0 if gated else None
            db_session.add(uw)
            db_session.commit()
            if scheduled_at_level is not None:
                FourLevelsPerWord.find_or_create(db_session, uw)
                uw.level = scheduled_at_level
                db_session.add(uw)
                db_session.commit()
            return uw

        rare = make_word("tidsel", rank=9_000, scheduled_at_level=1)
        kept = make_word("birk", rank=500, scheduled_at_level=1)
        gated_frequent = make_word("træ", rank=100, gated=True)

        BasicSRSchedule.give_slots_to_more_frequent_words(user)

        self.assertIsNotNone(BasicSRSchedule.find_by_user_word(rare))
        self.assertIsNotNone(BasicSRSchedule.find_by_user_word(kept))
        self.assertNotIn(gated_frequent, BasicSRSchedule.user_words_to_study(user))

        # A legitimate frequent waiting word still evicts `rare` even with `gated_frequent` ranked higher.
        legit_frequent = make_word("skov", rank=200, gated=False)
        BasicSRSchedule.give_slots_to_more_frequent_words(user)
        to_study = BasicSRSchedule.user_words_to_study(user)

        self.assertIsNone(BasicSRSchedule.find_by_user_word(rare))
        self.assertIsNotNone(BasicSRSchedule.find_by_user_word(kept))
        self.assertIn(legit_frequent, to_study)
        self.assertNotIn(gated_frequent, to_study)
