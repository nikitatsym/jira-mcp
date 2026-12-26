"""TransitionIssue: what goes along with the change of the status, and what of it is read back."""

import re
from typing import Any

import httpx2
import pytest
from conftest import Agent, Jira
from test_create_issue import adf

OFFERED = ("GET", "/rest/api/3/issue/X-1/transitions")
COMMENTS = ("GET", "/rest/api/3/issue/X-1/comment")
MOVE = ("POST", "/rest/api/3/issue/X-1/transitions")
READ = ("GET", "/rest/api/3/issue/X-1")
PARAMS = {"issue_key": "X-1", "transition_id": "31"}
COMMENT = [{"add": {"body": adf("done")}}]
SCREENS = [{"id": "31", "hasScreen": True}, {"id": "21", "hasScreen": False}]
OLD = {"id": "7", "body": adf("done")}
OURS = {"id": "9", "body": adf("done")}
FOREIGN = {"id": "8", "body": adf("unrelated")}
WORKLOG = {"timeSpent": "1h", "started": "2026-06-08T10:00:00.000+0000", "comment": adf("tested")}
ROLE = {"type": "role", "value": "Administrators"}


@pytest.fixture(autouse=True)
def moves(jira: Jira) -> None:
    """Jira makes the transition, sets the fields and adds the comment."""

    def saved(_: httpx2.Request) -> httpx2.Response:
        body = jira.sent("POST")[-1]
        update = body.get("update", {}).items()
        fields = {name: action["set"] for name, [action, *_] in update if "set" in action}
        return httpx2.Response(200, json={"fields": body.get("fields", {}) | fields})

    def offered(request: httpx2.Request) -> httpx2.Response:
        asked = request.url.params["transitionId"]
        return httpx2.Response(200, json={"transitions": [t for t in SCREENS if t["id"] == asked]})

    jira.on(*MOVE, httpx2.Response(204))
    jira.on(*READ, saved)
    jira.on(*OFFERED, offered)
    comments(jira, [OLD], [OURS, OLD])


def comments(jira: Jira, before: Any, after: Any) -> None:
    """What Jira answers before and after the transition: the comments, the newest first, or a response."""

    def shown(request: httpx2.Request) -> httpx2.Response:
        assert dict(request.url.params) == {"orderBy": "-created", "maxResults": "20"}
        found = after if MOVE in jira.calls else before
        return httpx2.Response(200, json={"comments": found}) if isinstance(found, list) else found

    jira.on(*COMMENTS, shown)


@pytest.mark.parametrize(
    ("params", "sent", "read"),
    [
        ({}, {}, None),
        ({"resolution": "Done"}, {"fields": {"resolution": {"name": "Done"}}}, "resolution"),
        ({"resolution": None}, {"fields": {"resolution": None}}, "resolution"),
        ({"comment": "done"}, {"update": {"comment": COMMENT}}, None),
        ({"update": {"worklog": [{"add": WORKLOG}]}}, {"update": {"worklog": [{"add": WORKLOG}]}}, None),
        ({"update": {"worklog": [{"remove": {"id": "9"}}]}}, {"update": {"worklog": [{"remove": {"id": "9"}}]}}, None),
        ({"fields": {"b": None, "a": []}}, {"fields": {"b": None, "a": []}}, "a,b"),
        ({"fields": {}, "update": {}}, {}, None),
        ({"update": {"resolution": [{"set": None}]}}, {"update": {"resolution": [{"set": None}]}}, "resolution"),
        (
            {"update": {"labels": [{"set": []}, {"add": "a"}, {"remove": "b"}], "x": [{"copy": {}}, {"edit": 0}]}},
            {"update": {"labels": [{"set": []}, {"add": "a"}, {"remove": "b"}], "x": [{"copy": {}}, {"edit": 0}]}},
            None,
        ),
        (
            {
                "resolution": "Done", "comment": "done", "fields": {"a": 1},
                "update": {"b": [{"add": 1}], "c": [{"set": 2}]},
            },
            {
                "fields": {"resolution": {"name": "Done"}, "a": 1},
                "update": {"comment": COMMENT, "b": [{"add": 1}], "c": [{"set": 2}]},
            },
            "a,c,resolution",
        ),
    ],
)
def test_the_changes_go_along_and_the_values_that_are_set_are_read_back(
    jira: Jira, agent: Agent, params: dict[str, Any], sent: dict[str, Any], read: str | None
) -> None:
    assert agent.call("jira_execute", "TransitionIssue", **PARAMS, **params) == {"status": "ok"}

    assert jira.sent("POST") == [{"transition": {"id": "31"}} | sent]
    with_comment = "comment" in params
    before, after = ([OFFERED, COMMENTS], [COMMENTS]) if with_comment else ([], [])
    assert jira.calls == [*before, MOVE, *after, *([] if read is None else [READ])]
    if read is not None:
        assert jira.requests[-1].url.params["fields"] == read


