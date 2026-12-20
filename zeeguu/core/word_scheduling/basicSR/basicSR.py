from datetime import datetime, timedelta

from sqlalchemy.orm import joinedload
from wordstats import Word

from zeeguu.core.model import Phrase, ExerciseOutcome, UserPreference
from zeeguu.core.model.db import db
from zeeguu.core.model.meaning import Meaning
from zeeguu.core.model.user_word import UserWord
from zeeguu.core.word_scheduling.basicSR.frequency_slots import (
    LEVEL_THAT_KEEPS_ITS_SLOT,
    SlotWord,
    words_to_take_out,
)
from zeeguu.core.vocabulary_estimation import apply_reading_gate

ONE_DAY = 60 * 24

DEFAULT_MAX_WORDS_TO_SCHEDULE = 42
MAX_WORDS_TO_SCHEDULE_CAP = 100  # Maximum allowed value to prevent SQL LIMIT errors


class BasicSRSchedule(db.Model):
    # Named for the constraint production already carries, added in
    # tools/migrations/25-05-24--adding_the_user_word_table.sql. Undeclared, it
    # was invisible from the code and absent from the test database, which was
    # therefore happy to create the duplicate schedules MySQL refuses.
    __table_args__ = (
        db.UniqueConstraint("user_word_id", name="unique_user_word_schedule"),
        {"mysql_collate": "utf8_bin"},
    )
    __tablename__ = "basic_sr_schedule"

    id = db.Column(db.Integer, primary_key=True)

    user_word = db.relationship(UserWord)
    user_word_id = db.Column(db.Integer, db.ForeignKey(UserWord.id), nullable=False)

    next_practice_time = db.Column(db.DateTime, nullable=False)
    consecutive_correct_answers = db.Column(db.Integer)
    cooling_interval = db.Column(db.Integer)
    # every answer at the current level so far was clean ("C"); see
    # FourLevelsPerWord.update_schedule and tools/migrations/26-10-10--...
    fast_track = db.Column(db.Boolean, nullable=False, default=True)

    def __init__(self, user_word=None, user_word_id=None):
        if user_word_id:
            self.user_word_id = user_word_id
        else:
            self.user_word = user_word
        self.next_practice_time = datetime.now()
        self.consecutive_correct_answers = 0
        self.cooling_interval = 0
        self.fast_track = True

    def mark_learned_receptively(self, when=None):
        """Passed the top recognition level; the first time counts."""
        if self.user_word.learned_time_receptive is None:
            self.user_word.learned_time_receptive = when or datetime.now()

    def set_meaning_as_learned(self, db_session, productively=False):
        """Done studying the word (learned_time), at the top level for this
        word and learner: productively at level 4, else receptively."""
        now = datetime.now()
        if productively:
            self.user_word.learned_time_productive = now
        else:
            self.mark_learned_receptively(now)
        self.user_word.learned_time = now
        db_session.add(self.user_word)
        db_session.delete(self)
        db_session.commit()

    def there_was_no_need_for_practice_on_date(self, date: datetime = None):
        # a user might have arrived here by doing the
        # bookmarks in a text for a second time...
        # in general, as long as they didn't wait for the
        # cooldown period, they might have arrived to do
        # the exercise again; but it should not count
        return _get_end_of_date(date) < self.next_practice_time

    def update_schedule(
        self, db_session, correctness, exercise_time=None, outcome=None, source=None
    ):
        raise NotImplementedError

    def get_max_interval(self):
        raise NotImplementedError

    def get_cooling_interval_dictionary(self):
        raise NotImplementedError

    @classmethod
    def clear_user_word_schedule(cls, db_session, user_word):
        schedule = cls.find_by_user_word(user_word)
        if schedule is not None:
            db_session.delete(schedule)
            db_session.commit()

    @classmethod
    def find_or_create(cls, db_session, user_word):
        raise NotImplementedError

    @classmethod
    def find_by_user_word(cls, user_word):
        try:
            result = cls.query.filter(cls.user_word_id == user_word.id).one()
            return result
        except Exception as e:
            return None

    # TODO: There's no reason for this duplicating the behavior above.
    @classmethod
    def find(cls, user_word):

        results = cls.query.filter_by(user_word=user_word).all()

        if len(results) == 1:
            return results[0]

        if len(results) > 1:
            raise Exception(
                f"More than one Bookmark schedule entry found for {user_word.id}"
            )
        return None

    @classmethod
    def update(cls, db_session, user_word, outcome, time: datetime = None, source: str = None):
        if not time:
            time = datetime.now()

        if outcome == ExerciseOutcome.OTHER_FEEDBACK:
            # The learner took the word out of practice. Which choice that
            # was (known or skip) is up to UserWord.report_exercise_outcome.
            schedule = cls.find(user_word)
            if schedule:
                db_session.delete(schedule)

            user_word.fit_for_study = 0
            db_session.add(user_word)

            return

        correctness = _counts_as_progress(outcome)

        # Do we have more words scheduled than the user prefers?
        more_scheduled_words_than_user_prefers = cls.scheduled_user_words_count(
            user_word.user
        ) >= UserPreference.get_max_words_to_schedule(user_word.user)

        schedule = cls.find(user_word)

        if schedule and schedule.there_was_no_need_for_practice_on_date(time):
            # nothing to update in this case
            return

        if not schedule and more_scheduled_words_than_user_prefers:
            # we are not adding this word to scheduled words
            return

        # pipeline is not full, and the word was not scheduled before
        if not schedule and not more_scheduled_words_than_user_prefers:
            schedule = cls.find_or_create(db_session, user_word)
            if not schedule:
                # find_or_create declines a word whose translation failed
                # validation, that is unfit for study, or that duplicates a
                # meaning already being learned. Those are decisions, not
                # failures -- but calling update_schedule on the None it hands
                # back raised AttributeError into the endpoint's catch-all,
                # which answered FAIL and took the learner's exercise with it.
                return

        # the outcome string too, not only correctness: fast progression needs to
        # tell a clean answer ("C") from one that needed help ("HC", "TC"); and
        # the exercise type, since only a production answer may learn a word
        # for a learner who practices production
        schedule.update_schedule(db_session, correctness, time, outcome=outcome, source=source)

    @classmethod
    def user_words_not_scheduled(cls, user, limit, language_id=None):
        # Import here to avoid circular imports
        from zeeguu.core.model.bookmark import Bookmark

        unscheduled_meanings = (
            UserWord.query
            .options(
                # Eager load meaning and its relations
                joinedload(UserWord.meaning)
                .joinedload(Meaning.origin)
                .joinedload(Phrase.language),
                joinedload(UserWord.meaning)
                .joinedload(Meaning.translation)
                .joinedload(Phrase.language),
                # Eager load preferred_bookmark and its relations
                joinedload(UserWord.preferred_bookmark)
                .joinedload(Bookmark.text),
                joinedload(UserWord.preferred_bookmark)
                .joinedload(Bookmark.context),
                joinedload(UserWord.preferred_bookmark)
                .joinedload(Bookmark.source),
            )
            .filter(UserWord.user_id == user.id)
            .outerjoin(BasicSRSchedule)
            .filter(UserWord.learned_time == None)
            .filter(UserWord.fit_for_study == 1)
            .join(Meaning, UserWord.meaning_id == Meaning.id)
            .join(Phrase, Meaning.origin_id == Phrase.id)
            .filter(Phrase.language_id == (language_id or user.learned_language_id))
            .filter(BasicSRSchedule.cooling_interval == None)
            .order_by(
                -Phrase.rank.desc()
            )  # By using the negative for rank, we ensure NULL is last.
        )
        unscheduled_meanings = apply_reading_gate(unscheduled_meanings, user)
        if limit is None:
            return unscheduled_meanings.all()
        else:
            return unscheduled_meanings.limit(limit).all()

    @classmethod
    def user_words_to_study(cls, user):
        """
        Looks at all the bookmarks available to the user and prioritizes them
        based on the Rank of the words.

        This way the user will be practicing the easiest words first, and
        newer words are introduced as soon as they are translated. Using
        this method, we do not need to explicitly schedule new words.

        Currently, we prioritize bookmarks in the following way:
         1. Words that are most common in the language (utilizing the word rank in the db
         2. Words that are closest to being learned (indicated by `cooling_interval`,
        the highest the closest it is)

        Note: Uses scheduled_words_due_now (not due_today) so that words
        rescheduled into the future (e.g., after wrong answers) don't appear
        until their scheduled time. This gives a clean "session complete" feeling.
        """

        max_words_to_schedule = UserPreference.get_max_words_to_schedule(user)

        scheduled_candidates = cls.scheduled_words_due_now(
            user, max_words_to_schedule
        )

        scheduled_for_this_user = cls.scheduled_user_words_count(user)
        if scheduled_for_this_user < max_words_to_schedule:
            count_needed = max_words_to_schedule - scheduled_for_this_user
            unscheduled_bookmarks = cls.user_words_not_scheduled(user, count_needed)

            scheduled_candidates = scheduled_candidates + unscheduled_bookmarks

        # Batch load all schedules to avoid N+1 queries during sorting
        from zeeguu.core.word_scheduling.basicSR.four_levels_per_word import FourLevelsPerWord
        user_word_ids = [uw.id for uw in scheduled_candidates]
        if user_word_ids:
            schedules = FourLevelsPerWord.query.filter(
                FourLevelsPerWord.user_word_id.in_(user_word_ids)
            ).all()
            schedule_map = {s.user_word_id: s for s in schedules}
        else:
            schedule_map = {}

        sorted_candidates = sorted(
            scheduled_candidates, key=lambda x: priority_by_rank(x, schedule_map)
        )

        # Deduplicate by word text - same word with different meanings should only appear once
        # Keep the first occurrence (highest priority based on cooling_interval)
        seen_words = set()
        deduplicated = []
        for user_word in sorted_candidates:
            word_text = user_word.meaning.origin.content.lower()
            if word_text not in seen_words:
                seen_words.add(word_text)
                deduplicated.append(user_word)

        return deduplicated

    @classmethod
    def give_slots_to_more_frequent_words(cls, user):
        """
        With the frequency_priority strategy and every slot taken, a waiting
        word more frequent than a word in practice below level 2 takes its
        slot (frequency_slots.py). Writes, so only the endpoint that hands out a
        session calls it, before user_words_to_study; not the counts.

        The word taken out stays fit for study and goes back to waiting. Its
        schedule row is deleted: its level (on user_word) stays, but its
        place within level 1 does not, so if it comes back it starts that
        level again. The waiting word then fills the slot as any free slot
        is filled (user_words_not_scheduled, by rank).
        """
        strategy = UserPreference.get_word_scheduling_strategy(user)
        if strategy != UserPreference.FREQUENCY_PRIORITY:
            return
        max_words_to_schedule = UserPreference.get_max_words_to_schedule(user)
        if BasicSRSchedule.scheduled_user_words_count(user) < max_words_to_schedule:
            return

        def light_query(*columns):
            return apply_reading_gate(
                db.session.query(UserWord.id, Phrase.rank, Phrase.content, *columns)
                .join(Meaning, UserWord.meaning_id == Meaning.id)
                .join(Phrase, Meaning.origin_id == Phrase.id)
                .outerjoin(BasicSRSchedule, BasicSRSchedule.user_word_id == UserWord.id)
                .filter(UserWord.user_id == user.id)
                .filter(UserWord.fit_for_study == 1)
                .filter(UserWord.learned_time == None)
                .filter(Phrase.language_id == user.learned_language_id),
                user,
            )

        scheduled = [
            SlotWord(uw_id, rank, content, level or 0)
            for uw_id, rank, content, level in light_query(UserWord.level)
            .filter(BasicSRSchedule.id != None)
            .all()
        ]
        can_lose = sum(1 for w in scheduled if w.level < LEVEL_THAT_KEEPS_ITS_SLOT)
        if can_lose == 0:
            return

        # In the order user_words_not_scheduled fills free slots; ranked only,
        # since that puts unranked words last
        waiting = [
            SlotWord(uw_id, rank, content)
            for uw_id, rank, content in light_query()
            .filter(BasicSRSchedule.id == None)
            .filter(Phrase.rank != None)
            .order_by(Phrase.rank)
            .limit(can_lose)
            .all()
        ]

        taken_out = words_to_take_out(scheduled, waiting)
        if not taken_out:
            return
        BasicSRSchedule.query.filter(
            BasicSRSchedule.user_word_id.in_([w.user_word_id for w in taken_out])
        ).delete(synchronize_session=False)
        db.session.commit()

    @classmethod
    def _scheduled_user_words_query(cls, user, language=None):
        _lang_to_look_at = language.id if language else user.learned_language_id

        # Import here to avoid circular imports
        from zeeguu.core.model.bookmark import Bookmark
        from zeeguu.core.model.text import Text
        from zeeguu.core.model.bookmark_context import BookmarkContext

        query = (
            UserWord.query.join(cls)
            .options(
                # Eager load meaning and its relations
                joinedload(UserWord.meaning)
                .joinedload(Meaning.origin)
                .joinedload(Phrase.language),
                joinedload(UserWord.meaning)
                .joinedload(Meaning.translation)
                .joinedload(Phrase.language),
                # Eager load preferred_bookmark and its relations
                joinedload(UserWord.preferred_bookmark)
                .joinedload(Bookmark.text),
                joinedload(UserWord.preferred_bookmark)
                .joinedload(Bookmark.context),
                joinedload(UserWord.preferred_bookmark)
                .joinedload(Bookmark.source),
            )
            .filter(UserWord.user_id == user.id)
            .filter(UserWord.fit_for_study == 1)
            .join(Meaning, UserWord.meaning_id == Meaning.id)
            .join(Phrase, Meaning.origin_id == Phrase.id)
            .filter(Phrase.language_id == _lang_to_look_at)
            .filter(BasicSRSchedule.id != None)
        )
        return apply_reading_gate(query, user)

    @classmethod
    def scheduled_words_due_today(cls, user, limit=None):

        query = cls._scheduled_user_words_query(user)
        query = query.filter(cls.next_practice_time < _get_end_of_today())

        # The scheduled bookmarks are sorted by the most common in the language and
        # then by cooling interval, meaning the words that are closest to being learned
        # come before the ones that are just learned.
        query = query.order_by(
            -Phrase.rank.desc(), cls.cooling_interval.desc()
        )  # By using the negative for rank, we ensure NULL is last.

        if limit is not None:
            query = query.limit(limit)

        return query.all()

    @classmethod
    def scheduled_words_due_now(cls, user, limit=None):
        """
        Returns words that are due for practice RIGHT NOW (next_practice_time <= now).
        Unlike scheduled_words_due_today which returns all words due before midnight,
        this method only returns words that can be practiced immediately.

        This ensures a clean "session complete" experience - words rescheduled
        30 minutes into the future (after wrong answers) won't appear until then.
        """
        query = cls._scheduled_user_words_query(user)
        query = query.filter(cls.next_practice_time <= datetime.now())

        query = query.order_by(
            -Phrase.rank.desc(), cls.cooling_interval.desc()
        )

        if limit is not None:
            query = query.limit(limit)

        return query.all()

    @classmethod
    def scheduled_user_words(cls, user, language=None, required_count=None):
        query = cls._scheduled_user_words_query(user, language)
        if required_count is not None:
            query = query.limit(required_count)
        meanings = query.all()
        return meanings

    @classmethod
    def scheduled_user_words_count(cls, user, language=None) -> int:
        """In `language`, or the learned language when not given."""
        query = cls._scheduled_user_words_query(user, language)
        return query.distinct(UserWord.id).count()

    @classmethod
    def schedule_for_user(cls, user_id):
        schedule = (
            BasicSRSchedule.query.join(UserWord)
            .filter(UserWord.user_id == user_id)
            .join(Meaning, UserWord.meaning_id == Meaning.id)
            .join(Phrase, Meaning.origin_id == Phrase.id)
            .all()
        )
        return schedule

    @classmethod
    def print_schedule_for_user(cls, user_id):
        schedule = cls.schedule_for_user(user_id)
        res = ""
        for each in schedule:
            res += (
                each.user_word.meaning.origin.content
                + " "
                + str(each.next_practice_time)
                + " \n"
            )

    @classmethod
    def next_practice_time_for_user(cls, user):
        """
        Returns the datetime of the next scheduled word for practice.
        Returns None if no words are scheduled.
        """
        from zeeguu.core.model.bookmark import Bookmark

        query = (
            cls.query.join(UserWord)
            .filter(UserWord.user_id == user.id)
            .filter(UserWord.fit_for_study == 1)
            .join(Meaning, UserWord.meaning_id == Meaning.id)
            .join(Phrase, Meaning.origin_id == Phrase.id)
            .filter(Phrase.language_id == user.learned_language_id)
        )
        result = apply_reading_gate(query, user).order_by(cls.next_practice_time.asc()).first()

        if result:
            return result.next_practice_time
        return None


