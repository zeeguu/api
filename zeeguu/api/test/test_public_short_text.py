"""Sharing a short text by link, zeeguu.org/text/<code>: readable by others only
through a link its learner made, and only until they remove the text."""

import json
from unittest.mock import patch

import pytest

from fixtures import LoggedInClient, add_context_types, add_source_types
from fixtures import logged_in_client as client
from zeeguu.core.model import PublicTranslation, ShortText, UserActivityData

MESSAGE = "Das Training fällt aus. Wir sehen uns am Samstag."


@pytest.fixture(autouse=True)
def _types(app):
    with app.app_context():
        add_source_types()
        add_context_types()


@pytest.fixture
def text_id(client):
    return _add(client, MESSAGE)


@pytest.fixture
def link(client, text_id):
    return client.post(f"/short_texts/{text_id}/link")["code"]


@pytest.fixture
def other(client, app):
    return LoggedInClient(app.test_client(), email="other@mir.lu", username="other")


@pytest.fixture
def fake_translator():
    with patch("zeeguu.api.endpoints.public_article.IS_DEV_SKIP_TRANSLATION", False), patch(
        "zeeguu.api.endpoints.public_article.get_best_translation",
        side_effect=lambda word, *a, **k: {"translation": f"<{word}>", "source": "Test"},
    ) as translator:
        yield translator


def _add(client, text, **extra):
    return client.response_from_post("/short_texts", data=dict(text=text, **extra)).json["id"]


def _forget(client, text_id):
    return client.client.delete(client.append_session(f"/short_texts/{text_id}"))


def _anon_get(client, link):
    """GET without the session the LoggedInClient helper would append."""
    return client.client.get(f"/public_short_text/{link}")


def _translate(client, link, to="en", **changes):
    position = dict(part="text", paragraph_i=0, sent_i=0, token_i=1, total_tokens=1)
    return client.client.post(f"/public_translate_short_text/{link}/{to}", json={**position, **changes})


def test_the_link_is_made_once(client, text_id, link):
    assert len(link) == 10 and link.isalnum()
    assert client.post(f"/short_texts/{text_id}/link")["code"] == link
    assert UserActivityData.query.filter_by(event="SHORT_TEXT_SHARED").count() == 1


def test_only_a_learner_who_has_the_text_can_make_a_link(client, text_id, other):
    assert other.response_from_post(f"/short_texts/{text_id}/link").status_code == 404
    assert client.client.post(f"/short_texts/{text_id}/link").status_code == 401


def test_the_text_opens_without_an_account_and_says_nothing_about_the_sharer(client, link):
    response = _anon_get(client, link)
    assert response.status_code == 200
    assert set(response.json) == {"language", "part", "tokenized_paragraphs"}
    assert response.json["language"] == "de"
    words = [t["text"] for par in response.json["tokenized_paragraphs"] for sent in par for t in sent]
    assert "Training" in words


def test_unknown_codes_and_numeric_ids_open_nothing(client, text_id, link):
    for bad in ("wrongCode1", text_id):
        assert _anon_get(client, bad).status_code == 404
        assert _translate(client, bad).status_code == 404


def test_translates_the_word_at_a_position_once(client, link, fake_translator):
    first, second = _translate(client, link), _translate(client, link)
    assert first.json["translation"] == "<Training>"
    assert second.json == first.json
    assert fake_translator.call_count == 1


@pytest.mark.parametrize(
    "changes", [{"part": "title"}, {"token_i": 999}, {"total_tokens": 50}, {"sent_i": "0"}, {"part": None}]
)
def test_rejects_positions_that_are_not_in_the_text(client, link, fake_translator, changes):
    assert _translate(client, link, **changes).status_code == 400
    assert fake_translator.call_count == 0


def test_does_not_translate_into_the_texts_own_language(client, link):
    assert _translate(client, link, to="de").status_code == 404


def test_removing_the_text_ends_the_link_and_the_kept_translations(client, text_id, link, fake_translator):
    _translate(client, link)
    assert PublicTranslation.query.filter_by(short_text_id=text_id).count() == 1

    assert _forget(client, text_id).status_code == 200

    assert _anon_get(client, link).status_code == 404
    assert ShortText.find_by_id(text_id) is None
    assert PublicTranslation.query.count() == 0


