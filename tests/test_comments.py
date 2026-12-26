"""Comments and worklogs: the text on the wire, and a restriction that Jira has to confirm."""

from typing import Any

import httpx2
import pytest
from conftest import Agent, Jira
from test_create_issue import adf

ROLE = {"type": "role", "value": "Administrators"}

WRITES = {
    "AddComment": ("POST", "/rest/api/3/issue/X-1/comment", {"body": "internal"}),
    "UpdateComment": ("PUT", "/rest/api/3/issue/X-1/comment/7", {"comment_id": "7", "body": "internal"}),
    "AddWorklog": ("POST", "/rest/api/3/issue/X-1/worklog", {"time_spent": "1h", "comment": "internal"}),
}
writes = pytest.mark.parametrize("operation", WRITES)


def _params(operation: str) -> dict[str, Any]:
    return {"issue_key": "X-1", **WRITES[operation][2]}


def _saved(jira: Jira, operation: str, **fields: Any) -> None:
    method, path, _ = WRITES[operation]
    jira.on(method, path, {"id": "7", **fields})


@pytest.mark.parametrize("operation", ["AddComment", "UpdateComment"])
def test_plain_text_goes_as_adf(jira: Jira, agent: Agent, operation: str) -> None:
    _saved(jira, operation, visibility=ROLE)

    answer = agent.call("jira_write", operation, **_params(operation), visibility=ROLE)

    assert answer == {"id": "7", "visibility": ROLE}
    assert jira.calls == [WRITES[operation][:2]]
    assert jira.sent(WRITES[operation][0]) == [{"body": adf("internal"), "visibility": ROLE}]


@writes
@pytest.mark.parametrize(
    "answer",
    [
        pytest.param({}, id="absent"),
        pytest.param({"visibility": None}, id="null"),
        pytest.param({"visibility": {}}, id="empty"),
        pytest.param({"visibility": {"type": "role", "value": "Users"}}, id="other-role"),
        pytest.param({"visibility": {**ROLE, "type": "group"}}, id="other-type"),
    ],
)
def test_an_unconfirmed_restriction_is_an_error(
    jira: Jira, agent: Agent, operation: str, answer: dict[str, Any]
) -> None:
    _saved(jira, operation, **answer)

    text = agent.refusal("jira_write", operation, **_params(operation), visibility=ROLE)

    assert "on X-1 was saved with id 7, but Jira did not confirm its restriction" in text


@writes
@pytest.mark.parametrize(
    ("asked", "answer"),
    [
        (ROLE, {**ROLE, "identifier": "Administrators"}),
        ({"type": "group", "identifier": "g-1"}, {"type": "group", "identifier": "g-1", "value": "x"}),
        ({"type": "role", "value": "administrators"}, ROLE),
    ],
)
def test_a_confirmed_restriction_is_a_success(
    jira: Jira, agent: Agent, operation: str, asked: dict[str, str], answer: dict[str, str]
) -> None:
    _saved(jira, operation, visibility=answer)
    agent.call("jira_write", operation, **_params(operation), visibility=asked)


@writes
@pytest.mark.parametrize("asked", [{}, {"type": "role"}, {"value": "x"}, {"type": "all", "value": "x"}])
def test_a_restriction_to_nobody_is_not_sent(
    jira: Jira, agent: Agent, operation: str, asked: dict[str, str]
) -> None:
    text = agent.refusal("jira_write", operation, **_params(operation), visibility=asked)
    assert "visibility" in text
    assert jira.requests == []


@writes
def test_an_empty_answer_is_no_success(jira: Jira, agent: Agent, operation: str) -> None:
    jira.on(*WRITES[operation][:2], httpx2.Response(204))
    text = agent.crash("jira_write", operation, **_params(operation), visibility=ROLE)
    assert "expected a JSON object, got an empty answer" in text
