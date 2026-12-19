import hmac
import re
import sqlalchemy
import flask

from flask import request
from zeeguu.core.model import Session
from zeeguu.core.model import User
from zeeguu.core.model import UserAvatar
from zeeguu.core.model.unique_code import UniqueCode
from zeeguu.api.endpoints.sessions import get_anon_session, authorize_as_typed_or_as_old_clients_sent
from zeeguu.api.utils.abort_handling import make_error
from zeeguu.api.utils.session_helpers import end_other_sessions, platform_from_form

from zeeguu.api.utils.route_wrappers import cross_domain, requires_session, allows_unverified
from . import api, db_session

from zeeguu.logging import log


@api.route("/delete_user", methods=["POST"])
@cross_domain
@requires_session
def remove_user():
    from zeeguu.core.account_management.user_account_deletion import (
        delete_user_account_w_session,
    )

    try:
        delete_user_account_w_session(db_session, flask.g.session_uuid)
        return "OK"

    except Exception as e:
        from zeeguu.logging import print_and_log_to_sentry

        print_and_log_to_sentry(e)
        log(f"Attempt to delete user failed with session: '{flask.g.session_uuid}'")
        return make_error(400, str(e))


@api.route("/add_user/<email>", methods=["POST"])
@cross_domain
def add_user(email):
    """
    Creates user, then returns a session for that user
    """

    password = request.form.get("password")
    username = request.form.get("username")
    learned_language_code = request.form.get(
        "learned_language", "de"
    )  # default language; it's changed by the ui later
    native_language_code = request.form.get(
        "native_language", "en"
    )  # default language; it's changed by the ui later
    # None, not 0, when the client sends none: 0 is A0.
    learned_cefr_level = request.form.get("learned_cefr_level", None)
    invite_code = request.form.get("invite_code")
    platform = platform_from_form()

    # Checked before the account is created: create_account commits the user
    # before it stores the level, so a bad level there would leave the account
    # half-made, and a retry would find the email already taken.
    from zeeguu.core.model import UserLanguage

    try:
        UserLanguage.parse_cefr_level(learned_cefr_level)
    except ValueError as e:
        return make_error(400, str(e))

    from zeeguu.core.account_management.user_account_creation import create_account

    try:
        new_user = create_account(
            db_session,
            username,
            password,
            invite_code,
            email,
            learned_language_code,
            native_language_code,
            learned_cefr_level,
            creation_platform=platform,
        )
        new_session = Session.create_for_user(new_user, platform)
        db_session.add(new_session)
        db_session.commit()
        return new_session.uuid

    except Exception as e:
        log(f"Account creation failed for email: {email}")
        log(e)
        return make_error(400, str(e))


@api.route("/validate_invite_code/<invite_code>", methods=["GET"])
@cross_domain
def validate_invite_code(invite_code):
    from zeeguu.core.account_management.user_account_creation import valid_invite_code
    from zeeguu.core.model import Cohort

    if not valid_invite_code(invite_code):
        return make_error(400, "Invalid invite code")

    try:
        cohort = Cohort.find_by_code(invite_code)
        return flask.jsonify({"name": cohort.name})
    except Exception:
        return flask.jsonify({"name": ""})


@api.route("/add_basic_user/<email>", methods=["POST"])
@cross_domain
def add_basic_user(email):
    """
    Creates user, then returns a session for that user
    """

    from ...core.account_management.user_account_creation import create_basic_account

    password = request.form.get("password")
    username = request.form.get("username")
    invite_code = request.form.get("invite_code")
    platform = platform_from_form()

    try:
        new_user = create_basic_account(
            db_session, username, password, invite_code, email, creation_platform=platform
        )
        new_session = Session.create_for_user(new_user, platform)
        db_session.add(new_session)
        db_session.commit()
        return str(new_session.id)

    except Exception as e:
        log(f"Basic account creation failed for email: {email}")
        log(e)
        return make_error(400, str(e))