@pytest.mark.parametrize("screen", [{"hasScreen": False}, {"hasScreen": None}, {"hasScreen": "true"}, {}])
def test_a_comment_needs_a_transition_that_jira_shows_with_a_screen(
    jira: Jira, agent: Agent, screen: dict[str, Any]
) -> None:
    jira.on(*OFFERED, {"transitions": [{"id": "31", "hasScreen": True}, {"id": "21"} | screen]})
    params = {"issue_key": "X-1", "transition_id": "21"}
    text = agent.refusal("jira_execute", "TransitionIssue", **params, comment="done")
    assert "Jira does not show a screen for the transition 21, and without one it drops a comment" in text
    assert "jira_write.AddComment" in text
    assert "The transition was not made." in text
    assert jira.calls == [OFFERED]

    agent.call("jira_execute", "TransitionIssue", **params)
    assert jira.sent("POST") == [{"transition": {"id": "21"}}]


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ([], [OURS]),
        ([OLD], [OURS, OLD]),
        # Others write comments and delete them in the meantime.
        ([OLD], [OURS]),
        ([OLD], [FOREIGN, OURS, OLD]),
        ([OLD], [OURS, FOREIGN, OLD]),
    ],
)
def test_a_comment_is_confirmed_by_its_text_in_a_new_one(
    jira: Jira, agent: Agent, before: list[Any], after: list[Any]
) -> None:
    comments(jira, before, after)
    assert agent.call("jira_execute", "TransitionIssue", **PARAMS, comment="done") == {"status": "ok"}


@pytest.mark.parametrize("text", ["done", " a\tb \n\nc\n", "*x* https://x.example/?a=1 \u00e9"])
def test_the_text_of_a_comment_is_found_as_it_was_sent(jira: Jira, agent: Agent, text: str) -> None:
    def shown(_: httpx2.Request) -> httpx2.Response:
        sent = [body["update"]["comment"][0]["add"] for body in jira.sent("POST")]
        return httpx2.Response(200, json={"comments": [{"id": "9"} | comment for comment in sent]})

    jira.on(*COMMENTS, shown)
    agent.call("jira_execute", "TransitionIssue", **PARAMS, comment=text)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ([OLD], [OLD]),
        ([], []),
        ([], [FOREIGN]),
        ([OLD], [FOREIGN, OLD]),
        # The same number as before, but the new one is not ours.
        ([OLD], [FOREIGN]),
        # One with the same text that is older than those of the first look.
        ([FOREIGN], [FOREIGN, OLD]),
    ],
)
def test_a_comment_that_is_not_confirmed_is_not_said_to_be_lost(
    jira: Jira, agent: Agent, before: list[Any], after: list[Any]
) -> None:
    comments(jira, before, after)
    text = agent.refusal("jira_execute", "TransitionIssue", **PARAMS, comment="done")
    assert text == (
        "Jira does not show a new comment with the text that was sent.\n"
        "The transition was made, do not repeat it. The comment is not confirmed: it may be there, so "
        "look before you add it with jira_write.AddComment: "
        'jira_read(operation="GetIssue", params={"issue_key": "X-1", "fields": "comment,status"}). '
        "If its total is more than what it shows, look in Jira itself"
    )
    assert jira.calls == [OFFERED, COMMENTS, MOVE, COMMENTS]


