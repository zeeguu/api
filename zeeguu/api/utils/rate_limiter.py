# Rate limiting utilities for security-sensitive endpoints
import os
import unicodedata
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

import flask
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

# Global limiter instance - initialized in create_app()
limiter = None

# Endpoint names are "<blueprint>.<view function>". Every route below lives on
# the single blueprint declared in zeeguu/api/endpoints/__init__.py, which is
# *named* "endpoints" even though the variable holding it is called `api`. Keys
# written as "api.*" resolve to nothing, which is how every limit in this file
# sat inert from the day it was added; apply_rate_limits_to_endpoints now
# refuses to start rather than let that happen again.


@dataclass(frozen=True)
class Limit:
    """
    rate:  a flask-limiter rate string.
    key:   "ip" for endpoints reachable without a session, "session" for the
           ones behind @requires_session, where an IP bucket would put a whole
           class behind one school NAT into a single quota, "user" where the
           limit caps what one account may spend across all its sessions,
           "target_email" for endpoints that act on an address named in the
           route, and "form_email" for the same with the address in the form.

           An endpoint may carry several limits with different keys: a tight
           one on what is being protected, and a looser per-IP backstop.
    count: "failures" charges the bucket only for requests the endpoint
           rejected. Successful logins are then free, which is what lets the
           ceiling be low enough to matter without a classroom ever reaching
           it: 60 students signing in correctly cost nothing at all.
           "successes" is the reverse, for endpoints where only the request
           that did something is the costly one.
    dev_exempt: is_dev accounts are not counted, for a limit that only keeps
           learners from spending too much and gets in the way of testing.
    anon_rate: optional tighter flask-limiter rate string enforced for
           anonymous (guest) accounts on key="user" endpoints. Use "0 per day"
           for actions that require creating a free account first.
    label: short human-readable noun phrase for the limited action (e.g.
           "article simplifications"), used to build clear 429 messages.
    """

    rate: str
    key: str = "ip"
    count: str = "all"
    dev_exempt: bool = False
    anon_rate: str | None = None
    label: str | None = None

    def __post_init__(self):
        # A misspelt count would fall through to charging every request, which
        # is the same species of silent misconfiguration this whole file exists
        # to stop. (A misspelt key already fails loudly, as a KeyError.)
        if self.count not in ("all", "failures", "successes"):
            raise ValueError(
                f"unknown count {self.count!r}: expected 'all', 'failures' or 'successes'"
            )


