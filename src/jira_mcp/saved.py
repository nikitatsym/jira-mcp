"""Jira may answer with success and still ignore or change what was sent: compare what it shows."""

from collections.abc import Mapping
from typing import Any, Literal

from mcp_plinth import UNSET, InputFile, ToolError, Unset

from .inputs import Visibility

_UNCLEAR = object()
"""A value that cannot be compared, such as a priority by its id where the answer is to have a name."""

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
"""What tells the values of a field from one another."""

_LISTS = ("components", "fixVersions", "versions")
_LONG_TEXTS = ("description", "environment")


def fields_of(issue: dict[str, Any]) -> dict[str, Any]:
    fields = issue.get("fields")
    if isinstance(fields, dict):
        return fields
    raise ValueError("the answer has no fields")


def check_fields(asked: Mapping[str, Any], issue: dict[str, Any]) -> list[str]:
    """Refuse an issue that lacks a field or shows another value than the one sent.

    A value that Jira may rewrite, such as a long text or that of a custom field, is not compared.
    The result is the names of the fields that were compared.
    """
    fields = fields_of(issue)
    matched, wrong = [], []
    for name, sent in asked.items():
        if name not in fields:
            wrong.append(f"{name} is missing")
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


def _is_clear(name: str, sent: Any) -> bool:
    if name in _LONG_TEXTS:
        return sent is None
    # In these cases Jira picks the user.
    if (name, sent) in (("reporter", None), ("assignee", {"accountId": "-1"})):
        return False
    return _comparable(name, sent) is not _UNCLEAR


def _is_cleared(text: Any) -> bool:
    # A text that was cleared Jira shows as a document without content.
    return text is None or (
        isinstance(text, dict) and text.get("type") == "doc" and text.get("content") == []
    )


def _difference(name: str, sent: Any, shown: Any) -> str | None:
    """How the value shown differs from the one sent, which has to be a clear one."""
    if name in _LONG_TEXTS:
        return None if _is_cleared(shown) else "was to be None and is not"
    want, got = _comparable(name, sent), _comparable(name, shown)
    if got is _UNCLEAR:
        raise ValueError(f"the answer has a {name} that cannot be read")
    same = _folded(want) == _folded(got) if _TOLD_BY.get(name) in ("name", "key") else want == got
    return None if same else f"was to be {want!r} and is {got!r}"


def _comparable(name: str, value: Any) -> Any:
    key = _TOLD_BY.get(name)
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


def _folded(value: str | list[str] | None) -> Any:
    """Jira may find a name or a key whatever its case."""
    if isinstance(value, list):
        return {text.casefold() for text in value}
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
    """Refuse an upload after which Jira does not show exactly this file."""
    if len(uploaded) != 1 or not isinstance(uploaded[0], dict):
        raise ValueError(f"the answer has {len(uploaded)} rows and not one attachment")
    name, size = uploaded[0].get("filename"), uploaded[0].get("size")
    if (name, size) != (file.name, file.size):
        raise ToolError(
            f"Jira has attached the file with the id {id_of(uploaded[0])} as {name!r} with {size} "
            f"bytes, but it is {file.name!r} with {file.size} bytes."
        )


def comments_before(transition_id: str, issue: dict[str, Any]) -> int:
    """How many comments the issue has; refuse a transition with which Jira would drop another."""
    offered = issue.get("transitions")
    if not isinstance(offered, list) or not all(isinstance(row, dict) for row in offered):
        raise ValueError("the answer has no list of transitions")
    if any(row.get("id") == transition_id and row.get("hasScreen") is False for row in offered):
        raise ToolError(
            f"The transition {transition_id} has no screen, and then Jira drops a comment without an "
            "error. Make the transition without it, then add it with jira_write.AddComment."
        )
    return _comment_count(issue)


def check_comment_added(before: int, issue: dict[str, Any]) -> None:
    if _comment_count(issue) <= before:
        raise ToolError(
            "Jira has dropped the comment, the issue has no more of them than before. Add it with "
            "jira_write.AddComment."
        )


def _comment_count(issue: dict[str, Any]) -> int:
    comments = fields_of(issue).get("comment")
    total = comments.get("total") if isinstance(comments, dict) else None
    if type(total) is int:
        return total
    raise ValueError("the answer does not tell how many comments the issue has")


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
