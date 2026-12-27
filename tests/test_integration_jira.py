"""The server against a sandbox in Jira Cloud, through MCP: see README, Development.

Without a sandbox they fail before the first request.
"""

import hashlib
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import bootstrap
import pytest
from conftest import STARTED_WITH, Agent, agent_of
from sandbox import ISSUES, SandboxClient

pytestmark = pytest.mark.integration

RUN = f"jira-mcp test {uuid.uuid4()}"
"""In the summary of every issue: if a key is lost, this tells our issues from those of others."""


@pytest.fixture(scope="module")
def env() -> dict[str, str]:
    return bootstrap.sandbox_env(STARTED_WITH)


@pytest.fixture
def client(env: dict[str, str]) -> Iterator[SandboxClient]:
    """For what the server does not offer; the issues of the test are deleted at its end."""
    client = SandboxClient(settings=bootstrap.sandbox_settings(env))
    try:
        yield client
    finally:
        client.delete_created()


@pytest.fixture
def agent(client: SandboxClient) -> Iterator[Agent]:
    with agent_of(client) as calls:
        yield calls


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


def test_texts_are_cleared(agent: Agent, new_issue: Callable[..., str]) -> None:
    key = new_issue("texts", description="<brief>text</brief>", environment="staging")
    cleared = {"description": None, "environment": None}
    answer = agent.call("jira_write", "UpdateIssue", issue_key=key, **cleared)
    assert answer == {"key": key, "matched": ["description", "environment"], "not_compared": []}


def _document(*pieces: tuple[str, bool]) -> dict[str, Any]:
    texts = [
        {"type": "text", "text": text, **({"marks": [{"type": "strong"}]} if bold else {})}
        for text, bold in pieces
    ]
    return {"version": 1, "type": "doc", "content": [{"type": "paragraph", "content": texts}]}


def test_every_list_shows_the_brief_as_plain_text(
    agent: Agent, client: SandboxClient, env: dict[str, str], new_issue: Callable[..., str]
) -> None:
    project = env["JIRA_TEST_PROJECT"]
    [board, *_] = [
        board
        for board in agent.call("jira_read", "ListBoards", project_key=project)["values"]
        if board["type"] == "scrum"
    ]
    sprints = agent.call("jira_read", "ListSprints", board_id=board["id"], state="active,future")
    sprint = sprints["values"][0]["id"]
    [field] = [f["id"] for f in agent.call("jira_read", "ListFields") if f["name"] == "Sprint"]

    def three(**where: Any) -> dict[str, str | None]:
        """The keys of an issue with a brief, of one partly bold and of one without the tag."""
        plain = new_issue("plain", description="<brief>Login fails</brief>\nMore.", **where)
        bold, none = new_issue("bold", **where), new_issue("none", **where)
        pieces = ("<brief>Login ", False), ("fails", True), (" after a reset</brief>", False)
        for key, document in ((bold, _document(*pieces)), (none, _document(("no tag", False)))):
            fields = {"description": document}
            client.put(f"{ISSUES}/{key}", json={"fields": fields}, look="")
        return {plain: "Login fails", bold: "Login fails after a reset", none: None}

    in_backlog, in_sprint = three(), three(custom_fields={field: sprint})

    def briefs(operation: str, among: dict[str, str | None], **params: Any) -> dict[str, str | None]:
        # Jira lists a new issue only after a while.
        until = time.monotonic() + 60
        while True:
            rows = agent.call("jira_read", operation, limit=100, **params)["issues"]
            assert not any("description" in row for row in rows)
            found = {row["key"]: row["brief"] for row in rows if row["key"] in among}
            if found == among or time.monotonic() > until:
                return found
            time.sleep(1)

    assert briefs("GetBoardBacklog", in_backlog, board_id=board["id"]) == in_backlog
    assert briefs("GetSprintIssues", in_sprint, sprint_id=sprint) == in_sprint

    both = in_backlog | in_sprint
    assert briefs("SearchIssues", both, jql=f"key in ({', '.join(both)})") == both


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


def test_an_edit_keeps_who_may_read_a_comment(
    agent: Agent, client: SandboxClient, issue: str
) -> None:
    only = {"type": "role", "value": "Administrators"}
    comment = agent.call("jira_write", "AddComment", issue_key=issue, body="one", visibility=only)
    reply = client.post_object(
        f"{ISSUES}/{issue}/comment",
        json={"body": _document(("reply", False)), "parentId": comment["id"], "visibility": only},
        look="",
    )
    for changed in (comment, reply):
        params = {"issue_key": issue, "comment_id": changed["id"], "body": "two"}
        agent.call("jira_write", "UpdateComment", **params)

    shown = agent.call("jira_read", "GetIssueComments", issue_key=issue)["comments"]
    assert [(row["id"], row["body"]) for row in shown] == [(comment["id"], "two"), (reply["id"], "two")]
    assert all(row["visibility"].items() >= only.items() for row in shown)


