"""JiraClient: what it sends besides the request, and what it makes of each kind of answer."""

import base64
import logging
from typing import Any

import httpx2
import pytest
from conftest import EMAIL, TOKEN, URL, Agent, Jira, agent_of, text_of
from mcp_plinth import APIError

from jira_mcp import JiraClient, Settings

ISSUE = "/rest/api/3/issue/X-1"
MYSELF = "/rest/api/3/myself"


@pytest.mark.parametrize("status", [303, 400, 401, 403, 404, 429, 500, 502])
@pytest.mark.parametrize(
    ("content", "body"),
    [
        pytest.param(
            b'{"errorMessages": ["no"], "errors": {"priority": "bad"}}',
            '{"errorMessages": ["no"], "errors": {"priority": "bad"}}',
            id="json",
        ),
        pytest.param(b"<h1>Bad gateway</h1>", "<h1>Bad gateway</h1>", id="html"),
        pytest.param(b"\xff\xfe no", "\ufffd\ufffd no", id="not-utf-8"),
        pytest.param(b"", "", id="empty"),
    ],
)
def test_a_refusal_has_all_that_jira_says(jira: Jira, status: int, content: bytes, body: str) -> None:
    jira.on("GET", ISSUE, lambda _: httpx2.Response(status, content=content))
    client = jira.client()

    with pytest.raises(APIError) as error:
        client.get(ISSUE, params={"fields": "summary"})
    with pytest.raises(APIError) as streamed, client.stream(ISSUE, params={}):
        pass

    assert str(error.value) == str(streamed.value) == f"API {status} GET {ISSUE}: {body}"


@pytest.mark.parametrize(
    ("answer", "got"),
    [
        (httpx2.Response(200, html="<title>Log in</title>"), "text/html.*Expecting value"),
        (httpx2.Response(204), "an empty answer"),
        (httpx2.Response(200, text="null"), "NoneType"),
        (httpx2.Response(200, json="X-1"), "str"),
        (httpx2.Response(200, json=[]), "list"),
    ],
    ids=["page", "empty", "null", "string", "array"],
)
def test_a_success_that_is_no_object_is_a_crash_and_not_a_result(
    jira: Jira, agent: Agent, answer: httpx2.Response, got: str
) -> None:
    jira.on("GET", ISSUE, answer)

    text = agent.crash("jira_read", "GetIssue", issue_key="X-1")

    assert f"API {answer.status_code} GET {ISSUE}: expected a JSON object, got " in text
    with pytest.raises(APIError, match=f"got {got}"):
        jira.client().get(ISSUE)


def test_jira_gets_the_basic_credential_and_has_a_time_limit(jira: Jira) -> None:
    jira.on("GET", ISSUE, {})
    jira.client(jira_url=f"{URL}/").get(ISSUE)

    [request] = jira.requests
    assert str(request.url) == f"{URL}{ISSUE}"
    expected = base64.b64encode(f"{EMAIL}:{TOKEN}".encode()).decode()
    assert request.headers["authorization"] == f"Basic {expected}"
    assert None not in request.extensions["timeout"].values()


def test_the_log_has_neither_the_query_nor_the_credential(
    jira: Jira, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="jira_mcp")
    jira.on("GET", ISSUE, lambda _: httpx2.Response(404))

    with pytest.raises(APIError):
        jira.client().get(ISSUE, params={"fields": "a-private-word"})

    [record] = [r for r in caplog.records if r.name == "jira_mcp.client"]
    assert record.levelno == logging.WARNING
    assert record.getMessage().startswith(f"GET {ISSUE} 404 ")
    assert "a-private-word" not in record.getMessage()
    assert "Basic" not in record.getMessage()


def test_check_names_what_is_not_set_and_shows_no_value() -> None:
    client = JiraClient(settings=Settings(jira_url=URL, jira_token=TOKEN))
    with pytest.raises(ValueError, match="^not set: JIRA_EMAIL$"):
        client.check()
    with pytest.raises(ValueError, match="^not set: JIRA_URL, JIRA_EMAIL, JIRA_TOKEN$"):
        JiraClient(settings=Settings()).check()


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        (httpx2.Response(401, text="Client must be authenticated"), "must be authenticated"),
        (httpx2.Response(200, json={"displayName": "Jane"}), "no accountId"),
        (httpx2.Response(200, json={"accountId": None}), "no accountId"),
        (httpx2.Response(200, html="<title>Log in</title>"), "expected a JSON object"),
    ],
)
def test_check_fails_if_jira_does_not_know_the_account(
    jira: Jira, answer: httpx2.Response, why: str
) -> None:
    jira.on("GET", MYSELF, answer)
    with pytest.raises(APIError, match=why):
        jira.client().check()


def test_the_version_tool_tells_no_more_of_the_user_than_the_name(jira: Jira, agent: Agent) -> None:
    me: dict[str, Any] = {"accountId": "a-1", "displayName": "Jane Doe", "emailAddress": EMAIL}
    jira.on("GET", MYSELF, me)

    text = text_of(agent.tool("jira_version"))

    assert text.endswith('"service":{"status":"ok","user":"Jane Doe"}}')
    assert text.startswith('{"mcp":"')


def test_the_version_tool_checks_anew_and_explains_a_failure(jira: Jira) -> None:
    jira.on("GET", MYSELF, {"accountId": "a-1", "displayName": "Jane Doe"})
    with agent_of(jira.client()) as agent:
        assert not agent.tool("jira_version").is_error
        jira.on("GET", MYSELF, httpx2.Response(401, text="Client must be authenticated"))
        failed = agent.tool("jira_version")

    assert failed.is_error
    assert text_of(failed) == f"API 401 GET {MYSELF}: Client must be authenticated"


def test_a_negative_brief_limit_is_no_setting() -> None:
    with pytest.raises(ValueError, match="greater than or equal to 0"):
        Settings(mcp_jira_brief_max=-1)
