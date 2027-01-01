"""ContentTrust: how signals move a generated artifact's trust, and what
exercises make of it when they pick example sentences."""
from unittest import TestCase
from unittest.mock import patch

import zeeguu.core
from zeeguu.core.exercises import example_contexts
from zeeguu.core.exercises.example_contexts import (
    _usable_contexts,
    examples_to_show_query,
    usable_examples,
    usable_examples_query,
)
from zeeguu.core.exercises.example_trust import record_example_practiced, record_example_reported
from zeeguu.core.llm_services.content_trust_service import ContentTrustService as Trust
from zeeguu.core.model import ExampleSentenceMisfit, Teacher, WordReport
from zeeguu.core.model.content_trust import ContentTrust, ContentTrustUserSignal
from zeeguu.core.model.example_sentence import ExampleSentence
from zeeguu.core.model.example_sentence_context import ExampleSentenceContext
from zeeguu.core.model.user_content_broken_report import UserContentBrokenReport
from zeeguu.core.test.model_test_mixin import ModelTestMixIn
from zeeguu.core.test.rules.bookmark_rule import BookmarkRule
from zeeguu.core.test.rules.user_rule import UserRule

session = zeeguu.core.model.db.session


class _WithExamples(ModelTestMixIn, TestCase):
    def setUp(self):
        super().setUp()
        self.user = UserRule().user
        self.bookmark = BookmarkRule(self.user).bookmark
        self.user_word = self.bookmark.user_word
        self.example = self._example("one")

    def _example(self, sentence, level="A1"):
        example = ExampleSentence(sentence, self.user.learned_language, self.user_word.meaning, cefr_level=level)
        session.add(example)
        session.commit()
        return example

    def _teacher(self):
        teacher = UserRule().user
        session.add(Teacher(teacher))
        session.commit()
        return teacher

    def _trust(self, example=None):
        session.commit()
        return ContentTrust.find(session, example or self.example)

    def _assert(self, state, log_odds, clean_uses=0, reports=0):
        trust = self._trust()
        self.assertEqual((trust.state, trust.clean_uses, trust.report_count), (state, clean_uses, reports))
        self.assertAlmostEqual(trust.log_odds, log_odds)


