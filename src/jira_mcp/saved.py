"""Jira may answer with success and still ignore or change what was sent: compare what it shows."""

import itertools
from collections.abc import Mapping
from typing import Any, Literal

from mcp_plinth import UNSET, InputFile, ToolError, Unset

from .inputs import Visibility
from .prepare import plain_text

_UNCLEAR = object()

_TOLD_BY = {
    "priority": "name",
    "resolution": "name",
    "assignee": "accountId",
    "reporter": "accountId",
    "parent": "key",
    "components": "name",
    "fixVersions": "name",
    "versions": "name",
}

_LISTS = ("components", "fixVersions", "versions")
_USERS = ("assignee", "reporter")
_LONG_TEXTS = ("description", "environment")


def fields_of(issue: dict[str, Any]) -> dict[str, Any]:
    fields = issue.get("fields")
    if isinstance(fields, dict):
        return fields
    raise ValueError("the answer has no fields")


def check_fields(asked: Mapping[str, Any], issue: dict[str, Any]) -> list[str]:
    """Refuse an issue that lacks a field or shows another value than the one sent.

    A value that Jira may rewrite, such as a long text or that of a custom field, is not compared,
    only a long text must not be gone. The result is the names of the fields that were compared.
    """
    fields = fields_of(issue)
    matched, wrong = [], []
    for name, value in asked.items():
        sent = _by_account(value) if name in _USERS else value
        if name not in fields:
            wrong.append(f"{name} is missing")
        elif name in _LONG_TEXTS and _has_text(sent) and not _has_text(fields[name]):
            wrong.append(f"{name} was to have a text and is empty")
        elif not _is_clear(name, sent):
            continue
        elif difference := _difference(name, sent, fields[name]):
            wrong.append(f"{name} {difference}")
        else:
            matched.append(name)
    if wrong:
        raise ToolError(
            f"Jira has not taken all fields: {'; '.join(wrong)}. Is the field on the screen of the "
            "project, may this account change it, and does the value exist there?"
        )
    return matched


def _by_account(user: Any) -> Any:
    """Jira takes the accountId as the id too, but shows it only as accountId."""
    by_id = isinstance(user, dict) and isinstance(user.get("id"), str)
    return {"accountId": user["id"]} if by_id else user


def _is_clear(name: str, sent: Any) -> bool:
    if name in _LONG_TEXTS:
        return sent is None
    # In these cases Jira picks the user.
    if (name, sent) in (("reporter", None), ("assignee", {"accountId": "-1"})):
        return False
    if name in _LISTS:
        return isinstance(sent, list) and (not sent or any(map(_told, sent)))
    return _comparable(name, sent, _key(name, sent)) is not _UNCLEAR


def _key(name: str, sent: Any) -> str | None:
    """By what to compare: Jira goes by the id if there is one, and does not look at the name then."""
    by_id = name in _TOLD_BY and _part(sent, "id") is not _UNCLEAR
    return "id" if by_id else _TOLD_BY.get(name)


def _told(row: Any) -> dict[str, str]:
    """The id of a row that was sent, or else its name; empty if it cannot be compared."""
    for key in ("id", "name"):
        if (value := _part(row, key)) is not _UNCLEAR:
            return {key: value}
    return {}


def _has_text(document: Any) -> bool:
    return document is not None and bool(plain_text(document).strip())


def _is_cleared(text: Any) -> bool:
    # A text that was cleared Jira shows as a document without content.
    return text is None or (
        isinstance(text, dict) and text.get("type") == "doc" and text.get("content") == []
    )


def _difference(name: str, sent: Any, shown: Any) -> str | None:
    if name in _LONG_TEXTS:
        return None if _is_cleared(shown) else "was to be None and is not"
    key = "name" if name in _LISTS else _key(name, sent)
    got = _comparable(name, shown, key)
    if got is _UNCLEAR:
        raise ValueError(f"the answer has a {name} that cannot be read")
    if name in _LISTS:
        return _list_difference([*map(_told, sent)], shown)
    want = _comparable(name, sent, key)
    same = _folded(want) == _folded(got) if key in ("name", "key") else want == got
    return None if same else f"was to be {want!r} and is {got!r}"


def _list_difference(asked: list[dict[str, str]], shown: list[dict[str, Any]]) -> str | None:
    """Neither the order nor how often one is named counts."""

    def is_it(one: dict[str, str], row: dict[str, Any]) -> bool:
        if "id" in one:
            return bool(row.get("id") == one["id"])
        return _folded(row["name"]) == _folded(one["name"])

    clear = [one for one in asked if one]
    lost = any(not any(is_it(one, row) for row in shown) for one in clear)
    # One too many may be what a row that cannot be compared has asked for.
    more = clear == asked and any(not any(is_it(one, row) for one in clear) for row in shown)
    if not lost and not more:
        return None
    if any("id" in one for one in clear):
        found = [{"id": row.get("id"), "name": row["name"]} for row in shown]
        return f"was to be {clear!r} and is {found!r}"
    want, got = ({row["name"] for row in rows} for rows in (clear, shown))
    return f"was to be {sorted(want)!r} and is {sorted(got)!r}"


