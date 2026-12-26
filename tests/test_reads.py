"""Reads: short rows unless the caller names the fields, and nothing unreadable passed off as empty."""

from typing import Any

import pytest
from conftest import Agent, Jira
from test_create_issue import adf

ISSUE = "/rest/api/3/issue/X-1"
SEARCH = "/rest/api/3/search/jql"
ROW = {
    "id": "1",
    "key": "X-1",
    "fields": {
        "summary": "s",
        "status": {"id": "3", "name": "Open"},
        "priority": None,
        "issuetype": {"name": "Task"},
        "assignee": {"accountId": "a-1", "displayName": "Jane"},
        "labels": [],
        "updated": "2026-01-01",
        "created": "2025-01-01",
    },
}
SHORT = {
    "key": "X-1", "summary": "s", "updated": "2026-01-01", "labels": [], "status": "Open",
    "priority": None, "issuetype": "Task", "assignee": "Jane",
}


def test_a_search_gives_short_rows_on_every_page(jira: Jira, agent: Agent) -> None:
    jira.on("GET", SEARCH, {"issues": [ROW], "nextPageToken": "t-2", "isLast": False})

    first = agent.call("jira_read", "SearchIssues", jql="project = X")
    token = first["nextPageToken"]
    second = agent.call("jira_read", "SearchIssues", jql="project = X", limit=0, next_page_token=token)

    assert first == second == {"issues": [SHORT], "nextPageToken": "t-2", "isLast": False}
    one, two = (request.url.params for request in jira.requests)
    fields = "assignee,description,issuetype,key,labels,priority,status,summary,updated"
    assert dict(one) == {"jql": "project = X", "maxResults": "20", "fields": fields}
    assert dict(two) == dict(one) | {"maxResults": "0", "nextPageToken": "t-2"}


@pytest.mark.parametrize("fields", ["summary,created", ""])
def test_only_named_fields_turn_the_short_form_off(jira: Jira, agent: Agent, fields: str) -> None:
    jira.on("GET", SEARCH, {"issues": [ROW]})
    jira.on("GET", ISSUE, ROW)

    assert agent.call("jira_read", "SearchIssues", jql="x", fields=fields) == {"issues": [ROW]}
    assert agent.call("jira_read", "GetIssue", issue_key="X-1", fields=fields) == ROW

    assert [request.url.params["fields"] for request in jira.requests] == [fields, fields]


LONG = "a" * 201
RESTRICTED = {"type": "role", "value": "Administrators"}
COMMENTS = {
    "total": 3,
    "comments": [
        {"id": "7", "author": {"displayName": "Jane", "avatarUrls": {}}, "created": "c", "updated": "u",
         "body": {"type": "doc", "content": [*adf("one")["content"], *adf("two")["content"]]}},
        {"id": 8, "author": None, "body": adf(LONG), "visibility": RESTRICTED, "jsdPublic": False},
    ],
}
SHORT_COMMENTS = {
    "total": 3,
    "comments": [
        {"id": "7", "author": "Jane", "created": "c", "updated": "u", "body": "one\ntwo"},
        {"id": "8", "author": None, "body": LONG[:200], "truncated": True, "visibility": RESTRICTED,
         "jsdPublic": False},
    ],
}


@pytest.mark.parametrize(
    ("operation", "params", "path", "name", "row", "shown"),
    [
        ("SearchIssues", {"jql": "x"}, SEARCH, "issues", {"key": "X-1", "fields": {}}, {"key": "X-1"}),
        (
            "SearchIssues", {"jql": "x"}, SEARCH, "issues",
            {"key": "X-1", "fields": {"assignee": None, "priority": None, "status": {"name": "Open"}}},
            {"key": "X-1", "assignee": None, "priority": None, "status": "Open"},
        ),
        (
            "SearchIssues", {"jql": "x"}, SEARCH, "issues",
            {"key": "X-1", "fields": {"assignee": {"accountId": "a-1"}, "status": {"id": "3", "name": None}}},
            {"key": "X-1", "assignee": {"accountId": "a-1"}, "status": {"id": "3", "name": None}},
        ),
        ("GetIssueComments", {"issue_key": "X-1"}, f"{ISSUE}/comment", "comments", {"id": "7"}, {"id": "7"}),
        (
            "GetIssueComments", {"issue_key": "X-1"}, f"{ISSUE}/comment", "comments",
            {"id": "7", "author": {"accountId": "a-1"}, "updated": None, "body": None},
            {"id": "7", "author": {"accountId": "a-1"}, "updated": None, "body": None},
        ),
        (
            "GetIssueComments", {"issue_key": "X-1"}, f"{ISSUE}/comment", "comments",
            {"id": "7", "body": ""}, {"id": "7", "body": ""},
        ),
    ],
)
def test_null_is_shown_only_where_jira_shows_it(
    jira: Jira, agent: Agent, operation: str, params: dict[str, Any], path: str, name: str, row: Any, shown: Any
) -> None:
    jira.on("GET", path, {name: [row]})
    assert agent.call("jira_read", operation, **params) == {name: [shown]}


