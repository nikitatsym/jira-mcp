"""The operations of the server; each one makes its requests itself, so that the tests can read them."""

import json
from collections.abc import Iterator
from importlib.metadata import version
from typing import Annotated, Any

import httpx2
from mcp_plinth import ROOT, UNSET, APIError, InputFile, Server, ToolError, Unset
from pydantic import Field

from .client import JiraClient
from .config import Settings
from .outcome import explained
from .prepare import (
    adf_to_text,
    build_payload,
    check_visibility,
    prepare_issue_fields,
    text_to_adf,
    validate_brief,
    verify_response,
    verify_restricted,
)

server = Server("jira", settings=Settings, client=JiraClient)
get_client = server.get_client

# For what goes into a path, where ".." or a slash would lead to another endpoint: with ".." for the
# id, the deletion of a comment would delete the issue.
PathId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]+$")]

# If nobody is named, Jira adds the calling user as a watcher.
AccountId = Annotated[
    str,
    Field(
        pattern=r"^\S+$",
        description="accountId from jira_read.SearchUsers, not an email or a name. A user has to be "
        "named, also the one of this server: that is jira_read.GetMyself.",
    ),
]


# ── What to do after a write whose outcome is not known ───────────────


def _read(operation: str, **params: str) -> str:
    """The call that shows it."""
    return f'jira_read(operation="{operation}", params={json.dumps(params)})'


def _read_page(issue_key: str, field: str) -> str:
    """The same for what Jira shows only a page of."""
    call = _read("GetIssue", issue_key=issue_key, fields=field)
    return f"{call}. If its total is more than what it shows, look in Jira itself"


_ACCEPTED = "Jira has accepted the change, only the check after it failed. Look at the issue: "


def _assignee(issue: dict[str, Any]) -> str | None:
    """The accountId of the assignee. Only an explicit null says that there is none."""
    fields = issue.get("fields")
    if not isinstance(fields, dict) or "assignee" not in fields:
        raise ValueError("the answer has no field assignee")
    if (assignee := fields["assignee"]) is None:
        return None
    account_id = assignee.get("accountId") if isinstance(assignee, dict) else None
    if not isinstance(account_id, str) or not account_id:
        raise ValueError("the assignee has no accountId")
    return account_id


# ── Slim helpers ──────────────────────────────────────────────────────

_SLIM_ISSUE_FIELDS = {
    "key", "summary", "status", "priority", "assignee", "issuetype", "updated", "labels",
}

_SLIM_PROJECT_FIELDS = {"key", "name", "projectTypeKey", "style"}

_SLIM_BOARD_FIELDS = {"id", "name", "type"}

_SLIM_ATTACHMENT_FIELDS = {"id", "filename", "mimeType", "size", "created"}

_SLIM_USER_FIELDS = {"accountId", "displayName", "emailAddress", "active"}


def _slim(item: dict, fields: set) -> dict:
    return {k: v for k, v in item.items() if k in fields}


def _slim_list(items: list, fields: set) -> list:
    return [_slim(i, fields) for i in items if isinstance(i, dict)]


def _slim_issue(issue: dict) -> dict:
    """Extract slim fields from a Jira issue (fields are nested)."""
    fields = issue.get("fields", {})
    result: dict = {"key": issue.get("key")}
    for f in ("summary", "updated", "labels"):
        if f in fields:
            result[f] = fields[f]
    for f in ("status", "priority", "issuetype"):
        val = fields.get(f)
        if val is None:
            result[f] = None
        elif isinstance(val, dict):
            result[f] = val.get("name")
    assignee = fields.get("assignee")
    if assignee is None:
        result["assignee"] = None
    elif isinstance(assignee, dict):
        result["assignee"] = assignee.get("displayName")
    return result