def test_a_worklog_is_shown_as_it_was_added(agent: Agent, new_issue: Callable[..., str]) -> None:
    key = new_issue("worklog", custom_fields={"timetracking": {"originalEstimate": "4h"}})
    only = {"type": "role", "value": "Administrators"}
    params = {"time_spent": "1h 30m", "started": "2026-06-08T10:00:00+02:00", "visibility": only}
    added = agent.call("jira_write", "AddWorklog", issue_key=key, **params)

    [worklog] = _field(agent, key, "worklog")["worklogs"]
    assert (worklog["id"], worklog["timeSpentSeconds"]) == (added["id"], 5400)
    started = datetime.strptime(worklog["started"], "%Y-%m-%dT%H:%M:%S.%f%z")
    assert started == datetime.fromisoformat(params["started"])
    assert worklog["visibility"].items() >= only.items()
    assert _field(agent, key, "timetracking")["remainingEstimateSeconds"] == 9000

    agent.call("jira_delete", "DeleteWorklog", issue_key=key, worklog_id=added["id"])
    assert _field(agent, key, "timetracking")["remainingEstimateSeconds"] == 14400

    added = agent.call("jira_write", "AddWorklog", issue_key=key, time_spent_seconds=3660)
    [worklog] = _field(agent, key, "worklog")["worklogs"]
    assert (worklog["id"], worklog["timeSpentSeconds"]) == (added["id"], 3660)
    assert _field(agent, key, "timetracking")["remainingEstimateSeconds"] == 10740


def _onward(agent: Agent, key: str, *, screen: bool) -> dict[str, Any]:
    before = _field(agent, key, "status")["id"]
    offered = agent.call("jira_read", "GetIssueTransitions", issue_key=key)["transitions"]
    found = [t for t in offered if t["to"]["id"] != before and t["hasScreen"] == screen]
    assert found, f"the sandbox workflow must offer a transition to another status, {screen=}"
    onward: dict[str, Any] = found[0]
    return onward


def test_a_comment_and_a_resolution_go_along_with_a_transition_that_has_a_screen(
    agent: Agent, client: SandboxClient, issue: str
) -> None:
    onward = _onward(agent, issue, screen=True)
    [shown] = client.get(
        f"{ISSUES}/{issue}/transitions",
        params={"transitionId": onward["id"], "expand": "transitions.fields"},
    )["transitions"]
    assert "resolution" in shown["fields"], "the screen of the transition must have the resolution"
    resolution = shown["fields"]["resolution"]["allowedValues"][-1]["name"]
    text = "moved\n\nby a test"
    # One with the same text from before must not pass for the new one.
    old = agent.call("jira_write", "AddComment", issue_key=issue, body=text)

    params = {"transition_id": onward["id"], "comment": text, "resolution": resolution}
    agent.call("jira_execute", "TransitionIssue", issue_key=issue, **params)

    assert _field(agent, issue, "status")["id"] == onward["to"]["id"]
    assert _field(agent, issue, "resolution")["name"] == resolution
    first, second = agent.call("jira_read", "GetIssueComments", issue_key=issue)["comments"]
    assert first["id"] == old["id"] != second["id"]
    assert first["body"] == second["body"] == text


def test_a_comment_on_a_transition_without_a_screen_is_refused(agent: Agent, issue: str) -> None:
    onward = _onward(agent, issue, screen=False)
    before = _field(agent, issue, "status")["id"]
    params = {"issue_key": issue, "transition_id": onward["id"], "comment": "moved"}

    text = agent.refusal("jira_execute", "TransitionIssue", **params)

    assert "Jira does not show a screen for the transition" in text
    assert _field(agent, issue, "status")["id"] == before
    assert _field(agent, issue, "comment")["total"] == 0


def test_transition_changes_the_status(agent: Agent, issue: str) -> None:
    onward = _onward(agent, issue, screen=False)
    agent.call("jira_execute", "TransitionIssue", issue_key=issue, transition_id=onward["id"])
    assert _field(agent, issue, "status")["id"] == onward["to"]["id"]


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


@pytest.mark.usefixtures("answered_files")
def test_attachment_upload_download_delete(agent: Agent, issue: str, tmp_path: Path) -> None:
    payload = bytes(range(256)) * 3
    name = "\u043e\u0442\u0447\u0451\u0442 1.bin"
    source = tmp_path / name
    source.write_bytes(payload)
    file = {"file": source.as_uri()}

    [uploaded] = agent.call("jira_write", "UploadAttachment", issue_key=issue, attachment=file)
    [listed] = agent.call("jira_read", "ListAttachments", issue_key=issue)
    assert (listed["id"], listed["filename"]) == (uploaded["id"], name)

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
