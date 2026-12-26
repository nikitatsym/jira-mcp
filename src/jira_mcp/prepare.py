"""From the params of an operation to the JSON of Jira, and from its texts back to plain ones."""

import re
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from mcp_plinth import UNSET, ToolError, Unset

_BRIEF = re.compile(r"<brief>(.*?)</brief>", re.DOTALL)


def require_brief(description: str, limit: int) -> None:
    """Refuse a description without a short <brief>; with the limit 0 it needs none."""
    if limit == 0:
        return
    found = _BRIEF.search(description)
    if not found:
        raise ToolError(
            "Nothing was sent: the description needs a <brief>one-line summary</brief> of at most "
            f"{limit} characters, best at its top."
        )
    if (length := len(found[1].strip())) > limit:
        raise ToolError(
            f"Nothing was sent: the <brief> has {length} characters, and this server takes {limit}."
        )


def text_to_adf(text: str) -> dict[str, Any]:
    """Atlassian Document Format with a paragraph for each line."""
    paragraphs = [
        {"type": "paragraph", "content": [{"type": "text", "text": line}] if line else []}
        for line in text.split("\n")
    ]
    return {"version": 1, "type": "doc", "content": paragraphs}


def adf_to_text(node: Any) -> str:
    """The texts of a document, a line each."""
    return "\n".join(_texts(node))


def _texts(node: Any) -> list[str]:
    if isinstance(node, list):
        return [text for child in node for text in _texts(child)]
    if not isinstance(node, dict):
        return []
    own = [node["text"]] if node.get("type") == "text" else []
    return own + _texts(node.get("content"))


def jira_time(moment: datetime) -> str:
    """Jira takes no time without milliseconds, nor an offset with a colon."""
    return f"{moment:%Y-%m-%dT%H:%M:%S}.{moment.microsecond // 1000:03}{moment:%z}"


def transition_changes(
    resolution: str | None | Unset,
    comment: str | Unset,
    fields: dict[str, Any] | Unset,
    update: Mapping[str, Any] | Unset,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The fields to set and the actions on fields. One that is named twice would be lost or done twice."""
    done = None if resolution is None else {"name": resolution}
    short_fields = {} if resolution is UNSET else {"resolution": done}
    short_update = {} if comment is UNSET else {"comment": [{"add": {"body": text_to_adf(comment)}}]}
    fields = {} if fields is UNSET else fields
    update = {} if update is UNSET else update
    # Nothing checks the audience there, so with a misspelled one everybody could read the text.
    if "comment" in fields or "comment" in update:
        raise ToolError(
            "Nothing was sent: pass a comment as the param comment, which everybody who sees the "
            "issue can read, or add a restricted one with jira_write.AddComment and its param "
            "visibility."
        )
    named = [*short_fields, *fields, *update]
    if twice := sorted({name for name in named if named.count(name) > 1}):
        raise ToolError(
            f"Nothing was sent: {', '.join(twice)} is passed more than once. Pass it in one place: "
            "the param of its own, fields or update."
        )
    return short_fields | fields, short_update | dict(update)


def values_set(update: Mapping[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """The fields that are only set. What other actions make of a field, the request does not tell."""
    return {
        name: actions[0]["set"]
        for name, actions in update.items()
        if len(actions) == 1 and "set" in actions[0]
    }


def _by_name(names: list[str]) -> list[dict[str, str]]:
    return [{"name": name} for name in names]


# How Jira takes the value of a param. The others, and every null, go as they are.
_WRAPPED: dict[str, Callable[[Any], Any]] = {
    "project": lambda key: {"key": key},
    "issuetype": lambda name: {"name": name},
    "parent": lambda key: {"key": key},
    "description": text_to_adf,
    "environment": text_to_adf,
    "priority": lambda name: {"name": name},
    "assignee": lambda account_id: {"accountId": account_id},
    "reporter": lambda account_id: {"accountId": account_id},
    "components": _by_name,
    "fixVersions": _by_name,
    "versions": _by_name,
}

# The params whose fields have another name in Jira.
_PARAMS = {
    "project": "project_key",
    "issuetype": "issue_type",
    "parent": "parent_key",
    "duedate": "due_date",
    "fixVersions": "fix_versions",
    "versions": "affects_versions",
}


def issue_fields(
    named: Mapping[str, Any], custom_fields: dict[str, Any] | Unset
) -> dict[str, Any]:
    """The fields for Jira: the params in `named`, by the name of their field, and the custom ones.

    What the caller has omitted is left out; null, [] and "" are values.
    """
    custom = {} if custom_fields is UNSET else custom_fields
    if taken := sorted(named.keys() & custom.keys()):
        params = ", ".join(_PARAMS.get(name, name) for name in taken)
        raise ToolError(
            f"Nothing was sent: {', '.join(taken)} in custom_fields would replace a param. "
            f"Pass it as {params}."
        )
    fields = {
        name: value if value is None or name not in _WRAPPED else _WRAPPED[name](value)
        for name, value in named.items()
        if value is not UNSET
    }
    return fields | custom
