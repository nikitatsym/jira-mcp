"""AssignIssue and UnassignIssue: Jira answers the change with nothing, so it is read back."""

from typing import Any

import httpx2
import pytest
from conftest import Agent, Jira

ASSIGN = ("PUT", "/rest/api/3/issue/X-1/assignee")
READ = ("GET", "/rest/api/3/issue/X-1")


@pytest.fixture(autouse=True)
def accepts(jira: Jira) -> None:
    jira.on(*ASSIGN, httpx2.Response(204))


def _shows(jira: Jira, **fields: Any) -> None:
    jira.on(*READ, {"key": "X-1", "fields": fields})


def test_the_user_is_assigned_and_read_back(jira: Jira, agent: Agent) -> None:
    _shows(jira, assignee={"accountId": "a-1"})

    answer = agent.call("jira_execute", "AssignIssue", issue_key="X-1", account_id="a-1")

    assert answer == {"status": "ok", "assignee": "a-1"}
    assert jira.calls == [ASSIGN, READ]
    assert jira.sent("PUT") == [{"accountId": "a-1"}]
    assert jira.requests[1].url.params["fields"] == "assignee"


def test_another_user_than_the_one_asked_for_is_an_error(jira: Jira, agent: Agent) -> None:
    _shows(jira, assignee={"accountId": "the-default"})
    text = agent.refusal("jira_execute", "AssignIssue", issue_key="X-1", account_id="a-1")
    assert "'a-1'" in text
    assert "'the-default'" in text


def test_unassigning_sends_null(jira: Jira, agent: Agent) -> None:
    _shows(jira, assignee=None)
    assert agent.call("jira_execute", "UnassignIssue", issue_key="X-1") == {"status": "ok"}
    assert jira.calls == [ASSIGN, READ]
    assert jira.sent("PUT") == [{"accountId": None}]


def test_a_user_who_is_still_there_is_an_error(jira: Jira, agent: Agent) -> None:
    _shows(jira, assignee={"accountId": "still-here"})
    text = agent.refusal("jira_execute", "UnassignIssue", issue_key="X-1")
    assert "still-here" in text