def _slim_comment(comment: dict) -> dict:
    """Slim a comment: id, author name, dates, body as plain text (first 200 chars)."""
    result: dict = {"id": comment.get("id")}
    author = comment.get("author")
    result["author"] = author.get("displayName") if isinstance(author, dict) else None
    for f in ("created", "updated"):
        result[f] = comment.get(f)
    body = comment.get("body")
    if body:
        result["body"] = adf_to_text(body)[:200]
    else:
        result["body"] = None
    return result


def _slim_issues(page: dict[str, Any]) -> dict[str, Any]:
    if "issues" in page:
        page["issues"] = [_slim_issue(issue) for issue in page["issues"]]
    return page


def _clean_issue(issue: dict) -> None:
    """Remove noise from a full issue response (in-place)."""
    fields = issue.get("fields")
    if not isinstance(fields, dict):
        return
    to_drop = [k for k, v in fields.items() if k.startswith("customfield_") and v is None]
    for k in to_drop:
        del fields[k]
    fields.pop("worklog", None)
    comment_data = fields.get("comment")
    if isinstance(comment_data, dict) and "comments" in comment_data:
        comment_data["comments"] = [_slim_comment(c) for c in comment_data["comments"]]
    _strip_avatars(fields)


def _strip_avatars(obj):
    if isinstance(obj, dict):
        obj.pop("avatarUrls", None)
        for v in obj.values():
            _strip_avatars(v)
    elif isinstance(obj, list):
        for item in obj:
            _strip_avatars(item)


def _whole_file(response: httpx2.Response, size: int) -> Iterator[bytes]:
    """The body, which has to have `size` bytes: an error here leaves no file and no link."""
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


def _fields_csv(payload: dict) -> str:
    """CSV of wire-keys from a prepared field payload — for ?fields= queries."""
    return ",".join(sorted(payload.keys()))


# ── Groups ────────────────────────────────────────────────────────────

_USAGE = """

"operation" is the name of an operation, "params" an object with its parameters.
operation="$help" lists the operations, a line each.
operation="$help", params={"search": "attachment"} shows the parameters of those with "attachment"
in the name or the description, and names those in the other groups.
operation="$schema", params={"op": "<OpName>"} describes one operation in full, with its limits.

Example: """

jira_read = server.group(
    "jira_read",
    "Read from Jira: issues, comments, attachments, projects, boards, users. Changes nothing."
    + _USAGE
    + 'jira_read(operation="$SearchIssues", params={"jql": "project = PROJ AND status = Open"})',
)

jira_write = server.group(
    "jira_write",
    "Create and update things in Jira: issues, comments, links, worklogs, attachments."
    + _USAGE
    + 'jira_write(operation="$CreateIssue", params={"project_key": "PROJ", "issue_type": "Task", '
    '"summary": "Fix login bug"})',
)

jira_execute = server.group(
    "jira_execute",
    "Move an issue in Jira through its workflow, and assign or unassign it."
    + _USAGE
    + 'jira_execute(operation="$TransitionIssue", params={"issue_key": "PROJ-1", '
    '"transition_id": "31"})',
)

jira_delete = server.group(
    "jira_delete",
    "Delete things in Jira for good: issues, comments, links, worklogs, attachments."
    + _USAGE
    + 'jira_delete(operation="$DeleteIssue", params={"issue_key": "PROJ-123"})',
)


# ── Standalone ────────────────────────────────────────────────────────


@server.op(ROOT)
def jira_version() -> dict[str, Any]:
    """Get the Jira MCP server version and service status."""
    return {"mcp": version("jira-mcp"), "service": get_client().check()}


# ── Read operations ──────────────────────────────────────────────────