def priority_by_rank(user_word, schedule_map=None):
    """
    Calculate priority for sorting user words.

    Args:
        user_word: The UserWord to calculate priority for
        schedule_map: Optional dict mapping user_word_id to schedule (avoids N+1 queries)
    """
    # Use database rank directly instead of Word.stats() lookup (faster)
    word_rank = user_word.meaning.origin.rank or Phrase.IMPOSSIBLE_RANK

    # Use pre-loaded schedule if available, otherwise query
    if schedule_map is not None:
        basic_sr_schedule = schedule_map.get(user_word.id)
    else:
        basic_sr_schedule = BasicSRSchedule.find_by_user_word(user_word)

    cooling_interval = (
        basic_sr_schedule.cooling_interval
        if basic_sr_schedule and basic_sr_schedule.cooling_interval is not None
        else -1
    )
    return word_rank, -cooling_interval


def _get_end_of_date(date):
    """
    Retrieves midnight date of the following date,
    essentially ensures we get all the bookmarks
    scheduled for the date day. < (date+1)
    """

    # Get tomorrow date
    tomorrows_date = (date + timedelta(days=1)).date()
    # Create an object that matches midnight of next day
    return datetime.combine(tomorrows_date, datetime.min.time())


def _get_end_of_today():
    return _get_end_of_date(datetime.now())


def _counts_as_progress(outcome: str):
    """
    Whether an answer moves the word forward in the schedule. Laxer than
    ExerciseOutcome.is_correct: a hint or a looked-up translation before the
    right answer still counts here, as does another word that fits the blank
    just as well (ALTERNATIVE), and so does hearing the word in a
    finished audio lesson (LISTENED), which is not an answer at all.

    TODO: the scheduler rewrite should use ExerciseOutcome.is_correct (or
    graded outcomes) and delete this; it is the only other notion of "correct".
    """
    return (
        ExerciseOutcome.is_correct(outcome)
        or outcome == ExerciseOutcome.CORRECT_AFTER_HINT
        or outcome in ExerciseOutcome.alternative_outcomes
        or outcome in ExerciseOutcome.correct_after_translation
        or outcome == ExerciseOutcome.LISTENED
    )
