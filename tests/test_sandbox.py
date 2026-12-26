"""The integration tests leave nothing in the sandbox, whatever fails in them."""

import httpx2
import pytest
from conftest import EMAIL, TOKEN, URL, Answer, Jira, agent_of, lost
from mcp_plinth import APIError
from sandbox import SandboxClient

from jira_mcp import Settings

ISSUE = {"project_key": "SBX", "issue_type": "Task", "summary": "s"}


def _client(jira: Jira) -> SandboxClient:
    settings = Settings(jira_url=URL, jira_email=EMAIL, jira_token=TOKEN)
    return SandboxClient(settings=settings, transport=httpx2.MockTransport(jira.respond))


@pytest.mark.parametrize(
    "check",
    [
        pytest.param(httpx2.Response(403, text="no"), id="refused"),
        pytest.param(httpx2.Response(502, text="bad gateway"), id="gateway"),
        pytest.param(httpx2.Response(200, text="{"), id="broken-json"),
        pytest.param({"fields": {}}, id="field-dropped"),
        pytest.param(lost(httpx2.ReadError, "connection lost"), id="no-answer"),
    ],
)
def test_an_issue_is_deleted_though_the_check_after_its_creation_fails(
    jira: Jira, check: Answer
) -> None:
    jira.on("POST", "/rest/api/3/issue", httpx2.Response(201, json={"key": "SBX-1"}))
    jira.on("GET", "/rest/api/3/issue/SBX-1", check)
    jira.on("DELETE", "/rest/api/3/issue/SBX-1", httpx2.Response(204))
    client = _client(jira)
    with agent_of(client) as agent:
        failed = agent.tool("jira_write", {"operation": "CreateIssue", "params": ISSUE})
    assert failed.is_error

    client.delete_created()

    assert jira.calls[-1] == ("DELETE", "/rest/api/3/issue/SBX-1")


def test_issues_that_cannot_be_deleted_are_named_and_do_not_keep_the_others(jira: Jira) -> None:
    keys = [f"SBX-{number}" for number in range(1, 5)]
    left = iter(keys)
    jira.on("POST", "/rest/api/3/issue", lambda _: httpx2.Response(201, json={"key": next(left)}))
    for key in keys:
        jira.on("DELETE", f"/rest/api/3/issue/{key}", httpx2.Response(204))
    jira.on("DELETE", "/rest/api/3/issue/SBX-2", httpx2.Response(403, text="not allowed"))
    jira.on("DELETE", "/rest/api/3/issue/SBX-3", lost(httpx2.ConnectError, "refused"))
    client = _client(jira)
    for _ in keys:
        client.post_object("/rest/api/3/issue", json={})

    with pytest.raises(APIError, match="/rest/api/3/issue/SBX-2: not allowed") as error:
        client.delete_created()

    other = error.value.__context__
    assert isinstance(other, httpx2.ConnectError)
    assert other.request.url.path == "/rest/api/3/issue/SBX-3"
    deleted = {path for method, path in jira.calls if method == "DELETE"}
    assert deleted == {f"/rest/api/3/issue/{key}" for key in keys}
