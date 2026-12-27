"""After CreateIssue and UpdateIssue: which values in the answer of Jira mean that it has not taken one."""

from typing import Any

import httpx2
import pytest
from conftest import Agent, Jira
from test_create_issue import adf

ISSUE = "/rest/api/3/issue/X-1"

PARAMS = {
    "CreateIssue": {"project_key": "X", "issue_type": "Task", "summary": "s"},
    "UpdateIssue": {"issue_key": "X-1", "summary": "s"},
}
STATE = {
    "CreateIssue": "Issue X-1 was created, do not create it again",
    "UpdateIssue": "Jira has accepted the update, but not confirmed all of it. See jira_read(",
}
writes = pytest.mark.parametrize("operation", PARAMS)


def shows(jira: Jira, fields: dict[str, Any]) -> None:
    issue = {"key": "X-1", "fields": {"summary": "s", **fields}}
    jira.on("POST", "/rest/api/3/issue", httpx2.Response(201, json={"key": "X-1"}))
    jira.on("GET", ISSUE, issue)
    jira.on("PUT", ISSUE, issue)


def update(params: dict[str, Any]) -> dict[str, Any]:
    return PARAMS["UpdateIssue"] | params


@pytest.mark.parametrize(
    ("params", "shown"),
    [
        ({"summary": " new "}, {"summary": "new"}),
        ({"priority": "high"}, {"priority": {"id": "2", "name": "High"}}),
        ({"assignee": "a-1"}, {"assignee": {"accountId": "a-1", "displayName": "Jane"}}),
        # Jira picks one.
        ({"assignee": "-1"}, {"assignee": {"accountId": "the-default"}}),
        ({"reporter": None}, {"reporter": {"accountId": "the-default"}}),
        ({"reporter": "a-1"}, {"reporter": {"accountId": "a-1", "displayName": "Jane"}}),
        ({"labels": ["b", "a", "b"]}, {"labels": ["a", "b"]}),
        ({"components": ["web", "API", "web"]}, {"components": [{"id": "1", "name": "api"}, {"name": "web"}]}),
        ({"fix_versions": ["1.0"]}, {"fixVersions": [{"id": "5", "name": "1.0", "released": False}]}),
        ({"affects_versions": []}, {"versions": []}),
        ({"description": "<brief>a</brief>"}, {"description": {"type": "doc", "content": [{"type": "rule"}]}}),
        ({"environment": "a"}, {"environment": adf("b")}),
        ({"environment": " "}, {"environment": {"version": 1, "type": "doc", "content": []}}),
        ({"environment": ""}, {"environment": None}),
        ({"environment": None}, {"environment": None}),
        ({"environment": None}, {"environment": {"version": 1, "type": "doc", "content": []}}),
        ({"custom_fields": {"customfield_1": "X-9"}}, {"customfield_1": {"rewritten": True}}),
    ],
)
def test_what_jira_may_rewrite_is_no_error(
    jira: Jira, agent: Agent, params: dict[str, Any], shown: dict[str, Any]
) -> None:
    shows(jira, shown)
    assert agent.call("jira_write", "UpdateIssue", **update(params))["key"] == "X-1"


@writes
def test_each_of_them_tells_that_the_change_was_made(
    jira: Jira, agent: Agent, operation: str
) -> None:
    shows(jira, {"priority": {"name": "Low"}})
    text = agent.refusal("jira_write", operation, **PARAMS[operation], priority="High")
    assert "priority was to be 'High' and is 'Low'" in text
    assert STATE[operation] in text


@pytest.mark.parametrize(
    ("params", "shown", "why"),
    [
        ({"summary": "new"}, {"summary": "New"}, "summary was to be 'new' and is 'New'"),
        ({"priority": "High"}, {"priority": None}, "priority was to be 'High' and is None"),
        ({"assignee": "a-1"}, {"assignee": {"accountId": "a-2"}}, "assignee was to be 'a-1' and is 'a-2'"),
        ({"assignee": None}, {"assignee": {"accountId": "a-2"}}, "assignee was to be None and is 'a-2'"),
        ({"reporter": "a-1"}, {"reporter": {"accountId": "a-2"}}, "reporter was to be 'a-1' and is 'a-2'"),
        ({"reporter": "a-1"}, {"reporter": None}, "reporter was to be 'a-1' and is None"),
        ({"components": []}, {"components": [{"name": "api"}]}, "components was to be [] and is ['api']"),
        ({"fix_versions": ["1.0"]}, {"fixVersions": []}, "fixVersions was to be ['1.0'] and is []"),
        ({"affects_versions": ["1"]}, {"versions": [{"name": "2"}]}, "versions was to be ['1'] and is ['2']"),
        (
            {"environment": None},
            {"environment": {"type": "doc", "content": [{"type": "rule"}]}},
            "environment was to be None and is not",
        ),
        ({"environment": None}, {"environment": {"type": "doc"}}, "environment was to be None and is not"),
        *(
            (params, {name: empty}, f"{name} was to have a text and is empty")
            for name, params in (
                ("description", {"description": "<brief>a</brief>"}), ("environment", {"environment": "a"}),
            )
            for empty in (None, {"version": 1, "type": "doc", "content": []}, adf(""), adf(" "))
        ),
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
    jira: Jira, agent: Agent, params: dict[str, Any], shown: dict[str, Any], why: str
) -> None:
    shows(jira, shown)
    assert why in agent.refusal("jira_write", "UpdateIssue", **update(params))


def test_the_parent_and_a_cleared_description_are_compared(jira: Jira, agent: Agent) -> None:
    child = {**PARAMS["CreateIssue"], "parent_key": "x-3"}
    shows(jira, {"parent": {"id": "3", "key": "X-3"}})
    agent.call("jira_write", "CreateIssue", **child)
    for parent, shown in ((None, "None"), ({"key": "X-4"}, "'X-4'")):
        shows(jira, {"parent": parent})
        text = agent.refusal("jira_write", "CreateIssue", **child)
        assert f"parent was to be 'x-3' and is {shown}" in text

    cleared = update({"description": None})
    shows(jira, {"description": {"type": "doc", "content": [{"type": "rule"}]}})
    assert "description was to be None and is not" in agent.refusal("jira_write", "UpdateIssue", **cleared)
    shows(jira, {"description": {"version": 1, "type": "doc", "content": []}})
    answer = agent.call("jira_write", "UpdateIssue", **cleared)
    assert answer["matched"] == ["summary", "description"]


@pytest.mark.parametrize(
    ("params", "shown"),
    [
        ({}, {"summary": 5}),
        ({"priority": "High"}, {"priority": "High"}),
        ({"priority": "High"}, {"priority": {"name": 123}}),
        ({"assignee": None}, {"assignee": {"accountId": None}}),
        ({"reporter": "a-1"}, {"reporter": {}}),
        ({"due_date": None}, {"duedate": {}}),
        ({"labels": ["a"]}, {"labels": [1]}),
        ({"components": []}, {"components": None}),
        ({"components": ["a"]}, {"components": ["a"]}),
        ({"fix_versions": ["1"]}, {"fixVersions": [{"name": 1}]}),
    ],
)
def test_a_value_that_cannot_be_read_is_a_crash(
    jira: Jira, agent: Agent, params: dict[str, Any], shown: dict[str, Any]
) -> None:
    shows(jira, shown)
    text = agent.crash("jira_write", "UpdateIssue", **update(params))
    [name] = shown
    assert f"ValueError: the answer has a {name} that cannot be read" in text
    assert STATE["UpdateIssue"] in text
