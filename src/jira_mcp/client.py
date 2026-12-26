import logging
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from typing import Any

import httpx2
from mcp_plinth import APIError, ToolError

from .config import Settings

_log = logging.getLogger("jira_mcp.client")

# Jira stores a file before it answers; a gateway drops a call after 10 minutes.
_FILE_TIMEOUT = httpx2.Timeout(30.0, read=540.0)


class JiraClient:
    def __init__(self, *, settings: Settings, transport: httpx2.BaseTransport | None = None) -> None:
        self.brief_max = settings.mcp_jira_brief_max
        connection = ("jira_url", "jira_email", "jira_token")
        self._missing = [name.upper() for name in connection if not getattr(settings, name)]
        self._http = httpx2.Client(
            base_url=settings.jira_url.rstrip("/"),
            auth=(settings.jira_email, settings.jira_token),
            timeout=30.0,
            transport=transport,
        )

    def check(self) -> dict[str, Any]:
        """Verify the credential; returns what `jira_version` reports as `service`."""
        if self._missing:
            raise ValueError(f"not set: {', '.join(self._missing)}")
        path = "/rest/api/3/myself"
        me = self.get(path)
        if not isinstance(account := me.get("accountId"), str) or not account:
            raise APIError(200, "GET", path, "the answer names no user, it has no accountId")
        # A host shows this to whoever opens its start page, so no more of the user than the name.
        return {"status": "ok", "user": me.get("displayName")}

    def get(self, path: str, *, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return _parsed(dict, self._send("GET", path, params=params))

    def get_list(self, path: str, *, params: dict[str, Any] | None = None) -> list[Any]:
        return _parsed(list, self._send("GET", path, params=params))

    @contextmanager
    def stream(self, path: str, *, params: dict[str, Any]) -> Iterator[httpx2.Response]:
        """A response whose body is still to be read."""
        response = self._send("GET", path, stream=True, params=params, timeout=_FILE_TIMEOUT)
        with closing(response):
            yield response

    def post(self, path: str, *, json: Any) -> Any:
        """For a request that Jira answers without a body; then the result is None."""
        return _parsed_if_any(self._send("POST", path, json=json))

    def post_object(self, path: str, *, json: Any) -> dict[str, Any]:
        return _parsed(dict, self._send("POST", path, json=json))

    def upload(self, path: str, *, files: dict[str, Any]) -> list[Any]:
        # Jira blocks an upload without this header.
        headers = {"X-Atlassian-Token": "no-check"}
        response = self._send("POST", path, files=files, headers=headers, timeout=_FILE_TIMEOUT)
        return _parsed(list, response)

    def put(self, path: str, *, json: Any) -> Any:
        """As `post`."""
        return _parsed_if_any(self._send("PUT", path, json=json))

    def put_object(
        self, path: str, *, json: Any, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        return _parsed(dict, self._send("PUT", path, json=json, params=params))

    def delete(self, path: str, *, params: dict[str, Any] | None = None) -> Any:
        """As `post`."""
        return _parsed_if_any(self._send("DELETE", path, params=params))

    def _send(
        self, method: str, path: str, *, stream: bool = False, **request: Any
    ) -> httpx2.Response:
        """The response if Jira has carried the request out, else an error with all that it says."""
        started = time.perf_counter()
        try:
            built = self._http.build_request(method, path, **request)
        except httpx2.InvalidURL as exc:
            # The address of Jira was parsed before, so the fault is in what the caller has passed.
            raise ToolError(f"Nothing was sent, the params do not make a URL: {exc}") from exc
        response = self._http.send(built, stream=stream)
        duration_ms = int((time.perf_counter() - started) * 1000)
        status = response.status_code
        if status >= 500:
            level = logging.ERROR
        elif status >= 300:
            level = logging.WARNING
        else:
            level = logging.INFO
        _log.log(level, "%s %s %d %dms", method, built.url.path, status, duration_ms)
        if response.is_success:
            return response
        with closing(response):
            response.read()
            raise APIError(status, method, built.url.path, response.text)


_WANTED: dict[type[Any], str] = {dict: "a JSON object", list: "a JSON array", object: "JSON"}


def _parsed_if_any(response: httpx2.Response) -> Any:
    return _parsed(object, response) if response.content else None


def _parsed[T](kind: type[T], response: httpx2.Response) -> T:
    """The JSON of a success; anything but `kind` breaks the contract of Jira."""
    request = response.request

    def broken(got: str) -> APIError:
        text = f"expected {_WANTED[kind]}, got {got}"
        return APIError(response.status_code, request.method, request.url.path, text)

    if not response.content:
        raise broken("an empty answer")
    try:
        data = response.json()
    except ValueError as exc:
        raise broken(f"{response.headers.get('content-type')}: {exc}") from exc
    if not isinstance(data, kind):
        raise broken(type(data).__name__)
    return data
