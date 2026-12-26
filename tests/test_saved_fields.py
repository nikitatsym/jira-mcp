"""After CreateIssue and UpdateIssue: which values in the answer of Jira mean that it has not taken one."""

from typing import Any

import httpx2
import pytest
from conftest import Agent, Jira

ISSUE = "/rest/api/3/issue/X-1"

PARAMS = {
    "CreateIssue": {"project_key": "X", "issue_type": "Task", "summary": "s"},
    "UpdateIssue": {"issue_key": "X-1", "summary": "s"},
}
STATE = {
    "CreateIssue": "Issue X-1 was created, do not create it again",
    "UpdateIssue": "Jira has carried out the rest of the update. See jira_read(",
}
writes = pytest.mark.parametrize("operation", PARAMS)


def _shows(jira: Jira, fields: dict[str, Any]) -> None:
    issue = {"key": "X-1", "fields": {"summary": "s", **fields}}
    jira.on("POST", "/rest/api/3/issue", httpx2.Response(201, json={"key": "X-1"}))
    jira.on("GET", ISSUE, issue)
    jira.on("PUT", ISSUE, issue)


@writes
@pytest.mark.parametrize(
    ("params", "shown"),
    [
        ({"summary": " new "}, {"summary": "new"}),
        ({"priority": "high"}, {"priority": {"id": "2", "name": "High"}}),
        ({"assignee": "a-1"}, {"assignee": {"accountId": "a-1", "displayName": "Jane"}}),
        # Jira picks one.
        ({"assignee": "-1"}, {"assignee": {"accountId": "the-default"}}),
        ({"reporter": None}, {"reporter": {"accountId": "the-default"}}),
        ({"labels": ["b", "a", "b"]}, {"labels": ["a", "b"]}),
        ({"environment": "a"}, {"environment": {"version": 1, "type": "doc", "content": []}}),
        ({"custom_fields": {"customfield_1": "X-9"}}, {"customfield_1": {"rewritten": True}}),
    ],
)
def test_what_jira_may_rewrite_is_no_error(
    jira: Jira, agent: Agent, operation: str, params: dict[str, Any], shown: dict[str, Any]
) -> None:
    _shows(jira, shown)
    assert agent.call("jira_write", operation, **PARAMS[operation] | params)["key"] == "X-1"


@writes
@pytest.mark.parametrize(
    ("params", "shown", "why"),
    [
        ({"summary": "new"}, {"summary": "New"}, "summary was to be 'new' and is 'New'"),
        ({"priority": "High"}, {"priority": {"name": "Low"}}, "priority was to be 'High' and is 'Low'"),
        ({"priority": "High"}, {"priority": None}, "priority was to be 'High' and is None"),
        ({"priority": None}, {"priority": {"name": "Low"}}, "priority was to be None and is 'Low'"),
        ({"assignee": "a-1"}, {"assignee": {"accountId": "a-2"}}, "assignee was to be 'a-1' and is 'a-2'"),
        ({"assignee": None}, {"assignee": {"accountId": "a-2"}}, "assignee was to be None and is 'a-2'"),
        ({"labels": ["a"]}, {"labels": ["A"]}, "labels was to be ['a'] and is ['A']"),
        ({"labels": []}, {"labels": ["a"]}, "labels was to be [] and is ['a']"),
        ({"due_date": "2027-01-15"}, {"duedate": "2027-01-16"}, "was to be '2027-01-15' and is '2027-01-16'"),
        ({"due_date": "2027-01-15"}, {"duedate": None}, "duedate was to be '2027-01-15' and is None"),
        ({"due_date": None}, {"duedate": "2027-01-16"}, "duedate was to be None and is '2027-01-16'"),
        ({"environment": None}, {}, "environment is missing"),
        ({"custom_fields": {"customfield_1": 1}}, {}, "customfield_1 is missing"),
    ],
)
def test_another_value_than_the_one_sent_is_an_error(
    jira: Jira, agent: Agent, operation: str, params: dict[str, Any], shown: dict[str, Any], why: str
) -> None:
    _shows(jira, shown)
    text = agent.refusal("jira_write", operation, **PARAMS[operation] | params)
    assert why in text
    assert STATE[operation] in text


@writes
def test_a_value_that_cannot_be_read_is_a_crash(jira: Jira, agent: Agent, operation: str) -> None:
    _shows(jira, {"priority": "High"})
    text = agent.crash("jira_write", operation, **PARAMS[operation], priority="High")
    assert "the answer has a priority that cannot be read" in text
    assert STATE[operation] in text
