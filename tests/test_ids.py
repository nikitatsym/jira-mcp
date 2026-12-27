"""An id cannot turn the request of an operation into another one, nor stand for another user."""

import re
from typing import Any

import httpx2
import pytest
from conftest import Agent, Jira
from mcp_plinth.operation import params_schema
from test_swagger_conformance import extract_ops

from jira_mcp.tools import server

SCHEMAS: dict[str, dict[str, Any]] = {
    operation.run.__name__: params_schema(operation.params)["properties"] for operation in server.operations
}


def test_every_param_in_a_path_is_a_number_or_has_the_pattern_of_an_id() -> None:
    in_paths = {
        (function, name)
        for function, calls in extract_ops().analyzed.items()
        for call in calls
        for name in re.findall(r"{(\w+)}", call.path)
    }
    params = {(function, name) for function, name in in_paths if name in SCHEMAS.get(function, {})}
    # The first is from an answer of Jira, the second a param that an operation passes on.
    assert in_paths - params == {("create_issue", "key"), ("_newest_comments", "issue_key")}

    pattern = SCHEMAS["delete_comment"]["comment_id"]["pattern"]
    open_ones = {
        (function, name)
        for function, name in params
        if (schema := SCHEMAS[function][name])["type"] != "integer" and schema.get("pattern") != pattern
    }
    assert open_ones == set()


@pytest.mark.parametrize("comment_id", ["..", ".", "", "a/b", "a?b", "a#b", "a%2Fb", "a\n"])
def test_the_deletion_of_a_comment_cannot_delete_anything_else(
    jira: Jira, agent: Agent, comment_id: str
) -> None:
    text = agent.refusal("jira_delete", "DeleteComment", issue_key="X-1", comment_id=comment_id)
    assert "  - comment_id - String should match pattern" in text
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
