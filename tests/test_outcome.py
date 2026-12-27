"""What an agent learns if a change fails: whether it may have been made, and how to look."""

import json
import re
from pathlib import Path
from typing import Any, NamedTuple

import httpx2
import pytest
from conftest import Agent, Answer, Jira, lost
from mcp_plinth.operation import bind

from jira_mcp.outcome import explained
from jira_mcp.tools import server

ISSUE = "/rest/api/3/issue/X-1"
KEY = {"issue_key": "X-1"}


class Change(NamedTuple):
    group: str
    method: str
    path: str
    params: dict[str, Any]
    look: tuple[str, dict[str, str]] | None
    """The call of jira_read that shows whether the change was made."""


CHANGES = {
    "CreateIssue": Change(
        "jira_write", "POST", "/rest/api/3/issue", {"project_key": "X", "issue_type": "Task", "summary": "s"},
        ("SearchIssues", {"jql": 'project = "X" AND creator = currentUser() ORDER BY created DESC'}),
    ),
    "UpdateIssue": Change(
        "jira_write", "PUT", ISSUE, KEY | {"summary": "s", "labels": []},
        ("GetIssue", KEY | {"fields": "labels,summary"}),
    ),
    "AddComment": Change(
        "jira_write", "POST", f"{ISSUE}/comment", KEY | {"body": "b"}, ("GetIssue", KEY | {"fields": "comment"}),
    ),
    "UpdateComment": Change(
        "jira_write", "PUT", f"{ISSUE}/comment/7",
        KEY | {"comment_id": "7", "body": "b", "visibility": {"type": "role", "value": "r"}},
        ("GetIssue", KEY | {"fields": "comment"}),
    ),
    "AddWatcher": Change(
        "jira_write", "POST", f"{ISSUE}/watchers", KEY | {"account_id": "a-1"}, ("GetIssueWatchers", KEY),
    ),
    "CreateIssueLink": Change(
        "jira_write", "POST", "/rest/api/3/issueLink",
        {"type": "Blocks", "inward_issue": "X-2", "outward_issue": "X-1"}, ("ListIssueLinks", KEY),
    ),
    "AddWorklog": Change(
        "jira_write", "POST", f"{ISSUE}/worklog", KEY | {"time_spent": "1h"},
        ("GetIssue", KEY | {"fields": "worklog"}),
    ),
    "UploadAttachment": Change(
        "jira_write", "POST", f"{ISSUE}/attachments", KEY, ("ListAttachments", KEY),
    ),
    "TransitionIssue": Change(
        "jira_execute", "POST", f"{ISSUE}/transitions", KEY | {"transition_id": "31"},
        ("GetIssue", KEY | {"fields": "status"}),
    ),
    "AssignIssue": Change(
        "jira_execute", "PUT", f"{ISSUE}/assignee", KEY | {"account_id": "a-1"},
        ("GetIssue", KEY | {"fields": "assignee"}),
    ),
    "UnassignIssue": Change(
        "jira_execute", "PUT", f"{ISSUE}/assignee", KEY, ("GetIssue", KEY | {"fields": "assignee"}),
    ),
    "DeleteIssue": Change("jira_delete", "DELETE", ISSUE, KEY, ("GetIssue", KEY | {"fields": "summary"})),
    "DeleteComment": Change(
        "jira_delete", "DELETE", f"{ISSUE}/comment/7", KEY | {"comment_id": "7"},
        ("GetIssue", KEY | {"fields": "comment"}),
    ),
    # The id does not tell which issues it links.
    "DeleteIssueLink": Change("jira_delete", "DELETE", "/rest/api/3/issueLink/5", {"link_id": "5"}, None),
    "RemoveWatcher": Change(
        "jira_delete", "DELETE", f"{ISSUE}/watchers", KEY | {"account_id": "a-1"}, ("GetIssueWatchers", KEY),
    ),
    "DeleteWorklog": Change(
        "jira_delete", "DELETE", f"{ISSUE}/worklog/9", KEY | {"worklog_id": "9"},
        ("GetIssue", KEY | {"fields": "worklog"}),
    ),
    "DeleteAttachment": Change(
        "jira_delete", "DELETE", "/rest/api/3/attachment/10", {"attachment_id": "10"},
        ("GetAttachment", {"attachment_id": "10"}),
    ),
}
OPERATIONS = {operation.name: operation for operation in server.operations}

MAYBE = "Jira may have made the change all the same. Look before you repeat it: "


@pytest.fixture
def params(name: str, tmp_path: Path, answered_files: Path) -> dict[str, Any]:
    if name != "UploadAttachment":
        return CHANGES[name].params
    (tmp_path / "a.txt").write_bytes(b"a")
    return KEY | {"attachment": {"file": (tmp_path / "a.txt").as_uri()}}


def test_every_operation_that_changes_something_is_here_with_its_group() -> None:
    changing = {o.name: o.group.name for o in server.operations if o.group.name not in ("root", "jira_read")}
    assert changing == {name: change.group for name, change in CHANGES.items()}


