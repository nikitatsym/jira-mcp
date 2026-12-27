import itertools
import json
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from importlib.metadata import version
from typing import Annotated, Any

import httpx2
from mcp_plinth import ROOT, UNSET, APIError, InputFile, Server, ToolError, Unset, with_brief
from pydantic import Field

from . import short
from .client import JiraClient
from .config import Settings
from .inputs import AccountId, AttachmentId, FieldActions, Moment, OnlyFor, PathId, Visibility
from .outcome import check_both, explained
from .prepare import (
    issue_fields,
    jira_time,
    param_of,
    text_to_adf,
    transition_changes,
    values_set,
)
from .saved import (
    check_attached,
    check_comment_added,
    check_fields,
    check_takes_comment,
    check_text,
    check_time_spent,
    fields_of,
    id_of,
    restriction_of,
)

server = Server("jira", settings=Settings, client=JiraClient)
get_client = server.get_client


def _read(operation: str, **params: str) -> str:
    return f'jira_read(operation="{operation}", params={json.dumps(params)})'


def _read_page(issue_key: str, field: str) -> str:
    """For comments and worklogs, of which Jira shows only a page."""
    call = _read("GetIssue", issue_key=issue_key, fields=field)
    return f"{call}. If its total is more than what it shows, look in Jira itself"


_ACCEPTED = "Jira has accepted the change, only the check after it failed. Look at the issue: "


def _assignee(issue: dict[str, Any]) -> str | None:
    """Only an explicit null says that there is none."""
    fields = fields_of(issue)
    if "assignee" not in fields:
        raise ValueError("the answer has no field assignee")
    if (assignee := fields["assignee"]) is None:
        return None
    account_id = assignee.get("accountId") if isinstance(assignee, dict) else None
    if not isinstance(account_id, str) or not account_id:
        raise ValueError("the assignee has no accountId")
    return account_id


def _whole_file(response: httpx2.Response, size: int) -> Iterator[bytes]:
    """An error here leaves no file and no link."""
    path = response.request.url.path
    if response.status_code != 200:
        raise APIError(response.status_code, "GET", path, "expected the whole file with status 200")
    got = 0
    for chunk in response.iter_bytes():
        got += len(chunk)
        if got > size:
            break
        yield chunk
    if got != size:
        more = "more than " if got > size else f"{got} of "
        raise APIError(200, "GET", path, f"got {more}the {size} bytes that the attachment has")


def _issue_error(row: dict[str, Any]) -> str:
    return f"{id_of(row)}: {row.get('errorMessage')}"


def _with_descriptions(found: dict[str, Any]) -> dict[str, Any]:
    """The Agile API has the descriptions only in wiki markup."""
    ids = short.rows(found.get("issues"), "issues", id_of)
    # Jira takes at most 100 issues in a request.
    pages = (
        get_client().fetch(
            "/rest/api/3/issue/bulkfetch",
            json={"issueIdsOrKeys": [*some], "fields": ["description"]},
        )
        for some in itertools.batched(ids, 100)
    )
    shown: dict[str, dict[str, Any]] = {}
    for page in pages:
        # Not for an issue that is gone or hidden: Jira leaves that one out without a word.
        if failed := short.rows(page.get("issueErrors", []), "issueErrors", _issue_error):
            raise ToolError(
                f"Jira could not read all issues of the list, by their ids: {'; '.join(failed)}. "
                "Try again, or with a smaller limit."
            )
        shown |= short.rows(
            page.get("issues"), "issues", lambda row: (id_of(row), fields_of(row))
        )
    issues = [
        row | {"fields": fields_of(row) | shown.get(issue_id, {})}
        for issue_id, row in zip(ids, found["issues"], strict=True)
    ]
    return found | {"issues": issues}


def _newest_comments(issue_key: str) -> list[dict[str, Any]]:
    found = get_client().get(
        f"/rest/api/3/issue/{issue_key}/comment", params={"orderBy": "-created", "maxResults": 20}
    )
    return short.rows(found.get("comments"), "comments", lambda row: row | {"id": id_of(row)})


def _fields_csv(fields: Iterable[str]) -> str:
    return ",".join(sorted(fields))


_USAGE = """

"operation" is the name of an operation, "params" an object with its parameters.
operation="$help" lists the operations, a line each.
operation="$help", params={"search": "attachment"} shows the parameters of those with "attachment"
in the name or the description, and names those in the other groups.
operation="$schema", params={"op": "<OpName>"} describes one operation in full, with its limits.

Example: """

_LOOK_FIRST = """

If a call ends without an answer, such as by the timeout of the client, Jira may still make the
change: look before you repeat it."""

jira_read = server.group(
    "jira_read",
    "Read from Jira: issues, comments, attachments, projects, boards, users. Changes nothing."
    + _USAGE
    + 'jira_read(operation="$SearchIssues", params={"jql": "project = PROJ AND status = Open"})',
)

