from zeeguu.api.test.fixtures import client
from zeeguu.core.model.db import db

from zeeguu.core.model import UniqueCode
import json

TEST_PASS = "test"
TEST_EMAIL = "i@mir.lu"
TEST_USER = "test_user"


def test_add_user(client):
    test_user_data = dict(password=TEST_PASS, username=TEST_USER)

    response = client.post(f"/add_user/{TEST_EMAIL}", data=test_user_data)
    assert str(response.data)


def test_cant_add_same_email_twice(client):
    first_user_data = dict(password=TEST_PASS, username="user_one")
    response = client.post(f"/add_user/{TEST_EMAIL}", data=first_user_data)
    assert str(response.data)

    second_user_data = dict(password=TEST_PASS, username="user_two")
    response = client.post(f"/add_user/{TEST_EMAIL}", data=second_user_data)
    assert response.status_code == 400
    data = json.loads(response.data)
    assert "There is already an account for this email" in data["message"]


# TODO: Implement these tests when username is implemented (currently the 'username' acts as the name/display name)
# def test_cant_add_same_username_twice(client):
#     first_user_data = dict(password=TEST_PASS, username="shared_username")
#     second_user_data = dict(password=TEST_PASS, username="shared_username")

#     response = client.post("/add_user/first@zeeguu.test", data=first_user_data)
#     assert response.status_code == 200

#     response = client.post("/add_user/second@zeeguu.test", data=second_user_data)
#     assert response.status_code == 400
#     data = json.loads(response.data)
#     assert "Username already in use" in data["message"]


# def test_create_user_returns_400_if_username_too_long(client):
#     form_data = dict(username="x" * 51, password=TEST_PASS, invite_code="test")
#     response = client.post("/add_user/longusername@zeeguu.test", data=form_data)
#     assert response.status_code == 400
#     data = json.loads(response.data)
#     assert "Username can be at most 50 characters" in data["message"]


def test_create_user_returns_400_if_password_too_short(client):
    form_data = dict(username="gigi", password="2sh", invite_code="test")
    response = client.post("/add_user/i@i.la", data=form_data)
    assert response.status_code == 400


def test_create_user_returns_400_if_password_absent(client):
    form_data = dict(username="gigi", invite_code="test")
    response = client.post("/add_user/i@i.la", data=form_data)
    assert response.status_code == 400


def test_create_user_returns_400_if_password_not_given(client):
    form_data = dict(username="gigi")
    response = client.post("/add_user/i@i.la", data=form_data)
    assert response.status_code == 400


def test_reset_password(client):
    _create_test_user(client)

    code = UniqueCode(TEST_EMAIL, UniqueCode.RESET)
    db.session.add(code)
    db.session.commit()

    # Store the code value before the object is detached
    code_value = code.code

    form_data = dict(code=code_value, password="updated")
    rv = client.post("/reset_password/" + TEST_EMAIL, data=form_data)
    assert rv.status_code == 200


def test_reset_password_can_use_new_password(client):
    _create_test_user(client)

    code = UniqueCode(TEST_EMAIL, UniqueCode.RESET)
    db.session.add(code)
    db.session.commit()

    # Store the code value before the object is detached
    code_value = code.code

    form_data = dict(code=code_value, password="updated")
    rv = client.post("/reset_password/" + TEST_EMAIL, data=form_data)
    assert rv.status_code == 200

    form_data = dict(password="updated")

    rv = client.post("/session/" + TEST_EMAIL, data=form_data)

    assert rv.status_code == 200


def test_reset_password_returns_400_invalid_code(client):
    _create_test_user(client)

    code = UniqueCode(TEST_EMAIL, UniqueCode.RESET)
    db.session.add(code)
    db.session.commit()

    # Store the code value before the object is detached
    code_value = code.code

    # invalid_code
    form_data = dict(code="thiswontwork", password="updated")
    rv = client.post("/reset_password/" + TEST_EMAIL, data=form_data)
    assert rv.status_code == 400

    # password too short
    form_data = dict(code=code_value, password="2sh")
    rv = client.post("/reset_password/" + TEST_EMAIL, data=form_data)
    assert rv.status_code == 400


# bcrypt takes at most 72 bytes; 40 Greek letters are 80. Over that used to be
# a 500 on reset and bcrypt's own wording at signup.
TOO_LONG = "α" * 40


def test_reset_password_refuses_a_too_long_password_with_a_400(client):
    _create_test_user(client)
    code = UniqueCode(TEST_EMAIL, UniqueCode.RESET)
    db.session.add(code)
    db.session.commit()

    rv = client.post("/reset_password/" + TEST_EMAIL, data=dict(code=code.code, password=TOO_LONG))

    assert rv.status_code == 400
    assert json.loads(rv.data)["message"] == "Password is too long"
    assert client.post("/session/" + TEST_EMAIL, data=dict(password=TEST_PASS)).status_code == 200


def test_create_user_refuses_a_too_long_password_in_words(client):
    form_data = dict(username="gigi", password=TOO_LONG)
    response = client.post("/add_user/i@i.la", data=form_data)
    assert response.status_code == 400
    assert json.loads(response.data)["message"] == "Password is too long"


def _create_test_user(client):
    test_user_data = dict(password=TEST_PASS, username=TEST_USER)

    _ = client.post(f"/add_user/{TEST_EMAIL}", data=test_user_data)
