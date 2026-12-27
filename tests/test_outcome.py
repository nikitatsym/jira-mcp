"""What an agent learns if a change fails: whether it may have been made, and how to look."""

import json
import re
from pathlib import Path
from typing import Any

import httpx2
import pytest
from conftest import Agent, Answer, Jira, lost
from mcp_plinth.operation import bind

from jira_mcp.tools import server

ISSUE = "/rest/api/3/issue/X-1"

CHANGES: dict[str, tuple[str, str, dict[str, Any]]] = {
    "CreateIssue": ("POST", "/rest/api/3/issue", {"project_key": "X", "issue_type": "Task", "summary": "s"}),
    "UpdateIssue": ("PUT", ISSUE, {"issue_key": "X-1", "summary": "s", "labels": []}),
    "AddComment": ("POST", f"{ISSUE}/comment", {"issue_key": "X-1", "body": "b"}),
    "UpdateComment": (
        "PUT",
        f"{ISSUE}/comment/7",
        {"issue_key": "X-1", "comment_id": "7", "body": "b", "visibility": {"type": "role", "value": "r"}},
    ),
    "AddWatcher": ("POST", f"{ISSUE}/watchers", {"issue_key": "X-1", "account_id": "a-1"}),
    "CreateIssueLink": (
        "POST", "/rest/api/3/issueLink", {"type": "Blocks", "inward_issue": "X-1", "outward_issue": "X-2"},
    ),
    "AddWorklog": ("POST", f"{ISSUE}/worklog", {"issue_key": "X-1", "time_spent": "1h"}),
    "UploadAttachment": ("POST", f"{ISSUE}/attachments", {"issue_key": "X-1"}),
    "TransitionIssue": ("POST", f"{ISSUE}/transitions", {"issue_key": "X-1", "transition_id": "31"}),
    "AssignIssue": ("PUT", f"{ISSUE}/assignee", {"issue_key": "X-1", "account_id": "a-1"}),
    "UnassignIssue": ("PUT", f"{ISSUE}/assignee", {"issue_key": "X-1"}),
    "DeleteIssue": ("DELETE", ISSUE, {"issue_key": "X-1"}),
    "DeleteComment": ("DELETE", f"{ISSUE}/comment/7", {"issue_key": "X-1", "comment_id": "7"}),
    "DeleteIssueLink": ("DELETE", "/rest/api/3/issueLink/5", {"link_id": "5"}),
    "RemoveWatcher": ("DELETE", f"{ISSUE}/watchers", {"issue_key": "X-1", "account_id": "a-1"}),
    "DeleteWorklog": ("DELETE", f"{ISSUE}/worklog/9", {"issue_key": "X-1", "worklog_id": "9"}),
    "DeleteAttachment": ("DELETE", "/rest/api/3/attachment/10", {"attachment_id": "10"}),
}
OPERATIONS = {operation.name: operation for operation in server.operations}

MAYBE = "Jira may have made the change all the same. Look before you repeat it: "

changes = pytest.mark.parametrize("name", CHANGES)


@pytest.fixture
def params(name: str, tmp_path: Path) -> dict[str, Any]:
    params = CHANGES[name][2]
    if name != "UploadAttachment":
        return params
    (tmp_path / "a.txt").write_bytes(b"a")
    return {**params, "attachment": {"file": (tmp_path / "a.txt").as_uri()}}


def test_every_operation_that_changes_something_is_here() -> None:
    changing = {o.name for o in server.operations if o.group.name not in ("root", "jira_read")}
    assert CHANGES.keys() == changing


