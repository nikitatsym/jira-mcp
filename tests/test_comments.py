from typing import Any

import httpx2
import pytest
from conftest import Agent, Answer, Jira, lost
from test_create_issue import adf

ROLE = {"type": "role", "value": "Administrators"}
GROUP = {"type": "group", "identifier": "276f955c-63d7-42c8-9520-92d01dca0625"}

WRITES: dict[str, tuple[str, str, dict[str, Any]]] = {
    "AddComment": ("POST", "/rest/api/3/issue/X-1/comment", {"body": "internal"}),
    "UpdateComment": ("PUT", "/rest/api/3/issue/X-1/comment/7", {"comment_id": "7", "body": "internal"}),
    "AddWorklog": ("POST", "/rest/api/3/issue/X-1/worklog", {"time_spent": "1h", "comment": "internal"}),
}
READ = ("GET", "/rest/api/3/issue/X-1/comment/7")
PUT = WRITES["UpdateComment"][:2]
writes = pytest.mark.parametrize("operation", WRITES)


def _params(operation: str) -> dict[str, Any]:
    return {"issue_key": "X-1", **WRITES[operation][2]}


def _saved(jira: Jira, operation: str, answer: Answer) -> None:
    jira.on(*WRITES[operation][:2], answer)
    jira.on(*READ, {"id": "7"})


@writes
def test_a_text_and_its_restriction_are_sent_as_they_are(
    jira: Jira, agent: Agent, operation: str
) -> None:
    _saved(jira, operation, {"id": "7", "visibility": ROLE})

    answer = agent.call("jira_write", operation, **_params(operation), visibility=ROLE)

    assert answer == {"id": "7", "visibility": ROLE}
    assert jira.calls == [WRITES[operation][:2]]
    [sent] = jira.sent(WRITES[operation][0])
    assert sent["visibility"] == ROLE
    assert sent["comment" if operation == "AddWorklog" else "body"] == adf("internal")


TWO_NAMES = {"type": "role", "value": "Users", "identifier": "Administrators"}


@writes
def test_two_names_for_the_readers_are_refused_before_any_request(
    jira: Jira, agent: Agent, operation: str
) -> None:
    text = agent.refusal("jira_write", operation, **_params(operation), visibility=TWO_NAMES)
    assert "pass exactly one of value and identifier" in text
    assert jira.requests == []


@pytest.mark.parametrize(
    "visibility",
    [
        {},
        None,
        {"type": "role"},
        {"value": "x"},
        {"type": "all", "value": "x"},
        {"type": "role", "value": ""},
        {"type": "role", "value": " "},
        {"type": "role", "value": None},
        {"type": "role", "value": "x", "identifer": "x"},
        {"type": "group", "identifier": ""},
        {"type": "group", "value": "x", "identifier": None},
        {"type": "role", "value": "Users", "identifier": "Users"},
    ],
)
def test_an_unclear_restriction_is_refused_before_any_request(
    jira: Jira, agent: Agent, visibility: Any
) -> None:
    text = agent.refusal("jira_write", "AddComment", **_params("AddComment"), visibility=visibility)
    assert "  - visibility" in text
    assert jira.requests == []


def test_help_and_schema_tell_how_to_name_the_readers(agent: Agent) -> None:
    text = agent.text("jira_write", "help", {"search": "AddComment"})
    assert "visibility?: Visibility" in text
    assert "named by exactly one of value and identifier" in text

    model = agent.call("jira_write", "schema", op="AddComment")["$defs"]["Visibility"]
    assert model["oneOf"] == [{"required": ["value"]}, {"required": ["identifier"]}]
    assert model["additionalProperties"] is False


STATE = {
    "AddComment": "A comment on X-1 was saved, do not add it again.",
    "UpdateComment": "The change of a comment on X-1 was saved.",
    "AddWorklog": "A worklog on X-1 was saved, do not add it again.",
}
REMEDY = {
    "AddComment": "jira_delete.DeleteComment",
    "UpdateComment": "jira_delete.DeleteComment",
    "AddWorklog": "jira_delete.DeleteWorklog",
}


