"""Shared helpers for tools.py: payload assembly, ADF, verify-writes."""

from __future__ import annotations

import re
from typing import Any

from .registry import UNSET

_BRIEF_RE = re.compile(r"<brief>(.*?)</brief>", re.DOTALL)


# ── Brief tag validation ────────────────────────────────────────────────────


def _extract_brief(text: str | None) -> str | None:
    """Extract <brief>...</brief> summary from text."""
    if not text:
        return None
    m = _BRIEF_RE.search(text)
    return m.group(1).strip() if m else None


def validate_brief(text: str | None, brief_max: int) -> None:
    """Raise if brief_max>0 and text lacks/exceeds <brief>...</brief>."""
    if brief_max == 0:
        return
    if not text or not _BRIEF_RE.search(text):
        raise ValueError(
            "description must contain a <brief>one-line summary</brief> tag. "
            "Add it at the top of the description text, or set "
            "MCP_JIRA_BRIEF_MAX=0 to disable this requirement."
        )
    brief = _extract_brief(text)
    if brief and len(brief) > brief_max:
        raise ValueError(
            f"<brief> too long: {len(brief)} chars, max {brief_max}. "
            "Keep it to a concise one-liner."
        )


# ── Payload assembly ────────────────────────────────────────────────────────


def ok(data):
    if data is None:
        return {"status": "ok"}
    return data


def build_payload(
    local_vars: dict,
    exclude=(),
    rename: dict | None = None,
    keep_null=(),
) -> dict:
    """Drop UNSET/None from locals; keep_null= opts specific keys into JSON null."""
    excl = set(exclude)
    rmap = rename or {}
    keep = set(keep_null)
    out: dict = {}
    for k, v in local_vars.items():
        if k in excl:
            continue
        if v is UNSET:
            continue
        if v is None and k not in keep:
            continue
        out[rmap.get(k, k)] = v
    return out


# ── ADF helpers ─────────────────────────────────────────────────────────────


def text_to_adf(text: str) -> dict:
    """Wrap plain text into minimal ADF paragraph nodes."""
    paragraphs = []
    for line in text.split("\n"):
        if line:
            paragraphs.append({
                "type": "paragraph",
                "content": [{"type": "text", "text": line}],
            })
        else:
            paragraphs.append({"type": "paragraph", "content": []})
    return {"version": 1, "type": "doc", "content": paragraphs}


def adf_to_text(adf: dict) -> str:
    """Extract plain text from ADF document."""
    if not isinstance(adf, dict):
        return str(adf) if adf else ""
    parts: list[str] = []

    def _walk(node):
        if isinstance(node, dict):
            if node.get("type") == "text":
                parts.append(node.get("text", ""))
            for child in node.get("content", []):
                _walk(child)
        elif isinstance(node, list):
            for child in node:
                _walk(child)

    _walk(adf)
    return "\n".join(parts) if parts else ""


# ── Field-shape mapper ──────────────────────────────────────────────────────


# Names we already reshape via dedicated params — `custom_fields` containing
# any of these is a layering mistake (caller bypassing the Python layer);
# reject fail-fast pointing at the dedicated param.
_RESHAPED_WIRE_NAMES = frozenset({
    "parent", "assignee", "reporter", "priority", "duedate",
    "versions", "fixVersions", "components", "labels", "summary",
    "description", "environment",
})


def prepare_issue_fields(sent: dict) -> dict:
    """Map build_payload() output to Jira wire shapes. custom_fields merges flat."""
    mapped: dict[str, Any] = {}
    for k, v in sent.items():
        if k == "custom_fields":
            continue  # handled at the bottom after the rest is built
        if k in ("description", "environment"):
            mapped[k] = text_to_adf(v) if isinstance(v, str) else v
        elif k in ("assignee", "reporter"):
            mapped[k] = {"accountId": v} if isinstance(v, str) else v
        elif k == "priority":
            mapped[k] = {"name": v} if isinstance(v, str) else v
        elif k == "parent":
            mapped[k] = {"key": v} if isinstance(v, str) else v
        elif k == "components":
            mapped[k] = [{"name": c} for c in v] if isinstance(v, list) else v
        elif k in ("fixVersions", "versions"):
            mapped[k] = [{"name": x} for x in v] if isinstance(v, list) else v
        else:
            mapped[k] = v  # labels, duedate, summary, anything else

    cf = sent.get("custom_fields")
    if cf:
        if not isinstance(cf, dict):
            raise ValueError(
                f"custom_fields must be a dict of {{wire_key: value}}, "
                f"got {type(cf).__name__}."
            )
        collisions = set(cf) & set(mapped)
        if collisions:
            raise ValueError(
                f"custom_fields keys collide with explicit params: "
                f"{sorted(collisions)}. Pass the value via the named param "
                "(e.g. summary=, due_date=) instead of in custom_fields."
            )
        shadow = set(cf) & _RESHAPED_WIRE_NAMES
        if shadow:
            raise ValueError(
                f"custom_fields contains keys that have dedicated params: "
                f"{sorted(shadow)}. Use the named param instead (e.g. "
                "parent_key= for parent, assignee= for assignee)."
            )
        mapped.update(cf)

    return mapped


