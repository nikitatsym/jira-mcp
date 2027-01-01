import functools
from contextlib import AbstractContextManager
from typing import Any

import httpx2
from mcp_plinth import APIClient, APIError, ToolError

from .config import Settings
from .outcome import explained

# Jira stores a file before it answers; a gateway drops a call after 10 minutes.
_FILE_TIMEOUT = httpx2.Timeout(30.0, read=540.0)

_NOT_SENT = (
    httpx2.ConnectError,
    httpx2.ConnectTimeout,
    httpx2.PoolTimeout,
    httpx2.ProxyError,
    httpx2.UnsupportedProtocol,
)


class JiraClient:
    """Requests that change something need `look`: how the caller finds out whether Jira has made
    the change if the answer does not tell. The client never repeats them.
    """

    def __init__(self, *, settings: Settings, transport: httpx2.BaseTransport | None = None) -> None:
        connection = ("jira_url", "jira_email", "jira_token")
        self._missing = [name.upper() for name in connection if not getattr(settings, name)]
        self._api = APIClient(
            base_url=settings.jira_url.rstrip("/"),
            auth=(settings.jira_email, settings.jira_token),
            timeout=30.0,
            transport=transport,
        )

    def check(self) -> dict[str, Any]:
        if self._missing:
            raise ValueError(f"not set: {', '.join(self._missing)}")
        path = "/rest/api/3/myself"
        me = self.get(path)
        if not isinstance(account := me.get("accountId"), str) or not account:
            raise APIError(200, "GET", path, "the answer names no user, it has no accountId")
        # A host shows this to whoever opens its start page, so no more of the user than the name.
        return {"status": "ok", "user": me.get("displayName")}

    def get(self, path: str, *, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._api.parse(self._api.request("GET", path, params=params), dict)

    def get_list(self, path: str, *, params: dict[str, Any] | None = None) -> list[Any]:
        return self._api.parse(self._api.request("GET", path, params=params), list)

    def fetch(self, path: str, *, json: Any) -> dict[str, Any]:
        """For a POST that only reads, so that an error does not speak of a change."""
        return self._api.parse(self._api.request("POST", path, json=json), dict)

    def stream(self, path: str, *, params: dict[str, Any]) -> AbstractContextManager[httpx2.Response]:
        return self._api.stream("GET", path, params=params, timeout=_FILE_TIMEOUT)

    def post(self, path: str, *, json: Any, look: str) -> Any:
        """For a request that Jira answers without a body; then the result is None."""
        return self._change("POST", path, look, json=json)

    def post_object(self, path: str, *, json: Any, look: str) -> dict[str, Any]:
        return self._change("POST", path, look, dict, json=json)

    def upload(self, path: str, *, files: dict[str, Any], look: str) -> list[Any]:
        # Jira blocks an upload without this header.
        headers = {"X-Atlassian-Token": "no-check"}
        request = {"files": files, "headers": headers, "timeout": _FILE_TIMEOUT}
        return self._change("POST", path, look, list, **request)

    def put(self, path: str, *, json: Any, look: str) -> Any:
        return self._change("PUT", path, look, json=json)

    def put_object(
        self, path: str, *, json: Any, look: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        return self._change("PUT", path, look, dict, json=json, params=params)

    def delete(self, path: str, *, look: str, params: dict[str, Any] | None = None) -> Any:
        return self._change("DELETE", path, look, params=params)

    def _change[T](
        self, method: str, path: str, look: str, kind: type[T] | None = None, **request: Any
    ) -> T | Any:
        with explained(functools.partial(_what_is_known, look)):
            response = self._api.request(method, path, **request)
            return self._api.parse(response, kind)


def _what_is_known(look: str, exc: Exception) -> str:
    if isinstance(exc, _NOT_SENT):
        return "Nothing was sent."
    if isinstance(exc, ToolError) or (isinstance(exc, APIError) and 300 <= exc.status < 500):
        return ""
    return f"Jira may have made the change all the same. Look before you repeat it: {look}"
