"""Reads: short rows unless the caller names the fields, and nothing unreadable passed off as empty."""

from typing import Any

import httpx2
import pytest
from conftest import Agent, Jira
from mcp_plinth.operation import params_schema
from test_create_issue import adf

from jira_mcp.tools import server

ISSUE = "/rest/api/3/issue/X-1"
SEARCH = "/rest/api/3/search/jql"
BULK = "/rest/api/3/issue/bulkfetch"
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


@pytest.fixture(autouse=True)
def no_descriptions(jira: Jira) -> None:
    jira.on("POST", BULK, {"issues": []})


def test_a_search_gives_short_rows_on_every_page(jira: Jira, agent: Agent) -> None:
    jira.on("GET", SEARCH, {"issues": [ROW], "nextPageToken": "t-2", "isLast": False})
    first = agent.call("jira_read", "SearchIssues", jql="project = X")
    assert first == {"issues": [SHORT], "nextPageToken": "t-2", "isLast": False}

    jira.on("GET", SEARCH, {"issues": [ROW | {"key": "X-2"}], "isLast": True})
    token = first["nextPageToken"]
    second = agent.call("jira_read", "SearchIssues", jql="project = X", limit=5, next_page_token=token)
    assert second == {"issues": [SHORT | {"key": "X-2"}], "isLast": True}

    one, two = (request.url.params for request in jira.requests)
    fields = "assignee,issuetype,key,labels,priority,status,summary,updated,description"
    assert dict(one) == {"jql": "project = X", "maxResults": "20", "fields": fields}
    assert dict(two) == dict(one) | {"maxResults": "5", "nextPageToken": "t-2"}


def test_every_limit_is_at_least_one(jira: Jira, agent: Agent) -> None:
    limits = {
        operation.name: schema["limit"]
        for operation in server.operations
        if "limit" in (schema := params_schema(operation.params)["properties"])
    }
    assert {name: limit.get("minimum") for name, limit in limits.items()} == dict.fromkeys(limits, 1)
    assert "SearchIssues" in limits

    text = agent.refusal("jira_read", "GetIssueChangelog", issue_key="X-1", limit=0)
    assert "  - limit - Input should be greater than or equal to 1" in text
    assert jira.requests == []


def test_a_search_takes_as_many_rows_as_jira(jira: Jira, agent: Agent) -> None:
    jira.on("GET", SEARCH, {"issues": []})
    agent.call("jira_read", "SearchIssues", jql="x", limit=5000)
    text = agent.refusal("jira_read", "SearchIssues", jql="x", limit=5001)
    assert "  - limit - Input should be less than or equal to 5000" in text
    assert len(jira.requests) == 1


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


DESCRIPTIONS: dict[str, tuple[Any, str | None]] = {
    "1": (adf("<brief>Login fails</brief>"), "Login fails"),
    "2": (
        {"type": "doc", "content": [
            _paragraph(_text("<brief>Login "), _text("fails", "strong"), _text(" after\ta reset</brief>")),
            _paragraph(_text("The rest.")),
        ]},
        "Login fails after a reset",
    ),
    "3": ({"type": "doc", "content": [_paragraph(_text("<brief>one")), _paragraph(_text("two</brief>"))]}, "one two"),
    "4": (adf("no tag"), None),
    "5": (None, None),
}


def test_a_search_shows_the_brief_in_the_place_of_the_description(jira: Jira, agent: Agent) -> None:
    rows = [{"key": f"X-{n}", "fields": {"summary": "s", "description": d}} for n, (d, _) in DESCRIPTIONS.items()]
    jira.on("GET", SEARCH, {"issues": rows})
    assert agent.call("jira_read", "SearchIssues", jql="x") == {
        "issues": [{"key": f"X-{n}", "summary": "s", "brief": brief} for n, (_, brief) in DESCRIPTIONS.items()]
    }
    assert agent.call("jira_read", "SearchIssues", jql="x", fields="summary,description") == {"issues": rows}