@writes
def test_a_restriction_that_jira_does_not_confirm_is_an_error(
    jira: Jira, agent: Agent, operation: str
) -> None:
    _saved(jira, operation, {"id": "7"})

    text = agent.refusal("jira_write", operation, **_params(operation), visibility=ROLE)

    assert "Others may be able to read the text with the id 7" in text
    assert STATE[operation] in text
    assert 'jira_read(operation="GetIssue", params={"issue_key": "X-1", "fields": ' in text
    assert REMEDY[operation] in text
    assert jira.calls == [WRITES[operation][:2]]


@pytest.mark.parametrize(
    ("asked", "shown"),
    [
        (ROLE, {"visibility": None}),
        (ROLE, {"visibility": {}}),
        (ROLE, {"visibility": {"type": "role", "value": "Users"}}),
        (ROLE, {"visibility": {**ROLE, "type": "group"}}),
        (ROLE, {"visibility": {"type": "role", "identifier": "Administrators"}}),
        ({"type": "role", "value": "None"}, {"visibility": {"type": "role", "value": None}}),
        ({"type": "role", "value": "None"}, {"visibility": {"type": "role"}}),
        (GROUP, {"visibility": {**GROUP, "identifier": GROUP["identifier"].upper()}}),
    ],
)
def test_another_restriction_than_the_one_asked_for_is_an_error(
    jira: Jira, agent: Agent, asked: dict[str, str], shown: dict[str, Any]
) -> None:
    _saved(jira, "AddComment", {"id": "7", **shown})
    text = agent.refusal("jira_write", "AddComment", **_params("AddComment"), visibility=asked)
    assert "Others may be able to read the text with the id 7" in text


@writes
def test_an_unknown_outcome_leaves_a_restriction_unconfirmed(
    jira: Jira, agent: Agent, operation: str
) -> None:
    _saved(jira, operation, httpx2.Response(502, text="bad gateway"))

    text = agent.refusal("jira_write", operation, **_params(operation), visibility=ROLE)
    assert "Its audience is not confirmed either" in text
    assert REMEDY[operation] in text

    text = agent.refusal("jira_write", operation, **_params(operation))
    assert "Look before you repeat it: " in text
    assert "confirmed" not in text


@pytest.mark.parametrize(
    ("asked", "shown"),
    [
        (ROLE, {**ROLE, "identifier": "Administrators"}),
        ({"type": "role", "value": "administrators"}, ROLE),
        ({"type": "role", "identifier": "administrators"}, {**ROLE, "identifier": "Administrators"}),
        ({"type": "group", "value": "staff"}, {**GROUP, "value": "Staff"}),
        (GROUP, {**GROUP, "value": "staff"}),
    ],
)
def test_a_confirmed_restriction_is_a_success(
    jira: Jira, agent: Agent, asked: dict[str, str], shown: dict[str, str]
) -> None:
    _saved(jira, "AddComment", {"id": "7", "visibility": shown})
    agent.call("jira_write", "AddComment", **_params("AddComment"), visibility=asked)
    assert jira.sent("POST")[0]["visibility"] == asked


@pytest.mark.parametrize(
    ("operation", "shown"),
    [
        *((operation, {}) for operation in WRITES),
        *(("AddComment", {"id": wrong}) for wrong in (None, " ", True, {})),
    ],
)
def test_an_answer_without_an_id_does_not_prove_that_it_was_saved(
    jira: Jira, agent: Agent, operation: str, shown: dict[str, Any]
) -> None:
    _saved(jira, operation, shown)
    text = agent.crash("jira_write", operation, **_params(operation))
    assert "the answer has no id" in text
    assert STATE[operation] in text


