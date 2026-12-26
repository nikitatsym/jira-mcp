"""What the integration tests need and the unit tests can check without a sandbox."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from jira_mcp.prepare import UncheckedIssueError
from jira_mcp.tools import create_issue, delete_issue


def create_test_issue(add_finalizer: Callable[[Callable[[], object]], None], **fields) -> str:
    """Create an issue that is deleted after the test, also when the check after it fails."""
    try:
        key = create_issue(**fields)["key"]
    except UncheckedIssueError as exc:
        add_finalizer(partial(delete_issue, issue_key=exc.key))
        raise
    add_finalizer(partial(delete_issue, issue_key=key))
    return key
