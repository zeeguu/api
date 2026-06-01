from datetime import datetime, timedelta
import json
from unittest import TestCase, mock

from sqlalchemy import event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Query

import zeeguu.core
from zeeguu.core.model.caption import Caption
from zeeguu.core.model.caption_tokenization_cache import CaptionTokenizationCache
from zeeguu.core.model.language import Language
from zeeguu.core.model.new_text import NewText
from zeeguu.core.model.source import Source
from zeeguu.core.model.source_type import SourceType
from zeeguu.core.model.user_video import UserVideo
from zeeguu.core.model.video import Video
from zeeguu.core.model.video_caption_context import VideoCaptionContext
from zeeguu.core.model.yt_channel import YTChannel
from zeeguu.core.test.model_test_mixin import ModelTestMixIn
from zeeguu.core.test.rules.bookmark_rule import BookmarkRule
from zeeguu.core.test.rules.user_rule import UserRule
from zeeguu.core.tokenization import retokenize

session = zeeguu.core.model.db.session


def _fake_tokens(text):
    return [[[{"text": w, "has_space": True} for w in text.split()]]]


class _BatchTokenizer:
    def __init__(self):
        self.batch_calls = []
        self.single_calls = []

    def tokenize_batch(self, texts, flatten=False):
        self.batch_calls.append(list(texts))
        return [_fake_tokens(t) for t in texts]

    def tokenize_text(self, text, flatten=False, **kwargs):
        self.single_calls.append(text)
        return _fake_tokens(text)


class _SingleOnlyTokenizer:
    def __init__(self):
        self.single_calls = []

    def tokenize_text(self, text, flatten=False, **kwargs):
        self.single_calls.append(text)
        return _fake_tokens(text)


