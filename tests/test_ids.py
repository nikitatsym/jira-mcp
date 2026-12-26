"""An id cannot turn the request of an operation into another one, nor stand for another user."""

import re
from collections.abc import Iterator

import httpx2
import pytest
from conftest import Agent, Jira
from mcp_plinth.operation import params_schema
from test_swagger_conformance import extract_ops

from jira_mcp.tools import server

BY_FUNCTION = {operation.run.__name__: operation for operation in server.operations}


def _strings_in_paths() -> Iterator[tuple[str, str, str]]:
    """The group, the operation and the param, for every param in a path that is no number."""
    analyzed = extract_ops().analyzed
    for function, operation in BY_FUNCTION.items():
        calls = analyzed.get(function, [])
        params = params_schema(operation.params)["properties"]
        in_paths = {name for call in calls for name in re.findall(r"{(\w+)}", call.path)}
        for name in sorted(in_paths & params.keys()):
            if params[name].get("type") != "integer":
                yield operation.group.name, operation.name, name


IN_PATHS = list(_strings_in_paths())


def test_the_ids_in_paths_are_found() -> None:
    assert ("jira_delete", "DeleteComment", "comment_id") in IN_PATHS
    assert ("jira_read", "ListVersions", "project_key") in IN_PATHS
    assert len({operation for _, operation, _ in IN_PATHS}) > 20


@pytest.mark.parametrize(("group", "operation", "param"), IN_PATHS)
def test_what_is_no_id_is_refused_before_any_request(
    jira: Jira, agent: Agent, group: str, operation: str, param: str
) -> None:
    for value in ("..", ".", "", "a/b", "a?b", "a#b", "a%2Fb", "a\n"):
        text = agent.refusal(group, operation, **{param: value})
        assert f"  - {param} - String should match pattern" in text
    assert jira.requests == []


@pytest.mark.parametrize(
    "key", ["HSP-1", "ACJIRA-1470", "R2D2_X-7", "10001", "6e2bde9f-f213-4920-95cd-28e015af59a1"]
)
def test_the_keys_and_ids_of_jira_are_taken(jira: Jira, agent: Agent, key: str) -> None:
    jira.on("GET", f"/rest/api/3/project/{key}", {"key": key})
    assert agent.call("jira_read", "GetProject", project_key=key) == {"key": key}


WATCHERS = "/rest/api/3/issue/X-1/watchers"


@pytest.mark.parametrize(
    ("group", "operation"), [("jira_write", "AddWatcher"), ("jira_delete", "RemoveWatcher")]
)
def test_a_watcher_has_to_be_named(jira: Jira, agent: Agent, group: str, operation: str) -> None:
    for account_id in ("", " ", "\t"):
        text = agent.refusal(group, operation, issue_key="X-1", account_id=account_id)
        assert "  - account_id - String should match pattern" in text
    assert jira.requests == []
    assert "A user has to be named" in agent.text(group, "help", {"search": operation})


def test_a_watcher_is_added_and_removed_by_id(jira: Jira, agent: Agent) -> None:
    jira.on("POST", WATCHERS, httpx2.Response(204))
    jira.on("DELETE", WATCHERS, httpx2.Response(204))
    user = {"issue_key": "X-1", "account_id": "557058:5b10ac8d"}

    assert agent.call("jira_write", "AddWatcher", **user) == {"status": "ok"}
    assert agent.call("jira_delete", "RemoveWatcher", **user) == {"status": "ok"}

    assert jira.sent("POST") == ["557058:5b10ac8d"]
    assert jira.requests[1].url.params["accountId"] == "557058:5b10ac8d"