@server.op(jira_read)
def search_issues(
    jql: str,
    limit: int = 20,
    next_page_token: str | Unset = UNSET,
    fields: Annotated[
        str | Unset,
        Field(description="Comma-separated wire field names to fetch. Override the default slim set. When set, the response is returned as-is without the slim-issue transform."),
    ] = UNSET,
):
    """Search issues using JQL. Paginate with next_page_token from response nextPageToken."""
    explicit_fields = fields is not UNSET
    fields_str = fields if explicit_fields else ",".join(_SLIM_ISSUE_FIELDS)
    params: dict = {"jql": jql, "maxResults": limit, "fields": fields_str}
    if next_page_token is not UNSET:
        params["nextPageToken"] = next_page_token
    data = get_client().get(
        "/rest/api/3/search/jql",
        params=params,
    )
    return data if explicit_fields else _slim_issues(data)


@server.op(jira_read)
def get_issue(
    issue_key: PathId,
    fields: Annotated[
        str | Unset,
        Field(description="Comma-separated wire field names. Override the default full fetch. When set, the slim/clean transform is skipped so the caller receives exactly what they asked for."),
    ] = UNSET,
    expand: Annotated[
        str | Unset,
        Field(description="Comma-separated expand directives (e.g. 'names,renderedFields,changelog'). Pass-through to Jira."),
    ] = UNSET,
):
    """Get full detail of a specific issue."""
    explicit_fields = fields is not UNSET
    params: dict = {}
    if explicit_fields:
        params["fields"] = fields
    if expand is not UNSET:
        params["expand"] = expand
    data = get_client().get(f"/rest/api/3/issue/{issue_key}", params=params)
    if not explicit_fields and isinstance(data, dict):
        _clean_issue(data)
    return data


@server.op(jira_read)
def get_issue_comments(issue_key: PathId, limit: int = 20):
    """Get comments on an issue."""
    data = get_client().get(
        f"/rest/api/3/issue/{issue_key}/comment",
        params={"maxResults": limit},
    )
    if isinstance(data, dict) and "comments" in data:
        data["comments"] = [_slim_comment(c) for c in data["comments"]]
    return data


@server.op(jira_read)
def get_issue_transitions(issue_key: PathId):
    """Get available status transitions for an issue."""
    return get_client().get(f"/rest/api/3/issue/{issue_key}/transitions")


@server.op(jira_read)
def get_issue_watchers(issue_key: PathId):
    """Get watchers of an issue."""
    data = get_client().get(f"/rest/api/3/issue/{issue_key}/watchers")
    if isinstance(data, dict) and "watchers" in data:
        data["watchers"] = _slim_list(data["watchers"], _SLIM_USER_FIELDS)
    return data


@server.op(jira_read)
def get_issue_changelog(issue_key: PathId, limit: int = 20):
    """Get history of field changes on an issue."""
    data = get_client().get(
        f"/rest/api/3/issue/{issue_key}/changelog",
        params={"maxResults": limit},
    )
    if isinstance(data, dict):
        _strip_avatars(data)
    return data


@server.op(jira_read)
def list_issue_links(issue_key: PathId):
    """List issue links. Slim shape {id, type, direction, other_key} for DeleteIssueLink discovery."""
    data = get_client().get(
        f"/rest/api/3/issue/{issue_key}",
        params={"fields": "issuelinks"},
    )
    links = data.get("fields", {}).get("issuelinks") if isinstance(data, dict) else None
    if not isinstance(links, list):
        return []
    out: list[dict] = []
    for link in links:
        if not isinstance(link, dict):
            continue
        link_type = link.get("type", {}).get("name") if isinstance(link.get("type"), dict) else None
        inward = link.get("inwardIssue")
        outward = link.get("outwardIssue")
        if isinstance(outward, dict):
            out.append({
                "id": link.get("id"),
                "type": link_type,
                "direction": "outward",
                "other_key": outward.get("key"),
            })
        if isinstance(inward, dict):
            out.append({
                "id": link.get("id"),
                "type": link_type,
                "direction": "inward",
                "other_key": inward.get("key"),
            })
    return out


@server.op(jira_read)
def list_projects(limit: int = 20):
    """List all accessible projects."""
    data = get_client().get(
        "/rest/api/3/project/search",
        params={"maxResults": limit},
    )
    if isinstance(data, dict) and "values" in data:
        data["values"] = _slim_list(data["values"], _SLIM_PROJECT_FIELDS)
    return data


