"""TransitionIssue: what goes along with the change of the status, and what of it is read back."""

from typing import Any

import httpx2
import pytest
from conftest import Agent, Jira
from test_create_issue import adf

MOVE = ("POST", "/rest/api/3/issue/X-1/transitions")
READ = ("GET", "/rest/api/3/issue/X-1")
PARAMS = {"issue_key": "X-1", "transition_id": "31"}
COMMENT = [{"add": {"body": adf("done")}}]


@pytest.fixture(autouse=True)
def moves(jira: Jira) -> None:
    jira.on(*MOVE, httpx2.Response(204))
    jira.on(*READ, lambda _: httpx2.Response(200, json={"fields": jira.sent("POST")[-1]["fields"]}))


@pytest.mark.parametrize(
    ("params", "sent"),
    [
        ({}, {}),
        ({"resolution": "Done"}, {"fields": {"resolution": {"name": "Done"}}}),
        ({"resolution": None}, {"fields": {"resolution": None}}),
        ({"comment": "done"}, {"update": {"comment": COMMENT}}),
        ({"fields": {"customfield_1": None, "labels": []}}, {"fields": {"customfield_1": None, "labels": []}}),
        ({"fields": {}, "update": {}}, {}),
        ({"update": {"resolution": [{"set": None}]}}, {"update": {"resolution": [{"set": None}]}}),
        (
            {"update": {"labels": [{"set": []}, {"add": "a"}, {"remove": "b"}], "x": [{"copy": {}}, {"edit": 0}]}},
            {"update": {"labels": [{"set": []}, {"add": "a"}, {"remove": "b"}], "x": [{"copy": {}}, {"edit": 0}]}},
        ),
        (
            {"resolution": "Done", "comment": "done", "fields": {"a": 1}, "update": {"b": [{"add": 1}]}},
            {
                "fields": {"resolution": {"name": "Done"}, "a": 1},
                "update": {"comment": COMMENT, "b": [{"add": 1}]},
            },
        ),
    ],
)
def test_the_changes_go_along_and_the_fields_are_read_back(
    jira: Jira, agent: Agent, params: dict[str, Any], sent: dict[str, Any]
) -> None:
    assert agent.call("jira_execute", "TransitionIssue", **PARAMS, **params) == {"status": "ok"}

    assert jira.sent("POST") == [{"transition": {"id": "31"}} | sent]
    assert jira.calls == ([MOVE, READ] if "fields" in sent else [MOVE])
    if "fields" in sent:
        assert jira.requests[1].url.params["fields"] == ",".join(sorted(sent["fields"]))


@pytest.mark.parametrize(
    ("params", "why"),
    [
        ({"update": {"labels": {"add": "a"}}}, "  - update.labels - Input should be a valid array"),
        ({"update": {"labels": [{"put": "a"}]}}, "  - update.labels.0.put - Extra inputs are not permitted"),
        ({"update": {"labels": [{}]}}, "  - update.labels - Value error, each object has exactly one action"),
        ({"update": {"labels": [{"add": "a", "remove": "b"}]}}, "each object has exactly one action"),
        ({"update": {"a": [{"set": 1}, {"add": 2}, {"set": 3}]}}, "  - update.a - Value error, set replaces"),
        ({"resolution": "Done", "fields": {"resolution": None}}, "resolution is passed more than once"),
        ({"resolution": None, "update": {"resolution": [{"set": None}]}}, "resolution is passed more than once"),
        ({"comment": "done", "update": {"comment": COMMENT}}, "comment is passed more than once"),
        ({"comment": "done", "fields": {"comment": {}}}, "comment is passed more than once"),
        ({"fields": {"a": 1, "b": 1}, "update": {"b": [{"set": 2}], "a": []}}, "a, b is passed more than once"),
        ({"comment": None}, "  - comment - "),
        ({"transition_id": 31}, "  - transition_id - Input should be a valid string (got 31)"),
    ],
)
def test_an_unclear_change_is_refused_before_any_request(
    jira: Jira, agent: Agent, params: dict[str, Any], why: str
) -> None:
    assert why in agent.refusal("jira_execute", "TransitionIssue", **PARAMS | params)
    assert jira.requests == []


@pytest.mark.parametrize(
    ("params", "shown", "why"),
    [
        ({"resolution": "Done"}, {"resolution": None}, "resolution was to be 'Done' and is None"),
        ({"resolution": None}, {"resolution": {"name": "Done"}}, "resolution was to be None and is 'Done'"),
        ({"fields": {"customfield_1": 1}}, {}, "customfield_1 is missing"),
    ],
)
def test_a_field_that_jira_has_not_taken_is_an_error_after_the_transition(
    jira: Jira, agent: Agent, params: dict[str, Any], shown: dict[str, Any], why: str
) -> None:
    jira.on(*READ, {"fields": shown})
    text = agent.refusal("jira_execute", "TransitionIssue", **PARAMS, **params)
    assert why in text
    assert "The transition was made, do not repeat it." in text


def test_values_as_jira_takes_them_are_no_error(jira: Jira, agent: Agent) -> None:
    jira.on(*READ, {"fields": {"priority": {"id": "2", "name": "High"}, "resolution": {"name": "Done"}}})
    fields = {"priority": {"id": "2"}}
    agent.call("jira_execute", "TransitionIssue", **PARAMS, resolution="done", fields=fields)
