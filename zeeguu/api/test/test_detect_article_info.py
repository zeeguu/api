import pytest

from fixtures import logged_in_client as client
from zeeguu.core.content_retriever.crawler_exceptions import (
    FailedToParseWithReadabilityServer,
)


@pytest.mark.parametrize(
    "failure, reported",
    [
        (FailedToParseWithReadabilityServer("timeout"), False),  # the page's fault
        (NameError("a bug of ours"), True),
    ],
)
def test_failure_is_a_422_and_only_our_bugs_reach_sentry(client, monkeypatch, failure, reported):
    import zeeguu.core.content_retriever as content_retriever
    import zeeguu.logging

    def fail(url, html_content=None):
        raise failure

    sent = []
    monkeypatch.setattr(content_retriever, "readability_download_and_parse", fail)
    monkeypatch.setattr(zeeguu.logging, "print_and_log_to_sentry", sent.append)

    response = client.response_from_post(
        "/detect_article_info", data=dict(url="https://example.com/a")
    )

    assert response.status_code == 422
    assert (sent == [failure]) == reported