def test_each_learners_link_is_their_own(client, text_id, link, other):
    _add(other, MESSAGE)
    others_link = other.post(f"/short_texts/{text_id}/link")["code"]
    assert others_link != link

    _forget(client, text_id)

    assert _anon_get(client, link).status_code == 404
    assert _anon_get(client, others_link).status_code == 200


def test_correcting_the_language_keeps_the_link(client, text_id, link):
    corrected = _add(client, MESSAGE, language="nl", instead_of=text_id)

    assert _anon_get(client, link).json["language"] == "nl"
    assert client.post(f"/short_texts/{corrected}/link")["code"] == link


def test_opening_a_link_with_an_account_keeps_the_text(client, text_id, link, other):
    assert client.client.post(f"/short_text_from_link/{link}").status_code == 401

    for _ in range(2):  # opening it again doesn't add it again
        assert other.post(f"/short_text_from_link/{link}") == {"id": text_id}

    assert [t["id"] for t in other.get("/short_texts")] == [text_id]
    added = [e for e in UserActivityData.query.filter_by(event="SHORT_TEXT_ADDED") if "from_link" in e.extra_data]
    assert len(added) == 1
    assert json.loads(added[0].extra_data)["from_link"] is True


def test_an_unknown_link_adds_nothing(client):
    assert client.response_from_post("/short_text_from_link/wrongCode1").status_code == 404
    assert client.get("/short_texts") == []


def _preview(client, link):
    return client.client.get(f"/shared_text_preview/{link}")


def test_the_preview_is_the_text(client, link):
    html = _preview(client, link).data.decode()
    assert f'<meta property="og:title" content="{MESSAGE}">' in html
    assert '<meta property="og:description" content="Tap for the interactive text">' in html
    assert f'<meta property="og:url" content="https://zeeguu.org/text/{link}">' in html
    assert "og:image" not in html


def test_the_preview_of_a_long_text_is_cut_at_a_word_and_escaped(client):
    text_id = _add(client, "<b>Achtung</b>\n" + "Training " * 60)
    link = client.post(f"/short_texts/{text_id}/link")["code"]
    html = _preview(client, link).data.decode()
    assert 'content="&lt;b&gt;Achtung&lt;/b&gt; Training Training' in html
    assert 'Training…">' in html
    assert "Tap for the full interactive text" in html


def test_there_is_no_preview_once_the_text_is_removed(client, text_id, link):
    assert _preview(client, link).headers["Cache-Control"] == "no-store"
    assert _preview(client, link).headers["X-Robots-Tag"] == "noindex"
    _forget(client, text_id)
    response = _preview(client, link)
    assert response.status_code == 404 and "Training" not in response.data.decode()


def test_deleting_the_account_ends_the_link(client, text_id, link):
    from zeeguu.core.account_management.user_account_deletion import delete_user_account
    from zeeguu.core.model import User
    from zeeguu.core.model.db import db

    delete_user_account(db.session, User.find(client.email))

    assert _anon_get(client, link).status_code == 404
    assert ShortText.find_by_id(text_id) is None


def _merge(source, target):
    from zeeguu.core.account_management.user_account_merge import merge_users
    from zeeguu.core.model import User
    from zeeguu.core.model.db import db

    merge_users(User.find(source.email), User.find(target.email), log=lambda *a: None)
    db.session.commit()


def test_after_a_merge_removing_the_text_ends_the_link(client, text_id, link, other):
    _add(other, MESSAGE)  # both accounts have it
    _merge(client, other)

    assert _anon_get(client, link).status_code == 200
    _forget(other, text_id)
    assert _anon_get(client, link).status_code == 404


def test_a_merge_leaves_no_link_nobody_can_end(client, text_id, link, other):
    _add(other, MESSAGE)
    others_link = other.post(f"/short_texts/{text_id}/link")["code"]
    _merge(client, other)

    assert _anon_get(client, link).status_code == 404
    assert _anon_get(client, others_link).status_code == 200


def test_new_tokens_drop_the_translations_kept_by_position(client, text_id, link, fake_translator):
    from zeeguu.core.model import Language
    from zeeguu.core.model.db import db
    from zeeguu.core.tokenization.retokenize import clear_rebuildable

    _translate(client, link)
    clear_rebuildable(db.session, Language.find("de"))
    assert PublicTranslation.query.count() == 0
