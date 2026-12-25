"""Unit-test fixtures for jira-mcp."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Annotated, Any, Literal

import httpx
import pytest
from mcp.client import Client
from mcp.types import CallToolResult
from pydantic import Field

from jira_mcp import config, server, tools
from jira_mcp.client import JiraClient
from jira_mcp.registry import UNSET, Group, op
from jira_mcp.server import _build_params_model


@pytest.fixture(autouse=True)
def _fresh_settings(monkeypatch):
    """Every test reads its own env: no settings or client left by another one."""
    monkeypatch.setattr(config, "_settings", None)
    monkeypatch.setattr(tools, "_client", None)


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "integration: end-to-end test requiring a live Jira tenant "
        "(env JIRA_URL/JIRA_EMAIL/JIRA_TOKEN/JIRA_TEST_PROJECT)",
    )


# ── Synthetic test ops ──────────────────────────────────────────────────────
#
# These exist purely to give server/help/schema something to chew on without
# importing real tools.py. They aren't registered with MCPServer — tests reach
# them directly through helper fixtures.


_TEST_READ = Group("test_read", "Synthetic read group (test-only).")
_TEST_WRITE = Group("test_write", "Synthetic write group (test-only).")
_TEST_EXECUTE = Group("test_execute", "Synthetic execute group (test-only).")


@op(_TEST_READ)
def list_things(owner: str, repo: str):
    """List things in a repository."""
    return {"owner": owner, "repo": repo}


@op(_TEST_READ)
def get_thing(thing_id: int):
    """Get a single thing by id."""
    return {"id": thing_id}


@op(_TEST_WRITE)
def create_thing(
    owner: str,
    name: str,
    body: Annotated[
        str | None,
        Field(description="Free-text body. Must contain <brief>summary</brief>."),
    ] = None,
    priority: Literal["low", "medium", "high"] = "medium",
    archived: bool = False,
):
    """Create a thing in the given owner's scope.

    Body must contain a <brief>summary</brief> tag for downstream slimming.
    """
    return {"owner": owner, "name": name, "body": body, "priority": priority,
            "archived": archived}


@op(_TEST_WRITE)
def update_thing(
    thing_id: int,
    name: str = UNSET,
    body: str | None = UNSET,
    archived: bool = UNSET,
):
    """Update an existing thing — every field is optional."""
    return {"id": thing_id, "name": name, "body": body, "archived": archived}


@op(_TEST_EXECUTE)
def transition_thing(thing_id: int, transition_id: str):
    """Trigger a state transition on a thing."""
    return {"id": thing_id, "transition_id": transition_id}


SYNTHETIC_OPS: dict[str, dict[str, Any]] = {
    "test_read": {
        "ListThings": list_things,
        "GetThing": get_thing,
    },
    "test_write": {
        "CreateThing": create_thing,
        "UpdateThing": update_thing,
    },
    "test_execute": {
        "TransitionThing": transition_thing,
    },
}


@pytest.fixture
def install_ops(monkeypatch):
    """Put `{group: {OpName: fn}}` in place of the real registry until the test ends."""

    def install(groups: dict[str, dict[str, Any]]) -> None:
        for ops in groups.values():
            for fn in ops.values():
                fn._params_model = _build_params_model(fn)
        monkeypatch.setattr(server, "_group_ops", groups)
        monkeypatch.setattr(
            server, "_all_grouped", {name: group for group, ops in groups.items() for name in ops}
        )

    return install


@pytest.fixture
def synthetic_ops(install_ops):
    install_ops(SYNTHETIC_OPS)


@pytest.fixture
def call_tool():
    """Call a registered tool the way an agent does: through an MCP client session."""

    async def call(tool: str, arguments: dict[str, Any]) -> CallToolResult:
        async with Client(server.mcp) as client:
            return await client.call_tool(tool, arguments)

    return lambda tool, **arguments: asyncio.run(call(tool, arguments))


# ── HTTP MockTransport ──────────────────────────────────────────────────────


class MockJira:
    """Record requests and return scripted responses."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.handlers: list[Callable[[httpx.Request], httpx.Response]] = []

    def handler(self, fn: Callable[[httpx.Request], httpx.Response]) -> MockJira:
        self.handlers.append(fn)
        return self

    def respond(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        for h in self.handlers:
            r = h(request)
            if r is not None:
                return r
        return httpx.Response(500, json={"err": "no handler matched"})


@pytest.fixture
def mock_jira(monkeypatch):
    """Wire every JiraClient made in the test to a MockTransport."""
    mock = MockJira()
    transport = httpx.MockTransport(mock.respond)

    real_init = JiraClient.__init__

    def _mocked_init(self, *args, **kwargs):
        real_init(self, *args, **kwargs)
        self._http = httpx.Client(
            base_url=self._http.base_url,
            headers=self._http.headers,
            transport=transport,
        )

    monkeypatch.setattr(JiraClient, "__init__", _mocked_init)
    # Force env so client construction doesn't fail.
    monkeypatch.setenv("JIRA_URL", "https://mock.atlassian.net")
    monkeypatch.setenv("JIRA_EMAIL", "test@example.com")
    monkeypatch.setenv("JIRA_TOKEN", "mock-token")
    return mock