jira_write = server.group(
    "jira_write",
    "Create and update things in Jira: issues, comments, links, worklogs, attachments."
    + _LOOK_FIRST
    + _USAGE
    + 'jira_write(operation="$CreateIssue", params={"project_key": "PROJ", "issue_type": "Task", '
    '"summary": "Fix login bug"})',
)

jira_execute = server.group(
    "jira_execute",
    "Move an issue in Jira through its workflow, and assign or unassign it."
    + _LOOK_FIRST
    + _USAGE
    + 'jira_execute(operation="$TransitionIssue", params={"issue_key": "PROJ-1", '
    '"transition_id": "31"})',
)

jira_delete = server.group(
    "jira_delete",
    "Delete things in Jira for good: issues, comments, links, worklogs, attachments."
    + _LOOK_FIRST
    + _USAGE
    + 'jira_delete(operation="$DeleteIssue", params={"issue_key": "PROJ-123"})',
)


@server.op(ROOT)
def jira_version() -> dict[str, Any]:
    """Get the Jira MCP server version and service status."""
    return {"mcp": version("jira-mcp"), "service": get_client().check()}


Limit = Annotated[
    int,
    Field(ge=1, description="Rows to get at most. total or isLast in the answer tells if there are more."),
]


@server.op(jira_read)
def search_issues(
    jql: str,
    limit: Annotated[Limit, Field(le=5000)] = 20,
    next_page_token: Annotated[
        str | Unset, Field(description="nextPageToken of the page before, with the same jql.")
    ] = UNSET,
    fields: Annotated[
        str | Unset,
        Field(
            description="Fields to get, by their id and with commas. With it the issues come as "
            "Jira sends them, without it as short rows."
        ),
    ] = UNSET,
) -> dict[str, Any]:
    """Search issues with JQL, page by page.

    In a row brief is the <brief>summary</brief> in the description, or null if there is none. A row
    without brief is one whose description Jira does not show.
    A new or changed issue is found only after a while. A project, a field or a value that does not
    exist gives no rows and no error, so check the names if there are none.
    """
    params: dict[str, Any] = {"jql": jql, "maxResults": limit}
    params["fields"] = f"{short.ISSUE_FIELDS},description" if fields is UNSET else fields
    if next_page_token is not UNSET:
        params["nextPageToken"] = next_page_token
    found = get_client().get("/rest/api/3/search/jql", params=params)
    return short.page(found, "issues", short.issue) if fields is UNSET else found


@server.op(jira_read)
def get_issue(
    issue_key: PathId,
    fields: Annotated[
        str | Unset,
        Field(
            description="Fields to get, by their id and with commas. With it they come as Jira "
            "sends them, without it all but the worklog and empty custom fields."
        ),
    ] = UNSET,
    expand: Annotated[
        str | Unset,
        Field(description="What else Jira is to add, with commas: names, renderedFields, changelog."),
    ] = UNSET,
) -> dict[str, Any]:
    """Get an issue, with the first 200 characters of its comments.

    fields="comment" gets them whole and fields="worklog" the worklog, both only a page: total is
    the number of all.
    """
    params: dict[str, Any] = {}
    if fields is not UNSET:
        params["fields"] = fields
    if expand is not UNSET:
        params["expand"] = expand
    issue = get_client().get(f"/rest/api/3/issue/{issue_key}", params=params)
    return short.clean(issue) if fields is UNSET else issue


@server.op(jira_read)
def get_issue_comments(issue_key: PathId, limit: Limit = 20) -> dict[str, Any]:
    """Get the first comments of an issue, with the first 200 characters of each.

    truncated marks a longer one, and [media] and the like stand for what is no text: GetIssue with
    fields="comment" gets those of its page whole. If total is more than what is shown, the others
    cannot be listed here: raise limit or look in Jira.
    """
    found = get_client().get(
        f"/rest/api/3/issue/{issue_key}/comment", params={"maxResults": limit}
    )
    return short.page(found, "comments", short.comment)


@server.op(jira_read)
def get_issue_transitions(issue_key: PathId) -> dict[str, Any]:
    """Get the transitions that an issue offers now, with their ids.

    One whose hasScreen is false takes neither fields nor a comment.
    """
    return get_client().get(f"/rest/api/3/issue/{issue_key}/transitions")


@server.op(jira_read)
def get_issue_watchers(issue_key: PathId) -> dict[str, Any]:
    """Get the watchers of an issue. An account that may not see who they are gets only watchCount."""
    found = get_client().get(f"/rest/api/3/issue/{issue_key}/watchers")
    return short.page(found, "watchers", short.user) if "watchers" in found else found