class ContentTrustServiceTest(_WithExamples):
    def test_an_automated_check_verifies(self):
        Trust.record_auto_verified(session, self.example)
        self._assert("auto_verified", 0.8)
        self.assertAlmostEqual(self._trust().p_good, 0.69, places=2)

    def test_three_learners_accept(self):
        for _ in range(2):
            Trust.record_clean_use(session, self.example, UserRule().user)
        self._assert("unverified", 0.5, clean_uses=2)
        Trust.record_clean_use(session, self.example, UserRule().user)
        self._assert("accepted", 0.75, clean_uses=3)

    def test_a_learner_counts_once(self):
        for _ in range(20):
            Trust.record_clean_use(session, self.example, self.user)
        self._assert("unverified", 0.25, clean_uses=1)

    def test_a_duplicate_the_first_look_missed_counts_once_and_keeps_the_transaction(self):
        Trust.record_clean_use(session, self.example, self.user)
        session.commit()
        self.example.sentence = "changed"
        with patch("zeeguu.core.llm_services.content_trust_service._user_signal_query") as signal_query:
            signal_query.return_value.first.return_value = None
            Trust.record_clean_use(session, self.example, self.user)
        self._assert("unverified", 0.25, clean_uses=1)
        self.assertEqual(self.example.sentence, "changed")

    def test_a_verified_example_a_teacher_used_is_accepted_by_its_log_odds(self):
        Trust.record_auto_verified(session, self.example)
        Trust.record_clean_use(session, self.example, self._teacher())
        self._assert("accepted", 1.6, clean_uses=1)

    def test_a_teacher_confirms_once(self):
        teacher = self._teacher()
        for _ in range(2):
            Trust.record_confirmed(session, self.example, teacher)
        self._assert("confirmed", 3.0)

    def test_a_clean_use_leaves_a_confirmed_artifact_confirmed(self):
        Trust.record_confirmed(session, self.example, self._teacher())
        Trust.record_clean_use(session, self.example, self.user)
        self._assert("confirmed", 3.25, clean_uses=1)

    def test_log_odds_are_clamped(self):
        for _ in range(5):
            Trust.record_confirmed(session, self.example, self._teacher())
        self._assert("confirmed", 10.0)
        for _ in range(5):
            Trust.record_report(session, self.example, self._teacher())
        self._assert("rejected", -10.0, reports=5)

    def test_two_learners_reports_reject_one_does_not(self):
        for _ in range(2):  # the second time changes nothing
            Trust.record_report(session, self.example, self.user, "odd")
        self._assert("unverified", -1.5, reports=1)
        Trust.record_report(session, self.example, UserRule().user, "wrong")
        self._assert("rejected", -3.0, reports=2)
        self.assertEqual(self._trust().rejected_reason, "wrong")
        reasons = [r.reason for r in UserContentBrokenReport.query.order_by(UserContentBrokenReport.id)]
        self.assertEqual(reasons, ["odd", "wrong"])

    def test_a_teachers_report_rejects(self):
        Trust.record_report(session, self.example, self._teacher(), "wrong")
        self._assert("rejected", -5.0, reports=1)

    def test_a_report_takes_back_the_reporters_clean_use(self):
        Trust.record_clean_use(session, self.example, self.user)
        Trust.record_report(session, self.example, self.user)
        self._assert("unverified", -1.5, reports=1)
        Trust.record_clean_use(session, self.example, self.user)
        self._assert("unverified", -1.5, reports=1)

    def test_each_artifact_has_its_own_trust_and_unregistered_models_are_rejected(self):
        other = self._example("two")
        Trust.record_clean_use(session, self.example, self.user)
        self._assert("unverified", 0.25, clean_uses=1)
        self.assertIsNone(self._trust(other))
        with self.assertRaises(ValueError):
            Trust.record_auto_verified(session, self.user_word)

    def test_deleting_the_artifact_cascades_to_its_trust_signals_and_reports(self):
        from sqlalchemy import text

        kept = self._example("two")
        Trust.record_clean_use(session, self.example, self.user)
        Trust.record_report(session, self.example, UserRule().user, "odd")
        Trust.record_auto_verified(session, kept)
        session.commit()

        session.execute(text("PRAGMA foreign_keys = ON"))
        try:
            session.execute(text("DELETE FROM example_sentence WHERE id = :id"), {"id": self.example.id})
            session.commit()
        finally:
            session.execute(text("PRAGMA foreign_keys = OFF"))

        self.assertEqual([t.example_sentence_id for t in ContentTrust.query.all()], [kept.id])
        self.assertEqual(ContentTrustUserSignal.query.count(), 0)
        self.assertEqual(UserContentBrokenReport.query.count(), 0)

    def test_nothing_but_a_confirmation_lifts_a_rejection(self):
        Trust.record_rejected(session, self.example, "wrong language")
        Trust.record_clean_use(session, self.example, self.user)
        Trust.record_auto_verified(session, self.example)
        self._assert("rejected", -5.0)
        self.assertEqual(ContentTrustUserSignal.query.count(), 0)
        Trust.record_confirmed(session, self.example, self._teacher())
        self._assert("confirmed", 3.0)
        self.assertIsNone(self._trust().rejected_reason)

    def test_a_confirmation_overrules_reports_which_can_come_again(self):
        teacher = self._teacher()
        Trust.record_confirmed(session, self.example, teacher)
        Trust.record_report(session, self.example, teacher)
        self._assert("rejected", -2.0, reports=1)
        Trust.record_confirmed(session, self.example, teacher)
        self._assert("confirmed", 3.0)
        Trust.record_report(session, self.example, teacher)
        self._assert("rejected", -2.0, reports=1)