agile = pytest.mark.parametrize(
    ("operation", "params", "path"),
    [
        ("GetSprintIssues", {"sprint_id": 4}, "/rest/agile/1.0/sprint/4/issue"),
        ("GetBoardBacklog", {"board_id": 5}, "/rest/agile/1.0/board/5/backlog"),
    ],
)


@agile
def test_the_agile_lists_take_the_brief_from_the_document_and_not_from_wiki_markup(
    jira: Jira, agent: Agent, operation: str, params: dict[str, int], path: str
) -> None:
    ids = [*DESCRIPTIONS, "6"]
    jira.on("GET", path, {"issues": [{"id": n, "key": f"X-{n}", "fields": {"summary": "s"}} for n in ids]})
    documents = [{"id": n, "key": f"X-{n}", "fields": {"description": d}} for n, (d, _) in DESCRIPTIONS.items()]
    jira.on("POST", BULK, {"issues": documents[::-1]})

    assert agent.call("jira_read", operation, **params) == {
        "issues": [
            *({"key": f"X-{n}", "summary": "s", "brief": brief} for n, (_, brief) in DESCRIPTIONS.items()),
            # Jira does not show this one any more, so nothing is known of its description.
            {"key": "X-6", "summary": "s"},
        ]
    }
    assert "description" not in jira.requests[0].url.params["fields"].split(",")
    assert jira.sent("POST") == [{"issueIdsOrKeys": ids, "fields": ["description"]}]


@agile
def test_descriptions_are_fetched_by_the_hundred(
    jira: Jira, agent: Agent, operation: str, params: dict[str, int], path: str
) -> None:
    def documents(_: httpx2.Request) -> httpx2.Response:
        asked = jira.sent("POST")[-1]["issueIdsOrKeys"]
        shown = [{"id": n, "fields": {"description": adf(f"<brief>{n}</brief>")}} for n in asked]
        return httpx2.Response(200, json={"issues": shown})

    jira.on("POST", BULK, documents)
    for count, requests in ((0, []), (100, [100]), (101, [100, 1])):
        jira.requests.clear()
        jira.on("GET", path, {"issues": [{"id": str(n), "key": f"X-{n}", "fields": {}} for n in range(count)]})
        rows = agent.call("jira_read", operation, **params, limit=1000)["issues"]
        assert rows == [{"key": f"X-{n}", "brief": str(n)} for n in range(count)]
        assert [len(sent["issueIdsOrKeys"]) for sent in jira.sent("POST")] == requests


@agile
@pytest.mark.parametrize("failed", [["0"], ["100"], ["3", "7"]], ids=["first", "second batch", "two"])
def test_an_issue_that_jira_could_not_read_is_an_error_and_no_row_without_brief(
    jira: Jira, agent: Agent, operation: str, params: dict[str, int], path: str, failed: list[str]
) -> None:
    def documents(_: httpx2.Request) -> httpx2.Response:
        asked = jira.sent("POST")[-1]["issueIdsOrKeys"]
        shown = [{"id": n, "fields": {"description": None}} for n in asked if n not in failed]
        errors = [{"id": n, "errorMessage": f"timeout {n}"} for n in asked if n in failed]
        return httpx2.Response(200, json={"issues": shown, "issueErrors": errors})

    jira.on("POST", BULK, documents)
    rows = [{"id": str(n), "key": f"X-{n}", "fields": {}} for n in range(101)]
    jira.on("GET", path, {"issues": rows})
    text = agent.refusal("jira_read", operation, **params, limit=101)
    reasons = "; ".join(f"{n}: timeout {n}" for n in failed)
    assert text == (
        f"Jira could not read all issues of the list, by their ids: {reasons}. "
        "Try again, or with a smaller limit."
    )


@agile
def test_without_the_descriptions_a_list_is_an_error_and_no_change(
    jira: Jira, agent: Agent, operation: str, params: dict[str, int], path: str
) -> None:
    jira.on("GET", path, {"issues": [ROW]})
    jira.on("POST", BULK, httpx2.Response(502, text="bad gateway"))
    assert agent.refusal("jira_read", operation, **params) == f"API 502 POST {BULK}: bad gateway"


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