RATE_LIMITS = {
    # Login. Charged only for rejected attempts, so signing in normally is
    # free. The per-account limit is the one doing the work: it counts failures
    # against the account being guessed at, so rotating IPs -- which defeats any
    # per-IP number -- buys an attacker nothing. Ten wrong passwords per quarter
    # hour is more than a person who has forgotten theirs will use before
    # reaching for the reset link, and useless to anybody guessing.
    #
    # That is also what lets the IP ceiling be generous. A class of thirty
    # shares one school NAT, and once a bucket is spent flask-limiter turns away
    # every request on that key -- including the students typing the right
    # password. So an IP number tight enough to matter would lock the room out,
    # and the room is not what needs stopping. It stays only as a backstop
    # against one host spraying attempts across many accounts at once.
    "endpoints.get_session": (
        Limit("10 per 15 minutes", key="target_account", count="failures"),
        Limit("300 per minute;3000 per hour", count="failures"),
    ),
    "endpoints.get_anon_session": (
        Limit("10 per 15 minutes", key="target_account", count="failures"),
        Limit("300 per minute;3000 per hour", count="failures"),
    ),

    # Requesting a reset code. Deliberately answers "OK" even for addresses
    # that don't exist, so that it can't be used to enumerate users - which
    # means charging on failures would never charge anything at all, and the
    # limit would be decorative. Here the *successful* request is the costly
    # one: it puts real mail in someone's inbox on our SMTP bill.
    #
    # Keyed first on the address being mailed, because that inbox is what
    # needs protecting and the host doing the asking can move: an attacker
    # rotating IPs walks around any per-IP number, but cannot send a sixth
    # message this hour to someone who has already had five. Nobody legitimate
    # needs more, so there is no crowd to catch - a whole school forgetting
    # their passwords is still one request each. The per-IP limit stays on as
    # a backstop against spraying one message at each of many addresses. It has
    # to clear a whole class clicking "forgot my password" in the same minute on
    # one school NAT, which 20 a minute would not: ten of thirty students would
    # be turned away.
    "endpoints.send_code": (
        Limit("5 per hour", key="target_email"),
        Limit("100 per minute;600 per hour"),
    ),

    # Submitting a code. A wrong code is a 400, so a legitimate reset costs
    # nothing. Per account for the same reason as login -- that is what stops
    # someone working through the code space for one address, and it leaves the
    # IP ceiling free to clear the class that just requested thirty codes and is
    # now typing them in, some of them wrongly.
    "endpoints.reset_password": (
        Limit("10 per hour", key="target_email", count="failures"),
        Limit("100 per minute;600 per hour", count="failures"),
    ),

    # The other two places a mailed code is typed in, limited the same way.
    # complete_account_upgrade names the address in the form; confirm_email
    # takes it from the session's own account, so there the account is the
    # key. Every code also stops working after a few wrong tries on its own
    # (UniqueCode.MAX_ATTEMPTS); these limits are what keep someone from just
    # asking for a fresh code and starting over, without limit.
    "endpoints.complete_account_upgrade": (
        Limit("10 per hour", key="form_email", count="failures"),
        Limit("100 per minute;600 per hour", count="failures"),
    ),
    "endpoints.confirm_email": (
        Limit("10 per hour", key="user", count="failures"),
        Limit("100 per minute;600 per hour", count="failures"),
    ),

    # Class invite codes. Teachers choose them, so they are often words, and
    # either endpoint tells a caller whether a guess names a class. Charged
    # only for codes that don't, so a class typing its code in costs nothing.
    # Typos do cost, and a whole class makes them at once: on 19 Oct 2026 two
    # classes behind one NAT made ~125 wrong attempts in 20 minutes and were
    # locked out at 30 a minute. So the per-IP ceiling allows a few typos each
    # from a class of 40.
    # join_cohort needs a session, but anonymous sessions are free to make, so
    # the per-account limit comes with the same per-IP one.
    "endpoints.validate_invite_code": Limit("120 per minute;1000 per hour", count="failures"),
    "endpoints.join_cohort_api": (
        Limit("10 per hour", key="user", count="failures"),
        Limit("120 per minute;1000 per hour", count="failures"),
    ),

    # Changing one's own email. Requesting mails a code to an address of the
    # caller's choosing, so like send_code the successful request is the costly
    # one; confirming charges only failures (wrong password or code). Keyed on
    # the account, like confirm_email: logging in again for a fresh session
    # must not start the count over.
    "endpoints.request_email_change": (
        Limit("5 per hour", key="user"),
        Limit("100 per minute;600 per hour"),
    ),
    "endpoints.confirm_email_change": (
        Limit("10 per hour", key="user", count="failures"),
        Limit("100 per minute;600 per hour", count="failures"),
    ),

    # Changing the password with the current one. A wrong current password is
    # a failure, so this is what stops a stolen session from guessing it.
    # Keyed on the account for the same reason as the email change.
    "endpoints.change_password": (
        Limit("10 per hour", key="user", count="failures"),
        Limit("100 per minute;600 per hour", count="failures"),
    ),

    # Account creation. A whole school onboarding at once has to fit under
    # this, which is why it is generous: invite codes, not this limit, are the
    # primary protection against mass bot registration.
    "endpoints.add_user": Limit("500 per hour"),
    "endpoints.add_basic_user": Limit("500 per hour"),

    # Except here. add_anon_user passes its invite_code straight to
    # User.create_anonymous, which accepts it as an optional argument and never
    # validates it - so this is the one creation path with no second line of
    # defence, and its ceiling is the whole of it. Anonymous accounts also need
    # no email, which makes them the cheapest thing to mass-create.
    #
    # Two layers: a site-wide daily circuit breaker (immune to Tor / rotating
    # proxies; past 500/day, web visitors seamlessly fall back to email signup)
    # plus a per-IP ceiling generous enough for a classroom behind one NAT.
    "endpoints.add_anon_user": (
        Limit("500 per day", key="global", count="successes", label="guest sign-ups"),
        Limit("50 per hour;100 per day", key="ip", label="guest sign-ups"),
    ),

    # User search accepts a full email address as a search key. One lookup can
    # only confirm an address the searcher already typed, but without a ceiling
    # a script could sweep a wordlist to find which addresses have an account.
    # Per session, so one student's searching can't lock out the next desk.
    "endpoints.search_by_search_term": Limit("60 per minute;600 per hour", key="session"),

    # Account-less reading of a shared article. No session means no account to
    # key on. The endpoint only translates words at positions in real articles
    # and caches every answer, so the real spend ceiling is the global
    # cache-miss budget charged inside the view (public_article.GLOBAL_MISS_LIMIT);
    # this per-IP limit just keeps one host from walking positions quickly. The
    # page's "10 words" is a separate, client-side nudge.
    # Whole-text translation of a learner's short text (a chat message...).
    # Each call sends up to MAX_SHORT_TEXT_CHARS to a paid translator; a
    # learner reads a handful of messages a day, so this only stops a script.
    # Keeping a short text: each new one is a Stanza call and up to
    # MAX_SHORT_TEXT_CHARS stored. A learner brings a few a day.
    "endpoints.short_text_add": Limit(
        "30 per minute;300 per day",
        key="user",
        anon_rate="5 per day",
        label="saving short texts",
    ),
    # Reading the text off a photo: one paid vision call each. A learner
    # photographs a few signs or letters a day.
    "endpoints.text_from_image": Limit(
        "10 per minute;50 per day",
        key="user",
        anon_rate="3 per day",
        label="photos read",
    ),
    "endpoints.short_text_translate": Limit(
        "30 per minute;300 per day",
        key="user",
        anon_rate="10 per day",
        label="short text translations",
    ),

    "endpoints.public_translate": Limit("20 per minute;60 per hour;200 per day"),
    # Content fetch: cheap once the article is tokenized, but a cold article
    # triggers Stanza tokenization, so don't let one host walk the id space.
    "endpoints.public_article": Limit("60 per minute;600 per hour"),
    # The same two for a learner's short text shared by link.
    "endpoints.public_translate_short_text": Limit("20 per minute;60 per hour;200 per day"),
    "endpoints.public_short_text": Limit("60 per minute;600 per hour"),
    # Link lookups: codes are 62^10, so this isn't about guessing -- just the
    # same backstop as every other public endpoint.
    "endpoints.article_link_info": Limit("60 per minute;600 per hour"),
    "endpoints.article_share_link_info": Limit("60 per minute;600 per hour"),

    # Onboarding funnel events. Written before there is an account, so per IP.
    # A class onboarding together on one school NAT sends thirty newcomers'
    # worth of steps -- a dozen or so each within a few minutes -- and has to
    # fit; the limit is only there so one host can't fill the table.
    "endpoints.onboarding_funnel_event": Limit("300 per minute;3000 per hour"),

    # Deleting a daily audio lesson. Any learner may do it (a lesson generated
    # in the wrong language is useless to them), but each delete is followed by
    # a regeneration that costs LLM and TTS calls -- the settings dialog's
    # "apply to today" goes through here too. Per account, not per session, so a
    # second device doesn't double the allowance. Only successful deletes count,
    # so a 404 on an already-gone lesson doesn't use any of it up.
    # Not for is_dev: testing a lesson means deleting and regenerating it again
    # and again.
    "endpoints.delete_todays_lesson": Limit(
        "3 per 5 hours",
        key="user",
        count="successes",
        dev_exempt=True,
        anon_rate="1 per day",
        label="regenerating daily audio lessons",
    ),

    # --- Paid calls: LLM, machine translation, text to speech ---------------
    #
    # Each request below can end in a bill from Anthropic, DeepSeek, DeepL,
    # Google or Azure. Any account can make them, and accounts are cheap to
    # create, so without a ceiling one script could spend a month's budget in
    # an afternoon. Keyed on the account, so a second device or a fresh login
    # doesn't hand out a second allowance, and per day, because a day is what
    # the bill is counted in.
    #
    # Verified accounts get ceilings set from the heaviest real use we can
    # picture. Anonymous (guest) accounts get tighter `anon_rate` ceilings:
    # enough to read real articles, hear audio, and test simplification, while
    # keeping worst-case guest spend tiny and inviting them to create a free
    # account if they hit a ceiling.

    # Every word tap in the reader. Five hours of reading at a tap every ten
    # seconds is 1800; the own-past-translation shortcut makes many of those
    # free, but the limit counts them anyway, hence the headroom.
    "endpoints.translate_word": Limit(
        "3000 per day", key="user", anon_rate="150 per day", label="word translations"
    ),
    # The alternatives menu, opened on a fraction of the taps above.
    "endpoints.get_multiple_translations": Limit(
        "1000 per day", key="user", anon_rate="100 per day", label="translation alternatives"
    ),
    "endpoints.get_translations_stream": Limit(
        "1000 per day", key="user", anon_rate="100 per day", label="translation alternatives"
    ),
    "endpoints.translation_alternatives": Limit(
        "1000 per day", key="user", anon_rate="100 per day", label="translation alternatives"
    ),
    # Typed lookups in the Translate tab. Each is a deliberate search, so a
    # thousand is a very long session of looking words up.
    "endpoints.basic_translate": Limit(
        "1000 per day", key="user", anon_rate="100 per day", label="translations"
    ),
    # The explicit "Ask LLM" and "Explain" buttons. Both are a learner asking
    # about one word they are stuck on, a few dozen times on a hard day.
    "endpoints.ask_llm_translation": Limit(
        "300 per day", key="user", anon_rate="15 per day", label="AI translations"
    ),
    # Fires by itself after a lookup the translators disagree on, which is a
    # small share of the taps above.
    "endpoints.resolve_translation_disagreement": Limit(
        "300 per day", key="user", anon_rate="15 per day", label="AI translations"
    ),
    "endpoints.explain_selection_endpoint": Limit(
        "300 per day", key="user", anon_rate="15 per day", label="AI explanations"
    ),

    # Pronouncing a word or phrase. Exercises play audio on their own, so a
    # long practice session plus reading can reach several hundred. Cached
    # per phrase, so repeats cost us nothing, but they still count here.
    "endpoints.tts": Limit(
        "2000 per day", key="user", anon_rate="200 per day", label="word pronunciations"
    ),
    # A whole article read aloud is the single most expensive TTS call. It is
    # cached per article, and nobody listens to more than a handful a day.
    "endpoints.mp3_of_full_article": Limit(
        "30 per day", key="user", anon_rate="2 per day", label="full-article audio"
    ),

    # Example sentences and learning cards for words added by hand. Adding
    # a word is a deliberate act; three hundred in a day is a vocabulary
    # list being typed in, which is about as heavy as this gets.
    "endpoints.generate_examples_for_word": Limit(
        "300 per day", key="user", anon_rate="20 per day", label="example sentences"
    ),
    "endpoints.add_word_to_learning": Limit(
        "300 per day", key="user", anon_rate="20 per day", label="adding custom words"
    ),
    "endpoints.preview_learning_card": Limit(
        "300 per day", key="user", anon_rate="20 per day", label="word previews"
    ),
    # Not like the three above: every exercise fetches these on its own, to
    # offer other contexts to swipe through. Mostly served from the database,
    # with the LLM as the fallback. A marathon of exercises is a few hundred.
    "endpoints.alternative_sentences": Limit(
        "2000 per day", key="user", anon_rate="50 per day", label="practice sentences"
    ),
    # Asked only when a cloze answer differs from the expected word, and the
    # verdict is cached per (bookmark, typed word). Five hundred is a full day
    # of exercises with an unusually inventive learner.
    "endpoints.judge_cloze_alternative": Limit(
        "500 per day", key="user", anon_rate="50 per day", label="exercise answer checks"
    ),

    # Whole-text LLM calls: the expensive ones, so tighter than the rest. Ten
    # texts at three levels is thirty simplifications; the busiest teacher-day
    # in the year to Oct 2026 was 25 uploads. Anyone hitting these shows up as
    # RATE LIMIT HIT in the daily log digest; raise the number then.
    "endpoints.simplify_own_text": Limit(
        "30 per day", key="user", anon_rate="2 per day", label="article simplifications"
    ),
    "endpoints.simplify_article": Limit(
        "30 per day", key="user", anon_rate="2 per day", label="article simplifications"
    ),
    "endpoints.translate_and_adapt_article": Limit(
        "20 per day", key="user", anon_rate="2 per day", label="article adaptations"
    ),
    "endpoints.article_upload_simplify": Limit(
        "20 per day", key="user", anon_rate="0 per day", label="custom article uploads"
    ),
    "endpoints.article_upload_translate_and_adapt": Limit(
        "20 per day", key="user", anon_rate="0 per day", label="custom article uploads"
    ),
    # Promoting an upload runs an LLM CEFR assessment the first time.
    "endpoints.article_upload_promote": Limit(
        "30 per day", key="user", anon_rate="0 per day", label="custom article uploads"
    ),
    # The teacher's "assess with LLM" button in the text editor.
    "endpoints.assess_llm": Limit(
        "30 per day", key="user", anon_rate="0 per day", label="text difficulty checks"
    ),
    # Each share generates a copy adapted to the recipient, and sends an email.
    # A hundred shares in a day is more friends than anyone has.
    "endpoints.share_article_with_friend": Limit(
        "100 per day", key="user", anon_rate="0 per day", label="sharing articles with friends"
    ),
    # Generating a lesson is a script from the LLM plus several minutes of
    # TTS. An existing lesson for today is returned without generating, so
    # legitimate calls are a handful a day.
    "endpoints.generate_daily_lesson": Limit(
        "20 per day", key="user", anon_rate="1 per day", label="daily audio lessons"
    ),

    # --- OAuth 2.1 (MCP connectors) -----------------------------------------
    # authorize_info and authorize fetch remote CIMD documents (outbound HTTPS),
    # so cap them per user; issue_token is server-to-server from LLM hosts
    # (no Zeeguu session), so cap per IP as a backstop.
    "oauth.authorize_info": Limit("60 per minute;300 per hour", key="user"),
    "oauth.authorize": Limit("30 per minute;150 per hour", key="user"),
    "oauth.issue_token": Limit("120 per minute;1000 per hour", key="ip"),
    # MCP calls arrive from shared LLM host IPs (e.g. Anthropic), so key on the
    # OAuth token's user account (ADR 034) rather than the caller's IP.
    "mcp.mcp_endpoint": Limit("120 per minute;1000 per hour", key="oauth_user"),
}


