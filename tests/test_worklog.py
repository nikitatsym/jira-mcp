"""AddWorklog: how long, and since when."""

from datetime import datetime, timedelta, tzinfo
from typing import Any

import pytest
from conftest import Agent, Jira
from test_create_issue import adf

from jira_mcp import tools

WORKLOG = ("POST", "/rest/api/3/issue/X-1/worklog")


@pytest.fixture(autouse=True)
def clock(jira: Jira, monkeypatch: pytest.MonkeyPatch) -> None:
    """Half an hour passes between two looks at the clock."""
    jira.on(*WORKLOG, {"id": "9"})
    times = (datetime(2026, 1, 17, 12, 34, 0, 56_789) + n * timedelta(minutes=30) for n in range(9))

    class Clock(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return next(times).replace(tzinfo=tz)

    monkeypatch.setattr(tools, "datetime", Clock)


def test_without_a_start_the_time_of_each_call_is_sent(jira: Jira, agent: Agent) -> None:
    for _ in range(2):
        agent.call("jira_write", "AddWorklog", issue_key="X-1", time_spent="2h 30m")
    assert jira.sent("POST") == [
        {"timeSpent": "2h 30m", "started": "2026-01-17T12:34:00.056+0000"},
        {"timeSpent": "2h 30m", "started": "2026-01-17T13:04:00.056+0000"},
    ]


@pytest.mark.parametrize(
    ("started", "sent"),
    [
        ("2026-06-08T10:00:00+02:00", "2026-06-08T10:00:00.000+0200"),
        ("2026-06-08T10:00:00.123456Z", "2026-06-08T10:00:00.123+0000"),
        ("2026-06-08T10:00:00.000+0000", "2026-06-08T10:00:00.000+0000"),
        ("2026-06-08T10:00:00-09:30", "2026-06-08T10:00:00.000-0930"),
    ],
)
def test_a_start_is_sent_as_jira_reads_it(
    jira: Jira, agent: Agent, started: str, sent: str
) -> None:
    params = {"time_spent_seconds": 60, "comment": "", "started": started}
    agent.call("jira_write", "AddWorklog", issue_key="X-1", **params)
    assert jira.sent("POST") == [{"timeSpentSeconds": 60, "comment": adf(""), "started": sent}]


@pytest.mark.parametrize(
    ("params", "why"),
    [
        ({}, "pass exactly one of time_spent and time_spent_seconds"),
        ({"time_spent": "1h", "time_spent_seconds": 3600}, "pass exactly one of time_spent and"),
        ({"time_spent": ""}, "  - time_spent - "),
        ({"time_spent": " "}, "  - time_spent - "),
        ({"time_spent": None}, "  - time_spent - "),
        ({"time_spent_seconds": 0}, "  - time_spent_seconds - "),
        ({"time_spent_seconds": -60}, "  - time_spent_seconds - "),
        ({"time_spent_seconds": 1.5}, "  - time_spent_seconds - "),
        ({"time_spent_seconds": True}, "  - time_spent_seconds - "),
        ({"time_spent_seconds": None}, "  - time_spent_seconds - "),
        ({"time_spent": "1h", "comment": None}, "  - comment - "),
        ({"time_spent": "1h", "started": None}, "  - started - "),
        ({"time_spent": "1h", "started": "2026-06-08T10:00:00"}, "  - started - Input should have timezone"),
        ({"time_spent": "1h", "started": "2026-06-08"}, "  - started - "),
        ({"time_spent": "1h", "started": "20260608"}, "  - started - Value error, this is the year 1970"),
        ({"time_spent": "1h", "started": "20260608100000"}, "  - started - Value error, this is the year 2612"),
    ],
)
def test_an_unclear_time_is_refused_before_any_request(
    jira: Jira, agent: Agent, params: dict[str, Any], why: str
) -> None:
    assert why in agent.refusal("jira_write", "AddWorklog", issue_key="X-1", **params)
    assert jira.requests == []