def test_a_status_and_a_field_have_only_what_jira_sends(jira: Jira, agent: Agent) -> None:
    statuses = [
        {"id": "3", "name": "Open", "statusCategory": {"name": "To Do"}, "iconUrl": "u"},
        {"id": "4", "statusCategory": None},
        {"id": "5"},
    ]
    jira.on("GET", "/rest/api/3/status", statuses)
    assert agent.call("jira_read", "ListStatuses") == [
        {"id": "3", "name": "Open", "category": "To Do"}, {"id": "4", "category": None}, {"id": "5"},
    ]
    jira.on("GET", "/rest/api/3/field", [{"id": "a", "custom": False, "schema": {}}, {"id": "b"}])
    assert agent.call("jira_read", "ListFields") == [{"id": "a", "custom": False}, {"id": "b"}]


def _paragraph(*nodes: dict[str, Any]) -> dict[str, Any]:
    return {"type": "paragraph", "content": list(nodes)}


def _text(text: str, *marks: str) -> dict[str, Any]:
    return {"type": "text", "text": text, "marks": [{"type": mark} for mark in marks]}


MENTION = {"type": "mention", "attrs": {"id": "a-1", "text": "@Jane"}}
CARD = {"type": "inlineCard", "attrs": {"url": "https://x.example/1"}}
MEDIA = {"type": "mediaSingle", "content": [{"type": "media", "attrs": {"id": "1", "type": "file"}}]}


@pytest.mark.parametrize(
    ("nodes", "text"),
    [
        ([_paragraph(_text("a "), _text("bold", "strong"), _text(" word"))], "a bold word"),
        ([_paragraph(MENTION, _text(" review "), CARD)], "@Jane review https://x.example/1"),
        ([_paragraph(_text("a"), {"type": "hardBreak"}, _text("b"))], "a\nb"),
        ([_paragraph(_text("a")), _paragraph(), {"type": "paragraph"}, _paragraph(_text("b"))], "a\n\n\nb"),
        ([{"type": "bulletList", "content": [{"type": "listItem", "content": [_paragraph(_text(item))]}
                                             for item in "ab"]}], "a\nb"),
        ([MEDIA], "[media]"),
        ([_paragraph(_text("see")), MEDIA], "see\n[media]"),
        ([], ""),
        ([_paragraph({"type": "mention", "attrs": {"id": "a-1"}})], "[mention]"),
        ([_paragraph({"type": "mention", "attrs": {"id": "a-1", "text": ""}})], "[mention]"),
        ([{"type": "embedCard", "attrs": {"text": "", "url": "https://x.example/1"}}], "https://x.example/1"),
        ([{"type": "chart", "content": []}, _paragraph(_text("a"))], "[chart]\na"),
        ([{"type": "blockCard", "attrs": {"data": {}}}, {"type": "rule"}], "[blockCard]\n[rule]"),
        ([_paragraph({"type": "text"}, {"type": "text", "text": 5})], "[text][text]"),
    ],
)
def test_a_preview_has_all_pieces_of_a_comment(
    jira: Jira, agent: Agent, nodes: list[dict[str, Any]], text: str
) -> None:
    body = {"type": "doc", "version": 1, "content": nodes}
    jira.on("GET", f"{ISSUE}/comment", {"comments": [{"id": "7", "body": body}]})
    answer = agent.call("jira_read", "GetIssueComments", issue_key="X-1")
    assert answer == {"comments": [{"id": "7", "body": text}]}


def test_a_comment_whose_text_cannot_be_read_is_named(jira: Jira, agent: Agent) -> None:
    for body in (5, {"type": "doc", "content": [None]}):
        jira.on("GET", f"{ISSUE}/comment", {"comments": [{"id": "7"}, {"id": "8", "body": body}]})
        text = agent.crash("jira_read", "GetIssueComments", issue_key="X-1")
        assert "a part of the text is no object" in text
        assert "This is about comments[1] of the answer." in text