@pytest.mark.parametrize(
    ("answer", "refused"),
    [
        (httpx2.Response(502, text="bad gateway"), True),
        (httpx2.Response(200, json={}), False),
        ([{"body": adf("done")}], False),
        ([{"id": "9"}], False),
    ],
)
def test_an_answer_that_does_not_show_the_new_comments_confirms_nothing(
    jira: Jira, agent: Agent, answer: Any, refused: bool
) -> None:
    comments(jira, [OLD], answer)
    call = agent.refusal if refused else agent.crash
    text = call("jira_execute", "TransitionIssue", **PARAMS, comment="done")
    assert "The transition was made, do not repeat it. The comment is not confirmed" in text


@pytest.mark.parametrize(
    ("step", "answer", "refused", "why"),
    [
        (OFFERED, httpx2.Response(403, text="not allowed"), True, "not allowed"),
        (OFFERED, {"transitions": []}, True, "The issue does not offer the transition 31 now"),
        (OFFERED, {}, False, "the answer has no list of transitions"),
        (OFFERED, {"transitions": ["31"]}, False, "the answer has no list of transitions"),
        (COMMENTS, httpx2.Response(403, text="not allowed"), True, "not allowed"),
        (COMMENTS, {"total": 0}, False, "the answer has no list comments"),
        (COMMENTS, {"comments": [{"body": adf("done")}]}, False, "the answer has no id"),
    ],
)
def test_after_an_incomplete_look_no_transition_is_made(
    jira: Jira, agent: Agent, step: tuple[str, str], answer: Any, refused: bool, why: str
) -> None:
    jira.on(*step, answer)
    call = agent.refusal if refused else agent.crash
    text = call("jira_execute", "TransitionIssue", **PARAMS, comment="done")
    assert why in text
    assert "The transition was not made." in text
    assert MOVE not in jira.calls


def test_jira_itself_tells_that_a_transition_is_not_offered(jira: Jira, agent: Agent) -> None:
    jira.on(*MOVE, httpx2.Response(400, text="Transition id '99' is not valid for this issue."))
    text = agent.refusal("jira_execute", "TransitionIssue", issue_key="X-1", transition_id="99")
    assert text == f"API 400 POST {MOVE[1]}: Transition id '99' is not valid for this issue."


MISSPELLED = {"body": adf("done"), "visibility": {"type": "role", "identifer": "Administrators"}}


@pytest.mark.parametrize(
    ("params", "why"),
    [
        ({"update": {"labels": {"add": "a"}}}, "  - update.labels - Input should be a valid array"),
        ({"update": {"labels": [{"put": "a"}]}}, "  - update.labels.0.put - Extra inputs are not permitted"),
        ({"update": {"labels": []}}, "  - update.labels - List should have at least 1 item"),
        ({"update": {"labels": [{}]}}, "  - update.labels - Value error, each object has exactly one action"),
        ({"update": {"labels": [{"add": "a", "remove": "b"}]}}, "each object has exactly one action"),
        ({"update": {"a": [{"set": 1}, {"add": 2}, {"set": 3}]}}, "  - update.a - Value error, set replaces"),
        ({"resolution": "Done", "fields": {"resolution": None}}, "resolution is passed more than once"),
        ({"resolution": None, "update": {"resolution": [{"set": None}]}}, "resolution is passed more than once"),
        ({"update": {"comment": COMMENT}}, "pass a comment as the param comment"),
        ({"update": {"comment": [{"add": MISSPELLED}]}}, "a restricted one with jira_write.AddComment"),
        ({"comment": "done", "fields": {"comment": MISSPELLED}}, "a restricted one with jira_write.AddComment"),
        *(
            (params, "Nothing was sent: change the description with jira_write.UpdateIssue")
            for params in (
                {"fields": {"description": adf("no tag")}},
                {"fields": {"description": adf("<brief>a</brief>")}},
                {"fields": {"description": None}},
                {"update": {"description": [{"set": adf("no tag")}]}},
                {"comment": "done", "update": {"description": [{"edit": "x"}]}},
            )
        ),
        *(
            (params, "Nothing was sent: a worklog in a transition cannot have visib")
            for params in (
                {"update": {"worklog": [{"add": WORKLOG}, {"add": WORKLOG | {"visibility": ROLE}}]}},
                {"update": {"worklog": [{"add": WORKLOG | {"visibility": None}}]}},
                {"update": {"worklog": [{"add": WORKLOG | {"visibilty": ROLE}}]}},
                {"update": {"worklog": [{"set": [WORKLOG | {"visibility": ROLE}]}]}},
                {"fields": {"worklog": WORKLOG | {"visibility": ROLE}}},
            )
        ),
        ({"fields": {"a": 1, "b": 1}, "update": {"b": [{"set": 2}], "a": [{"add": 3}]}}, "a, b is passed more"),
        ({"comment": None}, "  - comment - "),
        ({"transition_id": 31}, "  - transition_id - Input should be a valid string (got 31)"),
    ],
)
def test_an_unclear_change_is_refused_before_any_request(
    jira: Jira, agent: Agent, params: dict[str, Any], why: str
) -> None:
    assert why in agent.refusal("jira_execute", "TransitionIssue", **PARAMS | params)
    assert jira.requests == []