@server.op(jira_read)
def get_project(project_key: PathId):
    """Get full detail of a project."""
    return get_client().get(f"/rest/api/3/project/{project_key}")


@server.op(jira_read)
def list_statuses():
    """List all issue statuses."""
    data = get_client().get_list("/rest/api/3/status")
    return [{"id": s.get("id"), "name": s.get("name"),
             "category": s.get("statusCategory", {}).get("name")}
            for s in data if isinstance(s, dict)]


@server.op(jira_read)
def list_priorities():
    """List all issue priorities."""
    return get_client().get_list("/rest/api/3/priority")


@server.op(jira_read)
def list_fields():
    """List all fields including custom fields."""
    data = get_client().get_list("/rest/api/3/field")
    return [{"id": f.get("id"), "name": f.get("name"), "custom": f.get("custom")}
            for f in data if isinstance(f, dict)]


@server.op(jira_read)
def list_issue_types(project_key: PathId):
    """List issue types available in a project."""
    return get_client().get(
        f"/rest/api/3/issue/createmeta/{project_key}/issuetypes"
    )


@server.op(jira_read)
def list_labels(limit: int = 20):
    """List all labels."""
    return get_client().get(
        "/rest/api/3/label",
        params={"maxResults": limit},
    )


@server.op(jira_read)
def search_users(query: str, limit: int = 20):
    """Search for users by name or email."""
    data = get_client().get_list(
        "/rest/api/3/user/search",
        params={"query": query, "maxResults": limit},
    )
    return _slim_list(data, _SLIM_USER_FIELDS)


@server.op(jira_read)
def get_myself():
    """Get the current authenticated user."""
    return _slim(get_client().get("/rest/api/3/myself"), _SLIM_USER_FIELDS)


@server.op(jira_read)
def list_components(project_key: PathId):
    """List components in a project."""
    return get_client().get_list(f"/rest/api/3/project/{project_key}/components")


@server.op(jira_read)
def list_versions(project_key: PathId):
    """List versions/releases in a project."""
    return get_client().get_list(f"/rest/api/3/project/{project_key}/versions")


@server.op(jira_read)
def list_boards(project_key: str | Unset = UNSET, limit: int = 20):
    """List agile boards, optionally filtered by project."""
    params: dict = {"maxResults": limit}
    if project_key is not UNSET:
        params["projectKeyOrId"] = project_key
    data = get_client().get("/rest/agile/1.0/board", params=params)
    if isinstance(data, dict) and "values" in data:
        data["values"] = _slim_list(data["values"], _SLIM_BOARD_FIELDS)
    return data


@server.op(jira_read)
def list_sprints(board_id: int, state: str | Unset = UNSET, limit: int = 20):
    """List sprints for a board. State: active, closed, future."""
    params: dict = {"maxResults": limit}
    if state is not UNSET:
        params["state"] = state
    return get_client().get(
        f"/rest/agile/1.0/board/{board_id}/sprint",
        params=params,
    )


@server.op(jira_read)
def get_sprint_issues(sprint_id: int, limit: int = 20):
    """Get issues in a sprint."""
    return _slim_issues(
        get_client().get(f"/rest/agile/1.0/sprint/{sprint_id}/issue", params={"maxResults": limit})
    )


@server.op(jira_read)
def get_board_backlog(board_id: int, limit: int = 20):
    """Get backlog issues for a board."""
    return _slim_issues(
        get_client().get(f"/rest/agile/1.0/board/{board_id}/backlog", params={"maxResults": limit})
    )


@server.op(jira_read)
def list_attachments(issue_key: PathId):
    """List attachments on an issue."""
    data = get_client().get(
        f"/rest/api/3/issue/{issue_key}",
        params={"fields": "attachment"},
    )
    attachments = data.get("fields", {}).get("attachment", [])
    return _slim_list(attachments, _SLIM_ATTACHMENT_FIELDS)