def _comparable(name: str, value: Any, key: str | None) -> Any:
    if name in _LISTS:
        return _texts([_part(row, key) for row in value]) if isinstance(value, list) else _UNCLEAR
    if name == "labels":
        return _texts(value)
    if name == "summary":
        return value.strip() if isinstance(value, str) else _UNCLEAR
    if value is None and (key or name == "duedate"):
        return None
    if name == "duedate":
        return value if isinstance(value, str) else _UNCLEAR
    return _part(value, key)


def _texts(value: Any) -> Any:
    """Neither the order nor how often one is named counts."""
    clear = isinstance(value, list) and all(isinstance(text, str) for text in value)
    return sorted(set(value)) if clear else _UNCLEAR


def _part(value: Any, key: str | None) -> Any:
    found = value.get(key) if isinstance(value, dict) else None
    return found if isinstance(found, str) else _UNCLEAR


def _folded(value: str | None) -> str | None:
    """Jira may find a name or a key whatever its case."""
    return value and value.casefold()


def id_of(thing: dict[str, Any], name: str = "id") -> str:
    """The id or key as a text: Jira shows the same ids now as numbers and now as strings."""
    found = thing.get(name)
    if type(found) is int:
        return str(found)
    if isinstance(found, str) and found.strip():
        return found
    raise ValueError(f"the answer has no {name}")


def check_attached(uploaded: list[Any], file: InputFile) -> None:
    if len(uploaded) != 1 or not isinstance(uploaded[0], dict):
        raise ValueError(f"the answer has {len(uploaded)} rows and not one attachment")
    name, size = uploaded[0].get("filename"), uploaded[0].get("size")
    if (name, size) != (file.name, file.size):
        raise ToolError(
            f"Jira has attached the file with the id {id_of(uploaded[0])} as {name!r} with {size} "
            f"bytes, but it is {file.name!r} with {file.size} bytes."
        )


def check_takes_comment(transition_id: str, answer: dict[str, Any]) -> None:
    offered = answer.get("transitions")
    if not isinstance(offered, list) or not all(isinstance(row, dict) for row in offered):
        raise ValueError("the answer has no list of transitions")
    found = [row for row in offered if row.get("id") == transition_id]
    if not found:
        raise ToolError(
            f"The issue does not offer the transition {transition_id} now, see "
            "jira_read.GetIssueTransitions."
        )
    if any(row.get("hasScreen") is not True for row in found):
        raise ToolError(
            f"Jira does not show a screen for the transition {transition_id}, and without one it "
            "drops a comment without an error. Make the transition without it, then add it with "
            "jira_write.AddComment."
        )


def check_comment_added(text: str, known: set[str], newest: list[dict[str, Any]]) -> None:
    """`known` are the ids from before, `newest` the comments of now, the newest first.

    What comes after a known one is older than it, also if it was not among the known.
    """
    new = itertools.takewhile(lambda comment: comment["id"] not in known, newest)
    if not any(plain_text(comment.get("body")) == text for comment in new):
        raise ToolError("Jira does not show a new comment with the text that was sent.")


def check_text(
    saved: dict[str, Any], asked: Visibility | Unset, comment_id: str | None = None
) -> None:
    """Refuse a comment or a worklog that Jira does not show restricted as it was asked to be."""
    found = id_of(saved)
    if comment_id is not None and found != comment_id:
        raise ValueError(f"the answer is about the comment {found} and not about {comment_id}")
    if asked is UNSET:
        return
    got = saved.get("visibility")
    if not isinstance(got, dict) or not _is_as_asked(asked, got):
        raise ToolError(
            f"Others may be able to read the text with the id {found}: it was to be restricted to "
            f"{asked}, and Jira does not confirm it, it shows {got!r}."
        )


def check_time_spent(worklog: dict[str, Any], asked: int | Unset) -> None:
    if asked is not UNSET and (got := worklog.get("timeSpentSeconds")) != asked:
        raise ToolError(
            f"The worklog with the id {id_of(worklog)} was to have {asked} seconds, and Jira shows {got!r}."
        )


def _is_as_asked(asked: Visibility, got: dict[str, Any]) -> bool:
    if got.get("type") != asked["type"]:
        return False
    if "identifier" in asked and asked["type"] == "group":
        return got.get("identifier") == asked["identifier"]
    # What names a role or a group may come back in another case.
    key: Literal["value", "identifier"] = "value" if "value" in asked else "identifier"
    name = got.get(key)
    return isinstance(name, str) and name.casefold() == asked[key].casefold()


def restriction_of(comment_id: str, comment: dict[str, Any]) -> Visibility | Unset:
    """Who may read a comment. It passes for open only if Jira shows it without the key `visibility`."""
    if id_of(comment) != comment_id:
        raise ValueError(f"the answer is not about the comment {comment_id}")
    if "visibility" not in comment:
        return UNSET
    shown = comment["visibility"]
    if isinstance(shown, dict):
        kind, identifier = shown.get("type"), shown.get("identifier")
        if kind in ("role", "group") and isinstance(identifier, str) and identifier.strip():
            return {"type": kind, "identifier": identifier}
    raise ToolError(
        f"The comment {comment_id} has the visibility {shown!r}, which names no role and no group, so "
        "it could not be checked that an update keeps it. Pass visibility."
    )