@pytest.mark.parametrize(
    ("params", "shown", "why"),
    [
        ({"resolution": "Done"}, {"resolution": None}, "resolution was to be 'Done' and is None"),
        ({"resolution": None}, {"resolution": {"name": "Done"}}, "resolution was to be None and is 'Done'"),
        (
            {"update": {"resolution": [{"set": {"name": "Done"}}]}},
            {"resolution": {"name": "Won't Do"}},
            "resolution was to be 'Done' and is \"Won't Do\"",
        ),
        (
            {"update": {"resolution": [{"set": None}]}, "fields": {"a": 1}},
            {"resolution": {"name": "Done"}, "a": 1},
            "resolution was to be None and is 'Done'",
        ),
        ({"fields": {"customfield_1": 1}}, {}, "customfield_1 is missing"),
        ({"fields": {"environment": adf("a")}}, {"environment": None}, "environment was to have a text and is empty"),
    ],
)
def test_a_field_that_jira_has_not_taken_is_an_error_after_the_transition(
    jira: Jira, agent: Agent, params: dict[str, Any], shown: dict[str, Any], why: str
) -> None:
    jira.on(*READ, {"fields": shown})
    text = agent.refusal("jira_execute", "TransitionIssue", **PARAMS, **params)
    assert why in text
    assert "The transition was made, do not repeat it." in text


LOOK = (
    'jira_read(operation="GetIssue", params={"issue_key": "X-1", "fields": "comment,resolution,status"}). '
    "If its total is more than what it shows, look in Jira itself"
)
COMMENT_HINT = (
    "The transition was made, do not repeat it. The comment is not confirmed: it may be there, so look "
    f"before you add it with jira_write.AddComment: {LOOK}"
)
FIELDS_HINT = (
    "The transition was made, do not repeat it. Jira has accepted the change, only the check after it "
    f"failed. Look at the issue: {LOOK}"
)
NOT_SHOWN = f"Jira does not show a new comment with the text that was sent.\n{COMMENT_HINT}"
NOT_TAKEN = (
    "Jira has not taken all fields: resolution was to be 'Done' and is None. Is the field on the screen "
    f"of the project, may this account change it, and does the value exist there?\n{FIELDS_HINT}"
)
GATEWAY = httpx2.Response(502, text="bad gateway")
NO_COMMENTS = httpx2.Response(200, json={"total": 1})
NO_JSON = httpx2.Response(200, text="<html>")
TAKEN = {"fields": {"resolution": {"name": "Done"}}}
OPEN = {"fields": {"resolution": None}}


