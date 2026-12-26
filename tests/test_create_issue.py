"""CreateIssue: the fields on the wire, and what an agent learns if the check after it fails."""

import json
from typing import Any

import httpx2
import pytest
from conftest import Agent, Answer, Jira, lost

CREATE = ("POST", "/rest/api/3/issue")
CHECK = ("GET", "/rest/api/3/issue/X-6")
NEW = {"project_key": "X", "issue_type": "Task", "summary": "s"}
BASE = {"project": {"key": "X"}, "issuetype": {"name": "Task"}, "summary": "s"}


def adf(text: str) -> dict[str, Any]:
    content = [{"type": "text", "text": text}] if text else []
    return {"version": 1, "type": "doc", "content": [{"type": "paragraph", "content": content}]}


@pytest.fixture(autouse=True)
def saves(jira: Jira) -> None:
    """Jira saves each issue as it was sent."""

    def saved(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"key": "X-6", "fields": jira.sent("POST")[-1]["fields"]})

    jira.on(*CREATE, lambda _: httpx2.Response(201, json={"id": "10006", "key": "X-6"}))
    jira.on(*CHECK, saved)


FIELDS: list[tuple[dict[str, Any], dict[str, Any]]] = [
    ({"description": "text"}, {"description": adf("text")}),
    ({"description": ""}, {"description": adf("")}),
    ({"environment": "prod"}, {"environment": adf("prod")}),
    ({"environment": None}, {"environment": None}),
    ({"priority": "High"}, {"priority": {"name": "High"}}),
    ({"priority": None}, {"priority": None}),
    ({"assignee": "a-1"}, {"assignee": {"accountId": "a-1"}}),
    ({"assignee": None}, {"assignee": None}),
    ({"reporter": "a-1"}, {"reporter": {"accountId": "a-1"}}),
    ({"reporter": None}, {"reporter": None}),
    ({"due_date": "2027-01-15"}, {"duedate": "2027-01-15"}),
    ({"due_date": None}, {"duedate": None}),
    ({"labels": ["a", "b"]}, {"labels": ["a", "b"]}),
    ({"labels": []}, {"labels": []}),
    ({"components": ["api"]}, {"components": [{"name": "api"}]}),
    ({"components": []}, {"components": []}),
    ({"fix_versions": ["1.0"]}, {"fixVersions": [{"name": "1.0"}]}),
    ({"fix_versions": []}, {"fixVersions": []}),
    ({"affects_versions": ["1.0"]}, {"versions": [{"name": "1.0"}]}),
    ({"affects_versions": []}, {"versions": []}),
    ({"custom_fields": {"customfield_1": None}}, {"customfield_1": None}),
]
"""Params that CreateIssue and UpdateIssue share, and what Jira gets."""


@pytest.mark.parametrize(
    ("params", "fields"),
    [
        *FIELDS,
        ({}, {}),
        ({"parent_key": "X-2"}, {"parent": {"key": "X-2"}}),
        ({"custom_fields": {}}, {}),
    ],
)
def test_the_fields_on_the_wire(
    jira: Jira, agent: Agent, params: dict[str, Any], fields: dict[str, Any]
) -> None:
    created = agent.call("jira_write", "CreateIssue", **NEW, **params)

    assert created == {"id": "10006", "key": "X-6"}
    assert jira.sent("POST") == [{"fields": BASE | fields}]
    [read] = [request for request in jira.requests if request.method == "GET"]
    assert read.url.params["fields"].split(",") == sorted({"summary", *fields})


@pytest.mark.parametrize(
    ("custom_fields", "why"),
    [
        ({"summary": "B"}, "['summary']"),
        ({"assignee": "a-1"}, "['assignee']"),
        ({"parent": {"key": "X-1"}}, "['parent']"),
        ({"duedate": "2027-01-15"}, "['duedate']"),
    ],
)
def test_custom_fields_do_not_replace_a_param(
    jira: Jira, agent: Agent, custom_fields: dict[str, Any], why: str
) -> None:
    text = agent.refusal("jira_write", "CreateIssue", **NEW, custom_fields=custom_fields)

    assert why in text
    assert jira.requests == []


CREATED = "Issue X-6 was created, do not create it again"


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (httpx2.Response(403, text="no permission"), f"API 403 GET {CHECK[1]}: no permission"),
        (httpx2.Response(502, text="bad gateway"), f"API 502 GET {CHECK[1]}: bad gateway"),
        (lost(httpx2.ReadError, "connection lost"), "ReadError: connection lost"),
        ({"fields": {"labels": []}}, "'summary'"),
    ],
    ids=["refused", "gateway", "no-answer", "field-dropped"],
)
def test_a_created_issue_keeps_its_key_if_the_check_is_refused(
    jira: Jira, agent: Agent, answer: Answer, reason: str
) -> None:
    jira.on(*CHECK, answer)

    text = agent.refusal("jira_write", "CreateIssue", **NEW)

    assert CREATED in text
    assert reason in text
    assert jira.calls == [CREATE, CHECK]


def test_a_created_issue_keeps_its_key_if_the_check_breaks(jira: Jira, agent: Agent) -> None:
    jira.on(*CHECK, httpx2.Response(200, text="{"))

    text = agent.crash("jira_write", "CreateIssue", **NEW)

    assert CREATED in text
    assert "expected a JSON object" in text
    assert jira.calls == [CREATE, CHECK]


def test_another_due_date_than_the_one_asked_for_is_an_error(jira: Jira, agent: Agent) -> None:
    jira.on(*CHECK, {"fields": {"summary": "s", "duedate": "2027-01-16"}})

    text = agent.refusal("jira_write", "CreateIssue", **NEW, due_date="2027-01-15")

    assert CREATED in text
    assert "'2027-01-15'" in text
    assert "'2027-01-16'" in text


def test_the_schema_has_the_required_params(agent: Agent) -> None:
    schema = agent.call("jira_write", "schema", op="CreateIssue")
    assert set(schema["required"]) == {"project_key", "issue_type", "summary"}
    assert "accountId" in json.dumps(schema["properties"]["assignee"])