@server.op(jira_read)
def get_issue_changelog(issue_key: PathId, limit: Limit = 20) -> dict[str, Any]:
    """Get the first changes of the fields of an issue."""
    found = get_client().get(
        f"/rest/api/3/issue/{issue_key}/changelog", params={"maxResults": limit}
    )
    changes: dict[str, Any] = short.without_avatars(found)
    return changes


@server.op(jira_read)
def list_issue_links(issue_key: PathId) -> list[dict[str, Any]]:
    """List the links of an issue to others, with the ids for DeleteIssueLink.

    A row reads as: this issue, phrase, other_key. A phrase is such as "blocks" or "is blocked by".
    """
    issue = get_client().get(f"/rest/api/3/issue/{issue_key}", params={"fields": "issuelinks"})
    return [link for links in short.rows_of_issue(issue, "issuelinks", short.links) for link in links]


@server.op(jira_read)
def list_projects(limit: Limit = 20) -> dict[str, Any]:
    """List the first projects that this account sees, at most 100."""
    found = get_client().get("/rest/api/3/project/search", params={"maxResults": limit})
    return short.page(found, "values", short.project)


@server.op(jira_read)
def get_project(project_key: PathId) -> dict[str, Any]:
    """Get full detail of a project."""
    return get_client().get(f"/rest/api/3/project/{project_key}")


@server.op(jira_read)
def list_statuses() -> list[dict[str, Any]]:
    """List all issue statuses."""
    return short.rows(get_client().get_list("/rest/api/3/status"), "statuses", short.status)


@server.op(jira_read)
def list_priorities() -> list[Any]:
    """List all issue priorities."""
    return get_client().get_list("/rest/api/3/priority")


@server.op(jira_read)
def list_fields() -> list[dict[str, Any]]:
    """List all fields of issues with their ids, custom fields too."""
    return short.rows(get_client().get_list("/rest/api/3/field"), "fields", short.field)


@server.op(jira_read)
def list_issue_types(project_key: PathId) -> dict[str, Any]:
    """List the issue types that can be created in a project, the first page."""
    return get_client().get(f"/rest/api/3/issue/createmeta/{project_key}/issuetypes")


@server.op(jira_read)
def list_labels(limit: Limit = 20) -> dict[str, Any]:
    """List the first labels."""
    return get_client().get("/rest/api/3/label", params={"maxResults": limit})


@server.op(jira_read)
def search_users(
    query: str,
    limit: Annotated[int, Field(ge=1, description="Rows to get at most; there may be more.")] = 20,
) -> list[dict[str, Any]]:
    """Search users by name or email, to get their accountId."""
    found = get_client().get_list(
        "/rest/api/3/user/search", params={"query": query, "maxResults": limit}
    )
    return short.rows(found, "users", short.user)


@server.op(jira_read)
def get_myself() -> dict[str, Any]:
    """Get the user of this server."""
    return short.user(get_client().get("/rest/api/3/myself"))


@server.op(jira_read)
def list_components(project_key: PathId) -> list[Any]:
    """List components in a project."""
    return get_client().get_list(f"/rest/api/3/project/{project_key}/components")


@server.op(jira_read)
def list_versions(project_key: PathId) -> list[Any]:
    """List versions/releases in a project."""
    return get_client().get_list(f"/rest/api/3/project/{project_key}/versions")


@server.op(jira_read)
def list_boards(project_key: str | Unset = UNSET, limit: Limit = 20) -> dict[str, Any]:
    """List the first agile boards, of all projects or of one."""
    params: dict[str, Any] = {"maxResults": limit}
    if project_key is not UNSET:
        params["projectKeyOrId"] = project_key
    found = get_client().get("/rest/agile/1.0/board", params=params)
    return short.page(found, "values", short.board)


@server.op(jira_read)
def list_sprints(
    board_id: int,
    state: Annotated[
        str | Unset, Field(description="future, active or closed; several with commas.")
    ] = UNSET,
    limit: Limit = 20,
) -> dict[str, Any]:
    """List the first sprints of a board."""
    params: dict[str, Any] = {"maxResults": limit}
    if state is not UNSET:
        params["state"] = state
    return get_client().get(f"/rest/agile/1.0/board/{board_id}/sprint", params=params)


@server.op(jira_read)
def get_sprint_issues(sprint_id: int, limit: Limit = 20) -> dict[str, Any]:
    """Get the first issues in a sprint. SearchIssues with sprint = <id> has all, page by page.

    In a row brief is the <brief>summary</brief> in the description, or null if there is none. A row
    without brief is one whose description Jira does not show.
    """
    found = get_client().get(
        f"/rest/agile/1.0/sprint/{sprint_id}/issue",
        params={"maxResults": limit, "fields": short.ISSUE_FIELDS},
    )
    return short.page(_with_descriptions(found), "issues", short.issue)


