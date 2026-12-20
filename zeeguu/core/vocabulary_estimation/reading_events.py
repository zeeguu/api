"""
Extracting vocabulary-estimation events (TextRead, WordLookup) from Zeeguu's DB.

Every qualifying article UserReadingSession (full or scroll-bounded partial
slice) and every qualifying feed preview (PREVIEW CLOSED) becomes its own
TextRead event, minus any stems translated (directly or inside an MWE) during
that read. Distinct-context single-word look-ups become WordLookup events.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import math

from zeeguu.core.util.text import split_words_from_text
from zeeguu.core.vocabulary_estimation.model import ReadingEvent, TextRead, WordLookup
from zeeguu.core.vocabulary_estimation.scroll import (
    SCROLL_EVENT,
    SCROLL_MATCH_GRACE,
    scroll_events_by_source,
    session_scroll_span,
)

# An article session counts as read at 300 wpm or slower, and at least 30 s
# (the paper's _common.PLAUSIBLY_READ thresholds, applied per session rather
# than summed across visits). Previews use the same 300 wpm ceiling with a 5 s
# engagement floor.
MIN_READ_MS = 30_000
MIN_PREVIEW_MS = 5_000
MS_PER_WORD = 200
PREVIEW_CLOSED_EVENT = "PREVIEW CLOSED"

# Look-ups that say the learner did not know the word. generated_example and
# user_added are not look-ups; NULL is legacy reading.
LOOKUP_SOURCES = ("reading", "exercise", "article_preview")


@dataclass(frozen=True)
class _LookupHistory:
    """Single-word look-ups plus which stems were translated inside each read."""

    events: tuple[WordLookup, ...]
    in_session: dict[int, frozenset[str]]
    # Legacy reading look-ups created before Bookmark.reading_session_id existed:
    # {article_id: ((time, frozenset_of_stems), ...)}
    in_article_legacy: dict[int, tuple[tuple[datetime, frozenset[str]], ...]]
    in_preview_by_session: dict[tuple[int, int], frozenset[str]]
    in_preview_any: dict[int, frozenset[str]]

    def translated_in_session(self, session_id, article_id, start_time, end_time):
        stems = self.in_session.get(session_id, frozenset())
        legacy = self.in_article_legacy.get(article_id)
        if not legacy:
            return stems
        extra = set()
        for lookup_time, lookup_stems in legacy:
            if start_time <= lookup_time <= end_time:
                extra |= lookup_stems
        return stems | extra if extra else stems

    def translated_in_preview(self, article_id, browsing_session_id):
        stems = self.in_preview_any.get(article_id, frozenset())
        if browsing_session_id is not None:
            stems = stems | self.in_preview_by_session.get(
                (browsing_session_id, article_id), frozenset()
            )
        return stems


def _slice_words(words, start_frac, end_frac):
    """Return the sub-slice of `words` covering [start_frac, end_frac].

    Approximation: scroll fractions come from pixel height in the reader DOM,
    not word offsets, so hero/inline images and header chrome shift where words
    actually sit on screen. Exact slicing would require logging visible
    paragraph/sentence indices from the reader.
    """
    if start_frac <= 0.0 and end_frac >= 1.0:
        return words
    lo = max(0, int(len(words) * start_frac))
    hi = min(len(words), math.ceil(len(words) * end_frac))
    return words[lo:hi]


def _text_read_event(
    time,
    text,
    translations_in_read,
    reduce,
    stems_of_interest,
    span=(0.0, 1.0),
) -> TextRead | None:
    """Build a TextRead for any read text (summary, full article, or scrolled
    article slice `span=(start_frac, end_frac)`), excluding stems translated
    during that read."""
    words = _slice_words(split_words_from_text(text or ""), span[0], span[1])
    stems = {reduce(w) for w in words}
    stems &= stems_of_interest
    if translations_in_read:
        stems -= translations_in_read
    return TextRead(time, frozenset(stems)) if stems else None


# ------------------------------------------------------------------ look-ups


def _fetch_lookup_rows(user, language):
    from sqlalchemy import or_

    from zeeguu.core.model import Bookmark, Meaning, Phrase, Text
    from zeeguu.core.model.bookmark_context import BookmarkContext
    from zeeguu.core.model.context_type import ContextType
    from zeeguu.core.model.db import db
    from zeeguu.core.model.user_word import UserWord

    return (
        db.session.query(
            Phrase.content,
            Bookmark.time,
            Bookmark.is_mwe,
            Bookmark.translation_source,
            Bookmark.reading_session_id,
            Bookmark.browsing_session_id,
            Bookmark.context_id,
            Bookmark.id,
            Text.article_id,
        )
        .join(UserWord, Bookmark.user_word_id == UserWord.id)
        .join(Meaning, UserWord.meaning_id == Meaning.id)
        .join(Phrase, Meaning.origin_id == Phrase.id)
        .outerjoin(Text, Bookmark.text_id == Text.id)
        .outerjoin(BookmarkContext, Bookmark.context_id == BookmarkContext.id)
        .outerjoin(ContextType, BookmarkContext.context_type_id == ContextType.id)
        .filter(UserWord.user_id == user.id)
        .filter(Phrase.language_id == language.id)
        .filter(Bookmark.time.isnot(None))
        .filter(
            or_(
                Bookmark.translation_source.is_(None),
                Bookmark.translation_source.in_(LOOKUP_SOURCES),
            )
        )
        # Before api#789, practice re-anchors were labelled 'reading' too.
        .filter(
            or_(
                ContextType.type.is_(None),
                ContextType.type != ContextType.EXAMPLE_SENTENCE,
            )
        )
        .all()
    )


def _collect_lookups(user, language, reduce, stems_of_interest) -> _LookupHistory:
    """Return a _LookupHistory for `user` in `language`.

    Single-word look-ups are deduplicated per (stem, session_scope, context) so
    re-tapping the same sentence counts once while looking up the word again in
    a later sentence counts again. Multi-word selections emit no WordLookup,
    but their stems still count as translations inside that read.
    """
    in_session = defaultdict(set)
    in_article_legacy = defaultdict(list)
    in_preview_by_session = defaultdict(set)
    in_preview_any = defaultdict(set)
    first_click = {}  # (stem, session_scope, context) -> time

    def record_translation(
        stems, time, translation_source, reading_session_id, browsing_session_id, article_id
    ):
        if reading_session_id is not None:
            in_session[reading_session_id] |= stems
        elif article_id is not None:
            if translation_source == "article_preview" or browsing_session_id is not None:
                if browsing_session_id is not None:
                    in_preview_by_session[(browsing_session_id, article_id)] |= stems
                else:
                    in_preview_any[article_id] |= stems
            else:
                in_article_legacy[article_id].append((time, frozenset(stems)))

    for (
        content,
        time,
        is_mwe,
        translation_source,
        reading_session_id,
        browsing_session_id,
        context_id,
        bookmark_id,
        article_id,
    ) in _fetch_lookup_rows(user, language):
        content_str = (content or "").strip()
        words = split_words_from_text(content_str)
        stems = {reduce(w) for w in words}
        if is_mwe or len(content_str.split()) > 1 or len(words) > 1:
            record_translation(
                stems,
                time,
                translation_source,
                reading_session_id,
                browsing_session_id,
                article_id,
            )
            continue
        matched = stems & stems_of_interest
        if matched:
            record_translation(
                matched,
                time,
                translation_source,
                reading_session_id,
                browsing_session_id,
                article_id,
            )
        for stem in matched:
            if reading_session_id is not None:
                session_scope = ("r", reading_session_id)
            elif browsing_session_id is not None:
                session_scope = ("b", browsing_session_id)
            else:
                session_scope = ("bm", bookmark_id)
            key = (stem, session_scope, context_id or -bookmark_id)
            if key not in first_click or time < first_click[key]:
                first_click[key] = time

    return _LookupHistory(
        events=tuple(
            WordLookup(time, stem)
            for (stem, _session, _context), time in first_click.items()
        ),
        in_session={k: frozenset(v) for k, v in in_session.items()},
        in_article_legacy={k: tuple(v) for k, v in in_article_legacy.items()},
        in_preview_by_session={k: frozenset(v) for k, v in in_preview_by_session.items()},
        in_preview_any={k: frozenset(v) for k, v in in_preview_any.items()},
    )


# ------------------------------------------------------------ article reads


def _fetch_reading_sessions(user, language):
    from zeeguu.core.model import Article
    from zeeguu.core.model.db import db
    from zeeguu.core.model.user_reading_session import UserReadingSession

    return (
        db.session.query(
            UserReadingSession.id,
            UserReadingSession.article_id,
            Article.source_id,
            Article.word_count,
            UserReadingSession.duration,
            UserReadingSession.start_time,
            UserReadingSession.last_action_time,
        )
        .join(Article, UserReadingSession.article_id == Article.id)
        .filter(UserReadingSession.user_id == user.id)
        .filter(Article.language_id == language.id)
        .filter(UserReadingSession.start_time.isnot(None))
        .all()
    )


def _qualifying_article_sessions(rows, scrolls_by_source):
    """Keep reading sessions that cleared >= 30 s and <= 300 wpm for the slice
    actually scrolled through (or the full article when no scroll data exists)."""
    qualifying = []
    for (
        session_id,
        article_id,
        source_id,
        word_count,
        duration_ms,
        start_time,
        last_action_time,
    ) in rows:
        span = session_scroll_span(
            scrolls_by_source.get(source_id),
            start_time,
            last_action_time,
            duration_ms,
        )
        if span is None:
            span = (0.0, 1.0)
        fraction_read = span[1] - span[0]
        if fraction_read <= 0.0:
            continue
        words_read = round((word_count or 0) * fraction_read)
        if (duration_ms or 0) >= max(MIN_READ_MS, words_read * MS_PER_WORD):
            end_by_duration = start_time + timedelta(milliseconds=duration_ms or 0)
            end_time = max(last_action_time or start_time, end_by_duration) + SCROLL_MATCH_GRACE
            qualifying.append((session_id, article_id, start_time, end_time, span))
    return qualifying


def _article_contents(article_ids):
    from zeeguu.core.model import Article
    from zeeguu.core.model.db import db

    ids = list(article_ids)
    contents = {}
    for i in range(0, len(ids), 200):
        for article_id, content in db.session.query(Article.id, Article.content).filter(
            Article.id.in_(ids[i : i + 200])
        ):
            contents[article_id] = content or ""
    return contents


def _clean_encounters_from_article_reads(
    user, language, reduce, stems_of_interest, lookups
) -> list[TextRead]:
    """Return one TextRead per qualifying UserReadingSession (full or sliced)."""
    rows = _fetch_reading_sessions(user, language)
    if not rows:
        return []
    source_ids = {source_id for _, _, source_id, *_ in rows if source_id is not None}
    qualifying = _qualifying_article_sessions(rows, scroll_events_by_source(user, source_ids))
    if not qualifying:
        return []
    contents = _article_contents({article_id for _, article_id, *_ in qualifying})
    events = [
        _text_read_event(
            start_time,
            contents.get(article_id, ""),
            lookups.translated_in_session(session_id, article_id, start_time, end_time),
            reduce,
            stems_of_interest,
            span=span,
        )
        for session_id, article_id, start_time, end_time, span in qualifying
    ]
    return [e for e in events if e is not None]


# ------------------------------------------------------------ preview reads


def _fetch_qualifying_previews(user):
    """Return [(article_id, browsing_session_id, time, summary_words)] for
    PREVIEW CLOSED events kept visible >= 5 s and <= 300 wpm."""
    from zeeguu.core.model.db import db
    from zeeguu.core.model.user_activitiy_data import UserActivityData

    rows = (
        db.session.query(UserActivityData.time, UserActivityData.extra_data)
        .filter(UserActivityData.user_id == user.id)
        .filter(UserActivityData.event == PREVIEW_CLOSED_EVENT)
        .filter(UserActivityData.time.isnot(None))
        .all()
    )
    previews = []
    for time, extra_data in rows:
        if not extra_data:
            continue
        try:
            payload = json.loads(extra_data)
        except (ValueError, TypeError):
            continue
        if not isinstance(payload, dict):
            continue
        article_id = payload.get("article_id")
        visible_ms = payload.get("visible_ms") or 0
        summary_words = payload.get("summary_words") or 0
        total_words = (payload.get("title_words") or 0) + summary_words
        if article_id and total_words > 0 and visible_ms >= max(MIN_PREVIEW_MS, total_words * MS_PER_WORD):
            previews.append(
                (article_id, payload.get("browsing_session_id"), time, summary_words)
            )
    return previews


def _preview_articles_and_adaptations(article_ids, language):
    from zeeguu.core.model import Article
    from zeeguu.core.model.db import db
    from zeeguu.core.model.level_adapted_article_text import LevelAdaptedArticleText

    ids = list(article_ids)
    article_info = {}
    adapted_by_article = defaultdict(list)
    for i in range(0, len(ids), 200):
        articles = (
            db.session.query(
                Article.id, Article.title, Article.summary, Article.cefr_level
            )
            .filter(Article.id.in_(ids[i : i + 200]))
            .filter(Article.language_id == language.id)
            .all()
        )
        if not articles:
            continue
        lang_ids = []
        for aid, title, summary, cefr_level in articles:
            article_info[aid] = (title, summary, cefr_level)
            lang_ids.append(aid)
        for row in (
            db.session.query(
                LevelAdaptedArticleText.article_id,
                LevelAdaptedArticleText.cefr_level,
                LevelAdaptedArticleText.title,
                LevelAdaptedArticleText.summary,
            )
            .filter(LevelAdaptedArticleText.article_id.in_(lang_ids))
            .all()
        ):
            adapted_by_article[row.article_id].append(row)
    return article_info, adapted_by_article


def _pick_preview_text(
    article_title,
    article_summary,
    article_cefr,
    adapted_rows,
    user_level,
    expected_summary_words,
):
    """Pick the (title, summary) text the learner most likely saw in a preview.

    PREVIEW CLOSED logs summary_words rather than the LevelAdaptedArticleText
    id, so we prefer a candidate whose word count matches `expected_summary_words`
    and fall back to the learner's current CEFR level (or the article's own
    title + summary).
    """
    from zeeguu.core.model.level_adapted_article_text import LevelAdaptedArticleText

    best_adapted = LevelAdaptedArticleText.pick_best(
        adapted_rows, user_level, article_cefr
    )
    if expected_summary_words:
        matches = [
            row
            for row in adapted_rows
            if len((row.summary or "").split()) == expected_summary_words
        ]
        own_matches = len((article_summary or "").split()) == expected_summary_words
        if len(matches) == 1 and not own_matches:
            return matches[0].title or article_title, matches[0].summary
        if own_matches and not matches:
            return article_title, article_summary
        if matches and best_adapted in matches:
            return best_adapted.title or article_title, best_adapted.summary
        if own_matches:
            return article_title, article_summary
        if matches:
            return matches[0].title or article_title, matches[0].summary

    if best_adapted is not None:
        return best_adapted.title or article_title, best_adapted.summary
    return article_title, article_summary


def _clean_encounters_from_preview_reads(
    user, language, reduce, stems_of_interest, lookups
) -> list[TextRead]:
    """Return one TextRead per qualifying feed preview in `language`."""
    previews = _fetch_qualifying_previews(user)
    if not previews:
        return []
    user_level = user.level(language)
    article_info, adapted_by_article = _preview_articles_and_adaptations(
        {article_id for article_id, *_ in previews}, language
    )
    events = []
    for article_id, browsing_session_id, preview_time, summary_words in previews:
        if article_id not in article_info:
            continue
        article_title, article_summary, article_cefr = article_info[article_id]
        title, summary = _pick_preview_text(
            article_title,
            article_summary,
            article_cefr,
            adapted_by_article.get(article_id, ()),
            user_level,
            summary_words,
        )
        event = _text_read_event(
            preview_time,
            f"{title or ''} {summary or ''}",
            lookups.translated_in_preview(article_id, browsing_session_id),
            reduce,
            stems_of_interest,
        )
        if event is not None:
            events.append(event)
    return events


# -------------------------------------------------------------- entry point


def reading_events(user, language, reduce, stems_of_interest) -> list[ReadingEvent]:
    """The learner's reading history in `language` as an unsorted list of
    `WordLookup` and `TextRead` events for `replay()`, restricted to
    `stems_of_interest`.

    Every read text (full or scroll-bounded article session, or feed preview)
    becomes a TextRead minus the stems translated during that read; every
    single-word translation becomes a WordLookup.
    """
    lookups = _collect_lookups(user, language, reduce, stems_of_interest)
    # Flat unsorted list of WordLookup + TextRead events; replay() sorts by time.
    return (
        list(lookups.events)
        + _clean_encounters_from_article_reads(
            user, language, reduce, stems_of_interest, lookups
        )
        + _clean_encounters_from_preview_reads(
            user, language, reduce, stems_of_interest, lookups
        )
    )
