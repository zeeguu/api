"""
What a signal about a generated artifact does to its trust (ContentTrust).

Works on any model with a nullable `content_trust_id`. Trust is kept as
log-odds: independent signals add up, and the probability that the artifact is
good is 1 / (1 + e^-log_odds).

| Signal                       | log_odds      | State                                    |
|------------------------------|---------------|------------------------------------------|
| automated check passed       | +0.8          | unverified -> auto_verified              |
| clean use, once per user     | +0.25         | accepted at 3 clean uses or log_odds 1.5 |
| ... by a teacher             | +0.8          | same                                     |
| confirmation, once per user  | +3.0          | confirmed                                |
| report, once per user        | -1.5          | rejected at 2 reports or log_odds -2     |
| ... by a teacher             | -5.0          | rejected                                 |
| automated check failed       | set to -5.0   | rejected                                 |

Only a confirmation lifts a rejection. A regenerated artifact is a new row
with no trust yet.

Nothing here commits; the row stays locked until the caller does, so commit
soon, and never hold it across an LLM call.
"""

import sqlalchemy

from zeeguu.core.model.content_trust import ContentTrust, ContentTrustUserSignal
from zeeguu.core.model.user_content_broken_report import UserContentBrokenReport

MIN_LOG_ODDS, MAX_LOG_ODDS = -10.0, 10.0

AUTO_VERIFIED_WEIGHT = 0.8
CLEAN_USE_WEIGHT = 0.25
TEACHER_CLEAN_USE_WEIGHT = 0.8
CONFIRMED_WEIGHT = 3.0
REPORT_WEIGHT = -1.5
TEACHER_REPORT_WEIGHT = -5.0
AUTO_REJECTED_LOG_ODDS = -5.0

ACCEPT_AT_CLEAN_USES = 3
ACCEPT_AT_LOG_ODDS = 1.5
REJECT_AT_REPORTS = 2
REJECT_AT_LOG_ODDS = -2.0


class ContentTrustService:
    @classmethod
    def record_auto_verified(cls, session, artifact):
        """An automated check (the validator, a language check) passed."""
        trust = _locked_trust(session, artifact)
        if trust.state == ContentTrust.REJECTED:
            return trust
        _add(trust, AUTO_VERIFIED_WEIGHT)
        if trust.state == ContentTrust.UNVERIFIED:
            trust.state = ContentTrust.AUTO_VERIFIED
        return trust

    @classmethod
    def record_clean_use(cls, session, artifact, user):
        """The user consumed the artifact without reporting it. Counts once
        per user, and not at all for one who reported it."""
        # Most uses are repeats: seen without locking the shared row
        trust_id = artifact.content_trust_id
        if trust_id is not None and (
            _signals(session, trust_id, user, ContentTrustUserSignal.CLEAN_USE).first()
            or UserContentBrokenReport.find(session, user, trust_id)
        ):
            return

        trust = _locked_trust(session, artifact)
        if trust.state == ContentTrust.REJECTED:
            return
        if not _add_signal(session, trust, user, ContentTrustUserSignal.CLEAN_USE):
            return
        trust.clean_uses += 1
        _add(trust, _clean_use_weight(user))
        enough = trust.clean_uses >= ACCEPT_AT_CLEAN_USES or trust.log_odds >= ACCEPT_AT_LOG_ODDS
        if enough and trust.state != ContentTrust.CONFIRMED:
            trust.state = ContentTrust.ACCEPTED

    @classmethod
    def record_confirmed(cls, session, artifact, user):
        """A teacher or admin vouched for the artifact."""
        trust = _locked_trust(session, artifact)
        if trust.state == ContentTrust.REJECTED:
            # The confirmation overrules what led to the rejection. Added to
            # its log-odds, it would leave a confirmed artifact ranked below
            # untested ones and rejected again at the next report.
            _forget_reports(session, trust)
            trust.log_odds = 0.0
            trust.rejected_reason = None
            _add_signal(session, trust, user, ContentTrustUserSignal.CONFIRMATION)
        elif not _add_signal(session, trust, user, ContentTrustUserSignal.CONFIRMATION):
            return
        _add(trust, CONFIRMED_WEIGHT)
        trust.state = ContentTrust.CONFIRMED

    @classmethod
    def record_report(cls, session, artifact, user, reason=None):
        """The user reported a problem with the artifact. Counts once per user."""
        trust = _locked_trust(session, artifact)
        report = UserContentBrokenReport(
            user_id=user.id, content_trust_id=trust.id, reason=reason
        )
        if not _add_unless_there(session, report):
            return
        _retract_clean_use(session, trust, user)
        trust.report_count += 1
        by_teacher = user.isTeacher()
        _add(trust, TEACHER_REPORT_WEIGHT if by_teacher else REPORT_WEIGHT)
        if (
            by_teacher
            or trust.report_count >= REJECT_AT_REPORTS
            or trust.log_odds <= REJECT_AT_LOG_ODDS
        ):
            trust.state = ContentTrust.REJECTED
            trust.rejected_reason = trust.rejected_reason or reason

    @classmethod
    def record_rejected(cls, session, artifact, reason):
        """A hard automated failure: wrong language, a misfit example."""
        trust = _locked_trust(session, artifact)
        trust.log_odds = AUTO_REJECTED_LOG_ODDS
        trust.state = ContentTrust.REJECTED
        trust.rejected_reason = reason


