"""Tests for update_issue: resolution rejection + returnIssue=true path."""

from __future__ import annotations

import json

import httpx
import pytest

from jira_mcp.client import APIError
from jira_mcp.tools import update_issue


@pytest.fixture(autouse=True)
def _disable_brief(monkeypatch):
    monkeypatch.setenv("MCP_JIRA_BRIEF_MAX", "0")


def _put_returns_issuebean(fields_returned: dict):
    def _h(req: httpx.Request) -> httpx.Response:
        if req.method == "PUT" and "/issue/" in req.url.path:
            return httpx.Response(200, json={
                "id": "10001",
                "key": "MCPT-1",
                "fields": fields_returned,
            })
        return httpx.Response(500, json={"err": "unexpected"})

    return _h


class TestResolutionRejection:
    def test_resolution_in_custom_fields_rejected(self, mock_jira):
        with pytest.raises(ValueError) as exc:
            update_issue(
                issue_key="MCPT-1",
                custom_fields={"resolution": {"name": "Done"}},
            )
        msg = str(exc.value)
        assert "TransitionIssue" in msg or "transition_issue" in msg

    def test_plain_fields_pass(self, mock_jira):
        mock_jira.handler(_put_returns_issuebean({"summary": "new"}))
        update_issue(issue_key="MCPT-1", summary="new")


class TestDueDate:
    @pytest.mark.parametrize("due_date", ["2026-12-01", None])
    def test_agent_sets_and_clears_it(self, mock_jira, call_tool, due_date):
        mock_jira.handler(_put_returns_issuebean({"duedate": due_date}))
        result = call_tool(
            "jira_write",
            operation="UpdateIssue",
            params={"issue_key": "MCPT-1", "due_date": due_date},
        )
        assert result.is_error is False
        [put] = mock_jira.requests
        assert json.loads(put.content) == {"fields": {"duedate": due_date}}

    def test_ignored_clearing_is_an_error(self, mock_jira):
        mock_jira.handler(_put_returns_issuebean({"summary": "x"}))
        with pytest.raises(ValueError, match="dropped 'duedate'"):
            update_issue(issue_key="MCPT-1", due_date=None)

    @pytest.mark.parametrize("due_date", ["2026-12-01", None])
    def test_previous_date_in_the_answer_is_an_error(self, mock_jira, call_tool, due_date):
        mock_jira.handler(_put_returns_issuebean({"duedate": "2026-11-30"}))
        result = call_tool(
            "jira_write",
            operation="UpdateIssue",
            params={"issue_key": "MCPT-1", "due_date": due_date},
        )
        assert result.is_error is True
        assert f"asked for {due_date!r}, the issue has '2026-11-30'" in result.content[0].text


class TestReturnIssueTrue:
    def test_uses_return_issue_query(self, mock_jira):
        mock_jira.handler(_put_returns_issuebean({"summary": "new"}))
        update_issue(issue_key="MCPT-1", summary="new")
        put = next(r for r in mock_jira.requests if r.method == "PUT")
        assert put.url.params.get("returnIssue") == "true"

    def test_only_one_request(self, mock_jira):
        """update_issue should NOT do a follow-up GET — PUT carries the issue."""
        mock_jira.handler(_put_returns_issuebean({"summary": "new"}))
        update_issue(issue_key="MCPT-1", summary="new")
        assert len(mock_jira.requests) == 1
        assert mock_jira.requests[0].method == "PUT"

    def test_silent_drop_raises(self, mock_jira):
        """Sent summary but response doesn't include it."""
        mock_jira.handler(_put_returns_issuebean({"other": "x"}))
        with pytest.raises(ValueError) as exc:
            update_issue(issue_key="MCPT-1", summary="new")
        assert "summary" in str(exc.value)

    def test_refused_value_raises(self, mock_jira):
        reason = {"errors": {"priority": "The priority selected is invalid."}}
        mock_jira.handler(lambda _request: httpx.Response(400, json=reason))
        with pytest.raises(APIError) as exc:
            update_issue(issue_key="MCPT-1", priority="No such")
        assert exc.value.body == reason

    def test_no_fields_to_update_skips_call(self, mock_jira):
        out = update_issue(issue_key="MCPT-1")
        assert out["status"] == "ok"
        # No HTTP made.
        assert mock_jira.requests == []
