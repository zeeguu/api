from zeeguu.api.test.fixtures import LoggedInClient, client as raw_client
from zeeguu.api.test.fixtures import logged_in_client as client
from zeeguu.core.model import User
from zeeguu.core.model.db import db

PASSWORD = "test"  # LoggedInClient's
NEW_PASSWORD = "a new one"


def _change(client, current=PASSWORD, new=NEW_PASSWORD):
    return client.response_from_post(
        "/change_password",
        data=dict(current_password=current, new_password=new),
    )


def _other_session(client):
    response = client.client.post(f"/session/{client.email}", data=dict(password=PASSWORD))
    return response.get_json()["session"]


def _is_valid(client, session):
    # Drop the cookie /session set, so only the query param is in play
    client.client.delete_cookie("chocolatechip")
    return client.client.get(f"/validate?session={session}").status_code == 200


def test_change_password_with_the_current_one(client):
    assert _change(client).status_code == 200

    assert User.authorize(client.email, NEW_PASSWORD) is not None
    assert User.authorize(client.email, PASSWORD) is None


def test_wrong_current_password_is_refused(client):
    # A session alone is not proof of the password.
    response = _change(client, current="nope")

    assert response.status_code == 400
    assert User.authorize(client.email, PASSWORD) is not None
    assert User.authorize(client.email, NEW_PASSWORD) is None


def test_missing_fields_are_refused(client):
    assert _change(client, current="").status_code == 400
    assert _change(client, new="").status_code == 400
    assert User.authorize(client.email, PASSWORD) is not None


def test_too_short_new_password_is_refused(client):
    assert _change(client, new="abc").status_code == 400
    assert User.authorize(client.email, PASSWORD) is not None


def test_too_long_new_password_is_refused_not_a_500(client):
    # bcrypt takes at most 72 bytes; 40 Greek letters are 80.
    assert _change(client, new="α" * 40).status_code == 400
    assert User.authorize(client.email, PASSWORD) is not None


def test_other_sessions_end_and_this_one_stays(client):
    other = _other_session(client)
    assert _is_valid(client, other)  # now in the session cache too

    _change(client)

    assert not _is_valid(client, other)
    assert _is_valid(client, client.session)


def test_change_password_revokes_oauth_app_sessions_and_codes(client):
    from zeeguu.core.model import OAuthAppSession, OAuthAuthorizationCode

    user = User.find(client.email)
    app_session, raw_token = OAuthAppSession.create(
        user_id=user.id,
        client_id="https://claude.ai/oauth/client-metadata.json",
        client_name="Claude",
        scope="read write",
    )
    auth_code, raw_code = OAuthAuthorizationCode.create(
        user_id=user.id,
        client_id="https://claude.ai/oauth/client-metadata.json",
        client_name="Claude",
        redirect_uri="https://claude.ai/api/mcp/auth_callback",
        scope="read write",
        code_challenge="challenge",
    )
    db.session.add_all([app_session, auth_code])
    db.session.commit()

    assert _change(client).status_code == 200
    assert OAuthAppSession.find_active(raw_token) is None
    assert (
        OAuthAuthorizationCode.find_by_code(
            raw_code, "https://claude.ai/oauth/client-metadata.json"
        )
        is None
    )


def test_unverified_user_can_change_it(client):
    # Whoever never got the verification mail likely can't get a reset code either.
    user = User.find(client.email)
    user.email_verified = False
    db.session.commit()

    assert _change(client).status_code == 200


def test_password_stored_mangled_by_an_old_client_is_accepted(raw_client):
    # Typed "secret+1&x"; the old unencoded signup stored "secret 1".
    user = LoggedInClient(raw_client, email="i@mir.lu", password="secret 1")

    assert _change(user, current="secret+1&x").status_code == 200
    assert User.authorize("i@mir.lu", NEW_PASSWORD) is not None


def test_old_form_does_not_let_a_prefix_in(raw_client):
    user = LoggedInClient(raw_client, email="i@mir.lu", password="secret+1&x")

    assert _change(user, current="secret 1").status_code == 400


def test_the_owner_is_told_by_email(client, monkeypatch):
    sent = []
    monkeypatch.setattr(
        "zeeguu.core.emailer.password_reset.send_password_changed_notice", sent.append
    )

    _change(client)

    assert sent == [client.email]


def test_no_mail_when_the_change_is_refused(client, monkeypatch):
    sent = []
    monkeypatch.setattr(
        "zeeguu.core.emailer.password_reset.send_password_changed_notice", sent.append
    )

    _change(client, current="nope")

    assert sent == []