def _add(trust, weight):
    trust.log_odds = max(MIN_LOG_ODDS, min(MAX_LOG_ODDS, trust.log_odds + weight))


def _clean_use_weight(user):
    return TEACHER_CLEAN_USE_WEIGHT if user.isTeacher() else CLEAN_USE_WEIGHT


def _locked_trust(session, artifact):
    """
    The artifact's trust row, created if it has none, locked until the caller
    commits. Artifacts are shared across learners, so two requests can change
    one row at once; without the lock one of the two updates would be lost.
    (SQLite ignores FOR UPDATE; tests don't race.)
    """
    session.flush()  # a new artifact needs its id, and the reads below refresh rows
    trust_id = artifact.content_trust_id
    if trust_id is None:
        # Locking the artifact lets only one request create its row, and a
        # locking read sees a row committed after this transaction began.
        model = type(artifact)
        trust_id = (
            session.query(model.content_trust_id)
            .filter(model.id == artifact.id)
            .with_for_update()
            .scalar()
        )
        if trust_id is None:
            trust = ContentTrust()
            session.add(trust)
            session.flush()
            artifact.content_trust_id = trust.id
            session.flush()
            return trust
        artifact.content_trust_id = trust_id
    return (
        session.query(ContentTrust)
        .filter(ContentTrust.id == trust_id)
        .populate_existing()
        .with_for_update()
        .one()
    )


def _signals(session, trust_id, user, signal_type):
    return session.query(ContentTrustUserSignal).filter_by(
        content_trust_id=trust_id, user_id=user.id, signal_type=signal_type
    )


def _add_signal(session, trust, user, signal_type):
    """False if the user had already given this signal."""
    return _add_unless_there(
        session,
        ContentTrustUserSignal(content_trust_id=trust.id, user_id=user.id, signal_type=signal_type),
    )


def _add_unless_there(session, row):
    """False if the row's unique key is taken. In a savepoint, so that a
    duplicate does not fail the caller's transaction."""
    try:
        with session.begin_nested():
            session.add(row)
    except sqlalchemy.exc.IntegrityError:
        return False
    return True


def _retract_clean_use(session, trust, user):
    """A user who reports the artifact after using it was not a clean use."""
    if _signals(session, trust.id, user, ContentTrustUserSignal.CLEAN_USE).delete():
        trust.clean_uses -= 1
        _add(trust, -_clean_use_weight(user))


def _forget_reports(session, trust):
    """So that a user who reported it before can report it again."""
    session.query(UserContentBrokenReport).filter_by(content_trust_id=trust.id).delete()
    trust.report_count = 0
