"""Short forms of what Jira answers.

A row that cannot be read is an error. Left out, it would look as if there were no such thing.
"""

from collections.abc import Callable
from typing import Any

from mcp_plinth import ToolError

from .outcome import explained
from .prepare import adf_to_text
from .saved import fields_of, id_of

ISSUE_FIELDS = "assignee,issuetype,key,labels,priority,status,summary,updated"

_PREVIEW = 200


def rows[T](found: Any, name: str, short: Callable[[dict[str, Any]], T]) -> list[T]:
    """The list `name` of an answer, each row in its short form."""
    if isinstance(found, list):
        return [_row(row, f"{name}[{index}]", short) for index, row in enumerate(found)]
    raise ValueError(f"the answer has no list {name}")


def _row[T](row: Any, place: str, short: Callable[[dict[str, Any]], T]) -> T:
    if isinstance(row, dict):
        with explained(lambda _: f"This is about {place} of the answer."):
            return short(row)
    raise ValueError(f"{place} of the answer is no object")


def page(
    answer: dict[str, Any], name: str, short: Callable[[dict[str, Any]], Any]
) -> dict[str, Any]:
    """The answer with its list `name` in short form."""
    return answer | {name: rows(answer.get(name), name, short)}


def rows_of_issue[T](
    issue: dict[str, Any], field: str, short: Callable[[dict[str, Any]], T]
) -> list[T]:
    """The rows of a field. If Jira does not show it, that does not mean that it has none."""
    found = fields_of(issue).get(field)
    if found is None:
        raise ToolError(
            f"Jira does not show the field {field} of this issue, so it is not known whether there "
            "are any: the feature may be turned off, or this account may not see it."
        )
    return rows(found, field, short)


def only(*names: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
    return lambda row: {name: value for name, value in row.items() if name in names}


project = only("key", "name", "projectTypeKey", "style")
board = only("id", "name", "type")
user = only("accountId", "displayName", "emailAddress", "active")


def _inside(value: Any, name: str) -> Any:
    """What the object has for `name`; null stays null."""
    if value is None:
        return None
    if isinstance(value, dict):
        return value.get(name)
    raise ValueError(f"there is no object with {name}")


def status(row: dict[str, Any]) -> dict[str, Any]:
    category = _inside(row.get("statusCategory"), "name")
    return {"id": row.get("id"), "name": row.get("name"), "category": category}


def field(row: dict[str, Any]) -> dict[str, Any]:
    return {"id": row.get("id"), "name": row.get("name"), "custom": row.get("custom")}


def issue(row: dict[str, Any]) -> dict[str, Any]:
    fields = fields_of(row)
    known = {name: fields[name] for name in ("summary", "updated", "labels") if name in fields}
    names = {name: _inside(fields.get(name), "name") for name in ("status", "priority", "issuetype")}
    assignee = _inside(fields.get("assignee"), "displayName")
    return {"key": id_of(row, "key")} | known | names | {"assignee": assignee}


def comment(row: dict[str, Any]) -> dict[str, Any]:
    body = row.get("body")
    text = body if isinstance(body, str) else adf_to_text(body)
    short = {
        "id": id_of(row),
        "author": _inside(row.get("author"), "displayName"),
        "created": row.get("created"),
        "updated": row.get("updated"),
        "body": text[:_PREVIEW] if body else None,
    }
    if len(text) > _PREVIEW:
        short["truncated"] = True
    if "visibility" in row:
        short["visibility"] = row["visibility"]
    return short


def links(row: dict[str, Any]) -> list[dict[str, Any]]:
    """A link names only the other issue, as the outward or the inward one."""
    both = {"outward": row.get("outwardIssue"), "inward": row.get("inwardIssue")}
    found = [
        {
            "id": id_of(row),
            "type": _inside(row.get("type"), "name"),
            "direction": direction,
            "other_key": id_of(other, "key"),
        }
        for direction, other in both.items()
        if isinstance(other, dict)
    ]
    if not found:
        raise ValueError("the link names no other issue")
    return found


def attachment(row: dict[str, Any]) -> dict[str, Any]:
    names = ("filename", "mimeType", "size", "created")
    return {"id": id_of(row)} | {name: row[name] for name in names if name in row}


def clean(issue: dict[str, Any]) -> dict[str, Any]:
    """A whole issue without what is seldom needed, and with previews of its comments."""
    fields = {
        name: value
        for name, value in fields_of(issue).items()
        if name != "worklog" and not (name.startswith("customfield_") and value is None)
    }
    if fields.get("comment") is not None:
        fields["comment"] = page(fields["comment"], "comments", comment)
    return without_avatars(issue | {"fields": fields})


def without_avatars(answer: Any) -> Any:
    if isinstance(answer, dict):
        return {k: without_avatars(v) for k, v in answer.items() if k != "avatarUrls"}
    return [without_avatars(item) for item in answer] if isinstance(answer, list) else answer