@server.op(jira_read)
def get_board_backlog(board_id: int, limit: Limit = 20) -> dict[str, Any]:
    """Get the first issues in the backlog of a board.

    In a row brief is the <brief>summary</brief> in the description, or null if there is none. A row
    without brief is one whose description Jira does not show.
    """
    found = get_client().get(
        f"/rest/agile/1.0/board/{board_id}/backlog",
        params={"maxResults": limit, "fields": short.ISSUE_FIELDS},
    )
    return short.page(_with_descriptions(found), "issues", short.issue)


@server.op(jira_read)
def list_attachments(issue_key: PathId) -> list[dict[str, Any]]:
    """List the attachments of an issue, with the ids for the other operations."""
    issue = get_client().get(f"/rest/api/3/issue/{issue_key}", params={"fields": "attachment"})
    return short.rows_of_issue(issue, "attachment", short.attachment)


@server.op(jira_read)
def get_attachment(attachment_id: AttachmentId) -> dict[str, Any]:
    """Get full metadata of an attachment."""
    return get_client().get(f"/rest/api/3/attachment/{attachment_id}")


@server.op(jira_read)
def download_attachment(attachment_id: AttachmentId) -> dict[str, Any]:
    """Get the file of an attachment."""
    meta = get_client().get(f"/rest/api/3/attachment/{attachment_id}")
    name, size = meta.get("filename"), meta.get("size")
    if not isinstance(name, str) or type(size) is not int:
        raise ValueError(f"the metadata of attachment {attachment_id} have no filename or no size")
    # Without redirect=false Jira sends the caller to a storage, where nothing is to be asked for.
    with get_client().stream(
        f"/rest/api/3/attachment/content/{attachment_id}", params={"redirect": False}
    ) as response:
        return server.save_file(name, _whole_file(response, size))


Priority = Annotated[
    str | Unset,
    Field(
        description="Name such as High, in the same case as in jira_read.ListPriorities. It cannot "
        "be cleared."
    ),
]
Assignee = Annotated[
    str | None | Unset,
    Field(
        description="accountId from jira_read.SearchUsers, not an email or a name. "
        'null leaves the issue unassigned. With "-1" Jira takes the default assignee of the project, '
        "which may be nobody, and it is not checked whom."
    ),
]
Reporter = Annotated[
    str | None | Unset,
    Field(
        description="accountId, as for assignee. null for none, which Jira refuses where the "
        "project needs a reporter."
    ),
]
DueDate = Annotated[
    str | None | Unset, Field(description="YYYY-MM-DD. null clears it. In Jira it is duedate.")
]
Environment = Annotated[
    str | None | Unset, Field(description="Plain text, no markdown. null clears it.")
]
Labels = Annotated[list[str] | Unset, Field(description="All labels; [] for none.")]
Components = Annotated[
    list[str] | Unset,
    Field(
        description="Names of all components, see jira_read.ListComponents; [] for none. Jira may "
        "create one that does not exist instead of refusing it."
    ),
]
FixVersions = Annotated[
    list[str] | Unset,
    Field(
        description="Names of all versions, see jira_read.ListVersions; [] for none. "
        "In Jira it is fixVersions."
    ),
]
AffectsVersions = Annotated[
    list[str] | Unset, Field(description="As fix_versions. In Jira it is versions.")
]
CustomFields = Annotated[
    dict[str, Any] | Unset,
    Field(
        description="Fields without a param of their own, by the id from jira_read.ListFields, such "
        "as customfield_10014, with values as Jira takes them."
    ),
]


def _shared_fields(
    priority: Priority,
    assignee: Assignee,
    reporter: Reporter,
    due_date: DueDate,
    environment: Environment,
    labels: Labels,
    components: Components,
    fix_versions: FixVersions,
    affects_versions: AffectsVersions,
) -> dict[str, Any]:
    return {
        "priority": priority,
        "assignee": assignee,
        "reporter": reporter,
        "duedate": due_date,
        "environment": environment,
        "labels": labels,
        "components": components,
        "fixVersions": fix_versions,
        "versions": affects_versions,
    }


