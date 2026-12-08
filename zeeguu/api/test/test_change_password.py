from zeeguu.api.test.fixtures import logged_in_client as client
from zeeguu.core.model import Session, User
from zeeguu.core.model.db import db

PASSWORD = "test"  # LoggedInClient's
NEW_PASSWORD = "a new one"


def _change(client, current=PASSWORD, new=NEW_PASSWORD):
    return client.response_from_post(
        "/change_password",
        data=dict(current_password=current, new_password=new),
    )


def _other_session(client):
    session = Session.create_for_user(User.find(client.email))
    db.session.add(session)
    db.session.commit()
    return session.uuid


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


def test_other_sessions_end_and_this_one_stays(client):
    other = _other_session(client)

    _change(client)

    assert Session.query.filter_by(uuid=other).first() is None
    assert client.get("/get_user_details")["email"] == client.email