@api.route("/add_anon_user", methods=["POST"])
@cross_domain
def add_anon_user():
    """

    Creates anonymous user, then redirects to the get_session
    endpoint. Returns a session

    """

    # These two are post parameters required by the method
    uuid = request.form.get("uuid", None)
    password = request.form.get("password", None)

    # These are optional
    language_code = request.form.get("learned_language_code", None)
    native_code = request.form.get("native_language_code", None)
    cefr_level = request.form.get("learned_cefr_level", None)
    platform = platform_from_form()
    turnstile_token = request.form.get("turnstile_token", None)
    # Stripped of surrounding spaces, which the class lookup ignores too.
    invite_code = (request.form.get("invite_code") or "").strip() or None

    from zeeguu.api.utils.turnstile import verify_turnstile_token

    turnstile_ok, _ = verify_turnstile_token(turnstile_token)
    if not turnstile_ok:
        return make_error(
            403,
            "Verification check failed. Please try again or create a free account with your email.",
        )

    # Checked before the user is created: a bad level after the commit below
    # would leave the account half-made, and a retry with the same uuid fails.
    from zeeguu.core.model import UserLanguage

    try:
        UserLanguage.parse_cefr_level(cefr_level)
    except ValueError:
        return bad_request("Could not create anon user: invalid learned_cefr_level.")

    try:
        generated_username, adjective, animal = User.generate_unique_username(
            language_code=language_code
        )
        generated_display_name = f"{adjective.capitalize()} {animal.capitalize()}"
        new_user = User.create_anonymous(
            uuid,
            password,
            generated_username,
            name=generated_display_name,
            learned_language_code=language_code,
            native_language_code=native_code,
            creation_platform=platform,
            invite_code=invite_code
         )
        db_session.add(new_user)
        db_session.commit()

        character_color, background_color = UserAvatar.random_colors()
        avatar_image = UserAvatar.image_name_for_handle(animal)
        user_avatar = UserAvatar(new_user.id, avatar_image, character_color, background_color)
        db_session.add(user_avatar)
        db_session.commit()

        # Create UserLanguage record with CEFR level if provided
        if language_code and cefr_level not in (None, ""):
            new_user.set_learned_language(language_code, cefr_level, db_session)
            db_session.commit()
    except ValueError as e:
        return bad_request("Could not create anon user.")
    except sqlalchemy.exc.IntegrityError as e:
        return bad_request("Could not create anon user. Maybe uuid already exists?")

    _join_class_of_invite_code(new_user, invite_code)
    return get_anon_session(uuid)


def _join_class_of_invite_code(user, invite_code):
    """Put a guest who signed up with a class's invite code into that class.

    Signing up with an email (create_account) has always done this at signup;
    the guest path only did it at the upgrade to a full account, so a student
    who stayed a guest never showed up in the teacher's class (Danish
    challenge, Nov 2026: two of them, found only by hand).

    Best effort: the account already exists, so a guest is never turned away.
    With an unknown code or a full class they just get no class, and if the
    join itself fails it is rolled back and logged, and the signup still
    returns a session (the client retries with the same uuid otherwise, and
    that fails).
    """
    if not invite_code:
        return
    try:
        user.join_class_of_invite_code(invite_code, db_session)
    except Exception as e:
        from sentry_sdk import capture_exception

        db_session.rollback()
        log(f"Guest {user.id}: could not join the class of invite code {invite_code!r}: {e}")
        # Reported, not only logged: a guest missing from their class is
        # invisible to the teacher, which is the bug this join fixes.
        capture_exception(e)


@api.route("/upgrade_anon_user", methods=["POST"])
@cross_domain
@requires_session
def upgrade_anon_user():
    """
    Upgrade an anonymous account to a full account with email/username.
    Requires an active session from an anonymous user.
    Sends a confirmation email with a code.
    """
    from zeeguu.core.emailer.email_confirmation import send_email_confirmation

    email = request.form.get("email", None)
    username = request.form.get("username", None)
    password = request.form.get("password", None)  # Optional - keeps existing if not provided

    if not email or not username:
        return bad_request("Email and username are required")

    try:
        user = User.find_by_id(flask.g.user_id)
        user.upgrade_to_full_account(email, username, password)
        user.email_verified = False  # Requires confirmation
        db_session.commit()
      
        # Send confirmation email
        code = UniqueCode(email, UniqueCode.VERIFY)
        db_session.add(code)
        db_session.commit()
        send_email_confirmation(email, code)

        return "OK"

    except ValueError as e:
        return bad_request(str(e))
    except Exception as e:
        log(f"Failed to upgrade anonymous user: {e}")
        return bad_request("Could not upgrade account")