@server.op(jira_write)
def create_issue(
    project_key: str,
    issue_type: Annotated[str, Field(description="Name from jira_read.ListIssueTypes.")],
    summary: str,
    description: Annotated[str | Unset, with_brief("Plain text, no markdown.")] = UNSET,
    priority: Priority = UNSET,
    assignee: Assignee = UNSET,
    reporter: Reporter = UNSET,
    parent_key: Annotated[
        str | Unset,
        Field(
            description="Key of the parent issue. A company-managed project may need the field Epic "
            "Link instead: pass its id in custom_fields."
        ),
    ] = UNSET,
    due_date: DueDate = UNSET,
    environment: Environment = UNSET,
    labels: Labels = UNSET,
    components: Components = UNSET,
    fix_versions: FixVersions = UNSET,
    affects_versions: AffectsVersions = UNSET,
    custom_fields: CustomFields = UNSET,
) -> dict[str, Any]:
    """Create an issue; a description, a priority, an assignee and other fields are optional.

    Then its summary, priority, assignee, reporter, parent, due date, labels, components and versions
    are compared with what was sent. Of a description and an environment it is only checked that Jira
    does not show them empty, of custom fields that it shows them. The project, the issue type and a
    user that Jira picks itself are not checked.
    """
    named = {
        "project": project_key,
        "issuetype": issue_type,
        "summary": summary,
        "description": description,
        "parent": parent_key,
    } | _shared_fields(
        priority, assignee, reporter, due_date, environment, labels, components, fix_versions,
        affects_versions,
    )
    fields = issue_fields(named, custom_fields)

    newest = f"project = {json.dumps(project_key)} AND creator = currentUser() ORDER BY created DESC"
    look = (
        f"{_read('SearchIssues', jql=newest)} shows the newest issues of this account, compare the "
        "summary. The search lags behind: that it finds nothing does not prove that there is nothing"
    )
    created = get_client().post_object("/rest/api/3/issue", json={"fields": fields}, look=look)
    key = created.get("key")
    if not isinstance(key, str) or not key:
        raise ValueError(f"Jira has created the issue, but its answer has no key. {look}")

    asked = {name: value for name, value in fields.items() if name not in ("project", "issuetype")}
    with explained(
        lambda _: f"Issue {key} was created, do not create it again: only the check after it failed."
    ):
        received = get_client().get(
            f"/rest/api/3/issue/{key}", params={"fields": _fields_csv(asked)}
        )
        check_fields(asked, received)
    return created


@server.op(jira_write)
def update_issue(
    issue_key: PathId,
    summary: str | Unset = UNSET,
    description: Annotated[
        str | None | Unset, with_brief("Plain text, no markdown. null clears the description.")
    ] = UNSET,
    labels: Labels = UNSET,
    components: Components = UNSET,
    fix_versions: FixVersions = UNSET,
    affects_versions: AffectsVersions = UNSET,
    priority: Priority = UNSET,
    assignee: Assignee = UNSET,
    reporter: Reporter = UNSET,
    due_date: DueDate = UNSET,
    environment: Environment = UNSET,
    custom_fields: CustomFields = UNSET,
) -> dict[str, Any]:
    """Change the summary, the description, the priority, the assignee or other fields of an issue.

    Only what is passed changes, and lists are replaced. The answer names the params that were
    passed: under matched if Jira now shows the same value, under not_compared if it shows one that
    it may have rewritten, such as a text. For the rest of the issue call jira_read.GetIssue with
    fields. The status and the resolution are changed by jira_execute.TransitionIssue. Without
    anything to change nothing is sent, and the answer has the issue_key as it was passed, even if
    there is no such issue.
    """
    if custom_fields is not UNSET and "resolution" in custom_fields:
        raise ToolError(
            "Nothing was sent: most projects drop a resolution from an update without an error. "
            "Set it with jira_execute.TransitionIssue and its param resolution."
        )
    if custom_fields is not UNSET and "parent" in custom_fields:
        raise ToolError("Nothing was sent: UpdateIssue does not change the parent of an issue.")
    named = {"summary": summary, "description": description} | _shared_fields(
        priority, assignee, reporter, due_date, environment, labels, components, fix_versions,
        affects_versions,
    )
    fields = issue_fields(named, custom_fields)
    if not fields:
        return {"key": issue_key, "matched": [], "not_compared": []}

    look = _read("GetIssue", issue_key=issue_key, fields=_fields_csv(fields))
    received = get_client().put_object(
        f"/rest/api/3/issue/{issue_key}",
        params={"returnIssue": "true"},
        json={"fields": fields},
        look=look,
    )
    with explained(lambda _: f"Jira has accepted the update, but not confirmed all of it. See {look}"):
        matched = check_fields(fields, received)
        key = id_of(received, "key")
    custom = {} if custom_fields is UNSET else custom_fields
    params = {name: name if name in custom else param_of(name) for name in fields}
    return {
        "key": key,
        "matched": [params[name] for name in matched],
        "not_compared": [param for name, param in params.items() if name not in matched],
    }


PlainText = Annotated[str, Field(description="Plain text, no markdown.")]
Restriction = Annotated[
    OnlyFor | Unset,
    Field(description="Who may read it; if omitted, everybody who sees the issue."),
]
_COMMENT_REMEDY = (
    "If others may read it, restrict it with jira_write.UpdateComment and its param visibility, or "
    "delete it with jira_delete.DeleteComment. A reply has the visibility of the comment that it "
    "answers: restrict that one"
)
_WORKLOG_REMEDY = (
    "If others may read it, restrict it in Jira or delete it with jira_delete.DeleteWorklog."
)


