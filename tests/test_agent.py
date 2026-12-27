import json
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx2
import pytest
from conftest import Agent, Jira, agent_of, text_of

GROUPS = ("jira_read", "jira_write", "jira_execute", "jira_delete")
ISSUE = "/rest/api/3/issue/X-1"
NEW = {"project_key": "X", "issue_type": "Task", "summary": "s"}


@pytest.mark.parametrize("group", GROUPS)
def test_a_group_tells_how_to_go_on_from_its_description(agent: Agent, group: str) -> None:
    description = agent.tools()[group].description

    assert "$" not in description
    assert ("look before you repeat it" in description) == (group != "jira_read")
    calls = {
        'operation="help"': {},
        'operation="help", params={"search": "attachment"}': {"search": "attachment"},
        'operation="schema"': {},
    }
    for shown, params in calls.items():
        assert shown in description
        assert agent.text(group, shown.split('"')[1], params)
    assert "ListAttachments" in agent.text(group, "help", {"search": "attachment"})
    # The example names an operation of this group, with params that it takes.
    call = description.partition(f"Example: {group}(operation=")[2]
    name, _, params = call.removesuffix(")").partition(", params=")
    schema = agent.call(group, "schema", op=json.loads(name))
    assert json.loads(params).keys() <= schema["properties"].keys()
    assert json.loads(params).keys() >= set(schema["required"])


@pytest.mark.parametrize(
    ("group", "param", "operations"),
    [
        ("jira_execute", "resolution", ["TransitionIssue"]),
        ("jira_execute", "comment", ["TransitionIssue"]),
        ("jira_write", "comment", ["AddComment", "UpdateComment", "AddWorklog"]),
        ("jira_write", "visibility", ["AddComment", "UpdateComment", "AddWorklog"]),
        ("jira_write", "description", ["CreateIssue", "UpdateIssue"]),
        ("jira_write", "priority", ["CreateIssue", "UpdateIssue"]),
    ],
)
def test_a_search_for_a_param_finds_the_operations_that_take_it(
    agent: Agent, group: str, param: str, operations: list[str]
) -> None:
    text = agent.text(group, "help", {"search": param})
    assert [name for name in operations if f"\n  {name}(" not in text] == []


@pytest.mark.parametrize(
    ("group", "arguments", "why"),
    [
        ("jira_read", {"operation": "GetIssue"}, "issue_key - Field required"),
        ("jira_read", {"operation": "DeleteIssue"}, "belongs to 'jira_delete', not 'jira_read'"),
        ("jira_read", {"operation": "NoSuch"}, "Unknown operation 'NoSuch'"),
        (
            "jira_read",
            {"operation": "GetIssueComments", "params": {"issue_key": "X-1", "limit": "5"}},
            "limit - Input should be a valid integer (got '5')",
        ),
        (
            "jira_delete",
            {"operation": "DeleteIssue", "params": {"issue_key": "X-1", "delete_subtasks": "true"}},
            "delete_subtasks - Input should be a valid boolean (got 'true')",
        ),
        (
            "jira_write",
            {"operation": "CreateIssue", "params": {**NEW, "parentKey": "X-2"}},
            "parentKey - Extra inputs are not permitted",
        ),
        ("jira_read", {"operation": "ListProjects", "params": None}, "params - Input should be"),
        # A param beside the others would be lost, and the issue created without it.
        (
            "jira_write",
            {"operation": "CreateIssue", "params": NEW, "due_date": "2027-01-15"},
            "due_date - Extra inputs are not permitted",
        ),
    ],
)
def test_a_wrong_call_is_explained_before_any_request(
    jira: Jira, agent: Agent, group: str, arguments: dict[str, Any], why: str
) -> None:
    result = agent.tool(group, arguments)

    assert result.is_error
    assert why in text_of(result)
    assert jira.requests == []


