"""The <brief>summary</brief> in a long text, which lists show instead of the text."""

import re

from mcp_plinth import ToolError

_BRIEF = re.compile(r"<brief>(.*?)</brief>", re.DOTALL)

BRIEF_RULE = (
    "It needs a <brief>one-line summary</brief> of at most 100 characters, which the lists of issues "
    "show. A server may have another limit or, with MCP_JIRA_BRIEF_MAX=0, none; a refusal names it."
)


def brief_of(text: str) -> str:
    """The summary as one line; empty if there is none."""
    found = _BRIEF.search(text)
    return " ".join(found[1].split()) if found else ""


def require_brief(description: str, limit: int) -> None:
    """Refuse a description without a short <brief>; with the limit 0 it needs none."""
    if limit == 0:
        return
    brief = brief_of(description)
    if not brief:
        raise ToolError(
            "Nothing was sent: the description needs a <brief>one-line summary</brief> of at most "
            f"{limit} characters, best at its top."
        )
    if len(brief) > limit:
        raise ToolError(
            f"Nothing was sent: the <brief> has {len(brief)} characters, and this server takes {limit}."
        )
