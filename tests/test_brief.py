"""The <brief> of a description: each instance has a limit of its own, and lists show the summary."""

from typing import Any

import httpx2
import pytest
from conftest import Agent, Jira, agent_of
from test_create_issue import adf

ISSUE = "/rest/api/3/issue/X-1"
EIGHT = "<brief>eight ch</brief>"

writes = pytest.mark.parametrize(
    ("operation", "params"),
    [
        ("CreateIssue", {"project_key": "X", "issue_type": "Task", "summary": "s"}),
        ("UpdateIssue", {"issue_key": "X-1", "summary": "s"}),
    ],
)


@pytest.fixture
def accepting(jira: Jira) -> Jira:
    issue = {"key": "X-1", "fields": {"summary": "s", "description": {}}}
    jira.on("POST", "/rest/api/3/issue", httpx2.Response(201, json={"key": "X-1"}))
    jira.on("GET", ISSUE, issue)
    jira.on("PUT", ISSUE, issue)
    return jira


@writes
def test_each_instance_applies_its_own_limit(
    accepting: Jira, operation: str, params: dict[str, str]
) -> None:
    strict = accepting.client(mcp_jira_brief_max=5)
    lax = accepting.client(mcp_jira_brief_max=8, jira_url="https://lax.example")
    with agent_of(strict) as one, agent_of(lax) as two:
        text = one.refusal("jira_write", operation, **params, description=EIGHT)
        assert "the <brief> has 8 characters, and this server takes 5" in text
        assert accepting.requests == []

        two.call("jira_write", operation, **params, description=EIGHT)
        assert {request.url.host for request in accepting.requests} == {"lax.example"}


@writes
@pytest.mark.parametrize(
    "description", ["no tag", "", "<brief>not closed", "<brief></brief>", "<brief> \n </brief> text"]
)
def test_a_description_without_a_brief_is_refused_unless_the_limit_is_0(
    accepting: Jira, operation: str, params: dict[str, str], description: str
) -> None:
    with agent_of(accepting.client(mcp_jira_brief_max=7)) as agent:
        text = agent.refusal("jira_write", operation, **params, description=description)
        assert "needs a <brief>one-line summary</brief> of at most 7 characters" in text
        agent.call("jira_write", operation, **params)
    sent = accepting.sent("POST") + accepting.sent("PUT")
    assert [body["fields"].keys() & {"description"} for body in sent] == [set()]

    with agent_of(accepting.client(mcp_jira_brief_max=0)) as agent:
        agent.call("jira_write", operation, **params, description=description)


LISTS = {
    "SearchIssues": ("/rest/api/3/search/jql", {"jql": "project = X"}),
    "GetSprintIssues": ("/rest/agile/1.0/sprint/4/issue", {"sprint_id": 4}),
    "GetBoardBacklog": ("/rest/agile/1.0/board/5/backlog", {"board_id": 5}),
}


def _pieces(*texts: str) -> dict[str, Any]:
    """A paragraph as Jira keeps it if parts of it look different."""
    nodes = [{"type": "text", "text": text, "marks": [{"type": "strong"}]} for text in texts]
    return {"type": "paragraph", "content": nodes}


@pytest.mark.parametrize("operation", LISTS)
@pytest.mark.parametrize(
    ("description", "brief"),
    [
        (adf("Before <brief>Login fails</brief> after"), "Login fails"),
        ({"type": "doc", "content": [_pieces("<bri", "ef>Login ", "fails", "</brief>"), _pieces("x")]}, "Login fails"),
        ({"type": "doc", "content": [_pieces("<brief>"), _pieces("Login"), _pieces("fails</brief>")]}, "Login fails"),
        # The API for boards shows a description as a text.
        ("<brief>Login\nfails</brief>\n\nSteps", "Login fails"),
        (adf("written by a person"), None),
        (adf("<brief> </brief>"), None),
        (adf(""), None),
        (None, None),
    ],
    ids=["one-piece", "pieces", "paragraphs", "text", "no-tag", "empty-tag", "empty", "null"],
)
def test_a_list_shows_the_brief_instead_of_the_description(
    jira: Jira, agent: Agent, operation: str, description: Any, brief: str | None
) -> None:
    path, params = LISTS[operation]
    jira.on("GET", path, {"issues": [{"key": "X-1", "fields": {"summary": "s", "description": description}}]})

    [row] = agent.call("jira_read", operation, **params)["issues"]

    assert row == {"key": "X-1", "summary": "s"} | ({} if brief is None else {"brief": brief})
    assert "description" in jira.requests[0].url.params["fields"].split(",")


def test_named_fields_come_without_a_brief(jira: Jira, agent: Agent) -> None:
    issue = {"key": "X-1", "fields": {"description": adf("<brief>Login fails</brief>")}}
    jira.on("GET", "/rest/api/3/search/jql", {"issues": [issue]})
    answer = agent.call("jira_read", "SearchIssues", jql="project = X", fields="description")
    assert answer == {"issues": [issue]}