def _was_rejected(response):
    """Charge the bucket only when the endpoint turned the request away."""
    return response.status_code in (400, 401, 403, 404)


def _succeeded(response):
    """Charge the bucket only when the endpoint did what was asked."""
    return 200 <= response.status_code < 300


def _normalized_email(email):
    """
    An address folded about as far as the database folds it.

    user.email and unique_code.email use utf8mb4_unicode_ci, which ignores
    accents and width and treats ß as ss, as well as ignoring case. lower()
    only does the last, so keying on it alone would hand every accented
    spelling of an address its own bucket while the query behind the endpoint
    still found the same row. This doesn't have to reproduce the collation
    exactly: it only has to fold at least as much, for the addresses that have
    no account (those with one are keyed by id, see _account_or_email_key).
    """
    decomposed = unicodedata.normalize("NFKD", email.strip())
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()


def _account_or_email_key(email):
    """
    The account an address resolves to, or the normalized address when there
    is none.

    The id is the one key that can't be spelt two ways: whichever variant of
    the address a request uses, if the database says it is this account, it
    lands in this account's bucket.
    """
    from sqlalchemy.orm.exc import NoResultFound, MultipleResultsFound
    from zeeguu.core.model.user import User

    try:
        return f"account-id:{User.find(email.strip()).id}"
    except (NoResultFound, MultipleResultsFound):
        return f"email:{_normalized_email(email)}"