@server.op(jira_read)
def get_attachment(attachment_id: PathId):
    """Get full metadata of an attachment."""
    return get_client().get(f"/rest/api/3/attachment/{attachment_id}")


@server.op(jira_read)
def download_attachment(attachment_id: PathId) -> dict[str, Any]:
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


# ── Write operations ─────────────────────────────────────────────────


@server.op(jira_write)
def create_issue(
    project_key: str,
    issue_type: str,
    summary: str,
    description: Annotated[
        str | None | Unset,
        Field(description="Plain text (converted to ADF). Must contain <brief>summary</brief> when MCP_JIRA_BRIEF_MAX>0 (default 100). Set the env var to 0 to disable. Sent as fields.description on the wire."),
    ] = UNSET,
    priority: Annotated[
        str | None | Unset,
        Field(description="Priority name e.g. 'High'. Pass null to clear (where the screen allows). Wrapped as {'name': ...}."),
    ] = UNSET,
    assignee: Annotated[
        str | None | Unset,
        Field(description="accountId of the assignee, NOT email or username. Pass null to leave unassigned. Wrapped as {'accountId': ...}."),
    ] = UNSET,
    reporter: Annotated[
        str | None | Unset,
        Field(description="accountId of the reporter. Pass null to reset to project default (may be substituted server-side). Wrapped as {'accountId': ...}."),
    ] = UNSET,
    parent_key: Annotated[
        str | Unset,
        Field(description="Parent issue key (e.g. 'STS-238'). For Epic Link on company-managed projects use custom_fields={'customfield_<id>': key} instead. Sent as fields.parent.key."),
    ] = UNSET,
    due_date: Annotated[
        str | None | Unset,
        Field(description="Due date YYYY-MM-DD. Pass null to clear. Sent as fields.duedate on the wire (Python param uses snake_case)."),
    ] = UNSET,
    environment: Annotated[
        str | None | Unset,
        Field(description="Free-text environment field (converted to ADF). Pass null to clear."),
    ] = UNSET,
    labels: Annotated[
        list[str] | Unset,
        Field(description="Label strings. Pass [] to clear (cannot be null)."),
    ] = UNSET,
    components: Annotated[
        list[str] | Unset,
        Field(description="Component names. Pass [] to clear. Wrapped as [{'name': ...}, ...]."),
    ] = UNSET,
    fix_versions: Annotated[
        list[str] | Unset,
        Field(description="Fix-version names. Pass [] to clear. Sent as fields.fixVersions on the wire. Wrapped as [{'name': ...}, ...]."),
    ] = UNSET,
    affects_versions: Annotated[
        list[str] | Unset,
        Field(description="Affects-version names. Sent as fields.versions on the wire. Wrapped as [{'name': ...}, ...]."),
    ] = UNSET,
    custom_fields: Annotated[
        dict[str, Any] | Unset,
        Field(description="Map of customfield_NNNNN → value, merged flat into fields. Collisions with named params or wire-shape names (parent/assignee/...) are rejected fail-fast — use the named param instead."),
    ] = UNSET,
):
    """Create a new issue. Description/environment are plain text (converted to ADF)."""
    if description is not UNSET and isinstance(description, str):
        validate_brief(description, get_client().brief_max)

    local_vars = dict(locals())
    sent = build_payload(
        local_vars,
        exclude=("project_key", "issue_type"),
        rename={
            "parent_key": "parent",
            "due_date": "duedate",
            "fix_versions": "fixVersions",
            "affects_versions": "versions",
        },
        keep_null=(
            "assignee", "reporter", "priority", "due_date", "environment",
        ),
    )
    fields = prepare_issue_fields(sent)
    fields["project"] = {"key": project_key}
    fields["issuetype"] = {"name": issue_type}

    newest = f"project = {json.dumps(project_key)} AND creator = currentUser() ORDER BY created DESC"
    created = get_client().post_object(
        "/rest/api/3/issue",
        json={"fields": fields},
        look=f"{_read('SearchIssues', jql=newest)} shows the newest issues of this account, compare "
        "the summary. The search lags behind: that it finds nothing does not prove that there is "
        "nothing",
    )
    key = created.get("key")
    if not isinstance(key, str) or not key:
        raise ValueError("Jira has created the issue, but its answer has no key")

    asked = {k: v for k, v in fields.items() if k not in ("project", "issuetype")}
    with explained(
        lambda _: f"Issue {key} was created, do not create it again: only the check after it failed."
    ):
        received = get_client().get(
            f"/rest/api/3/issue/{key}", params={"fields": _fields_csv(asked)}
        )
        verify_response(asked, received)
    return created


