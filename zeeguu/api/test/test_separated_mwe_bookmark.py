"""A separated MWE lookup is saved, so the reader can restore it (#769)."""
from unittest.mock import patch

from fixtures import (
    logged_in_client as client,
    add_context_types,
    add_source_types,
    create_and_get_article,
)
from zeeguu.core.bookmark_quality.fit_for_study import fit_for_study, unfit_reason
from zeeguu.core.model import Bookmark
from zeeguu.core.model.context_identifier import ContextIdentifier
from zeeguu.core.model.context_type import ContextType
from zeeguu.core.model.study_choice import UnfitReason


def test_a_separated_mwe_lookup_is_saved_but_not_studied(client):
    add_context_types()
    add_source_types()
    article = create_and_get_article(client)
    context_i = ContextIdentifier(ContextType.ARTICLE_TITLE, None, article["id"])
    with patch(
        "zeeguu.api.endpoints.translation.get_best_translation",
        return_value={"translation": "calls", "source": "DeepL", "likelihood": 90},
    ):
        result = client.post(
            "/get_one_translation/de/en",
            json={
                "word": "ruft an",
                "context": "Er ruft seine Mutter an",
                "source_id": article["source_id"],
                "context_identifier": context_i.as_dictionary(),
                "is_mwe_expression": True,
                "is_separated_mwe": True,
                "full_sentence_context": "Er ruft seine Mutter an",
                "token_i": 1,
                "mwe_partner_token_i": 4,
            },
        )

    bookmark = Bookmark.find(result["bookmark_id"])
    assert bookmark.mwe_partner_token_i == 4
    # Exercises still assume a contiguous span, so it stays out of study
    assert unfit_reason(bookmark.user_word) == UnfitReason.SEPARATED_MWE
    assert not fit_for_study(bookmark.user_word)
