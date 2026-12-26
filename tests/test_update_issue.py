"""UpdateIssue: one PUT whose answer has the issue, so that ignored fields are noticed."""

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
    updated = agent.call("jira_write", "UpdateIssue", issue_key="X-1", **params)

    assert updated == {"key": "X-1", "fields": fields}
    [put] = jira.requests
    assert put.url.params["returnIssue"] == "true"
    assert jira.sent("PUT") == [{"fields": fields}]


def test_without_changes_nothing_is_sent(jira: Jira, agent: Agent) -> None:
    answer = agent.call("jira_write", "UpdateIssue", issue_key="X-1")
    assert answer == {"status": "ok", "note": "no fields to update"}
    assert jira.requests == []


def test_a_resolution_is_refused_with_the_operation_that_sets_it(jira: Jira, agent: Agent) -> None:
    fields = {"resolution": {"name": "Done"}}
    text = agent.refusal("jira_write", "UpdateIssue", issue_key="X-1", custom_fields=fields)
    assert "jira_execute.TransitionIssue" in text
    assert jira.requests == []


@pytest.mark.parametrize("due_date", ["2027-01-15", None])
def test_a_date_that_jira_has_not_taken_is_an_error(
    jira: Jira, agent: Agent, due_date: str | None
) -> None:
    jira.on("PUT", ISSUE, {"fields": {"duedate": "2026-11-30"}})
    text = agent.refusal("jira_write", "UpdateIssue", issue_key="X-1", due_date=due_date)
    assert repr(due_date) in text
    assert "'2026-11-30'" in text


def test_a_field_that_jira_has_dropped_is_an_error(jira: Jira, agent: Agent) -> None:
    jira.on("PUT", ISSUE, {"fields": {"labels": []}})
    text = agent.refusal("jira_write", "UpdateIssue", issue_key="X-1", due_date=None)
    assert "'duedate'" in text


def test_the_reason_of_jira_is_told_in_full(jira: Jira, agent: Agent) -> None:
    reason = {"errorMessages": [], "errors": {"priority": "The priority selected is invalid."}}
    jira.on("PUT", ISSUE, httpx2.Response(400, json=reason))
    text = agent.refusal("jira_write", "UpdateIssue", issue_key="X-1", priority="No such")
    assert text == f"API 400 PUT {ISSUE}: " + httpx2.Response(400, json=reason).text