def _target_email_key():
    """
    Rate-limit key for endpoints that act on an address named in the route,
    so the limit protects the person on the receiving end rather than
    throttling whoever happens to be asking.
    """
    email = (flask.request.view_args or {}).get("email") or ""
    return _account_or_email_key(email)


def _form_email_key():
    """
    As _target_email_key, for endpoints that take the address as a form
    field. Falls back to the IP when there is none; the view rejects that
    request anyway.
    """
    email = flask.request.form.get("email") or ""
    return _account_or_email_key(email) if email.strip() else get_remote_address()


def _target_account_key():
    """
    Rate-limit key for endpoints that authenticate an account named in the
    route, so failed attempts are counted against the account being guessed at
    rather than against whoever is asking.

    This is the limit that actually stops brute force. An IP bucket cannot:
    anyone willing to rotate addresses steps around it. It is also the one
    that makes the IP numbers safe to keep loose, because a class of thirty
    behind one school NAT is thirty separate buckets here, not one.

    /session/<email> names the account by address, /get_anon_session/<uuid> by
    uuid. Falling back to the IP when neither is present is deliberate: a
    constant would put every caller in a single bucket, which is the failure
    this file exists to prevent.
    """
    args = flask.request.view_args or {}
    email = args.get("email")
    if email:
        return _account_or_email_key(email)
    uuid = args.get("uuid")
    if uuid:
        # There is no uuid column on user: an anonymous account's uuid is the
        # local part of the address it was generated with, and
        # authorize_anonymous appends the domain back on. So this route and
        # /session/<uuid>@anon.zeeguu reach one account by two doors, and since
        # flask-limiter buckets per endpoint that account gets ten guesses at
        # each -- twenty rather than ten. Left alone deliberately: twenty wrong
        # passwords a quarter of an hour is no more use to someone guessing
        # than ten, and merging the buckets costs more than it buys.
        return f"account:{uuid.strip().lower()}"
    return get_remote_address()


