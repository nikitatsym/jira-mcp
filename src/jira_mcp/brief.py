"""The <brief>summary</brief> that a description has to have."""

import re

from mcp_plinth import ToolError

_BRIEF = re.compile(r"<brief>(.*?)</brief>", re.DOTALL)

BRIEF_RULE = (
    "It needs a <brief>one-line summary</brief> of at most 100 characters. A server may have another "
    "limit or, with MCP_JIRA_BRIEF_MAX=0, none; a refusal names it."
)


def require_brief(description: str, limit: int) -> None:
    """Refuse a description without a short <brief>; with the limit 0 it needs none."""
    if limit == 0:
        return
    found = _BRIEF.search(description)
    brief = found[1].strip() if found else ""
    if not brief:
        raise ToolError(
            "Nothing was sent: the description needs a <brief>one-line summary</brief> of at most "
            f"{limit} characters, best at its top."
        )
    if len(brief) > limit:
        raise ToolError(
            f"Nothing was sent: the <brief> has {len(brief)} characters, and this server takes {limit}."
        )
