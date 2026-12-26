"""The server against a sandbox in Jira Cloud, through MCP: see README, Development.

Without a sandbox they fail before the first request.
"""

import hashlib
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import bootstrap
import pytest
from conftest import STARTED_WITH, Agent, agent_of
from sandbox import SandboxClient

pytestmark = pytest.mark.integration

RUN = f"jira-mcp test {uuid.uuid4()}"
"""In the summary of every issue: if a key is lost, this tells our issues from those of others."""


@pytest.fixture(scope="module")
def env() -> dict[str, str]:
    return bootstrap.sandbox_env(STARTED_WITH)


@pytest.fixture
def agent(env: dict[str, str]) -> Iterator[Agent]:
    """An agent of the sandbox; its issues are deleted after the session has ended."""
    client = SandboxClient(settings=bootstrap.sandbox_settings(env))
    try:
        with agent_of(client) as calls:
            yield calls
    finally:
        client.delete_created()


@pytest.fixture
def new_issue(agent: Agent, env: dict[str, str]) -> Callable[..., str]:
    def create(summary: str, **fields: Any) -> str:
        project = {"project_key": env["JIRA_TEST_PROJECT"], "issue_type": "Task"}
        issue = agent.call(
            "jira_write", "CreateIssue", **project, summary=f"{RUN}: {summary}", **fields
        )
        key: str = issue["key"]
        return key

    return create


@pytest.fixture
def issue(new_issue: Callable[..., str]) -> str:
    description = "<brief>integration smoke</brief>\n\nDeleted when the test ends."
    return new_issue("smoke", description=description, labels=["integration", "auto"])


def _field(agent: Agent, key: str, name: str) -> Any:
    return agent.call("jira_read", "GetIssue", issue_key=key, fields=name)["fields"][name]


def test_create_with_rich_params(agent: Agent, new_issue: Callable[..., str]) -> None:
    key = new_issue(
        "rich params",
        description="<brief>rich</brief>",
        labels=["a", "b"],
        due_date="2027-01-15",
        environment="staging",
    )
    assert _field(agent, key, "duedate") == "2027-01-15"


def test_update(agent: Agent, issue: str) -> None:
    summary = f"{RUN}: updated"
    answer = agent.call("jira_write", "UpdateIssue", issue_key=issue, summary=summary, labels=["updated"])
    assert answer == {"key": issue, "matched": ["summary", "labels"], "not_compared": []}
    assert _field(agent, issue, "summary") == summary
    assert _field(agent, issue, "labels") == ["updated"]


def test_due_date_is_set_and_cleared(agent: Agent, issue: str) -> None:
    for due_date in ("2027-01-15", None):
        agent.call("jira_write", "UpdateIssue", issue_key=issue, due_date=due_date)
        assert _field(agent, issue, "duedate") == due_date


def test_assign_self_then_unassign(agent: Agent, issue: str) -> None:
    me = agent.call("jira_read", "GetMyself")["accountId"]
    agent.call("jira_execute", "AssignIssue", issue_key=issue, account_id=me)
    assert _field(agent, issue, "assignee")["accountId"] == me
    agent.call("jira_execute", "UnassignIssue", issue_key=issue)
    assert _field(agent, issue, "assignee") is None


def test_comment_round_trip(agent: Agent, issue: str) -> None:
    added = agent.call("jira_write", "AddComment", issue_key=issue, body="integration comment")
    [comment] = agent.call("jira_read", "GetIssueComments", issue_key=issue)["comments"]
    assert (comment["id"], comment["body"]) == (added["id"], "integration comment")


def test_transition_changes_the_status(agent: Agent, issue: str) -> None:
    before = _field(agent, issue, "status")["id"]
    offered = agent.call("jira_read", "GetIssueTransitions", issue_key=issue)["transitions"]
    onward = [t for t in offered if t["to"]["id"] != before]
    assert onward, "the sandbox workflow must offer a transition to another status"

    agent.call(
        "jira_execute", "TransitionIssue", issue_key=issue, transition_id=onward[0]["id"]
    )

    assert _field(agent, issue, "status")["id"] == onward[0]["to"]["id"]


def test_priority_change_is_applied(agent: Agent, issue: str) -> None:
    details = agent.call(
        "jira_read", "GetIssue", issue_key=issue, fields="priority", expand="editmeta"
    )
    editable = details["editmeta"]["fields"]
    assert "priority" in editable, "the sandbox edit screen must have the priority field"
    current = details["fields"]["priority"]["id"]
    others = [p for p in editable["priority"]["allowedValues"] if p["id"] != current]
    assert others, "the sandbox project must allow more than one priority"

    agent.call("jira_write", "UpdateIssue", issue_key=issue, priority=others[0]["name"])

    assert _field(agent, issue, "priority")["id"] == others[0]["id"]


def test_attachment_upload_download_delete(agent: Agent, issue: str, tmp_path: Path) -> None:
    payload = bytes(range(256)) * 3
    source = tmp_path / "report 1.bin"
    source.write_bytes(payload)
    file = {"file": source.as_uri()}

    [uploaded] = agent.call("jira_write", "UploadAttachment", issue_key=issue, attachment=file)
    [listed] = agent.call("jira_read", "ListAttachments", issue_key=issue)
    assert (listed["id"], listed["filename"]) == (uploaded["id"], "report 1.bin")

    answer = agent.call("jira_read", "DownloadAttachment", attachment_id=listed["id"])
    assert Path.from_uri(answer["file"]).read_bytes() == payload
    assert answer["sha256"] == hashlib.sha256(payload).hexdigest()

    agent.call("jira_delete", "DeleteAttachment", attachment_id=listed["id"])
    assert agent.call("jira_read", "ListAttachments", issue_key=issue) == []


def test_a_link_has_the_direction_that_the_help_tells(
    agent: Agent, new_issue: Callable[..., str]
) -> None:
    blocker, blocked = new_issue("blocker"), new_issue("blocked")

    agent.call(
        "jira_write", "CreateIssueLink", type="Blocks", inward_issue=blocker, outward_issue=blocked
    )
    # Not by the phrase: each Jira may have its own.
    [link] = agent.call("jira_read", "ListIssueLinks", issue_key=blocker)
    assert (link["direction"], link["other_key"]) == ("outward", blocked)
    [seen] = agent.call("jira_read", "ListIssueLinks", issue_key=blocked)
    assert (seen["direction"], seen["other_key"]) == ("inward", blocker)
    assert seen["id"] == link["id"]

    agent.call("jira_delete", "DeleteIssueLink", link_id=link["id"])
    assert agent.call("jira_read", "ListIssueLinks", issue_key=blocker) == []