def _with_audience(look: str, visibility: Visibility | Unset, remedy: str) -> str:
    if visibility is UNSET:
        return look
    return f"{look}. Its audience is not confirmed either: look at its visibility. {remedy}"


@server.op(jira_write)
def add_comment(
    issue_key: PathId,
    body: PlainText,
    visibility: Restriction = UNSET,
) -> dict[str, Any]:
    """Add a comment to an issue, for everybody who sees it or, with visibility, for a role or a group.

    A role or a group does not make it an internal note of Jira Service Management, which this server
    cannot add. There jsdPublic in an answer tells whether the customer sees the comment.
    """
    payload: dict[str, Any] = {"body": text_to_adf(body)}
    if visibility is not UNSET:
        payload["visibility"] = visibility
    look = _read_page(issue_key, "comment")
    received = get_client().post_object(
        f"/rest/api/3/issue/{issue_key}/comment",
        json=payload,
        look=_with_audience(look, visibility, _COMMENT_REMEDY),
    )
    with explained(
        lambda _: f"A comment on {issue_key} was saved, do not add it again. See {look}. {_COMMENT_REMEDY}"
    ):
        check_text(received, visibility)
    return received


@server.op(jira_write)
def update_comment(
    issue_key: PathId,
    comment_id: PathId,
    body: PlainText,
    visibility: Annotated[
        OnlyFor | Unset,
        Field(description="Who may read the comment; if omitted, the role or group that may now."),
    ] = UNSET,
) -> dict[str, Any]:
    """Replace the text of a comment, and with visibility also the role or group that may read it.

    It is not checked whether an internal note of Jira Service Management stays internal.
    A reply has the visibility of the comment that it answers, and Jira refuses another one for it.
    Changing that of the answered comment changes that of its replies.
    """
    payload: dict[str, Any] = {"body": text_to_adf(body)}
    if visibility is UNSET:
        with explained(lambda _: "The comment was not changed."):
            current = get_client().get(f"/rest/api/3/issue/{issue_key}/comment/{comment_id}")
            visibility = restriction_of(comment_id, current)
    else:
        payload["visibility"] = visibility
    look = _read_page(issue_key, "comment")
    received = get_client().put_object(
        f"/rest/api/3/issue/{issue_key}/comment/{comment_id}",
        json=payload,
        look=_with_audience(look, visibility, _COMMENT_REMEDY),
    )
    with explained(
        lambda _: f"The change of a comment on {issue_key} was saved. See {look}. {_COMMENT_REMEDY}"
    ):
        check_text(received, visibility, comment_id)
    return received


@server.op(jira_write)
def add_watcher(issue_key: PathId, account_id: AccountId):
    """Add a watcher to an issue."""
    return get_client().post(
        f"/rest/api/3/issue/{issue_key}/watchers",
        json=account_id,
        look=_read("GetIssueWatchers", issue_key=issue_key),
    )


@server.op(jira_write)
def create_issue_link(
    type: Annotated[
        str,
        Field(description="Name of a link type in its own case, such as Blocks, Duplicate, Relates."),
    ],
    inward_issue: Annotated[
        str, Field(description="Key of the issue that blocks or duplicates the other.")
    ],
    outward_issue: Annotated[
        str, Field(description="Key of the issue that is blocked or duplicated.")
    ],
):
    """Link two issues: with the type Blocks, inward_issue blocks outward_issue."""
    return get_client().post(
        "/rest/api/3/issueLink",
        json={
            "type": {"name": type},
            "inwardIssue": {"key": inward_issue},
            "outwardIssue": {"key": outward_issue},
        },
        look=_read("ListIssueLinks", issue_key=outward_issue),
    )


