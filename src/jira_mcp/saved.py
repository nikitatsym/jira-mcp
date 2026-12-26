"""Jira may answer with success and still ignore or change what was sent: compare what it shows."""

from collections.abc import Mapping
from typing import Any

from mcp_plinth import UNSET, ToolError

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


def check_visibility(visibility: Any) -> None:
    """Refuse a restriction that names nobody before Jira saves the text for everyone."""
    if visibility is UNSET:
        return
    named = visibility.get("value") or visibility.get("identifier")
    if visibility.get("type") not in ("role", "group") or not named:
        raise ToolError(
            "visibility must be {'type': 'role' or 'group', 'value': '<name>'}; "
            f"got {visibility!r}. Nothing was sent."
        )


def verify_restricted(kind: str, issue_key: str, received: dict[str, Any], visibility: Any) -> None:
    """Raise unless `received` is the saved comment or worklog, restricted as asked."""
    if visibility is UNSET:
        return
    got = received.get("visibility")
    asked = {k: v for k, v in visibility.items() if k in ("type", "value", "identifier") and v}
    if not isinstance(got, dict) or any(
        str(got.get(k)).casefold() != str(v).casefold() for k, v in asked.items()
    ):
        raise ToolError(
            f"The {kind} on {issue_key} was saved with id {received.get('id')}, but Jira "
            f"did not confirm its restriction: asked for {asked}, got {got!r}. Others may "
            "be able to read it: restrict it again or delete it, do not add it again."
        )