@pytest.mark.parametrize("name", CHANGES)
def test_after_a_lost_answer_the_agent_is_told_how_to_look(
    jira: Jira, agent: Agent, name: str, params: dict[str, Any]
) -> None:
    group, method, path, _, look = CHANGES[name]
    jira.on(method, path, lost(httpx2.ReadTimeout, "timed out"))

    text = agent.refusal(group, name, **params)

    cause, _, hint = text.partition(f"\n{MAYBE}")
    assert "ReadTimeout: timed out" in cause
    assert jira.calls == [(method, path)], "it is sent once"
    if look is None:
        assert "jira_read.ListIssueLinks" in hint
        return
    [(operation, shown)] = re.findall(r'jira_read\(operation="(\w+)", params=({.*?})\)', hint)
    assert (operation, json.loads(shown)) == look
    assert bind(operation, OPERATIONS[operation].params, look[1], ""), "the server takes this call"


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (lost(httpx2.WriteError, "broken pipe"), "WriteError: broken pipe"),
        (lost(httpx2.RemoteProtocolError, "disconnected"), "RemoteProtocolError: disconnected"),
        (httpx2.Response(500, text="oops"), ": oops"),
    ],
    ids=["write", "disconnected", "500"],
)
def test_other_failures_leave_the_outcome_unknown_too(
    jira: Jira, agent: Agent, answer: Answer, reason: str
) -> None:
    group, method, path, params, _ = CHANGES["DeleteComment"]
    jira.on(method, path, answer)

    text = agent.refusal(group, "DeleteComment", **params)

    assert reason in text
    assert MAYBE in text
    assert jira.calls == [(method, path)]


@pytest.mark.parametrize(
    ("name", "wanted"),
    [("AddComment", "a JSON object"), ("UploadAttachment", "a JSON array"), ("DeleteComment", "JSON")],
)
def test_a_broken_success_is_a_crash_with_the_same_hint(
    jira: Jira, agent: Agent, name: str, params: dict[str, Any], wanted: str
) -> None:
    group, method, path, *_ = CHANGES[name]
    jira.on(method, path, httpx2.Response(200, html="<title>Log in</title>"))

    text = agent.crash(group, name, **params)

    assert f"expected {wanted}, got text/html" in text
    assert MAYBE in text
    assert jira.calls == [(method, path)]


@pytest.mark.parametrize(
    ("answer", "refused", "told"),
    [
        (httpx2.Response(303, text="elsewhere"), True, ": elsewhere"),
        (httpx2.Response(400, text="wrong"), True, ": wrong"),
        (lost(httpx2.ConnectError, "no route"), True, "ConnectError: no route\nNothing was sent."),
        (lost(httpx2.ConnectTimeout, "slow"), True, "ConnectTimeout: slow\nNothing was sent."),
        (lost(httpx2.PoolTimeout, "busy"), True, "PoolTimeout: busy\nNothing was sent."),
        (lost(httpx2.ProxyError, "refused"), True, "ProxyError: refused\nNothing was sent."),
        (lost(httpx2.UnsupportedProtocol, "no scheme"), False, "UnsupportedProtocol: no scheme\nNothing was sent."),
    ],
    ids=["303", "400", "unreachable", "connect-timeout", "pool-timeout", "proxy", "no-scheme"],
)
def test_what_was_certainly_not_done_is_not_said_to_be_unknown(
    jira: Jira, agent: Agent, answer: Answer, refused: bool, told: str
) -> None:
    group, method, path, params, _ = CHANGES["DeleteComment"]
    jira.on(method, path, answer)
    text = (agent.refusal if refused else agent.crash)(group, "DeleteComment", **params)
    assert text.endswith(told)


def test_params_that_make_no_url_are_not_sent(jira: Jira, agent: Agent) -> None:
    text = agent.refusal("jira_delete", "RemoveWatcher", issue_key="X-1", account_id="a" * 70_000)
    assert "Nothing was sent, the params do not make a URL" in text
    assert MAYBE not in text
    assert jira.requests == []


def test_a_hint_leaves_a_crash_the_error_that_it_is() -> None:
    """As a refusal it would look the same to the agent, but nobody would get a report."""
    with pytest.raises(ValueError) as error, explained(lambda _: "look"):
        raise ValueError("broken")
    assert error.value.__notes__ == ["look"]


ACCEPTED = "Jira has accepted the change, only the check after it failed."


@pytest.mark.parametrize(
    ("name", "more", "state"),
    [
        ("AssignIssue", {}, ACCEPTED),
        ("UnassignIssue", {}, ACCEPTED),
        ("TransitionIssue", {"resolution": "Done"}, "The transition was made, do not repeat it."),
    ],
)
def test_a_change_is_not_put_in_doubt_by_the_check_after_it(
    jira: Jira, agent: Agent, name: str, more: dict[str, str], state: str
) -> None:
    group, method, path, params, _ = CHANGES[name]
    jira.on(method, path, httpx2.Response(204))
    jira.on("GET", ISSUE, httpx2.Response(502, text="bad gateway"))

    text = agent.refusal(group, name, **params, **more)

    assert f"API 502 GET {ISSUE}: bad gateway" in text
    assert state in text
    assert 'jira_read(operation="GetIssue"' in text
    assert MAYBE not in text
    assert jira.calls == [(method, path), ("GET", ISSUE)]
