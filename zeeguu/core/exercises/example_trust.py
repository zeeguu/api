"""
What learners' exercises say about the generated example they were shown.

Both functions commit, and neither raises: they run after the learner's answer
or report is saved, which a problem here must not turn into an error.
"""

from zeeguu.core.llm_services.content_trust_service import ContentTrustService
from zeeguu.core.model.example_sentence_context import ExampleSentenceContext
from zeeguu.core.model.word_report import WordReport
from zeeguu.logging import log

# The reports that say the sentence is what is wrong. A wrong translation is
# about the meaning, and the validator judges it (word_reports.judge).
REPORTS_ABOUT_THE_SENTENCE = (WordReport.BAD_EXAMPLE, "context_confusing")


def record_example_practiced(session, user, bookmark_id):
    """The learner finished an exercise that showed this bookmark's sentence.
    Counts for the example, if it is one, unless they reported the exercise."""

    def record(example):
        reported = WordReport.query.filter_by(user_id=user.id, bookmark_id=bookmark_id).first()
        if not reported:
            ContentTrustService.record_clean_use(session, example, user)

    _update_trust_for_bookmark(session, bookmark_id, record)


def record_example_reported(session, report):
    """A learner's report; counts against the example if it is about one."""
    if report.kind not in REPORTS_ABOUT_THE_SENTENCE:
        return
    reason = f"{report.kind}: {report.comment or ''}".rstrip(": ")
    _update_trust_for_bookmark(
        session,
        report.bookmark_id,
        lambda example: ContentTrustService.record_report(session, example, report.user, reason),
    )


def _update_trust_for_bookmark(session, bookmark_id, record):
    """If `bookmark_id` is backed by a generated example, run `record(example)`
    and commit; roll back and log on any error so the caller is never failed."""
    if bookmark_id is None:
        return
    try:
        link = (
            ExampleSentenceContext.query.filter_by(bookmark_id=bookmark_id)
            .order_by(ExampleSentenceContext.id.desc())
            .first()
        )
        if link:
            record(link.example_sentence)
            session.commit()
    except Exception as e:
        session.rollback()
        log(f"[TRUST] example of bookmark {bookmark_id} not updated: {e}")