@server.op(jira_write)
def update_issue(
    issue_key: PathId,
    summary: Annotated[
        str | Unset,
        Field(description="New summary. Cannot be cleared — omit to leave unchanged."),
    ] = UNSET,
    description: Annotated[
        str | None | Unset,
        Field(description="Plain text (converted to ADF). Must contain <brief>summary</brief> when MCP_JIRA_BRIEF_MAX>0. Pass null to clear. Sent as fields.description."),
    ] = UNSET,
    priority: Annotated[
        str | None | Unset,
        Field(description="Priority name. Pass null to clear (where screen allows). Wrapped as {'name': ...}."),
    ] = UNSET,
    assignee: Annotated[
        str | None | Unset,
        Field(description="accountId. Pass null to unassign. NOTE: this also exists as a dedicated jira_execute.AssignIssue op; either works."),
    ] = UNSET,
    reporter: Annotated[
        str | None | Unset,
        Field(description="accountId. Pass null to reset to project default."),
    ] = UNSET,
    due_date: Annotated[
        str | None | Unset,
        Field(description="YYYY-MM-DD. Pass null to clear. Sent as fields.duedate."),
    ] = UNSET,
    environment: Annotated[
        str | None | Unset,
        Field(description="Plain text (converted to ADF). Pass null to clear."),
    ] = UNSET,
    labels: Annotated[
        list[str] | Unset,
        Field(description="Replace label list. Pass [] to clear."),
    ] = UNSET,
    components: Annotated[
        list[str] | Unset,
        Field(description="Component names. Pass [] to clear. Wrapped as [{'name': ...}, ...]."),
    ] = UNSET,
    fix_versions: Annotated[
        list[str] | Unset,
        Field(description="Fix-version names. Sent as fields.fixVersions. Wrapped as [{'name': ...}, ...]."),
    ] = UNSET,
    affects_versions: Annotated[
        list[str] | Unset,
        Field(description="Affects-version names. Sent as fields.versions. Wrapped as [{'name': ...}, ...]."),
    ] = UNSET,
    custom_fields: Annotated[
        dict[str, Any] | Unset,
        Field(description="customfield_NNNNN map, flat-merged. Rejected if it contains 'resolution' — use transition_issue instead."),
    ] = UNSET,
):
    """Update an issue. Only provided fields change. For resolution use TransitionIssue."""
    if isinstance(custom_fields, dict) and "resolution" in custom_fields:
        raise ToolError(
            "Setting 'resolution' via update_issue is rejected — most Jira "
            "workflows don't expose resolution on the edit-issue screen and "
            "the field is silently dropped. Use jira_execute.TransitionIssue "
            "(issue_key, transition_id, resolution=...) instead."
        )
    if description is not UNSET and isinstance(description, str):
        validate_brief(description, get_client().brief_max)

    local_vars = dict(locals())
    sent = build_payload(
        local_vars,
        exclude=("issue_key",),
        rename={
            "due_date": "duedate",
            "fix_versions": "fixVersions",
            "affects_versions": "versions",
        },
        keep_null=(
            "assignee", "reporter", "priority", "due_date",
            "description", "environment",
        ),
    )
    fields = prepare_issue_fields(sent)
    if not fields:
        return {"status": "ok", "note": "no fields to update"}

    received = get_client().put_object(
        f"/rest/api/3/issue/{issue_key}",
        params={"returnIssue": "true", "expand": "names"},
        json={"fields": fields},
        look=_read("GetIssue", issue_key=issue_key, fields=_fields_csv(fields)),
    )
    verify_response(fields, received)
    return received


