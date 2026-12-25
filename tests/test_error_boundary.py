"""What an agent and the server's log get when a call fails, over a real MCP session."""

from __future__ import annotations

import logging

import httpx
import pytest

from jira_mcp import server

SECRET = "must-not-leak"


def _text(result) -> str:
    [content] = result.content
    return content.text


def _answer(status: int, **response):
    return lambda _request: httpx.Response(status, **response)


def _unreachable(_request):
    raise httpx.ConnectError(f"refused by https://proxy.example/?token={SECRET}")


def test_api_error_keeps_request_status_and_reason(mock_jira, call_tool):
    mock_jira.handler(_answer(404, json={"errorMessages": ["Issue does not exist"], "token": SECRET}))

    result = call_tool(
        "jira_read", operation="GetIssue", params={"issue_key": "TEST-1", "fields": SECRET}
    )

    assert result.is_error is True
    assert _text(result) == (
        "Error executing tool jira_read: "
        "GET https://mock.atlassian.net/rest/api/3/issue/TEST-1 -> 404: "
        "{'errorMessages': ['Issue does not exist'], 'token': <redacted>}"
    )


def test_transport_error_names_the_request(mock_jira, call_tool):
    mock_jira.handler(_unreachable)

    result = call_tool(
        "jira_read", operation="GetIssue", params={"issue_key": "TEST-1", "fields": SECRET}
    )

    assert result.is_error is True
    assert _text(result) == (
        "Error executing tool jira_read: "
        "Jira transport failure: GET /rest/api/3/issue/TEST-1: "
        "ConnectError: refused by https://proxy.example/"
    )


def test_version_tool_explains_a_failure_too(mock_jira, call_tool):
    mock_jira.handler(_answer(401, text="Client must be authenticated"))

    result = call_tool("jira_version")

    assert result.is_error is True
    assert "/rest/api/3/myself -> 401: Client must be authenticated" in _text(result)


@pytest.mark.parametrize(
    ("tool", "arguments", "reason"),
    [
        pytest.param(
            "jira_read", {"operation": "GetIssue"},
            "issue_key: Field required", id="missing-param",
        ),
        pytest.param(
            "jira_read", {"operation": "help", "params": {"search": 1}},
            "search: Input should be a valid string", id="help-param",
        ),
        pytest.param(
            "jira_read", {"operation": "DeleteIssue"},
            "Call jira_delete(operation='DeleteIssue', ...)", id="other-group",
        ),
        pytest.param(
            "jira_read", {"operation": "GetIssue", "params": {"issue_key": "TEST\n1"}},
            "Invalid non-printable ASCII character in URL", id="malformed-key",
        ),
        pytest.param(
            "jira_write",
            {
                "operation": "UploadAttachment",
                "params": {"issue_key": "TEST-1", "file_path": "/nonexistent/report.txt"},
            },
            "No such file or directory: '/nonexistent/report.txt'", id="missing-file",
        ),
    ],
)
def test_bad_input_is_explained_without_calling_jira(
    mock_jira, call_tool, tool, arguments, reason
):
    result = call_tool(tool, **arguments)

    assert result.is_error is True
    assert reason in _text(result)
    assert mock_jira.requests == []


def test_success_is_one_compact_json_block(mock_jira, call_tool):
    mock_jira.handler(_answer(200, json=[{"id": "1", "name": "High"}]))

    result = call_tool("jira_read", operation="ListPriorities")

    assert result.is_error is False
    assert result.structured_content is None
    assert _text(result) == '[{"id":"1","name":"High"}]'


def test_bug_is_not_dressed_up_as_an_expected_failure(install_ops, call_tool):
    def broken():
        """Break."""
        raise AttributeError(SECRET)

    install_ops({"jira_read": {"Broken": broken}})

    result = call_tool("jira_read", operation="Broken")

    assert result.is_error is True
    assert _text(result) == "Error executing tool jira_read"


@pytest.mark.parametrize(
    "params",
    [
        pytest.param({"issue_key": "TEST-1", "unknown": SECRET}, id="unknown-param"),
        pytest.param({"issue_key": {"password": SECRET}}, id="wrong-type"),
        pytest.param({"issue_key": "TEST-1", "fields": SECRET}, id="refused-query"),
    ],
)
def test_neither_the_answer_nor_the_log_repeats_a_secret(mock_jira, call_tool, caplog, params):
    mock_jira.handler(_answer(403, json={"api_key": SECRET}))
    caplog.set_level(logging.INFO)

    result = call_tool("jira_read", operation="GetIssue", params=params)

    assert result.is_error is True
    assert SECRET not in _text(result)
    # httpx logs whole URLs by itself, whatever this server does.
    logged = [r.getMessage() for r in caplog.records if r.name != "httpx"]
    assert any("'jira_read' failed" in line for line in logged)
    assert SECRET not in "\n".join(logged)


def test_request_error_without_a_request_is_still_explained():
    assert server._error_text(httpx.ConnectError("refused")) == (
        "Jira transport failure: REQUEST <unknown path>: ConnectError: refused"
    )


@pytest.mark.parametrize(
    ("url", "shown"),
    [
        (f"https://user:{SECRET}@jira.example/x?token={SECRET}#{SECRET}", "https://jira.example/x"),
        (f"https://jira.example:99999/x?token={SECRET}", "https://jira.example/x"),
        (f"https://[{SECRET}/x", "<redacted-url>"),
    ],
)
def test_url_in_an_error_keeps_only_host_and_path(url, shown):
    assert server._redact_error_text(f"GET {url} failed") == f"GET {shown} failed"


def test_error_text_redacts_secret_fields():
    """Container values are redacted whole: a partial match would leave the
    tail of a list or nested dict in the reported error."""
    text = server._redact_error_text(
        {"password": ["too short", "p@ssw0rd"], "api_secret": "zzz", "detail": "keep me"}
    )

    assert "p@ssw0rd" not in text
    assert "zzz" not in text
    assert "keep me" in text
