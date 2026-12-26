"""UpdateIssue: one PUT whose answer has the issue, and what an agent learns of it."""

from typing import Any

import httpx2
import pytest
from conftest import Agent, Jira
from test_create_issue import FIELDS

ISSUE = "/rest/api/3/issue/X-1"


@pytest.fixture(autouse=True)
def saves(jira: Jira) -> None:
    """Jira saves what was sent."""

    def saved(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"key": "X-1", "fields": jira.sent("PUT")[-1]["fields"]})

    jira.on("PUT", ISSUE, saved)


@pytest.mark.parametrize(
    ("params", "fields"),
    [
        *FIELDS,
        ({"summary": "new"}, {"summary": "new"}),
        ({"description": None}, {"description": None}),
    ],
)
def test_only_what_is_passed_changes_and_null_clears(
    jira: Jira, agent: Agent, params: dict[str, Any], fields: dict[str, Any]
) -> None:
    agent.call("jira_write", "UpdateIssue", issue_key="X-1", **params)

    [put] = jira.requests
    assert dict(put.url.params) == {"returnIssue": "true"}
    assert jira.sent("PUT") == [{"fields": fields}]


@pytest.mark.parametrize(
    ("params", "matched", "not_compared"),
    [
        ({"due_date": "2027-01-15", "labels": ["a"]}, ["due_date", "labels"], []),
        ({"summary": "s", "description": "<brief>b</brief>"}, ["summary"], ["description"]),
        ({"description": None, "environment": None}, ["description", "environment"], []),
        ({"fix_versions": ["1"], "affects_versions": [], "components": ["a"]},
         ["components", "fix_versions", "affects_versions"], []),
        ({"assignee": "a-1", "reporter": "a-2", "priority": "Low"}, ["priority", "assignee", "reporter"], []),
        # Jira picks the user.
        ({"assignee": "-1", "reporter": None}, [], ["assignee", "reporter"]),
        ({"due_date": None, "custom_fields": {"customfield_1": 1, "issuetype": {"id": "3"}}},
         ["due_date"], ["customfield_1", "issuetype"]),
    ],
)
def test_the_answer_names_what_was_compared_as_it_was_passed(
    agent: Agent, params: dict[str, Any], matched: list[str], not_compared: list[str]
) -> None:
    answer = agent.call("jira_write", "UpdateIssue", issue_key="X-1", **params)
    assert answer == {"key": "X-1", "matched": matched, "not_compared": not_compared}


@pytest.mark.parametrize("params", [{}, {"custom_fields": {}}])
def test_without_changes_nothing_is_sent(
    jira: Jira, agent: Agent, params: dict[str, Any]
) -> None:
    answer = agent.call("jira_write", "UpdateIssue", issue_key="X-1", **params)
    assert answer == {"key": "X-1", "matched": [], "not_compared": []}
    assert jira.requests == []


@pytest.mark.parametrize(
    ("custom_fields", "why"),
    [
        ({"resolution": {"name": "Done"}}, "Set it with jira_execute.TransitionIssue"),
        ({"parent": {"key": "X-2"}}, "UpdateIssue does not change the parent"),
        ({"duedate": None}, "Pass it as due_date."),
    ],
)
def test_custom_fields_do_not_get_around_a_param(
    jira: Jira, agent: Agent, custom_fields: dict[str, Any], why: str
) -> None:
    text = agent.refusal("jira_write", "UpdateIssue", issue_key="X-1", custom_fields=custom_fields)
    assert why in text
    assert jira.requests == []


def test_null_does_not_clear_a_priority(jira: Jira, agent: Agent) -> None:
    text = agent.refusal("jira_write", "UpdateIssue", issue_key="X-1", priority=None)
    assert "  - priority - Input should be a valid string" in text
    assert jira.requests == []


def test_an_answer_without_the_issue_proves_nothing(jira: Jira, agent: Agent) -> None:
    for answer, why in (({"key": "X-1"}, "fields"), ({"fields": {"summary": "new"}}, "key")):
        jira.on("PUT", ISSUE, answer)
        text = agent.crash("jira_write", "UpdateIssue", issue_key="X-1", summary="new")
        assert f"the answer has no {why}" in text
        assert "Jira has accepted the update, but not confirmed all of it." in text


def test_the_reason_of_jira_is_told_in_full(jira: Jira, agent: Agent) -> None:
    reason = {"errorMessages": [], "errors": {"priority": "The priority selected is invalid."}}
    jira.on("PUT", ISSUE, httpx2.Response(400, json=reason))
    text = agent.refusal("jira_write", "UpdateIssue", issue_key="X-1", priority="No such")
    assert text == f"API 400 PUT {ISSUE}: " + httpx2.Response(400, json=reason).text