class ExamplesByTrustTest(_WithExamples):
    def _shown(self, level=None, explore=False):
        roll = 0.0 if explore else 0.99
        with patch.object(example_contexts.random, "random", return_value=roll):
            return [e.sentence for e in examples_to_show_query(self.user_word.meaning_id, level)]

    def test_most_trusted_first_then_newest_within_the_level(self):
        self._example("two")
        self._example("three")
        self._example("closer", "A2")
        Trust.record_clean_use(session, self.example, self.user)
        session.commit()
        self.assertEqual(self._shown("A2"), ["closer", "one", "three", "two"])

    def test_a_reported_example_comes_last_and_a_rejected_one_not_at_all(self):
        self._example("two")
        reported = self._example("three")
        Trust.record_report(session, reported, self.user)
        session.commit()
        self.assertEqual(self._shown(), ["two", "one", "three"])
        Trust.record_report(session, reported, UserRule().user)
        session.commit()
        self.assertEqual(self._shown(), ["two", "one"])
        self.assertEqual(usable_examples_query(self.user_word.meaning_id, "A1").count(), 2)

    def test_exploring_shows_the_least_practiced_first(self):
        self._example("two")
        reported = self._example("three")
        Trust.record_clean_use(session, self.example, self.user)
        Trust.record_report(session, reported, self.user)
        session.commit()
        self.assertEqual(self._shown("A1"), ["one", "two", "three"])
        self.assertEqual(self._shown("A1", explore=True), ["two", "one", "three"])

    def test_the_rotation_keeps_its_order_as_trust_changes(self):
        self._example("two")
        self._example("three")

        def rotation():
            return [item.sentence for kind, item in _usable_contexts(self.user_word, "A1") if kind == "example"]

        self.assertEqual(rotation(), ["three", "two", "one"])
        Trust.record_clean_use(session, self.example, self.user)
        session.commit()
        self.assertEqual(rotation(), ["three", "two", "one"])

    def test_a_misfit_is_rejected(self):
        ExampleSentenceMisfit.mark(session, self.example, "FIX: other unit")
        self._assert("rejected", -5.0)
        self.assertEqual(self._trust().rejected_reason, "FIX: other unit")
        self.assertIsNotNone(session.get(ExampleSentenceMisfit, self.example.id))
        self.assertEqual(usable_examples(self.user_word.meaning_id), [])


class ExampleSignalsFromExercisesTest(_WithExamples):
    def setUp(self):
        super().setUp()
        session.add(ExampleSentenceContext(self.bookmark, self.example))
        self.user_word.preferred_bookmark = self.bookmark
        self.user_word.meaning.validated = 1
        session.commit()

    def _answer(self, source="Recognize", outcome="C", **kwargs):
        self.user_word.report_exercise_outcome(session, source, outcome, 1000, None, "", **kwargs)

    def _report(self, kind):
        report = WordReport.for_bookmark(session, self.user, self.bookmark, kind, WordReport.EXERCISE)
        record_example_reported(session, report)

    def test_an_exercise_on_the_example_is_a_clean_use(self):
        self._answer()
        self._answer(outcome="W")
        self._assert("unverified", 0.25, clean_uses=1)

    def test_an_exercise_that_does_not_show_the_example_is_not(self):
        self._answer(source="Verbal Flashcards")
        self._answer(is_retry=True)
        self.assertIsNone(self._trust())

    def test_a_reported_example_is_not_a_clean_use(self):
        self._report(WordReport.BAD_EXAMPLE)
        self._answer()
        self._assert("unverified", -1.5, reports=1)

    def test_a_report_about_something_else_only_withholds_the_clean_use(self):
        self._report("audio_broken")
        self._answer()
        self.assertIsNone(self._trust())

    def test_a_failure_does_not_lose_the_answer(self):
        with patch.object(Trust, "record_clean_use", side_effect=RuntimeError):
            self._answer()
        self.assertEqual(len(self.user_word.exercise_log), 1)
        record_example_practiced(session, self.user, None)