@api.route("/request_email_verification", methods=["POST"])
@cross_domain
@requires_session
def request_email_verification():
    """
    Send a verification code to an email WITHOUT changing the user account.
    The user stays anonymous until complete_account_upgrade is called.
    This avoids the "limbo state" where the user is no longer anonymous
    but hasn't verified their email yet.
    """
    from zeeguu.core.emailer.email_confirmation import send_email_confirmation

    email = request.form.get("email", None)
    if not email:
        return bad_request("Email is required")

    email = email.lower().strip()

    if not re.match(User.EMAIL_VALIDATION_REGEX, email):
        return bad_request("Invalid email format")

    if User.email_exists(email):
        return bad_request("Email already in use")

    code = UniqueCode(email, UniqueCode.VERIFY)
    db_session.add(code)
    db_session.commit()
    send_email_confirmation(email, code)

    return "OK"


@api.route("/complete_account_upgrade", methods=["POST"])
@cross_domain
@requires_session
def complete_account_upgrade():
    """
    Verify the email code and upgrade the anonymous account atomically.
    The user goes directly from anonymous to fully verified — no limbo state.
    """
    email = request.form.get("email", None)
    code = request.form.get("code", None)
    password = request.form.get("password", None)

    if not email or not code or not password:
        return bad_request("Email, code, and password are required")

    email = email.lower().strip()
    user = User.find_by_id(flask.g.user_id)
    if not user.is_anonymous():
        return bad_request("Only anonymous accounts can be upgraded")

    # Everything that can make the upgrade fail is checked before the code is
    # looked at, and every way of failing the check gets the same answer. If
    # an address that already has an account got to the code check, a correct
    # code would fail later, differently, and the difference would tell the
    # caller the code was right. The web client sends the person back to
    # request a new code on any message mentioning "expired".
    if User.email_exists(email):
        return bad_request(INVALID_CODE)
    if redeem_code(email, UniqueCode.VERIFY, code) is None:
        return bad_request(INVALID_CODE)

    try:
        user.upgrade_to_full_account(email, password=password)
        end_other_sessions(user, keep_session_uuid=flask.g.session_uuid)
        user.email_verified = True  # Already verified via code

        # Clean up codes
        for c in UniqueCode.all_codes_for(email):
            db_session.delete(c)
        db_session.commit()

        return "OK"

    except ValueError as e:
        return bad_request(str(e))
    except Exception as e:
        log(f"Failed to complete account upgrade: {e}")
        return bad_request("Could not upgrade account")


@api.route("/confirm_email", methods=["POST"])
@cross_domain
@requires_session
@allows_unverified
def confirm_email():
    """
    Confirm email address using the code sent via email.
    """
    code = request.form.get("code", None)

    if not code:
        return bad_request("Code is required")

    try:
        user = User.find_by_id(flask.g.user_id)
        if redeem_code(user.email, UniqueCode.VERIFY, code) is None:
            return bad_request(INVALID_CODE)

        user.email_verified = True
        # Clean up codes
        for c in UniqueCode.all_codes_for(user.email):
            db_session.delete(c)
        db_session.commit()

        return "OK"

    except Exception as e:
        log(f"Failed to confirm email: {e}")
        return bad_request("Could not confirm email")


@api.route("/resend_verification_code", methods=["POST"])
@cross_domain
@requires_session
@allows_unverified
def resend_verification_code():
    """
    Resend email verification code to the current user.
    """
    from zeeguu.core.emailer.email_confirmation import send_email_confirmation

    try:
        user = User.find_by_id(flask.g.user_id)

        if user.email_verified:
            return bad_request("Email is already verified")

        # Create new code and send
        code = UniqueCode(user.email, UniqueCode.VERIFY)
        db_session.add(code)
        db_session.commit()
        send_email_confirmation(user.email, code)

        return "OK"

    except Exception as e:
        log(f"Failed to resend verification code: {e}")
        return bad_request("Could not send verification code")


