"""The <brief> limit belongs to the instance that serves the call, not to the process."""

from __future__ import annotations

import httpx
import pytest

from jira_mcp.client import JiraClient
from jira_mcp.config import Settings
from jira_mcp.tools import client_var

DESCRIPTION = "<brief>eight ch</brief>"

writes = pytest.mark.parametrize(
    ("operation", "params"),
    [
        ("CreateIssue", {"project_key": "X", "issue_type": "Task", "summary": "s"}),
        ("UpdateIssue", {"issue_key": "X-1"}),
    ],
)


def _accept(request: httpx.Request) -> httpx.Response:
    if request.method == "POST":
        return httpx.Response(201, json={"key": "X-1"})
    return httpx.Response(200, json={"fields": {"summary": "s", "description": {}}})


def _instance(name: str, brief_max: int) -> JiraClient:
    return JiraClient(
        settings=Settings(
            jira_url=f"https://{name}.example",
            jira_email="jane@example.com",
            jira_token="t",
            mcp_jira_brief_max=brief_max,
        )
    )


@writes
def test_each_instance_applies_its_own_limit(
    mock_jira, call_tool, monkeypatch, operation, params
):
    monkeypatch.setenv("MCP_JIRA_BRIEF_MAX", "3")
    mock_jira.handler(_accept)

    def write(client: JiraClient | None):
        token = client_var.set(client)
        try:
            return call_tool(
                "jira_write",
                operation=operation,
                params={**params, "description": DESCRIPTION},
            )
        finally:
            client_var.reset(token)

    strict = write(_instance("strict", 5))
    assert strict.is_error is True
    assert "<brief> too long: 8 chars, max 5" in strict.content[0].text
    assert mock_jira.requests == []

    assert write(_instance("lax", 8)).is_error is False
    assert {r.url.host for r in mock_jira.requests} == {"lax.example"}

    own = write(None)
    assert own.is_error is True
    assert "max 3" in own.content[0].text