# ── Verify-writes ───────────────────────────────────────────────────────────


class UncheckedIssueError(Exception):
    """An issue was created, but the check after it failed. Without the key a caller creates it again."""

    def __init__(self, key: str, cause: Exception):
        self.key = key
        super().__init__(
            f"Issue {key} was created, do not create it again. "
            f"The check after it failed: {type(cause).__name__}: {cause}"
        )


def verify_response(
    sent_fields: dict,
    received_issue: dict | None,
    *,
    skip: frozenset[str] | set[str] = frozenset(),
) -> None:
    """Walk sent keys against received_issue["fields"]; raise on silent drop.

    Catches *dropped* fields (key absent from response), NOT *substituted*
    values (key present, value swapped — e.g. Jira replacing an invalid
    priority with the project default). For ops where the value itself is
    the contract (assign/unassign), use an inline value-equality check.
    """
    if not sent_fields:
        return
    if not received_issue or not isinstance(received_issue, dict):
        raise ValueError(
            "Verify-writes: write succeeded but the response was empty or "
            "non-dict. Likely cause: the follow-up GET / returnIssue path "
            "is wired wrong. The write may or may not have applied — "
            "re-read the resource and reconcile manually."
        )
    fields = received_issue.get("fields")
    if not isinstance(fields, dict) or not fields:
        keys = sorted(received_issue.keys()) if received_issue else []
        raise ValueError(
            f"Verify-writes: write succeeded but response did not include "
            f"'fields' (got top-level keys: {keys}). Likely causes: PUT "
            "was issued without ?returnIssue=true, the follow-up GET hit "
            "the wrong path, or Jira returned an unexpected shape. The "
            "write may or may not have applied — re-read the resource "
            "and reconcile manually."
        )
    skip_set = set(skip)
    for key, sent in sent_fields.items():
        if key in skip_set:
            continue
        if key not in fields:
            raise ValueError(
                f"API silently dropped {key!r}. Resource was "
                "created/updated but the field was ignored. Common "
                "causes: field not on the screen scheme, permission "
                "missing, value format wrong (e.g. status name vs id, "
                "assignee email vs accountId)."
            )
        # Jira returns a date as it was sent; the other values it may reshape.
        if key == "duedate" and fields[key] != sent:
            raise ValueError(
                f"Jira did not take the due date: asked for {sent!r}, "
                f"the issue has {fields[key]!r}."
            )


def check_visibility(visibility: Any) -> None:
    """Refuse a restriction that names nobody before Jira saves the text for everyone."""
    if visibility is UNSET:
        return
    named = visibility.get("value") or visibility.get("identifier")
    if visibility.get("type") not in ("role", "group") or not named:
        raise ValueError(
            "visibility must be {'type': 'role' or 'group', 'value': '<name>'}; "
            f"got {visibility!r}. Nothing was sent."
        )


def verify_restricted(kind: str, issue_key: str, received: dict | None, visibility: Any) -> None:
    """Raise unless `received` is the saved comment or worklog, restricted as asked."""
    if not received or not isinstance(received, dict):
        raise ValueError(
            f"Verify-writes: the answer is empty, so the {kind} on {issue_key} may "
            "or may not have been saved: read the issue before you try again."
        )
    if visibility is UNSET:
        return
    got = received.get("visibility")
    asked = {k: v for k, v in visibility.items() if k in ("type", "value", "identifier") and v}
    if not isinstance(got, dict) or any(
        str(got.get(k)).casefold() != str(v).casefold() for k, v in asked.items()
    ):
        raise ValueError(
            f"The {kind} on {issue_key} was saved with id {received.get('id')}, but Jira "
            f"did not confirm its restriction: asked for {asked}, got {got!r}. Others may "
            "be able to read it: restrict it again or delete it, do not add it again."
        )
