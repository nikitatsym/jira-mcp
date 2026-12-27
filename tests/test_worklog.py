"""AddWorklog: how long, and since when."""

from datetime import datetime, timedelta, tzinfo
from typing import Any

import httpx2
import pytest
from conftest import Agent, Jira
from test_create_issue import adf

from jira_mcp import tools

WORKLOG = ("POST", "/rest/api/3/issue/X-1/worklog")


@pytest.fixture(autouse=True)
def saves(jira: Jira) -> None:
    def saved(_: httpx2.Request) -> httpx2.Response:
        spent = jira.sent("POST")[-1].get("timeSpentSeconds", 9000)
        return httpx2.Response(201, json={"id": "9", "timeSpentSeconds": spent})

    jira.on(*WORKLOG, saved)


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Half an hour passes between two looks at the clock."""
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
        ("2026-06-08 10:00Z", "2026-06-08T10:00:00.000+0000"),
        ("1999-06-08T10:00:00Z", "1999-06-08T10:00:00.000+0000"),
        ("2026-06-08T10:00:00+14:00", "2026-06-08T10:00:00.000+1400"),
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
        ({"time_spent_seconds": 90}, "  - time_spent_seconds - Input should be a multiple of 60"),
        ({"time_spent_seconds": 1.5}, "  - time_spent_seconds - "),
        ({"time_spent_seconds": True}, "  - time_spent_seconds - "),
        ({"time_spent_seconds": None}, "  - time_spent_seconds - "),
        ({"time_spent": "1h", "comment": None}, "  - comment - "),
        *(
            ({"time_spent": "1h", "started": started}, "  - started - Value error, pass a date, a time and Z or")
            for started in (
                None, 2026060810, "2026-06-08T10:00:00", "2026-06-08", "2026-06-08+02:00", "10:00Z",
                # Seconds or milliseconds since 1970, the first two in this century.
                "2026060810", "2026060810300", "20260608", "20260608100000",
                # For Python 10:00, with the first 1 as what stands between the date and the time.
                "20260608110000Z",
                "2026-06-08T10:00:00+01:60", "2026-06-08T10:00:00-0099", "2026-06-08T10:00:00+20:00",
            )
        ),
        ({"time_spent": "1h", "started": "2026-02-30T10:00:00Z"}, "  - started - Value error, day 30 must be"),
    ],
)
def test_an_unclear_time_is_refused_before_any_request(
    jira: Jira, agent: Agent, params: dict[str, Any], why: str
) -> None:
    assert why in agent.refusal("jira_write", "AddWorklog", issue_key="X-1", **params)
    assert jira.requests == []


def test_the_help_tells_that_seconds_are_lost(agent: Agent) -> None:
    text = agent.text("jira_write", "help", {"search": "AddWorklog"})
    assert "time_spent_seconds: Whole minutes only" in text
    assert "Jira drops the seconds" in text


@pytest.mark.parametrize("shown", [{"timeSpentSeconds": 60}, {}])
def test_another_duration_than_the_one_sent_is_an_error(
    jira: Jira, agent: Agent, shown: dict[str, int]
) -> None:
    jira.on(*WORKLOG, {"id": "9"} | shown)

    text = agent.refusal("jira_write", "AddWorklog", issue_key="X-1", time_spent_seconds=120)

    assert f"id 9 was to have 120 seconds, and Jira shows {shown.get('timeSpentSeconds')}." in text
    assert "A worklog on X-1 was saved, do not add it again." in text
    assert "delete" not in text, "nobody has asked for a restriction"
    assert jira.calls == [WORKLOG]


def test_a_wrong_duration_and_a_lost_restriction_are_both_told(jira: Jira, agent: Agent) -> None:
    jira.on(*WORKLOG, {"id": "9", "timeSpentSeconds": 60})
    only = {"type": "role", "value": "Administrators"}

    text = agent.refusal(
        "jira_write", "AddWorklog", issue_key="X-1", time_spent_seconds=120, visibility=only
    )

    assert "was to have 120 seconds, and Jira shows 60" in text
    assert "Others may be able to read the text with the id 9" in text
    assert "jira_delete.DeleteWorklog" in text
    assert text.count("do not add it again") == 1
    assert jira.calls == [WORKLOG]