@pytest.mark.parametrize(
    ("after", "issue", "told"),
    [
        ([OLD], TAKEN, NOT_SHOWN),
        ([OURS, OLD], OPEN, NOT_TAKEN),
        ([OLD], OPEN, f"{NOT_SHOWN}\n{NOT_TAKEN}"),
        (GATEWAY, OPEN, f"API 502 GET {COMMENTS[1]}: bad gateway\n{COMMENT_HINT}\n{NOT_TAKEN}"),
        ([OLD], GATEWAY, f"{NOT_SHOWN}\nAPI 502 GET {READ[1]}: bad gateway\n{FIELDS_HINT}"),
    ],
)
def test_the_comment_and_the_fields_are_both_checked_and_told_in_one_error(
    jira: Jira, agent: Agent, after: Any, issue: Any, told: str
) -> None:
    comments(jira, [OLD], after)
    jira.on(*READ, issue)
    params = {"comment": "done", "resolution": "Done"}
    assert agent.refusal("jira_execute", "TransitionIssue", **PARAMS, **params) == told
    assert jira.calls == [OFFERED, COMMENTS, MOVE, COMMENTS, READ]


@pytest.mark.parametrize(
    ("after", "issue", "stacks", "told"),
    [
        (NO_COMMENTS, TAKEN, ["check_comment"], ["ValueError: the answer has no list comments", COMMENT_HINT]),
        (
            NO_COMMENTS, OPEN, ["check_comment"],
            ["ValueError: the answer has no list comments", COMMENT_HINT, NOT_TAKEN],
        ),
        ([OLD], {}, ["check_values"], ["ValueError: the answer has no fields", FIELDS_HINT, NOT_SHOWN]),
        (
            NO_COMMENTS, {}, ["check_comment", "check_values"],
            ["ValueError: the answer has no list comments", COMMENT_HINT, "ValueError: the answer has no fields", FIELDS_HINT],
        ),
        # A crash with a cause of its own keeps that too.
        (NO_JSON, OPEN, ["check_comment"], ["JSONDecodeError: ", f"API 200 GET {COMMENTS[1]}: ", COMMENT_HINT, NOT_TAKEN]),
        ([OLD], NO_JSON, ["check_values"], ["JSONDecodeError: ", f"API 200 GET {READ[1]}: ", FIELDS_HINT, NOT_SHOWN]),
    ],
)
def test_a_crash_in_one_check_keeps_its_stack_and_tells_the_other_failure(
    jira: Jira, agent: Agent, after: Any, issue: Any, stacks: list[str], told: list[str]
) -> None:
    comments(jira, [OLD], after)
    jira.on(*READ, issue)
    params = {"comment": "done", "resolution": "Done"}
    text = agent.crash("jira_execute", "TransitionIssue", **PARAMS, **params)
    assert re.findall(r"in (check_comment|check_values)\n", text) == stacks
    assert [text.count(one) for one in told] == [1] * len(told)
    assert [text.index(one) for one in told] == sorted(text.index(one) for one in told)
    assert jira.calls == [OFFERED, COMMENTS, MOVE, COMMENTS, READ]


@pytest.mark.parametrize(
    ("params", "fields", "a_page"),
    [
        ({}, "status", False),
        ({"resolution": "Done"}, "resolution,status", False),
        ({"fields": {"b": 1}, "update": {"a": [{"add": 1}]}}, "a,b,status", False),
        ({"comment": "done", "resolution": None}, "comment,resolution,status", True),
        ({"update": {"worklog": [{"add": WORKLOG}]}}, "status,worklog", True),
    ],
)
def test_after_an_unknown_outcome_the_hint_names_what_was_sent(
    jira: Jira, agent: Agent, params: dict[str, Any], fields: str, a_page: bool
) -> None:
    jira.on(*MOVE, httpx2.Response(502, text="bad gateway"))
    text = agent.refusal("jira_execute", "TransitionIssue", **PARAMS, **params)
    assert f'params={{"issue_key": "X-1", "fields": "{fields}"}})' in text
    assert ("If its total is more" in text) == a_page


def test_values_as_jira_takes_them_are_no_error(jira: Jira, agent: Agent) -> None:
    shown = {
        "priority": {"id": "2", "name": "High"}, "components": [{"id": "1", "name": "api"}],
        "parent": {"key": "X-3"}, "resolution": {"name": "Done"},
    }
    jira.on(*READ, {"fields": shown})
    fields = {"priority": {"id": "2"}, "components": [{"id": "1"}], "parent": {"key": 3}}
    agent.call("jira_execute", "TransitionIssue", **PARAMS, resolution="done", fields=fields)