def test_an_answer_about_another_comment_proves_nothing(jira: Jira, agent: Agent) -> None:
    _saved(jira, "UpdateComment", {"id": "8"})
    text = agent.crash("jira_write", "UpdateComment", **_params("UpdateComment"))
    assert "about the comment 8 and not about 7" in text


@pytest.mark.parametrize("shown", ["7", 7])
def test_an_open_comment_is_updated_without_visibility(
    jira: Jira, agent: Agent, shown: str | int
) -> None:
    jira.on(*READ, {"id": shown, "body": {}})
    jira.on(*PUT, {"id": shown})

    agent.call("jira_write", "UpdateComment", **_params("UpdateComment"))

    assert jira.calls == [READ, PUT]
    assert jira.sent("PUT") == [{"body": adf("internal")}]


SHOWN_ROLE = {**ROLE, "identifier": "Administrators"}
SHOWN_GROUP = {**GROUP, "value": "staff"}


@pytest.mark.parametrize("visibility", [SHOWN_ROLE, SHOWN_GROUP], ids=["role", "group"])
def test_an_update_without_visibility_keeps_the_restriction(
    jira: Jira, agent: Agent, visibility: dict[str, str]
) -> None:
    comment = {"id": "7", "visibility": visibility}
    jira.on(*READ, comment)
    jira.on(*PUT, comment)

    assert agent.call("jira_write", "UpdateComment", **_params("UpdateComment")) == comment

    assert jira.calls == [READ, PUT]
    assert jira.sent("PUT") == [{"body": adf("internal")}]


@pytest.mark.parametrize(
    ("comment", "shown"),
    [
        ({"id": "7"}, {}),
        ({"id": "7"}, {"visibility": {"type": "role", "identifier": "Users"}}),
        ({"id": "7", "parentId": 6}, {}),
    ],
)
def test_a_restriction_that_an_update_has_lost_is_an_error(
    jira: Jira, agent: Agent, comment: dict[str, Any], shown: dict[str, Any]
) -> None:
    jira.on(*READ, comment | {"visibility": SHOWN_ROLE})
    jira.on(*PUT, comment | shown)

    text = agent.refusal("jira_write", "UpdateComment", **_params("UpdateComment"))

    assert "Others may be able to read the text with the id 7" in text
    assert STATE["UpdateComment"] in text
    assert REMEDY["UpdateComment"] in text


@pytest.mark.parametrize(
    "visibility",
    [{}, None, "role", ROLE, {**SHOWN_ROLE, "type": "user"}, {**SHOWN_ROLE, "identifier": " "}],
)
def test_a_comment_with_an_unknown_restriction_is_not_updated_without_visibility(
    jira: Jira, agent: Agent, visibility: Any
) -> None:
    jira.on(*READ, {"id": "7", "visibility": visibility})
    jira.on(*PUT, {"id": "7"})

    text = agent.refusal("jira_write", "UpdateComment", **_params("UpdateComment"))

    assert "The comment 7 has the visibility" in text
    assert "Pass visibility." in text
    assert "The comment was not changed." in text
    assert jira.calls == [READ]


@pytest.mark.parametrize(
    ("answer", "refused"),
    [
        (httpx2.Response(403, text="not allowed"), True),
        (httpx2.Response(502, text="bad gateway"), True),
        (lost(httpx2.ReadError, "connection lost"), True),
        (httpx2.Response(204), False),
        (httpx2.Response(200, text="{"), False),
        ({}, False),
        ({"id": "8"}, False),
    ],
    ids=["403", "502", "lost", "empty", "broken", "no-id", "other-comment"],
)
def test_a_comment_that_cannot_be_read_is_not_taken_for_an_open_one(
    jira: Jira, agent: Agent, answer: Answer, refused: bool
) -> None:
    jira.on(*READ, answer)
    jira.on(*PUT, {"id": "7"})
    call = agent.refusal if refused else agent.crash
    text = call("jira_write", "UpdateComment", **_params("UpdateComment"))
    assert "The comment was not changed." in text
    assert jira.calls == [READ]