def _email_change_error(user, new_email, password):
    """None if `user` may move to `new_email`, else the error message.

    The password is checked on both steps, not only the first: codes are keyed
    by address, not by user, so the code only proves the inbox, and the
    password is what proves the person.
    """
    if user.is_anonymous():
        return "Anonymous accounts add an email by upgrading the account"
    if not new_email or not password:
        return "New email and password are required"
    if not re.match(User.EMAIL_VALIDATION_REGEX, new_email):
        return "Invalid email format"
    if new_email == user.email:
        return "That is already your email address"
    if authorize_as_typed_or_as_old_clients_sent(user.email, password) is None:
        return "Wrong password"
    if User.email_exists(new_email):
        return "Email already in use"
    return None


@api.route("/request_email_change", methods=["POST"])
@cross_domain
@requires_session
@allows_unverified
def request_email_change():
    """
    Step 1 of changing the logged-in user's email: send a code to the new
    address. Nothing changes on the account until /confirm_email_change.

    Allowed while unverified: someone who mistyped their address at sign-up is
    exactly who needs this.
    """
    from zeeguu.core.emailer.email_confirmation import send_email_confirmation

    new_email = (request.form.get("new_email") or "").lower().strip()
    user = User.find_by_id(flask.g.user_id)
    error = _email_change_error(user, new_email, request.form.get("password"))
    if error:
        return bad_request(error)

    code = UniqueCode(new_email, UniqueCode.CHANGE_EMAIL)
    db_session.add(code)
    db_session.commit()
    send_email_confirmation(new_email, code)
    log(f"EMAIL CHANGE REQUESTED: user_id={user.id}")
    return "OK"


@api.route("/confirm_email_change", methods=["POST"])
@cross_domain
@requires_session
@allows_unverified
def confirm_email_change():
    """
    Step 2: the code mailed to the new address proves the user owns it; the
    email is switched and marked verified, and the old address is told.
    """
    from zeeguu.core.emailer.email_confirmation import send_email_changed_notice

    new_email = (request.form.get("new_email") or "").lower().strip()
    user = User.find_by_id(flask.g.user_id)
    error = _email_change_error(user, new_email, request.form.get("password"))
    if error:
        return bad_request(error)

    if redeem_code(new_email, UniqueCode.CHANGE_EMAIL, request.form.get("code")) is None:
        return bad_request(INVALID_CODE)

    old_email = user.email
    try:
        with db_session.begin_nested():
            user.email = new_email
            user.email_verified = True
    except sqlalchemy.exc.IntegrityError:
        # taken between the check above and now
        return bad_request("Email already in use")
    delete_all_codes_for_email(new_email)
    db_session.commit()
    log(f"EMAIL CHANGED: user_id={user.id}")

    send_email_changed_notice(old_email, new_email)
    return "OK"


@api.route("/change_password", methods=["POST"])
@cross_domain
@requires_session
@allows_unverified
def change_password():
    """
    Change the logged-in user's password by giving the current one.

    The current password is what proves the person here, as it does for the
    email change: a session alone (a stolen cookie) must not be able to lock
    the owner out. Unlike /send_code + /reset_password this needs no mail, so
    it still works for people whose school mail server swallows our codes.
    Someone who has forgotten the current password uses the reset flow.

    Allowed while unverified, like the email change: whoever never got the
    verification mail is likely the person who cannot get a reset code either.
    """
    user = User.find_by_id(flask.g.user_id)
    current_password = request.form.get("current_password")
    new_password = request.form.get("new_password")

    if user.is_anonymous():
        return bad_request("Anonymous accounts set a password by upgrading the account")
    if not current_password or not new_password:
        return bad_request("Current and new password are required")
    # As login does: accounts made by old clients store the password mangled,
    # and changing it is what finally stores the real one.
    if authorize_as_typed_or_as_old_clients_sent(user.email, current_password) is None:
        return bad_request("Wrong password")
    if password_is_too_short(new_password):
        return bad_request("Password is too short")
    if password_is_too_long(new_password):
        return bad_request("Password is too long")

    user.update_password(new_password)
    end_other_sessions(user, keep_session_uuid=flask.g.session_uuid)
    db_session.commit()
    log(f"PASSWORD CHANGED: user_id={user.id}")

    from zeeguu.core.emailer.password_reset import send_password_changed_notice

    send_password_changed_notice(user.email)
    return "OK"