@server.op(jira_write)
def add_comment(
    issue_key: PathId,
    body: str,
    visibility: Annotated[
        dict[str, Any] | Unset,
        Field(description="Restrict the comment to a role or group: {'type': 'role'|'group', 'value': '<name>'}. Omit for unrestricted."),
    ] = UNSET,
):
    """Add a comment. Body is plain text (converted to ADF)."""
    check_visibility(visibility)
    payload: dict[str, Any] = {"body": text_to_adf(body)}
    if visibility is not UNSET:
        payload["visibility"] = visibility
    received = get_client().post_object(
        f"/rest/api/3/issue/{issue_key}/comment",
        json=payload,
        look=_read_page(issue_key, "comment"),
    )
    verify_restricted("comment", issue_key, received, visibility)
    return received


@server.op(jira_write)
def update_comment(
    issue_key: PathId,
    comment_id: PathId,
    body: str,
    visibility: Annotated[
        dict[str, Any] | Unset,
        Field(description="Restrict the comment to a role or group. Same shape as add_comment.visibility."),
    ] = UNSET,
):
    """Update an existing comment. Body is plain text (converted to ADF)."""
    check_visibility(visibility)
    payload: dict[str, Any] = {"body": text_to_adf(body)}
    if visibility is not UNSET:
        payload["visibility"] = visibility
    received = get_client().put_object(
        f"/rest/api/3/issue/{issue_key}/comment/{comment_id}",
        json=payload,
        look=_read_page(issue_key, "comment"),
    )
    verify_restricted("comment", issue_key, received, visibility)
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
def create_issue_link(type: str, inward_issue: str, outward_issue: str):
    """Link two issues. Type e.g. 'Blocks', 'Duplicate', 'Relates'."""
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
        str | None | Unset,
        Field(description="Jira format e.g. '2h 30m', '1d'. Mutually exclusive with time_spent_seconds — passing both is rejected (Jira would silently pick one)."),
    ] = UNSET,
    time_spent_seconds: Annotated[
        int | None | Unset,
        Field(description="Integer seconds. Mutually exclusive with time_spent."),
    ] = UNSET,
    comment: Annotated[
        str | None | Unset,
        Field(description="Plain text (converted to ADF)."),
    ] = UNSET,
    started: Annotated[
        str | None | Unset,
        Field(description="ISO timestamp e.g. '2026-06-08T10:00:00.000+0000'. Defaults to now if omitted."),
    ] = UNSET,
    visibility: Annotated[
        dict[str, Any] | Unset,
        Field(description="Restrict to role/group: {'type': 'role'|'group', 'value': '<name>'}."),
    ] = UNSET,
):
    """Add a worklog entry. Pass exactly one of time_spent or time_spent_seconds."""
    if time_spent is not UNSET and time_spent_seconds is not UNSET:
        raise ToolError(
            "Pass exactly one of time_spent (Jira format e.g. '2h 30m') or "
            "time_spent_seconds (int) — Jira accepts only one and silently "
            "picks one when both are sent."
        )
    if time_spent is UNSET and time_spent_seconds is UNSET:
        raise ToolError(
            "Either time_spent or time_spent_seconds must be set."
        )
    check_visibility(visibility)
    body: dict[str, Any] = {}
    if time_spent is not UNSET:
        body["timeSpent"] = time_spent
    if time_spent_seconds is not UNSET:
        body["timeSpentSeconds"] = time_spent_seconds
    if comment is not UNSET and isinstance(comment, str):
        body["comment"] = text_to_adf(comment)
    if started is not UNSET:
        body["started"] = started
    if visibility is not UNSET:
        body["visibility"] = visibility
    received = get_client().post_object(
        f"/rest/api/3/issue/{issue_key}/worklog",
        json=body,
        look=_read_page(issue_key, "worklog"),
    )
    verify_restricted("worklog", issue_key, received, visibility)
    return received


