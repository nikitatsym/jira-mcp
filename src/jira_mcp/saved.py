"""Jira may answer with success and still ignore or change what was sent: compare what it shows."""

from collections.abc import Mapping
from typing import Any, Literal

from mcp_plinth import UNSET, InputFile, ToolError, Unset

from .inputs import Visibility

_UNCLEAR = object()
"""A value that cannot be compared, such as a priority by its id where the answer is to have a name."""


def fields_of(issue: dict[str, Any]) -> dict[str, Any]:
    fields = issue.get("fields")
    if isinstance(fields, dict):
        return fields
    raise ValueError("the answer has no fields")


def check_fields(asked: Mapping[str, Any], issue: dict[str, Any]) -> None:
    """Refuse an issue that has not all fields as they were sent.

    Jira rewrites texts in its document format and the values of many custom fields, so of these
    only the presence is checked.
    """
    fields = fields_of(issue)
    wrong = []
    for name, sent in asked.items():
        if name not in fields:
            wrong.append(f"{name} is missing")
            continue
        want, got = _comparable(name, sent), _comparable(name, fields[name])
        if want is _UNCLEAR:
            continue
        if got is _UNCLEAR:
            raise ValueError(f"the answer has a {name} that cannot be read")
        if _folded(name, want) != _folded(name, got):
            wrong.append(f"{name} was to be {want!r} and is {got!r}")
    if wrong:
        raise ToolError(
            f"Jira has not taken all fields: {'; '.join(wrong)}. Is the field on the screen of the "
            "project, may this account change it, and does the value exist there?"
        )


def _comparable(name: str, value: Any) -> Any:
    if name == "duedate":
        return value
    if name == "summary" and isinstance(value, str):
        return value.strip()
    if name == "labels" and isinstance(value, list) and all(isinstance(v, str) for v in value):
        return sorted(set(value))
    key = {"priority": "name", "resolution": "name", "assignee": "accountId"}.get(name)
    if key is None:
        return _UNCLEAR
    if value is None:
        return None
    # For the assignee -1 Jira picks one.
    found = value.get(key, _UNCLEAR) if isinstance(value, dict) else _UNCLEAR
    return _UNCLEAR if found == "-1" else found


def _folded(name: str, value: Any) -> Any:
    """Jira may find a name whatever its case."""
    return value.casefold() if name in ("priority", "resolution") and value else value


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


def refuse_if_restricted(comment_id: str, comment: dict[str, Any]) -> None:
    """Only a comment that Jira shows without the key `visibility` is known to be open."""
    if id_of(comment) != comment_id:
        raise ValueError(f"the answer is not about the comment {comment_id}")
    if "visibility" not in comment:
        return
    raise ToolError(
        f"The comment {comment_id} is restricted to {comment['visibility']!r}, and it is not known "
        "whether Jira keeps that if an update does not say it. Pass visibility. Jira refuses it for "
        "a reply to another comment: edit a reply in Jira itself."
    )