def test_a_cut_comment_and_a_restricted_one_are_marked(jira: Jira, agent: Agent) -> None:
    jira.on("GET", f"{ISSUE}/comment", COMMENTS)
    assert agent.call("jira_read", "GetIssueComments", issue_key="X-1", limit=2) == SHORT_COMMENTS
    assert jira.requests[0].url.params["maxResults"] == "2"


def test_an_issue_comes_without_what_is_seldom_needed(jira: Jira, agent: Agent) -> None:
    fields = {
        "summary": "s", "worklog": {"total": 1}, "customfield_1": None, "customfield_2": 0,
        "comment": COMMENTS, "reporter": {"accountId": "a-1", "avatarUrls": {"16x16": "u"}},
    }
    jira.on("GET", ISSUE, {"key": "X-1", "names": {"summary": "Summary"}, "fields": fields})

    issue = agent.call("jira_read", "GetIssue", issue_key="X-1", expand="names")

    assert dict(jira.requests[0].url.params) == {"expand": "names"}
    assert issue == {
        "key": "X-1",
        "names": {"summary": "Summary"},
        "fields": {
            "summary": "s", "customfield_2": 0, "comment": SHORT_COMMENTS, "reporter": {"accountId": "a-1"},
        },
    }


def test_filters_are_sent_only_if_passed(jira: Jira, agent: Agent) -> None:
    jira.on("GET", "/rest/agile/1.0/board", {"values": []})
    jira.on("GET", "/rest/agile/1.0/board/5/sprint", {"values": []})

    agent.call("jira_read", "ListBoards")
    agent.call("jira_read", "ListBoards", project_key="X")
    agent.call("jira_read", "ListSprints", board_id=5)
    agent.call("jira_read", "ListSprints", board_id=5, state="active,future")
    sent = [dict(request.url.params) for request in jira.requests]

    assert sent == [
        {"maxResults": "20"},
        {"maxResults": "20", "projectKeyOrId": "X"},
        {"maxResults": "20"},
        {"maxResults": "20", "state": "active,future"},
    ]


@pytest.mark.parametrize(
    ("operation", "params"),
    [
        ("SearchIssues", {"jql": "x", "next_page_token": None}),
        ("SearchIssues", {"jql": "x", "fields": None}),
        ("GetIssue", {"issue_key": "X-1", "expand": None}),
        ("ListBoards", {"project_key": None}),
        ("ListSprints", {"board_id": 5, "state": None}),
    ],
)
def test_null_does_not_stand_for_an_omitted_filter(
    jira: Jira, agent: Agent, operation: str, params: dict[str, Any]
) -> None:
    assert " - Input should be a valid string" in agent.refusal("jira_read", operation, **params)
    assert jira.requests == []


BLOCKS = {"id": "1010", "name": "Blocks", "inward": "is blocked by", "outward": "blocks"}
LINK = {"id": 5, "type": BLOCKS, "outwardIssue": {"key": "X-2"}}
FILE = {"id": 10, "filename": "a.txt", "size": 1, "mimeType": "text/plain", "created": "c", "author": {}}


@pytest.mark.parametrize(
    ("operation", "field", "found", "shown"),
    [
        ("ListIssueLinks", "issuelinks", [], []),
        (
            "ListIssueLinks",
            "issuelinks",
            [
                LINK,
                {"id": "6", "type": BLOCKS, "inwardIssue": {"key": "X-3"}},
                {"id": "7", "type": {"name": "Relates"}, "inwardIssue": {"key": "X-4"}},
            ],
            [
                {"id": "5", "type": "Blocks", "direction": "outward", "phrase": "blocks", "other_key": "X-2"},
                {"id": "6", "type": "Blocks", "direction": "inward", "phrase": "is blocked by", "other_key": "X-3"},
                {"id": "7", "type": "Relates", "direction": "inward", "other_key": "X-4"},
            ],
        ),
        ("ListAttachments", "attachment", [], []),
        (
            "ListAttachments",
            "attachment",
            [FILE],
            [{"id": "10", "filename": "a.txt", "size": 1, "mimeType": "text/plain", "created": "c"}],
        ),
    ],
)
def test_a_list_of_an_issue_is_empty_only_if_jira_says_so(
    jira: Jira, agent: Agent, operation: str, field: str, found: list[Any], shown: list[Any]
) -> None:
    jira.on("GET", ISSUE, {"fields": {field: found}})
    assert agent.call("jira_read", operation, issue_key="X-1") == shown
    assert dict(jira.requests[0].url.params) == {"fields": field}

    for hidden in ({}, {field: None}):
        jira.on("GET", ISSUE, {"fields": hidden})
        text = agent.refusal("jira_read", operation, issue_key="X-1")
        assert f"Jira does not show the field {field} of this issue" in text
    jira.on("GET", ISSUE, {"key": "X-1"})
    assert "the answer has no fields" in agent.crash("jira_read", operation, issue_key="X-1")