def _session_key():
    """
    Rate-limit key for endpoints that require a session.

    Reads the session uuid the same way requires_session does, but does not
    validate it: an invalid uuid is going to be rejected by the view anyway,
    and for bucketing purposes any opaque per-account token will do. Falls
    back to the IP when no session is present.
    """
    session_uuid = flask.request.args.get("session") or flask.request.cookies.get("chocolatechip")
    return f"session:{session_uuid}" if session_uuid else get_remote_address()


def _user_key():
    """
    Rate-limit key for endpoints whose limit protects something the account
    spends, so logging in again or on a second device doesn't hand out a
    fresh allowance. The limiter runs before @requires_session, so the session
    is resolved here. Falls back to the session key when it doesn't resolve;
    the view rejects such a request anyway.
    """
    session = _request_session()
    return f"user:{session.user_id}" if session else _session_key()


def _request_session():
    """The request's Session, or None; looked up once per request (_user_key
    and _is_dev both need it). Not validated: see _session_key."""
    if "rate_limit_session" not in flask.g:
        from zeeguu.core.model.session import Session

        session_uuid = flask.request.args.get("session") or flask.request.cookies.get("chocolatechip")
        flask.g.rate_limit_session = Session.find(session_uuid) if session_uuid else None
    return flask.g.rate_limit_session


