"""The <brief> limit belongs to the instance that serves the call, not to the process."""

import httpx2
import pytest
from conftest import Jira, agent_of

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