@api.route("/send_code/<email>", methods=["POST"])
@cross_domain
def send_code(email):
    """
    This endpoint generates a unique code that will be used to allow
    the user to change his/her password. The unique code is send to
    the specified email address.

    Security: Always returns OK to prevent user enumeration.
    """
    from zeeguu.core.emailer.password_reset import send_password_reset_email

    try:
        user = User.find(email)
        # Only send email and create code if user exists. Code and mail go to
        # the address on the account, not to the one in the route: the email
        # column's collation matches addresses that differ in more than case
        # (accents, for one), and the reset mail belongs in the owner's inbox.
        code = UniqueCode(user.email, UniqueCode.RESET)
        db_session.add(code)
        db_session.commit()
        send_password_reset_email(user.email, code)
    except sqlalchemy.orm.exc.NoResultFound:
        # Silently ignore non-existent emails to prevent user enumeration
        # Don't reveal whether the email exists in our system
        log(f"PASSWORD RESET: Attempted reset for non-existent email (not revealing to client)")
        pass

    # Always return OK to prevent user enumeration
    return "OK"


@api.route("/reset_password/<email>", methods=["POST"])
@cross_domain
def reset_password(email):
    log(f"PASSWORD RESET ATTEMPT: email='{email}'")

    code = request.form.get("code", None)
    submitted_pass = request.form.get("password", None)

    # Security: Use generic error messages to prevent information disclosure
    try:
        user = User.find(email)
    except sqlalchemy.orm.exc.NoResultFound:
        log(f"PASSWORD RESET FAILED: email='{email}' - Email unknown")
        return bad_request(INVALID_CODE)

    # Looked up under the account's own address, where send_code stored it.
    if redeem_code(user.email, UniqueCode.RESET, code) is None:
        log(f"PASSWORD RESET FAILED: email='{email}' - Invalid, expired or used-up code")
        return bad_request(INVALID_CODE)
    if password_is_too_short(submitted_pass):
        log(f"PASSWORD RESET FAILED: email='{email}' - Password too short")
        return bad_request("Password is too short")
    if password_is_too_long(submitted_pass):
        log(f"PASSWORD RESET FAILED: email='{email}' - Password too long")
        return bad_request("Password is too long")

    log(f"PASSWORD RESET: email='{email}', user_id={user.id} - Updating password")
    user.update_password(submitted_pass)
    end_other_sessions(user)
    delete_all_codes_for_email(user.email)

    db_session.commit()

    log(f"PASSWORD RESET SUCCESS: email='{email}', user_id={user.id} - Password updated successfully")
    return "OK"


def bad_request(msg):
    return make_error(400, msg)


# The one answer for a code that is missing, expired, wrong or used up, so
# that the reply never says which. Contains "expired" on purpose: the web
# upgrade flow sends the person back to request a new code when it sees that.
INVALID_CODE = "Invalid or expired code"


def redeem_code(email, purpose, submitted_code):
    """
    The latest code issued to `email` for `purpose`, if `submitted_code`
    matches it, otherwise None.

    Every submission counts against the code (UniqueCode.claim_attempt), so
    after MAX_ATTEMPTS it stops matching anything and a new one has to be
    requested. The caller deletes the code once it has done what it was for.
    """
    code_obj = UniqueCode.find_last_code(email, purpose)
    if code_obj is None or code_obj.is_expired():
        return None
    if not code_obj.claim_attempt(db_session):
        return None
    if submitted_code_is_wrong(code_obj.code, submitted_code):
        return None
    return code_obj


def submitted_code_is_wrong(submitted_code, db_code):
    # Use constant-time comparison to prevent timing attacks
    if submitted_code is None or db_code is None:
        return True
    return not hmac.compare_digest(str(submitted_code), str(db_code))


def password_is_too_short(password):
    return len(password) < 4


def password_is_too_long(password):
    # Checked before update_password would refuse it, so the request is
    # refused before it changes anything else.
    return len(password.encode("utf-8")) > User.MAX_PASSWORD_BYTES


def delete_all_codes_for_email(email):
    for x in UniqueCode.all_codes_for(email):
        db_session.delete(x)