@server.op(jira_write)
def upload_attachment(issue_key: PathId, attachment: InputFile) -> list[Any]:
    """Attach a file to an issue."""
    return get_client().upload(
        f"/rest/api/3/issue/{issue_key}/attachments",
        files={"file": (attachment.name, attachment.file)},
        look=_read("ListAttachments", issue_key=issue_key),
    )


# ── Execute operations (state changes on existing issues) ────────────


@server.op(jira_execute)
def transition_issue(
    issue_key: PathId,
    transition_id: str,
    resolution: Annotated[
        str | None | Unset,
        Field(description="Resolution name (e.g. 'Done', \"Won't Do\"). Sent as fields.resolution={'name': value}. SOME workflows reject this shape and require the update.resolution=[{'set': {'name': value}}] form — if you get a 'field resolution cannot be set' error, retry passing the same value via the update= param instead."),
    ] = UNSET,
    comment: Annotated[
        str | None | Unset,
        Field(description="Plain text (converted to ADF). Adds a comment in the same call."),
    ] = UNSET,
    fields: Annotated[
        dict[str, Any] | Unset,
        Field(description="Additional field updates merged into body.fields during the transition. Wire-shape values."),
    ] = UNSET,
    update: Annotated[
        dict[str, Any] | Unset,
        Field(description="Additional update operations merged into body.update. Wire-shape values, e.g. {'resolution': [{'set': {'name': 'Done'}}]}."),
    ] = UNSET,
):
    """Transition an issue. Get available transitions via GetIssueTransitions."""
    body: dict[str, Any] = {"transition": {"id": transition_id}}
    body_fields: dict[str, Any] = {}
    body_update: dict[str, Any] = {}
    if resolution is not UNSET:
        if resolution is None:
            body_fields["resolution"] = None
        else:
            body_fields["resolution"] = {"name": resolution}
    if fields is not UNSET and fields:
        body_fields.update(fields)
    if update is not UNSET and update:
        body_update.update(update)
    if comment is not UNSET and isinstance(comment, str):
        body_update.setdefault("comment", []).append(
            {"add": {"body": text_to_adf(comment)}}
        )
    if body_fields:
        body["fields"] = body_fields
    if body_update:
        body["update"] = body_update

    look = _read("GetIssue", issue_key=issue_key, fields="status,resolution")
    get_client().post(f"/rest/api/3/issue/{issue_key}/transitions", json=body, look=look)

    if body_fields:
        with explained(
            lambda _: f"The transition was made, do not repeat it. {_ACCEPTED}{look}"
        ):
            received = get_client().get(
                f"/rest/api/3/issue/{issue_key}", params={"fields": _fields_csv(body_fields)}
            )
            verify_response(body_fields, received)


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


# ── Delete operations ────────────────────────────────────────────────


@server.op(jira_delete)
def delete_issue(issue_key: PathId, delete_subtasks: bool = False):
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
    """Delete a worklog entry."""
    return get_client().delete(
        f"/rest/api/3/issue/{issue_key}/worklog/{worklog_id}",
        look=_read_page(issue_key, "worklog"),
    )


@server.op(jira_delete)
def delete_attachment(attachment_id: PathId):
    """Delete an attachment. Irreversible."""
    look = _read("GetAttachment", attachment_id=attachment_id)
    return get_client().delete(
        f"/rest/api/3/attachment/{attachment_id}",
        look=f"{look}. 404 means that it is gone or that this account may not see it",
    )