def _is_dev():
    """Whether the request comes from an is_dev account (see _user_key: the
    limiter runs before @requires_session)."""
    session = _request_session()
    return bool(session and session.user and session.user.is_dev)


def _is_anonymous_request():
    """Whether the request comes from an anonymous (guest) account."""
    session = _request_session()
    return bool(session and session.user and session.user.is_anonymous())


def _oauth_user_key():
    """Rate-limit key for OAuth Bearer endpoints: bucket by the token's user_id."""
    from zeeguu.api.oauth.token_auth import resolve_oauth_token

    principal = resolve_oauth_token(touch=False)
    return f"oauth-user:{principal.user_id}" if principal else get_remote_address()


def _global_key():
    """Site-wide shared bucket, immune to IP rotation / Tor exit nodes."""
    return "global"


def _endpoint_limit_meta(endpoint):
    """Return (label, has_anon_rate) configured for an endpoint, if any."""
    entry = RATE_LIMITS.get(endpoint)
    if entry is None:
        return None, False
    items = (entry,) if isinstance(entry, Limit) else entry
    label = next((item.label for item in items if item.label), None)
    has_anon_rate = any(item.anon_rate is not None for item in items)
    return label, has_anon_rate


def _breach_payload(endpoint, request_limit, is_anon):
    """Build a clear, user-facing JSON body for HTTP 429 responses."""
    label, has_anon_rate = _endpoint_limit_meta(endpoint)

    if endpoint == "endpoints.add_anon_user":
        return {
            "error": "rate_limited",
            "reason": "anon_signup_limit",
            "message": (
                "Guest sign-ups are busy right now. "
                "Please create a free account with your email to continue."
            ),
        }

    if is_anon and has_anon_rate:
        amount = getattr(request_limit.limit, "amount", None)
        what = label or "this feature"
        if amount == 0:
            msg = (
                f"Create a free account to use {what}. "
                "Your saved words and reading progress will stay with you."
            )
        else:
            msg = (
                f"You've reached the guest daily limit for {what} ({amount} per day). "
                "Create a free account to keep going!"
            )
        return {
            "error": "rate_limited",
            "reason": "anon_limit",
            "message": msg,
        }

    if label:
        msg = f"You've reached the limit for {label}. Please try again later."
    else:
        msg = "Too many requests right now. Please wait a moment and try again."
    return {
        "error": "rate_limited",
        "reason": "rate_limit",
        "message": msg,
    }