@changes
@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (lost(httpx2.ReadTimeout, "timed out"), "ReadTimeout: timed out"),
        (lost(httpx2.WriteError, "broken pipe"), "WriteError: broken pipe"),
        (lost(httpx2.RemoteProtocolError, "disconnected"), "RemoteProtocolError: disconnected"),
        (httpx2.Response(500, text="oops"), ": oops"),
        (httpx2.Response(502, text="bad gateway"), ": bad gateway"),
        (httpx2.Response(504, text="gateway timeout"), ": gateway timeout"),
    ],
    ids=["timeout", "write", "disconnected", "500", "502", "504"],
)
def test_after_an_unknown_outcome_the_agent_is_told_how_to_look(
    jira: Jira, agent: Agent, name: str, params: dict[str, Any], answer: Answer, reason: str
) -> None:
    method, path, _ = CHANGES[name]
    jira.on(method, path, answer)

    text = agent.refusal(OPERATIONS[name].group.name, name, **params)

    cause, _, look = text.partition(f"\n{MAYBE}")
    assert reason in cause
    assert look
    assert jira.calls == [(method, path)], "it is sent once"
    # What the hint proposes is a call that the server takes.
    for operation, shown in re.findall(r'jira_read\(operation="(\w+)", params=({.*?})\)', look):
        assert OPERATIONS[operation].group.name == "jira_read"
        assert bind(operation, OPERATIONS[operation].params, json.loads(shown), "")
    assert "jira_read" in look


@changes
def test_a_broken_success_is_a_crash_with_the_same_hint(
    jira: Jira, agent: Agent, name: str, params: dict[str, Any]
) -> None:
    method, path, _ = CHANGES[name]
    jira.on(method, path, httpx2.Response(200, html="<title>Log in</title>"))

    text = agent.crash(OPERATIONS[name].group.name, name, **params)

    assert "got text/html" in text
    assert MAYBE in text
    assert jira.calls == [(method, path)]


@changes
@pytest.mark.parametrize(
    ("answer", "told"),
    [
        (httpx2.Response(303, text="elsewhere"), ": elsewhere"),
        (httpx2.Response(400, text="wrong"), ": wrong"),
        (httpx2.Response(403, text="not allowed"), ": not allowed"),
        (lost(httpx2.ConnectError, "no route"), "ConnectError: no route\nNothing was sent."),
        (lost(httpx2.ConnectTimeout, "slow"), "ConnectTimeout: slow\nNothing was sent."),
    ],
    ids=["303", "400", "403", "unreachable", "connect-timeout"],
)
def test_what_was_certainly_not_done_is_not_said_to_be_unknown(
    jira: Jira, agent: Agent, name: str, params: dict[str, Any], answer: Answer, told: str
) -> None:
    method, path, _ = CHANGES[name]
    jira.on(method, path, answer)

    text = agent.refusal(OPERATIONS[name].group.name, name, **params)

    assert text.endswith(told)


ACCEPTED = "Jira has accepted the change, only the check after it failed."


@pytest.mark.parametrize(
    ("name", "state", "fields"),
    [
        ("AssignIssue", ACCEPTED, "assignee"),
        ("UnassignIssue", ACCEPTED, "assignee"),
        ("TransitionIssue", "The transition was made, do not repeat it.", "resolution,status"),
    ],
)
@pytest.mark.parametrize(
    ("answer", "refused", "reason"),
    [
        (httpx2.Response(403, text="not allowed"), True, f"API 403 GET {ISSUE}: not allowed"),
        (httpx2.Response(502, text="bad gateway"), True, f"API 502 GET {ISSUE}: bad gateway"),
        (lost(httpx2.ReadError, "connection lost"), True, "ReadError: connection lost"),
        (httpx2.Response(200, text="{"), False, "expected a JSON object"),
    ],
    ids=["403", "502", "lost", "broken-json"],
)
def test_a_change_is_not_put_in_doubt_by_the_check_after_it(
    jira: Jira, agent: Agent, name: str, state: str, fields: str, answer: Answer, refused: bool, reason: str
) -> None:
    method, path, params = CHANGES[name]
    if name == "TransitionIssue":
        params = {**params, "resolution": "Done"}
    jira.on(method, path, httpx2.Response(204))
    jira.on("GET", ISSUE, answer)

    text = (agent.refusal if refused else agent.crash)("jira_execute", name, **params)

    assert reason in text
    assert state in text
    assert f'params={{"issue_key": "X-1", "fields": "{fields}"}}' in text
    assert MAYBE not in text
    assert jira.calls == [(method, path), ("GET", ISSUE)]