@pytest.mark.parametrize(
    ("params", "query"),
    [
        ({"delete_subtasks": True}, {"deleteSubtasks": "true"}),
        ({"delete_subtasks": False}, {}),
        ({}, {}),
    ],
)
def test_subtasks_are_deleted_only_if_asked_for(
    jira: Jira, agent: Agent, params: dict[str, bool], query: dict[str, str]
) -> None:
    jira.on("DELETE", ISSUE, httpx2.Response(204))
    assert agent.call("jira_delete", "DeleteIssue", issue_key="X-1", **params) == {"status": "ok"}
    [request] = jira.requests
    assert dict(request.url.params) == query


SECRET = "must-not-leak"


def test_a_failure_tells_the_reason_without_credentials(jira: Jira, agent: Agent) -> None:
    jira.on("GET", ISSUE, httpx2.Response(404, json={"errors": ["Gone"], "token": SECRET}))
    text = agent.refusal("jira_read", "GetIssue", issue_key="X-1", fields=SECRET)
    assert f"API 404 GET {ISSUE}: " in text
    assert "Gone" in text
    assert SECRET not in text

    jira.on("GET", ISSUE, httpx2.ConnectError(f"refused by https://u:{SECRET}@proxy.example/?k={SECRET}"))
    text = agent.refusal("jira_read", "GetIssue", issue_key="X-1", fields=SECRET)
    assert "ConnectError: refused by https://proxy.example/" in text
    assert SECRET not in text


@pytest.mark.parametrize(
    ("operation", "params", "path", "answer"),
    [
        (
            "GetProject", {"project_key": "X"}, "project/X",
            {"key": "X", "description": "token: abc, see https://x.example/?q=1#top"},
        ),
        ("GetMyself", {}, "myself", {"accountId": "a-1", "displayName": "Jane"}),
        (
            "GetIssueTransitions", {"issue_key": "X-1"}, "issue/X-1/transitions",
            {"transitions": [{"id": "31", "name": "Done", "hasScreen": False}]},
        ),
        ("ListPriorities", {}, "priority", [{"id": "1", "name": "High"}]),
        ("ListLabels", {}, "label", {"total": 1, "values": ["a"]}),
        (
            "ListIssueTypes", {"project_key": "X"}, "issue/createmeta/X/issuetypes",
            {"issueTypes": [{"id": "3", "name": "Task"}]},
        ),
        ("ListComponents", {"project_key": "X"}, "project/X/components", [{"id": "1", "name": "api"}]),
        ("ListVersions", {"project_key": "X"}, "project/X/versions", [{"id": "5", "name": "1.0"}]),
    ],
)
def test_a_success_comes_as_jira_has_sent_it(
    jira: Jira, agent: Agent, operation: str, params: dict[str, str], path: str, answer: Any
) -> None:
    jira.on("GET", f"/rest/api/3/{path}", answer)
    assert agent.call("jira_read", operation, **params) == answer


def test_instances_in_one_process_do_not_mix(jira: Jira) -> None:
    both_called = threading.Barrier(2, timeout=20)
    fails = {"first.example"}

    def answer(request: httpx2.Request) -> httpx2.Response:
        both_called.wait()
        if request.url.host in fails:
            return httpx2.Response(403, text=f"refused by {request.url.host}")
        return httpx2.Response(200, json={"seen": request.headers["authorization"]})

    jira.on("GET", "/rest/api/3/project/X", answer)
    first = jira.client(jira_url="https://first.example", jira_email="first@x.example")
    second = jira.client(jira_url="https://second.example", jira_email="second@x.example")
    call = ("jira_read", {"operation": "GetProject", "params": {"project_key": "X"}})

    with agent_of(first) as one, agent_of(second) as two, ThreadPoolExecutor(2) as threads:
        refused, seen = threads.map(lambda agent: agent.tool(*call), (one, two))
        fails.clear()
        recovered, again = threads.map(lambda agent: agent.tool(*call), (one, two))

    assert text_of(refused).endswith("refused by first.example")
    assert text_of(seen) == text_of(again)
    credentials = {request.url.host: request.headers["authorization"] for request in jira.requests}
    assert credentials["first.example"] != credentials["second.example"]
    assert json.loads(text_of(recovered))["seen"] == credentials["first.example"]
    assert json.loads(text_of(seen))["seen"] == credentials["second.example"]
