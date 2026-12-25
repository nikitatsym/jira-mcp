"""End-to-end integration tests against a live Jira Cloud tenant.

They create, change and delete issues in JIRA_TEST_PROJECT. Run them via
`npm run test:integration` or `uv run pytest tests/ -m integration`; without
the sandbox variables they fail before the first request.
"""

from __future__ import annotations

import time

import bootstrap
import pytest

from jira_mcp.tools import (
    add_comment,
    assign_issue,
    create_issue,
    create_issue_link,
    delete_attachment,
    delete_issue,
    delete_issue_link,
    download_attachment,
    get_issue,
    get_issue_comments,
    get_issue_transitions,
    get_myself,
    list_attachments,
    list_issue_links,
    transition_issue,
    unassign_issue,
    update_issue,
    upload_attachment,
)

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module", autouse=True)
def project():
    """Point the server at the sandbox project for the tests of this file."""
    env = bootstrap.sandbox_env()
    with pytest.MonkeyPatch.context() as patch:
        for key, value in env.items():
            patch.setenv(key, value)
        yield env["JIRA_TEST_PROJECT"]


@pytest.fixture
def new_issue(project, request):
    """Create issues; each one is deleted after the test, whatever happens to the others."""

    def create(summary: str, **fields) -> str:
        key = create_issue(project_key=project, issue_type="Task", summary=summary, **fields)["key"]
        request.addfinalizer(lambda: delete_issue(issue_key=key))
        return key

    return create


@pytest.fixture
def issue(new_issue) -> str:
    return new_issue(
        f"integration test {time.time()}",
        description=(
            "<brief>integration smoke</brief>\n\n"
            "Created by tests/test_integration_jira.py. Auto-deleted on teardown."
        ),
        labels=["integration", "auto"],
    )


def _field(key: str, name: str):
    return get_issue(issue_key=key, fields=name)["fields"][name]


class TestIssueLifecycle:
    def test_create_with_rich_params(self, new_issue):
        key = new_issue(
            "rich-params test",
            description="<brief>rich</brief>",
            labels=["a", "b"],
            due_date="2027-01-15",
            environment="staging",
        )
        assert _field(key, "duedate") == "2027-01-15"

    def test_update_via_return_issue(self, issue):
        update_issue(
            issue_key=issue,
            summary="updated summary",
            labels=["updated"],
        )
        assert _field(issue, "summary") == "updated summary"

    def test_due_date_is_set_and_cleared(self, issue):
        update_issue(issue_key=issue, due_date="2027-01-15")
        assert _field(issue, "duedate") == "2027-01-15"
        update_issue(issue_key=issue, due_date=None)
        assert _field(issue, "duedate") is None

    def test_assign_self_then_unassign(self, issue):
        assign_issue(issue_key=issue, account_id=get_myself()["accountId"])
        unassign_issue(issue_key=issue)

    def test_comment_round_trip(self, issue):
        add_comment(issue_key=issue, body="integration comment")
        comments = get_issue_comments(issue_key=issue)
        bodies = [c.get("body", "") for c in comments.get("comments", [])]
        assert any("integration comment" in b for b in bodies)

    def test_transition_changes_the_status(self, issue):
        before = _field(issue, "status")["id"]
        transitions = get_issue_transitions(issue_key=issue)["transitions"]
        onward = [t for t in transitions if t["to"]["id"] != before]
        assert onward, "the sandbox workflow must offer a transition to another status"

        transition_issue(issue_key=issue, transition_id=onward[0]["id"])

        assert _field(issue, "status")["id"] == onward[0]["to"]["id"]

    def test_priority_change_is_applied(self, issue):
        details = get_issue(issue_key=issue, fields="priority", expand="editmeta")
        editable = details["editmeta"]["fields"]
        assert "priority" in editable, "the sandbox edit screen must have the priority field"
        current = details["fields"]["priority"]["id"]
        others = [p for p in editable["priority"]["allowedValues"] if p["id"] != current]
        assert others, "the sandbox project must allow more than one priority"

        update_issue(issue_key=issue, priority=others[0]["name"])

        assert _field(issue, "priority")["id"] == others[0]["id"]


class TestAttachments:
    def test_upload_download_delete(self, issue, tmp_path):
        payload = b"integration test payload"
        source = tmp_path / "report.txt"
        source.write_bytes(payload)

        upload_attachment(issue_key=issue, file_path=str(source))
        [attachment] = list_attachments(issue_key=issue)
        assert attachment["filename"] == "report.txt"

        copy = tmp_path / "copy.txt"
        download_attachment(attachment_id=attachment["id"], path=str(copy))
        assert copy.read_bytes() == payload

        delete_attachment(attachment_id=attachment["id"])
        assert list_attachments(issue_key=issue) == []


class TestIssueLinks:
    def test_create_list_delete(self, new_issue):
        a = new_issue("link a", description="<brief>a</brief>")
        b = new_issue("link b", description="<brief>b</brief>")

        create_issue_link(type="Relates", inward_issue=a, outward_issue=b)
        [link] = list_issue_links(issue_key=a)
        assert link["other_key"] == b

        delete_issue_link(link_id=link["id"])
        assert list_issue_links(issue_key=a) == []
