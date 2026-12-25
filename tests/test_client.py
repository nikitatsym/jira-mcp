"""JiraClient turns every HTTP refusal into an APIError, whatever the body is."""

from __future__ import annotations

import httpx
import pytest

from jira_mcp.client import APIError, JiraClient


@pytest.mark.parametrize("method", ["get", "get_raw"])
@pytest.mark.parametrize(
    ("content", "body"),
    [
        pytest.param(b'{"errorMessages": ["no"]}', {"errorMessages": ["no"]}, id="json"),
        pytest.param(b"<h1>Bad gateway</h1>", "<h1>Bad gateway</h1>", id="html"),
        pytest.param(b"\xff\xfe no", "\ufffd\ufffd no", id="not-utf-8"),
        pytest.param(b"", "", id="empty"),
    ],
)
def test_refusal_carries_the_body(mock_jira, method, content, body):
    mock_jira.handler(lambda _request: httpx.Response(502, content=content))

    with pytest.raises(APIError) as exc:
        getattr(JiraClient(), method)("/rest/api/3/issue/X-1")

    assert (exc.value.status, exc.value.method, exc.value.body) == (502, "GET", body)


def test_refusal_of_the_download_host_is_an_api_error(mock_jira, monkeypatch):
    mock_jira.handler(
        lambda _request: httpx.Response(303, headers={"location": "https://cdn.example/f?sig=1"})
    )

    def cdn(url, **_kwargs):
        return httpx.Response(403, text="expired", request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", cdn)

    with pytest.raises(APIError) as exc:
        JiraClient().get_raw("/rest/api/3/attachment/content/1")

    assert (exc.value.status, exc.value.body) == (403, "expired")


def test_broken_json_of_a_success_is_not_taken_for_data(mock_jira):
    mock_jira.handler(lambda _request: httpx.Response(200, content=b"<html>login</html>"))

    with pytest.raises(ValueError):
        JiraClient().get("/rest/api/3/myself")
