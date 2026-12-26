"""Comments and worklogs on the wire: ADF body, and a restriction that Jira has to confirm."""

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


restricted = pytest.mark.parametrize(
    ("operation", "params"),
    [
        ("AddComment", {"issue_key": "MCPT-1", "body": "internal"}),
        ("UpdateComment", {"issue_key": "MCPT-1", "comment_id": "7", "body": "internal"}),
        ("AddWorklog", {"issue_key": "MCPT-1", "time_spent": "1h", "comment": "internal"}),
    ],
)


@restricted
@pytest.mark.parametrize(
    "answer",
    [
        pytest.param({}, id="absent"),
        pytest.param({"visibility": None}, id="null"),
        pytest.param({"visibility": {}}, id="empty"),
        pytest.param({"visibility": {"type": "role", "value": "Users"}}, id="other-role"),
        pytest.param({"visibility": {**RESTRICTION, "type": "group"}}, id="other-type"),
    ],
)
def test_unconfirmed_restriction_is_an_error(mock_jira, call_tool, operation, params, answer):
    mock_jira.handler(_answer(**answer))

    result = call_tool(
        "jira_write", operation=operation, params={**params, "visibility": RESTRICTION}
    )

    assert result.is_error is True
    text = result.content[0].text
    assert "on MCPT-1 was saved with id 7, but Jira did not confirm its restriction" in text


@restricted
@pytest.mark.parametrize(
    ("asked", "answer"),
    [
        (RESTRICTION, {**RESTRICTION, "identifier": "Administrators"}),
        ({"type": "group", "identifier": "g-1"}, {"type": "group", "identifier": "g-1", "value": "x"}),
        ({"type": "role", "value": "administrators"}, RESTRICTION),
    ],
)
def test_confirmed_restriction_is_a_success(
    mock_jira, call_tool, operation, params, asked, answer
):
    mock_jira.handler(_answer(visibility=answer))

    result = call_tool("jira_write", operation=operation, params={**params, "visibility": asked})

    assert result.is_error is False


@restricted
@pytest.mark.parametrize("asked", [{}, {"type": "role"}, {"value": "x"}, {"type": "all", "value": "x"}])
def test_restriction_to_nobody_is_not_sent(mock_jira, call_tool, operation, params, asked):
    result = call_tool("jira_write", operation=operation, params={**params, "visibility": asked})

    assert result.is_error is True
    assert "Nothing was sent" in result.content[0].text
    assert mock_jira.requests == []


@writes
def test_empty_answer_is_an_error(mock_jira, write, args, method, path):
    mock_jira.handler(lambda _request: httpx.Response(204))

    with pytest.raises(ValueError, match="may or may not have been saved"):
        write(**args, body="hello")
