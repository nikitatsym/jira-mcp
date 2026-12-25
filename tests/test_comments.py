"""add_comment and update_comment on the wire: ADF body, visibility, a lost restriction."""

from __future__ import annotations

import json

import httpx
import pytest

from jira_mcp.tools import add_comment, update_comment

RESTRICTION = {"type": "role", "value": "Administrators"}

writes = pytest.mark.parametrize(
    ("write", "args", "method", "path"),
    [
        pytest.param(
            add_comment, {"issue_key": "MCPT-1"},
            "POST", "/rest/api/3/issue/MCPT-1/comment", id="add",
        ),
        pytest.param(
            update_comment, {"issue_key": "MCPT-1", "comment_id": "7"},
            "PUT", "/rest/api/3/issue/MCPT-1/comment/7", id="update",
        ),
    ],
)


def _answer(**fields):
    comment = {"id": "7", "body": {"type": "doc", "content": []}, **fields}
    return lambda _request: httpx.Response(200, json=comment)


@writes
def test_plain_text_goes_as_adf_without_visibility(mock_jira, write, args, method, path):
    mock_jira.handler(_answer())

    assert write(**args, body="hello")["id"] == "7"

    [request] = mock_jira.requests
    assert (request.method, request.url.path) == (method, path)
    assert json.loads(request.content) == {
        "body": {
            "version": 1,
            "type": "doc",
            "content": [{"type": "paragraph", "content": [{"type": "text", "text": "hello"}]}],
        }
    }


@writes
def test_restriction_is_sent(mock_jira, write, args, method, path):
    mock_jira.handler(_answer(visibility=RESTRICTION))

    write(**args, body="hello", visibility=RESTRICTION)

    assert json.loads(mock_jira.requests[0].content)["visibility"] == RESTRICTION


@writes
def test_lost_restriction_is_an_error(mock_jira, write, args, method, path):
    mock_jira.handler(_answer())

    with pytest.raises(ValueError, match="dropped 'visibility'"):
        write(**args, body="hello", visibility=RESTRICTION)


@writes
def test_empty_answer_is_an_error(mock_jira, write, args, method, path):
    mock_jira.handler(lambda _request: httpx.Response(204))

    with pytest.raises(ValueError, match="may or may not have been saved"):
        write(**args, body="hello")