def _storage_uri(app):
    """
    Where the counters live. memory:// keeps them inside each gunicorn worker,
    so with N workers across zapi and pink every limit in this file is really
    N times what it says, and a deploy resets them all. A shared store
    (redis://host:6379/0) makes the numbers mean what they say.

    The config file wins; the environment variable lets docker-compose set it
    without touching api.cfg. Neither set means memory://, which is right for
    local development and the tests.
    """
    return (
        app.config.get("RATELIMIT_STORAGE_URI")
        or os.environ.get("RATELIMIT_STORAGE_URI")
        or "memory://"
    )


def _redacted(uri):
    """The storage URI without its password, fit for a log line."""
    parts = urlsplit(uri)
    if not parts.password:
        return uri
    netloc = parts.netloc.replace(f":{parts.password}@", ":***@")
    return urlunsplit(parts._replace(netloc=netloc))


def _log_breach(request_limit):
    """
    One log line per refused request, so that a real user running into a
    limit shows up in the daily log digest and the number can be raised.
    Names the account when the request has a session and the address
    otherwise; never the limiter key or the path, which can contain an email
    address or a session id. The limiter runs before @requires_session, so
    flask.g.user_id isn't set yet: the account comes from _user_key.
    """
    from zeeguu.logging import log

    user_key = _user_key()
    who = (
        f"user={user_key.removeprefix('user:')}"
        if user_key.startswith("user:")
        else f"ip={get_remote_address()}"
    )
    is_anon = _is_anonymous_request()
    log(
        f"RATE LIMIT HIT: {who} endpoint={flask.request.endpoint} "
        f"limit={request_limit.limit}"
        + (" anon=1" if is_anon else "")
    )
    payload = _breach_payload(flask.request.endpoint, request_limit, is_anon)
    return flask.make_response(flask.jsonify(payload), 429)