class VideoTokenizationCacheTest(ModelTestMixIn, TestCase):
    def setUp(self):
        super().setUp()
        self.de = Language.find_or_create("de")
        self.fr = Language.find_or_create("fr")
        self.video_source_type = SourceType.find_or_create(session, SourceType.VIDEO)

        self.channel_de = YTChannel(
            channel_id="chan_de",
            name="DE Channel",
            description="desc",
            views=100,
            subscribers=10,
            language=self.de,
            thumbnail_url=None,
            should_crawl=None,
            last_crawled=None,
        )
        session.add(self.channel_de)
        session.commit()

    def _make_video(self, key, language, caption_texts, title="Video Title"):
        channel = self.channel_de
        if language.id != self.de.id:
            channel = YTChannel(
                channel_id=f"chan_{key}",
                name="Other Channel",
                description="desc",
                views=100,
                subscribers=10,
                language=language,
                thumbnail_url=None,
                should_crawl=None,
                last_crawled=None,
            )
            session.add(channel)

        source = Source.find_or_create(
            session,
            " ".join(caption_texts),
            self.video_source_type,
            language,
            False,
            False,
        )
        video = Video(
            video_unique_key=key,
            title=title,
            source=source,
            description="description",
            published_time=None,
            channel=channel,
            thumbnail_url=None,
            duration=60,
            language=language,
        )
        session.add(video)
        session.flush()

        captions = []
        for idx, text in enumerate(caption_texts):
            cap = Caption(
                video,
                idx * 1000,
                (idx + 1) * 1000,
                NewText.find_or_create(session, text, False),
            )
            session.add(cap)
            captions.append(cap)
        session.commit()
        return video, captions

    def test_create_get_many_and_delete_older_than(self):
        _, [c1, c2, c3] = self._make_video(
            "vid_basic", self.de, ["Eins zwei", "Drei vier", "Fuenf"]
        )

        # Create with payload, then verify idempotent re-fetch
        row1 = CaptionTokenizationCache.find_or_create(
            session, c1.id, tokenized_text=json.dumps(_fake_tokens("Eins zwei"))
        )
        again = CaptionTokenizationCache.find_or_create(session, c1.id)
        assert again is row1

        # Create empty, then populate via second find_or_create
        row2 = CaptionTokenizationCache.find_or_create(session, c2.id)
        assert row2.tokenized_text is None
        row2_filled = CaptionTokenizationCache.find_or_create(
            session, c2.id, tokenized_text=json.dumps(_fake_tokens("Drei vier"))
        )
        assert row2_filled is row2
        assert row2_filled.tokenized_text is not None
        session.commit()

        assert CaptionTokenizationCache.get_many(session, []) == {}
        found = CaptionTokenizationCache.get_many(session, [c1.id, c2.id, c3.id])
        assert set(found.keys()) == {c1.id, c2.id}
        assert json.loads(found[c1.id]) == _fake_tokens("Eins zwei")

        # Age sweep deletes only rows older than cutoff
        row1.created_at = datetime.now() - timedelta(days=40)
        row2.created_at = datetime.now() - timedelta(days=1)
        session.commit()

        deleted = CaptionTokenizationCache.delete_older_than(session, days=30)
        assert deleted == 1
        remaining = CaptionTokenizationCache.get_many(session, [c1.id, c2.id])
        assert list(remaining.keys()) == [c2.id]

    def test_duplicate_race_returns_winner_and_keeps_earlier_rows(self):
        _, [c1, c2] = self._make_video("vid_race", self.de, ["Hallo", "Welt"])

        # Another request already committed c2's cache row
        winner_payload = json.dumps(_fake_tokens("Welt"))
        winner = CaptionTokenizationCache(caption_id=c2.id, tokenized_text=winner_payload)
        session.add(winner)
        session.commit()

        # This transaction caches c1 first (uncommitted), then loses a race on c2
        r1 = CaptionTokenizationCache.find_or_create(
            session, c1.id, tokenized_text=json.dumps(_fake_tokens("Hallo"))
        )
        assert r1 is not None

        real_one_or_none = Query.one_or_none
        lookups = []

        def first_lookup_misses(query):
            lookups.append(query)
            if len(lookups) == 1:
                return None
            return real_one_or_none(query)

        with mock.patch.object(Query, "one_or_none", first_lookup_misses):
            r2 = CaptionTokenizationCache.find_or_create(
                session, c2.id, tokenized_text=json.dumps(_fake_tokens("Other"))
            )

        session.commit()

        # Loser received winner's row untouched, and c1 was NOT rolled back
        assert r2 is not None
        assert r2.caption_id == c2.id
        assert r2.tokenized_text == winner_payload
        cached = CaptionTokenizationCache.get_many(session, [c1.id, c2.id])
        assert set(cached.keys()) == {c1.id, c2.id}

    def test_operational_error_returns_none_and_keeps_earlier_rows(self):
        _, [c1, c2] = self._make_video("vid_operr", self.de, ["Eins", "Zwei"])

        r1 = CaptionTokenizationCache.find_or_create(
            session, c1.id, tokenized_text=json.dumps(_fake_tokens("Eins"))
        )
        assert r1 is not None

        def fail_c2_flush(sess, flush_context, instances):
            for obj in sess.new:
                if (
                    isinstance(obj, CaptionTokenizationCache)
                    and obj.caption_id == c2.id
                ):
                    raise OperationalError("INSERT", {}, Exception("lock wait timeout"))

        event.listen(session, "before_flush", fail_c2_flush)
        try:
            r2 = CaptionTokenizationCache.find_or_create(
                session, c2.id, tokenized_text=json.dumps(_fake_tokens("Zwei"))
            )
        finally:
            event.remove(session, "before_flush", fail_c2_flush)

        assert r2 is None
        session.commit()

        # Savepoint rolled back only c2; earlier row c1 survived
        cached = CaptionTokenizationCache.get_many(session, [c1.id, c2.id])
        assert list(cached.keys()) == [c1.id]

    def test_video_info_batches_misses_and_skips_tokenizer_on_hit(self):
        video, [c1, c2] = self._make_video(
            "vid_batch", self.de, ["Guten Tag", "Auf Wiedersehen"], title="Titel"
        )
        fake_tokenizer = _BatchTokenizer()
        enriched_calls = []

        def fake_enrich(tokens, lang_code, mode=None):
            enriched_calls.append((lang_code, mode))
            return tokens

        with (
            mock.patch(
                "zeeguu.core.tokenization.get_tokenizer", return_value=fake_tokenizer
            ),
            mock.patch("zeeguu.core.mwe.enrich_tokens_with_mwe", side_effect=fake_enrich),
        ):
            first = video.video_info(with_content=True)

            # All uncached captions were tokenized in a single batch call
            assert fake_tokenizer.batch_calls == [["Guten Tag", "Auf Wiedersehen"]]
            # Title used tokenize_text; captions did not
            assert fake_tokenizer.single_calls == ["Titel"]
            assert len(enriched_calls) == 3  # 2 captions + 1 title
            assert [c["tokenized_text"] for c in first["captions"]] == [
                _fake_tokens("Guten Tag"),
                _fake_tokens("Auf Wiedersehen"),
            ]

            # Cache is now populated
            cached = CaptionTokenizationCache.get_many(session, [c1.id, c2.id])
            assert set(cached.keys()) == {c1.id, c2.id}

            # Second call hits cache: zero caption tokenizer calls
            fake_tokenizer.batch_calls.clear()
            fake_tokenizer.single_calls.clear()
            enriched_calls.clear()

            second = video.video_info(with_content=True)

            assert fake_tokenizer.batch_calls == []
            assert fake_tokenizer.single_calls == ["Titel"]
            assert len(enriched_calls) == 1  # only title
            assert second["captions"] == first["captions"]

    def test_video_info_falls_back_without_tokenize_batch(self):
        video, _ = self._make_video(
            "vid_fallback", self.de, ["Hallo eins", "Hallo zwei"], title="Titel"
        )
        fake_tokenizer = _SingleOnlyTokenizer()

        with (
            mock.patch(
                "zeeguu.core.tokenization.get_tokenizer", return_value=fake_tokenizer
            ),
            mock.patch(
                "zeeguu.core.mwe.enrich_tokens_with_mwe", side_effect=lambda t, *a, **k: t
            ),
        ):
            first = video.video_info(with_content=True)
            assert fake_tokenizer.single_calls == ["Hallo eins", "Hallo zwei", "Titel"]

            fake_tokenizer.single_calls.clear()
            second = video.video_info(with_content=True)
            # Captions served from cache; only title tokenized
            assert fake_tokenizer.single_calls == ["Titel"]
            assert second["captions"] == first["captions"]

    def test_video_info_survives_none_from_find_or_create(self):
        video, [c1, c2] = self._make_video(
            "vid_none_safe", self.de, ["Alpha", "Beta"], title="Titel"
        )
        fake_tokenizer = _BatchTokenizer()
        real_find_or_create = CaptionTokenizationCache.find_or_create

        def fail_second(sess, caption_id, tokenized_text=None):
            if caption_id == c2.id:
                return None
            return real_find_or_create(sess, caption_id, tokenized_text=tokenized_text)

        with (
            mock.patch(
                "zeeguu.core.tokenization.get_tokenizer", return_value=fake_tokenizer
            ),
            mock.patch(
                "zeeguu.core.mwe.enrich_tokens_with_mwe", side_effect=lambda t, *a, **k: t
            ),
            mock.patch.object(
                CaptionTokenizationCache, "find_or_create", side_effect=fail_second
            ),
        ):
            info = video.video_info(with_content=True)

        assert len(info["captions"]) == 2
        cached = CaptionTokenizationCache.get_many(session, [c1.id, c2.id])
        assert list(cached.keys()) == [c1.id]

    def test_get_user_bookmarks_grouped_by_caption_and_user_video_info(self):
        user1 = UserRule().user
        user2 = UserRule().user
        video, [c1, c2, c3] = self._make_video(
            "vid_bookmarks", self.de, ["Satz eins", "Satz zwei", "Satz drei"]
        )

        b1 = BookmarkRule(user1).bookmark
        b2 = BookmarkRule(user1).bookmark
        b3 = BookmarkRule(user1).bookmark
        b_other = BookmarkRule(user2).bookmark

        VideoCaptionContext.find_or_create(session, b1, c1)
        VideoCaptionContext.find_or_create(session, b2, c1)
        VideoCaptionContext.find_or_create(session, b3, c2)
        VideoCaptionContext.find_or_create(session, b_other, c1)
        session.commit()

        assert VideoCaptionContext.get_user_bookmarks_grouped_by_caption(user1.id, []) == {}

        grouped = VideoCaptionContext.get_user_bookmarks_grouped_by_caption(
            user1.id, [c1.id, c2.id, c3.id]
        )
        assert set(grouped.keys()) == {c1.id, c2.id}
        assert {b["id"] for b in grouped[c1.id]} == {b1.id, b2.id}
        assert {b["id"] for b in grouped[c2.id]} == {b3.id}

        # Verify UserVideo.user_video_info wires grouped past_bookmarks onto captions
        UserVideo.find_or_create(session, user1, video)
        fake_tokenizer = _BatchTokenizer()
        with (
            mock.patch(
                "zeeguu.core.tokenization.get_tokenizer", return_value=fake_tokenizer
            ),
            mock.patch(
                "zeeguu.core.mwe.enrich_tokens_with_mwe", side_effect=lambda t, *a, **k: t
            ),
        ):
            info = UserVideo.user_video_info(user1, video, with_content=True)

        by_cap = {
            c["context_identifier"]["video_caption_id"]: c["past_bookmarks"]
            for c in info["captions"]
        }
        assert {b["id"] for b in by_cap[c1.id]} == {b1.id, b2.id}
        assert {b["id"] for b in by_cap[c2.id]} == {b3.id}
        assert by_cap[c3.id] == []

    def test_retokenize_counts_and_clears_caption_cache_for_language(self):
        _, [de_c1, de_c2] = self._make_video("vid_de", self.de, ["Hallo", "Welt"])
        _, [fr_c1] = self._make_video("vid_fr", self.fr, ["Bonjour"])

        CaptionTokenizationCache.find_or_create(
            session, de_c1.id, tokenized_text=json.dumps(_fake_tokens("Hallo"))
        )
        CaptionTokenizationCache.find_or_create(
            session, de_c2.id, tokenized_text=json.dumps(_fake_tokens("Welt"))
        )
        CaptionTokenizationCache.find_or_create(
            session, fr_c1.id, tokenized_text=json.dumps(_fake_tokens("Bonjour"))
        )
        session.commit()

        assert retokenize.count_cached(session, self.de)["video captions"] == 2
        assert retokenize.count_cached(session, self.fr)["video captions"] == 1

        retokenize.clear_rebuildable(session, self.de)

        assert retokenize.count_cached(session, self.de)["video captions"] == 0
        assert retokenize.count_cached(session, self.fr)["video captions"] == 1
        assert CaptionTokenizationCache.get_many(session, [de_c1.id, de_c2.id]) == {}
        assert list(CaptionTokenizationCache.get_many(session, [fr_c1.id]).keys()) == [
            fr_c1.id
        ]