@server.op(jira_write)
def add_worklog(
    issue_key: PathId,
    time_spent: Annotated[
        str | Unset, Field(pattern=r"\S", description="As Jira writes it, such as 2h 30m or 1d.")
    ] = UNSET,
    time_spent_seconds: Annotated[
        int | Unset,
        Field(gt=0, multiple_of=60, description="Whole minutes only, such as 5400: Jira drops the seconds."),
    ] = UNSET,
    comment: PlainText | Unset = UNSET,
    started: Annotated[
        Moment | Unset,
        Field(
            description="When the work began, with an offset, such as 2026-06-08T10:00:00+02:00; "
            "if omitted, now."
        ),
    ] = UNSET,
    visibility: Restriction = UNSET,
) -> dict[str, Any]:
    """Log work on an issue; a comment and a visibility are optional.

    It also reduces the remaining estimate of the issue by the time spent. Pass exactly one of
    time_spent and time_spent_seconds.
    """
    if (time_spent is UNSET) == (time_spent_seconds is UNSET):
        raise ToolError("Nothing was sent: pass exactly one of time_spent and time_spent_seconds.")
    # Jira needs the time, though its specification says so only in the description of the field.
    body: dict[str, Any] = {"started": jira_time(datetime.now(UTC) if started is UNSET else started)}
    if time_spent is not UNSET:
        body["timeSpent"] = time_spent
    if time_spent_seconds is not UNSET:
        body["timeSpentSeconds"] = time_spent_seconds
    if comment is not UNSET:
        body["comment"] = text_to_adf(comment)
    if visibility is not UNSET:
        body["visibility"] = visibility
    look = _read_page(issue_key, "worklog")
    received = get_client().post_object(
        f"/rest/api/3/issue/{issue_key}/worklog",
        json=body,
        look=_with_audience(look, visibility, _WORKLOG_REMEDY),
    )

    def check_audience() -> None:
        with explained(lambda _: _WORKLOG_REMEDY):
            check_text(received, visibility)

    with explained(
        lambda _: f"A worklog on {issue_key} was saved, do not add it again. See {look}"
    ):
        check_both(check_audience, lambda: check_time_spent(received, time_spent_seconds))
    return received


@server.op(jira_write)
def upload_attachment(issue_key: PathId, attachment: InputFile) -> list[Any]:
    """Attach a file to an issue."""
    look = _read("ListAttachments", issue_key=issue_key)
    uploaded = get_client().upload(
        f"/rest/api/3/issue/{issue_key}/attachments",
        files={"file": (attachment.name, attachment.file)},
        look=look,
    )
    with explained(
        lambda _: f"The upload to {issue_key} was accepted, do not repeat it before you look: {look}"
    ):
        check_attached(uploaded, attachment)
        return short.rows(uploaded, "attachments", lambda row: row | {"id": id_of(row)})


@server.op(jira_execute)
def transition_issue(
    issue_key: PathId,
    transition_id: Annotated[
        str, Field(description="The id of one from jira_read.GetIssueTransitions, as a text.")
    ],
    resolution: Annotated[
        str | None | Unset,
        Field(
            description="Name such as Done; null clears it. Jira refuses it if the transition has no "
            "screen with it, but the workflow may set one itself. If Jira refuses it although there "
            'is a screen, pass it as update={"resolution": [{"set": {"name": "Done"}}]} instead.'
        ),
    ] = UNSET,
    comment: Annotated[
        str | Unset,
        Field(
            description="Plain text, no markdown, to add as a comment. The transition needs a screen, "
            "see hasScreen in jira_read.GetIssueTransitions: without one Jira would drop the comment, "
            "so add it afterwards with jira_write.AddComment. Everybody who sees the issue can read "
            "it, in Jira Service Management the customer too; for a restricted one call "
            "jira_write.AddComment."
        ),
    ] = UNSET,
    fields: Annotated[
        dict[str, Any] | Unset,
        Field(
            description="Other fields on the screen of the transition, by their id, with values as "
            "Jira takes them. The description is changed by jira_write.UpdateIssue, not here."
        ),
    ] = UNSET,
    update: Annotated[
        dict[str, FieldActions] | Unset,
        Field(
            description="Actions on fields, by the id of the field, for what the other params "
            "cannot say. A field can be only in one of them. The result is checked only for a "
            "field whose one action is set. Everybody who sees the issue can read a worklog that is "
            "added here; for a restricted one call jira_write.AddWorklog."
        ),
    ] = UNSET,
) -> None:
    """Move an issue to another status by a transition; a resolution and a comment are optional.

    Then the summary, priority, resolution, assignee, reporter, parent, due date, labels, components
    and versions that it sets are compared with what Jira shows: by the id if it was passed as a
    text, otherwise by the name, the key of a parent or the accountId. A value without any of these
    and a user that Jira picks itself are not checked. Of an environment it is only checked that it
    is not empty, of other fields that Jira shows them.
    """
    body: dict[str, Any] = {"transition": {"id": transition_id}}
    body_fields, body_update = transition_changes(resolution, comment, fields, update)
    if body_fields:
        body["fields"] = body_fields
    if body_update:
        body["update"] = body_update

    sent = _fields_csv({"status", *body_fields, *body_update})
    if "comment" in body_update or "worklog" in body_update:
        look = _read_page(issue_key, sent)
    else:
        look = _read("GetIssue", issue_key=issue_key, fields=sent)

    known: set[str] = set()
    if comment is not UNSET:
        with explained(lambda _: "The transition was not made."):
            offered = get_client().get(
                f"/rest/api/3/issue/{issue_key}/transitions",
                params={"transitionId": transition_id},
            )
            check_takes_comment(transition_id, offered)
            known = {row["id"] for row in _newest_comments(issue_key)}
    get_client().post(f"/rest/api/3/issue/{issue_key}/transitions", json=body, look=look)

    def check_comment() -> None:
        if comment is UNSET:
            return
        with explained(
            lambda _: "The comment is not confirmed, but may be there: look before you add it with "
            "jira_write.AddComment."
        ):
            check_comment_added(comment, known, _newest_comments(issue_key))

    def check_values() -> None:
        if asked := body_fields | values_set(body_update):
            received = get_client().get(
                f"/rest/api/3/issue/{issue_key}", params={"fields": _fields_csv(asked)}
            )
            check_fields(asked, received)

    with explained(
        lambda _: f"The transition was made, do not repeat it. Look at the issue: {look}"
    ):
        check_both(check_comment, check_values)


