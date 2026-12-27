from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from mcp_plinth import UNSET, ToolError, Unset


def text_to_adf(text: str) -> dict[str, Any]:
    paragraphs = [
        {"type": "paragraph", "content": [{"type": "text", "text": line}] if line else []}
        for line in text.split("\n")
    ]
    return {"version": 1, "type": "doc", "content": paragraphs}


_ONE_TEXT = ("paragraph", "heading", "codeBlock", "taskItem", "decisionItem", "caption")


def plain_text(body: Any) -> str:
    """The text of a document or a node of it; [media] and the like stand for what has none."""
    if isinstance(body, str):
        return body
    if isinstance(body, dict):
        return _text_of(body)
    raise ValueError("a part of the text is no object")


def _text_of(node: dict[str, Any]) -> str:
    kind, content = node.get("type"), node.get("content")
    if content and isinstance(content, list):
        return ("" if kind in _ONE_TEXT else "\n").join(plain_text(child) for child in content)
    if not content and kind in ("doc", *_ONE_TEXT):
        return ""
    if kind == "hardBreak":
        return "\n"
    attrs = node.get("attrs")
    shown = attrs if isinstance(attrs, dict) else {}
    # A mention has its name in attrs.text, a card its link in attrs.url.
    found = (node.get("text"), shown.get("text"), shown.get("url"))
    return next((text for text in found if text and isinstance(text, str)), f"[{kind}]")


def jira_time(moment: datetime) -> str:
    """Jira takes no time without milliseconds, nor an offset with a colon."""
    return f"{moment:%Y-%m-%dT%H:%M:%S}.{moment.microsecond // 1000:03}{moment:%z}"


_OPEN_WORKLOG = {"id", "comment", "started", "timeSpent", "timeSpentSeconds", "properties"}


def _check_worklogs(values: list[Any]) -> None:
    items = [item for value in values for item in (value if isinstance(value, list) else [value])]
    rows = [item for item in items if isinstance(item, dict)]
    # Every unknown name is refused too: it may be a misspelled visibility.
    if others := sorted({name for row in rows for name in row} - _OPEN_WORKLOG):
        raise ToolError(
            f"Nothing was sent: a worklog in a transition cannot have {', '.join(others)}. Everybody "
            "who sees the issue can read it; add a restricted one with jira_write.AddWorklog and its "
            "param visibility."
        )
    seconds = [row["timeSpentSeconds"] for row in rows if "timeSpentSeconds" in row]
    # From AddWorklog Jira would take 90.5 and "90" too, and save 60.
    if wrong := [value for value in seconds if type(value) is not int or value <= 0 or value % 60]:
        raise ToolError(
            f"Nothing was sent: timeSpentSeconds of a worklog cannot be {', '.join(map(repr, wrong))}. "
            "Pass whole minutes, a number above 0 that is a multiple of 60, such as 5400: Jira drops "
            "what is less than a minute. Or pass timeSpent, such as 1h 30m."
        )


def transition_changes(
    resolution: str | None | Unset,
    comment: str | Unset,
    fields: dict[str, Any] | Unset,
    update: Mapping[str, Any] | Unset,
) -> tuple[dict[str, Any], dict[str, Any]]:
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
    if "description" in fields or "description" in update:
        raise ToolError(
            "Nothing was sent: change the description with jira_write.UpdateIssue, which checks its "
            "<brief>. A transition would not."
        )
    actions = update.get("worklog", [])
    _check_worklogs([fields.get("worklog"), *(value for a in actions for value in a.values())])
    # Jira would lose one of the two or do both.
    named = [*short_fields, *fields, *update]
    if twice := sorted({name for name in named if named.count(name) > 1}):
        raise ToolError(
            f"Nothing was sent: {', '.join(twice)} is passed more than once. Pass it in one place: "
            "the param of its own, fields or update."
        )
    return short_fields | fields, short_update | dict(update)


def values_set(update: Mapping[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """Without the other actions: what they make of a field, the request does not tell."""
    return {
        name: actions[0]["set"]
        for name, actions in update.items()
        if len(actions) == 1 and "set" in actions[0]
    }


def _by_name(names: list[str]) -> list[dict[str, str]]:
    return [{"name": name} for name in names]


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

_PARAMS = {
    "project": "project_key",
    "issuetype": "issue_type",
    "parent": "parent_key",
    "duedate": "due_date",
    "fixVersions": "fix_versions",
    "versions": "affects_versions",
}


def param_of(field: str) -> str:
    return _PARAMS.get(field, field)


def issue_fields(
    named: Mapping[str, Any], custom_fields: dict[str, Any] | Unset
) -> dict[str, Any]:
    custom = {} if custom_fields is UNSET else custom_fields
    if taken := sorted(named.keys() & custom.keys()):
        params = ", ".join(map(param_of, taken))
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