def init_limiter(app, enabled=True):
    """
    Initialize the rate limiter with the Flask app.
    Call this from create_app() after the configuration has been loaded, so
    that RATELIMIT_STORAGE_URI is actually visible here.

    `enabled=False` (used by the test suite) keeps the limiter wired up but
    stops it counting, so that hundreds of tests logging in as the same user
    from the same address don't trip the login limit.
    """
    global limiter

    storage_uri = _storage_uri(app)

    limiter = Limiter(
        key_func=get_remote_address,
        app=app,
        storage_uri=storage_uri,
        # No default limits - we'll apply specific limits to sensitive endpoints
        default_limits=[],
        # Return standard HTTP 429 for rate-limited requests
        strategy="fixed-window",
        # If the shared store goes away, count in this worker's memory until it
        # comes back, rather than answering 500 on every limited endpoint --
        # login among them. Per-worker counting is what we ran on for years;
        # a Redis restart shouldn't be an outage.
        in_memory_fallback_enabled=not storage_uri.startswith("memory://"),
        on_breach=_log_breach,
    )
    limiter.enabled = enabled

    from zeeguu.logging import log

    log(f"Rate limiter storage: {_redacted(storage_uri)}")

    # Configure headers to inform clients about rate limits
    app.config.setdefault("RATELIMIT_HEADERS_ENABLED", True)

    return limiter


def apply_rate_limits_to_endpoints(app):
    """
    Apply rate limits to security-sensitive endpoints after blueprint registration.
    Call this from create_app() AFTER registering blueprints.
    """
    global limiter
    if limiter is None:
        return

    key_funcs = {
        "ip": get_remote_address,
        "global": _global_key,
        "session": _session_key,
        "user": _user_key,
        "oauth_user": _oauth_user_key,
        "target_email": _target_email_key,
        "form_email": _form_email_key,
        "target_account": _target_account_key,
    }

    missing = sorted(ep for ep in RATE_LIMITS if ep not in app.view_functions)
    if missing:
        # Skipping these quietly is what made the whole file decorative: the
        # config kept claiming that login was throttled while it wasn't.
        raise RuntimeError(
            f"Rate limits configured for unknown endpoints: {', '.join(missing)}. "
            "Endpoint names are '<blueprint>.<view function>' and this app's "
            "blueprint is named 'endpoints'."
        )

    for endpoint, limits in RATE_LIMITS.items():
        for limit in (limits,) if isinstance(limits, Limit) else limits:
            deduct_when = {"failures": _was_rejected, "successes": _succeeded}.get(limit.count)
            rate_value = (
                (lambda r=limit.rate, a=limit.anon_rate: a if _is_anonymous_request() else r)
                if limit.anon_rate is not None
                else limit.rate
            )
            # The decorated function has to go back into the routing table.
            # Calling limiter.limit(...) for its side effect alone registers
            # the limit under a name that request dispatch never looks up,
            # which enforces nothing while still looking like a working call.
            app.view_functions[endpoint] = limiter.limit(
                rate_value,
                key_func=key_funcs[limit.key],
                deduct_when=deduct_when,
                exempt_when=_is_dev if limit.dev_exempt else None,
            )(app.view_functions[endpoint])


def get_limiter():
    """Get the global limiter instance."""
    global limiter
    return limiter