@server.op(jira_execute)
def assign_issue(
    issue_key: PathId,
    account_id: Annotated[
        AccountId,
        Field(
            description="accountId from jira_read.SearchUsers, not an email or a name. "
            '"-1", for which Jira picks the default assignee of the project, is refused.'
        ),
    ],
) -> dict[str, str]:
    """Assign an issue to a user. To unassign it, call UnassignIssue."""
    if account_id == "-1":
        raise ToolError(
            'Nothing was sent: for account_id "-1" Jira picks the default assignee of the project. '
            "Pass the accountId of the user."
        )
    look = _read("GetIssue", issue_key=issue_key, fields="assignee")
    get_client().put(
        f"/rest/api/3/issue/{issue_key}/assignee", json={"accountId": account_id}, look=look
    )
    with explained(lambda _: _ACCEPTED + look):
        received = get_client().get(f"/rest/api/3/issue/{issue_key}", params={"fields": "assignee"})
        if (got := _assignee(received)) != account_id:
            raise ToolError(
                f"The assignee of {issue_key} is {got!r} and not {account_id!r}. "
                "Can this user be assigned in the project?"
            )
    return {"status": "ok", "assignee": account_id}


@server.op(jira_execute)
def unassign_issue(issue_key: PathId) -> None:
    """Leave an issue without an assignee."""
    look = _read("GetIssue", issue_key=issue_key, fields="assignee")
    get_client().put(f"/rest/api/3/issue/{issue_key}/assignee", json={"accountId": None}, look=look)
    with explained(lambda _: _ACCEPTED + look):
        received = get_client().get(f"/rest/api/3/issue/{issue_key}", params={"fields": "assignee"})
        if (got := _assignee(received)) is not None:
            raise ToolError(f"{issue_key} is still assigned to {got!r}.")


@server.op(jira_delete)
def delete_issue(
    issue_key: PathId,
    delete_subtasks: Annotated[
        bool,
        Field(
            description="Delete its subtasks too. Without it Jira refuses to delete an issue that has any."
        ),
    ] = False,
):
    """Delete an issue. Irreversible."""
    params = {}
    if delete_subtasks:
        params["deleteSubtasks"] = "true"
    look = _read("GetIssue", issue_key=issue_key, fields="summary")
    return get_client().delete(
        f"/rest/api/3/issue/{issue_key}",
        params=params,
        look=f"{look}. 404 means that it is gone or that this account may not see it",
    )


@server.op(jira_delete)
def delete_comment(issue_key: PathId, comment_id: PathId):
    """Delete a comment. Irreversible."""
    return get_client().delete(
        f"/rest/api/3/issue/{issue_key}/comment/{comment_id}",
        look=_read_page(issue_key, "comment"),
    )


@server.op(jira_delete)
def delete_issue_link(link_id: PathId):
    """Delete an issue link."""
    return get_client().delete(
        f"/rest/api/3/issueLink/{link_id}",
        look="jira_read.ListIssueLinks of one of the two issues",
    )


@server.op(jira_delete)
def remove_watcher(issue_key: PathId, account_id: AccountId):
    """Remove a watcher from an issue."""
    return get_client().delete(
        f"/rest/api/3/issue/{issue_key}/watchers",
        params={"accountId": account_id},
        look=_read("GetIssueWatchers", issue_key=issue_key),
    )


@server.op(jira_delete)
def delete_worklog(issue_key: PathId, worklog_id: PathId):
    """Delete a worklog entry, which also adds its time to the remaining estimate of the issue."""
    return get_client().delete(
        f"/rest/api/3/issue/{issue_key}/worklog/{worklog_id}",
        look=_read_page(issue_key, "worklog"),
    )


@server.op(jira_delete)
def delete_attachment(attachment_id: AttachmentId) -> None:
    """Delete an attachment. Irreversible."""
    look = _read("GetAttachment", attachment_id=attachment_id)
    return get_client().delete(
        f"/rest/api/3/attachment/{attachment_id}",
        look=f"{look}. 404 means that it is gone or that this account may not see it",
    )
