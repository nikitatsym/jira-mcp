"""A synthetic Jira, and an agent that calls the server through MCP."""

import json
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx2
import pytest
from anyio.from_thread import BlockingPortal, start_blocking_portal
from mcp.types import CallToolResult, TextContent
from mcp_plinth import LocalFiles, Server, use_files
from mcp_plinth.files import current_files
from mcp_plinth.testing import Session, connect

# The schemas tell the limit of a <brief>, so it has to go before the server is imported.
os.environ.pop("MCP_BRIEF_MAX", None)

from jira_mcp import JiraClient, Settings
from jira_mcp.tools import server

STARTED_WITH = dict(os.environ)
"""Where the integration tests may find the sandbox."""

# These may name a working Jira, and the place where a live server reports its crashes.
_NOT_FOR_TESTS = {*Settings.model_fields, "jira_test_project", "sentry_dsn", "glitchtip_dsn"}
for _name in [name for name in os.environ if name.lower() in _NOT_FOR_TESTS]:
    del os.environ[_name]

# How a server with --http treats files, until something else is chosen.
NO_FILES = current_files()

URL = "https://jira.example"
EMAIL = "jane@example.com"
TOKEN = "synthetic-token"

Answer = Any
"""JSON for status 200, a response, an exception, or a function that makes one of the request."""


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "integration: writes to the Jira Cloud sandbox, see README, Development"
    )


class Jira:
    """Answers what a test tells it to, and keeps the requests."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self._answers: dict[tuple[str, str], Answer] = {}

    def on(self, method: str, path: str, answer: Answer) -> None:
        self._answers[method, path] = answer

    def client(self, **settings: Any) -> JiraClient:
        connection = {"jira_url": URL, "jira_email": EMAIL, "jira_token": TOKEN}
        return JiraClient(
            settings=Settings(**{**connection, **settings}),
            transport=httpx2.MockTransport(self.respond),
        )

    def respond(self, request: httpx2.Request) -> httpx2.Response:
        request.read()
        self.requests.append(request)
        key = (request.method, request.url.path)
        assert key in self._answers, f"the test expects no {request.method} {request.url.path}"
        answer = self._answers[key]
        if callable(answer):
            answer = answer(request)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, httpx2.Response):
            return answer
        return httpx2.Response(200, json=answer)

    @property
    def calls(self) -> list[tuple[str, str]]:
        return [(request.method, request.url.path) for request in self.requests]

    def sent(self, method: str) -> list[Any]:
        """The JSON of the requests with this method."""
        return [json.loads(r.content) for r in self.requests if r.method == method]


class Agent:
    """Calls operations through an MCP session, as an agent does."""

    def __init__(self, portal: BlockingPortal, session: Session) -> None:
        self._portal = portal
        self._client = session.client

    def tool(self, name: str, arguments: dict[str, Any] | None = None) -> CallToolResult:
        """The answer as it is, a failed one too."""
        return self._portal.call(self._client.call_tool, name, arguments or {})

    def tools(self) -> dict[str, Any]:
        return {tool.name: tool for tool in self._portal.call(self._client.list_tools).tools}

    def text(self, group: str, operation: str, params: dict[str, Any] | None = None) -> str:
        result = self.tool(group, {"operation": operation, "params": params or {}})
        assert not result.is_error, text_of(result)
        return text_of(result)

    def call(self, group: str, operation: str, /, **params: Any) -> Any:
        """The parsed answer of an operation that succeeds."""
        return json.loads(self.text(group, operation, params))

    def refusal(self, group: str, operation: str, /, **params: Any) -> str:
        """The message of an operation that is refused."""
        text = self._failure(group, operation, params)
        assert not text.startswith("Traceback "), text
        return text

    def crash(self, group: str, operation: str, /, **params: Any) -> str:
        """The traceback of an operation that breaks."""
        text = self._failure(group, operation, params)
        assert text.startswith("Traceback "), text
        return text

    def _failure(self, group: str, operation: str, params: dict[str, Any]) -> str:
        result = self.tool(group, {"operation": operation, "params": params})
        assert result.is_error, text_of(result)
        return text_of(result)


def text_of(result: CallToolResult) -> str:
    [block] = result.content
    assert isinstance(block, TextContent)
    return block.text


@contextmanager
def agent_of(client: JiraClient | None, server: Server[JiraClient] = server) -> Iterator[Agent]:
    """An agent whose session lives in a background event loop, so that tests stay synchronous."""
    with (
        start_blocking_portal() as portal,
        portal.wrap_async_context_manager(connect(server, client)) as session,
    ):
        yield Agent(portal, session)


@pytest.fixture
def jira() -> Jira:
    return Jira()


@pytest.fixture
def agent(jira: Jira) -> Iterator[Agent]:
    """An agent of the synthetic Jira."""
    with agent_of(jira.client()) as calls:
        yield calls


@pytest.fixture(autouse=True)
def answered_files(tmp_path: Path) -> Iterator[Path]:
    """Files as over stdio, with the answers in this directory; the mode is for the whole process."""
    before = current_files()
    directory = tmp_path / "answered"
    directory.mkdir()
    use_files(LocalFiles(directory))
    yield directory
    use_files(before)


def lost(error: type[httpx2.TransportError], text: str) -> Callable[[httpx2.Request], Exception]:
    """An answer that does not come."""
    return lambda request: error(text, request=request)
