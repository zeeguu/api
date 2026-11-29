import time

import sqlalchemy.orm
from sqlalchemy.orm.exc import NoResultFound
from sqlalchemy import Computed
from wordstats import Word

from zeeguu.core.model.db import db
from zeeguu.core.model.language import Language


class Phrase(db.Model):
    __tablename__ = "phrase"

    id = db.Column(db.Integer, primary_key=True)

    language_id = db.Column(db.Integer, db.ForeignKey(Language.id))
    language = db.relationship(Language)

    content = db.Column(db.String(255), nullable=False)

    # Generated column for fast case-insensitive lookups (indexed)
    # SQLAlchemy's Computed() tells it not to include this in INSERT/UPDATE statements
    content_lower = db.Column(db.String(255), Computed("LOWER(content)"))

    rank = db.Column(db.Integer)

    db.UniqueConstraint(content, language_id)

    IMPORTANCE_LEVEL_STEP = 1000
    IMPOSSIBLE_RANK = 1000000
    IMPOSSIBLE_IMPORTANCE_LEVEL = IMPOSSIBLE_RANK / IMPORTANCE_LEVEL_STEP

    def __init__(self, word, language):
        self.content = word
        self.language = language
        # rank is wordstats-derived and display-only (the importance bars). Word.stats()
        # cold-loads the language frequency list (~3s, and once *per gunicorn worker*),
        # so it must NOT run on the translation request path. It's computed in the
        # background right after the phrase is committed -- see _calculate_rank_async,
        # triggered from find_or_create. Until then rank is None (importance_level
        # already treats None as 0).
        self.rank = None

    def _compute_rank(self):
        """wordstats rank: for a multi-word phrase, the rank of the rarest word;
        None if it can't be determined. Slow (cold-loads frequency data), so only
        call off the request path."""
        try:
            words = self.content.split()
            if len(words) > 1:
                ranks = []
                for single_word in words:
                    try:
                        r = Word.stats(single_word, self.language.code).rank
                        if r is not None:
                            ranks.append(r)
                    except Exception:
                        # If we can't get rank for a word, treat it as very rare
                        ranks.append(self.IMPOSSIBLE_RANK)
                return max(ranks) if ranks else None
            return Word.stats(self.content, self.language.code).rank
        except Exception:
            return None

    @classmethod
    def _calculate_rank_async(cls, phrase_id):
        """Backfill a phrase's rank in a background thread (re-querying by id), so the
        expensive wordstats load never blocks bookmark/translation creation."""
        from zeeguu.api.utils.background import run_in_background

        def calc(pid):
            phrase = db.session.query(cls).get(pid)
            if phrase is None or phrase.rank is not None:
                return
            rank = phrase._compute_rank()
            if rank is not None:
                phrase.rank = rank
                db.session.commit()

        run_in_background(calc, phrase_id)

    def __repr__(self):
        return f"<@Phrase {self.content} {self.language_id} {self.rank}>"

    def __str__(self):
        return f"<@Phrase {self.content} {self.language_id} {self.rank}>"

    def __eq__(self, other):
        return self.content == other.content and self.language == other.language

    # Upper-bound frequency rank thresholds mapped to display importance (10..1).
    # Lower rank means a more frequent word; anything above 50000 gets 0.
    _IMPORTANCE_RANK_THRESHOLDS = (
        (10, 10),
        (50, 9),
        (100, 8),
        (250, 7),
        (500, 6),
        (1000, 5),
        (2500, 4),
        (5000, 3),
        (10000, 2),
        (50000, 1),
    )

    def importance_level(self):
        """
        Convert rank to importance level for display purposes.
        Lower rank = higher importance (more frequent word)
        Returns a number between 0 and 10 for visual representation.
        """
        if self.rank is None:
            return 0

        for max_rank, level in self._IMPORTANCE_RANK_THRESHOLDS:
            if self.rank <= max_rank:
                return level
        return 0

    # we use this in the bookmarks.html to show the importance of a word
    def importance_level_string(self):
        b = "|"
        return b * self.importance_level()

    def ensure_rank_is_calculated(self):
        """
        Ensures that the rank is calculated for this phrase.
        If rank is None and this is a multi-word phrase, recalculate it.
        """
        if self.rank is not None:
            return

        words = self.content.split()
        if len(words) <= 1:
            return

        try:
            ranks = []
            for single_word in words:
                try:
                    rank = Word.stats(single_word, self.language.code).rank
                    if rank is not None:
                        ranks.append(rank)
                except Exception:
                    # If we can't get rank for a word, treat it as very rare
                    ranks.append(self.IMPOSSIBLE_RANK)

            if not ranks:
                return

            # Take the highest rank (least frequent word)
            self.rank = max(ranks)
            self._persist_rank_in_separate_session(self.rank)
        except Exception:
            pass  # Keep rank as None if we can't calculate it

    def _persist_rank_in_separate_session(self, rank):
        """Persist rank in an isolated session to avoid deadlocks."""
        from zeeguu.core.model import db
        from sqlalchemy.orm import sessionmaker

        Session = sessionmaker(bind=db.engine)
        separate_session = Session()
        try:
            phrase_to_update = (
                separate_session.query(Phrase).filter(Phrase.id == self.id).first()
            )
            if phrase_to_update:
                phrase_to_update.rank = rank
                separate_session.commit()
        finally:
            separate_session.close()


    @classmethod
    def find(cls, _content: str, language: Language):
        # The DB does a case insensitive search so it will return both Pee and pee
        # Here we get all the results from the DB, and we do the equality test here in python
        # This has the downside that it will represent the same word twice :( Piss and piss.
        # Equally, if case insensitive would find it, now we ensure that.
        # Filter on the indexed content_lower column (idx_phrase_lang_content_lower)
        # — filtering on `content` ignores the index and scans every phrase in the
        # language (~98K rows for English, ~15s cold), which is the dominant cost of
        # bookmark/translation creation. The exact-case re-filter below is unchanged,
        # so behaviour is identical.
        ci_matches = (
            cls.query.filter(cls.content_lower == _content.lower())
            .filter(cls.language == language)
            .all()
        )

        # The column's collation (utf8mb4_unicode_ci) ignores accents as well
        # as case: 'accompagne' also returns 'accompagné', a different word.
        # Re-check in Python, where lower() keeps the accents.
        # Same canonical form as Meaning: NFC, lowercase, stripped.
        from zeeguu.core.model.meaning import Meaning

        wanted = Meaning._canonicalize(_content)
        ci_matches = [each for each in ci_matches if Meaning._canonicalize(each.content) == wanted]

        if len(ci_matches) == 0:
            raise NoResultFound()

        if len(ci_matches) == 1:
            return ci_matches[0]

        # if we have more than one we see if any matches the case

        matches = [each for each in ci_matches if each.content == _content]
        if len(matches) == 0:
            raise NoResultFound()

        return matches[0]

    @classmethod
    def find_or_create(cls, session, _word: str, language: Language):
        try:
            return cls.find(_word, language)
        except sqlalchemy.orm.exc.NoResultFound:
            try:
                new = cls(_word, language)
                session.add(new)
                session.commit()
                cls._calculate_rank_async(new.id)
                return new
            except sqlalchemy.exc.IntegrityError:
                for _ in range(10):
                    try:
                        session.rollback()
                        w = cls.find(_word, language)
                        print("successfully avoided race condition. nice! ")
                        return w
                    except sqlalchemy.orm.exc.NoResultFound:
                        time.sleep(0.3)
                        continue
                    break

    @classmethod
    def find_or_create_spelled(cls, session, _word: str, language: Language):
        """Like find_or_create, but never hands back another case: find()
        returns the only case variant there is, so asking it for "dette"
        gives "Dette" when that is all that exists."""
        spelled = [
            each
            for each in cls.query.filter(cls.content_lower == _word.lower())
            .filter(cls.language == language)
            .all()
            if each.content == _word
        ]
        if spelled:
            return spelled[0]
        new = cls(_word, language)
        session.add(new)
        session.commit()
        cls._calculate_rank_async(new.id)
        return new

    @classmethod
    def find_all(cls):
        return cls.query.all()

    @classmethod
    def exists(cls, content, language):
        try:
            cls.query.filter_by(language=language, content=content).one()
            return True
        except NoResultFound:
            return False