LISTS: list[tuple[str, dict[str, Any], str, str, Any]] = [
    ("SearchIssues", {"jql": "x"}, SEARCH, "issues", ROW),
    ("GetSprintIssues", {"sprint_id": 4}, "/rest/agile/1.0/sprint/4/issue", "issues", ROW),
    ("GetBoardBacklog", {"board_id": 5}, "/rest/agile/1.0/board/5/backlog", "issues", ROW),
    ("GetIssueComments", {"issue_key": "X-1"}, f"{ISSUE}/comment", "comments", {"id": "7"}),
    ("GetIssueWatchers", {"issue_key": "X-1"}, f"{ISSUE}/watchers", "watchers", {"accountId": "a"}),
    ("ListProjects", {}, "/rest/api/3/project/search", "values", {"key": "X"}),
    ("ListBoards", {}, "/rest/agile/1.0/board", "values", {"id": 5}),
    ("ListStatuses", {}, "/rest/api/3/status", "statuses", {"id": "3"}),
    ("ListFields", {}, "/rest/api/3/field", "fields", {"id": "summary"}),
    ("SearchUsers", {"query": "j"}, "/rest/api/3/user/search", "users", {"accountId": "a"}),
    ("ListIssueLinks", {"issue_key": "X-1"}, ISSUE, "issuelinks", LINK),
    ("ListAttachments", {"issue_key": "X-1"}, ISSUE, "attachment", FILE),
]
BARE = ("ListStatuses", "ListFields", "SearchUsers")


@pytest.mark.parametrize("operation", ["SearchIssues", "GetSprintIssues", "GetBoardBacklog"])
def test_the_description_of_an_issue_stays_out_of_its_row(
    jira: Jira, agent: Agent, operation: str
) -> None:
    _, params, path, name, _ = next(entry for entry in LISTS if entry[0] == operation)
    fields = {"summary": "s", "description": adf("long")}
    jira.on("GET", path, {name: [{"key": "X-1", "fields": fields}]})
    assert agent.call("jira_read", operation, **params) == {name: [{"key": "X-1", "summary": "s"}]}
    assert "description" in jira.requests[0].url.params["fields"].split(",")


@pytest.mark.parametrize(("operation", "params", "path", "name", "row"), LISTS)
def test_a_row_that_cannot_be_read_is_named_and_not_left_out(
    jira: Jira, agent: Agent, operation: str, params: dict[str, Any], path: str, name: str, row: Any
) -> None:
    def answer(rows: Any) -> Any:
        if path == ISSUE:
            return {"fields": {name: rows}}
        return rows if operation in BARE else {name: rows}

    jira.on("GET", path, answer([row]))
    assert agent.call("jira_read", operation, **params)
    for broken in ("text", None, 5):
        jira.on("GET", path, answer([row, broken]))
        text = agent.crash("jira_read", operation, **params)
        assert f"{name}[1] of the answer is no object" in text
    if operation not in BARE:
        jira.on("GET", path, answer("text"))
        assert f"the answer has no list {name}" in agent.crash("jira_read", operation, **params)


@pytest.mark.parametrize("operation", ["SearchIssues", "ListIssueLinks", "ListAttachments"])
def test_a_row_without_its_key_or_id_is_named(jira: Jira, agent: Agent, operation: str) -> None:
    _, params, path, name, row = next(entry for entry in LISTS if entry[0] == operation)
    key = "key" if name == "issues" else "id"
    for bad in (None, "", " ", True, {}):
        rows = [row, row | {key: bad}]
        jira.on("GET", path, {"fields": {name: rows}} if path == ISSUE else {name: rows})
        text = agent.crash("jira_read", operation, **params)
        assert f"the answer has no {key}" in text
        assert f"This is about {name}[1] of the answer." in text


def test_watchers_that_are_not_shown_are_not_said_to_be_none(jira: Jira, agent: Agent) -> None:
    jira.on("GET", f"{ISSUE}/watchers", {"watchCount": 3})
    assert agent.call("jira_read", "GetIssueWatchers", issue_key="X-1") == {"watchCount": 3}
