# jira-mcp

An MCP server for Jira Cloud: issues, comments, worklogs, links, attachments, workflow transitions,
projects, boards and sprints. It works with the API token of an Atlassian account and has the
permissions of that account. It is not for Jira Data Center.

## Install

1. On [id.atlassian.com](https://id.atlassian.com/manage-profile/security/api-tokens) choose
   **Create API token**, not the one with scopes: Jira takes that one only at another address.
   Atlassian shows the token once, and it expires after a year at the latest.
2. Install [uv](https://docs.astral.sh/uv/).
3. Add the server to the configuration of your MCP client. The
   [setup page](https://nikitatsym.github.io/jira-mcp/) makes this entry and says where the clients
   keep it:

```json
{
  "mcpServers": {
    "jira": {
      "command": "uvx",
      "args": ["--python", "3.14", "--refresh", "--extra-index-url", "https://nikitatsym.github.io/jira-mcp/simple", "jira-mcp"],
      "env": {
        "JIRA_URL": "https://myteam.atlassian.net",
        "JIRA_EMAIL": "you@example.com",
        "JIRA_TOKEN": "YOUR_API_TOKEN"
      }
    }
  }
}
```

With `--refresh` every start takes the latest release. Keep `--python 3.14`: with an older Python uv
installs an old release and does not say so.

## Configure

| Variable | |
|---|---|
| `JIRA_URL` | Needed. The address of the Jira site |
| `JIRA_EMAIL` | Needed. The email address of the account |
| `JIRA_TOKEN` | Needed. Its API token |
| `MCP_BRIEF_MAX` | The longest `<brief>one-line summary</brief>` in a description, in characters. 100 by default. Lists of issues show this summary, so a new description must have one; with 0 it need not |
| `SENTRY_DSN` or `GLITCHTIP_DSN` | Where [crashes](#errors) are reported. Without it they are only logged |

`jira-mcp --http` serves streamable HTTP at `http://127.0.0.1:8000/mcp` (`--host`, `--port`) instead of
stdio. Only programs on this machine can connect to it. If you set `MCP_BEARER_TOKEN`, `--host` can be
any address, and every request needs `Authorization: Bearer <token>`. For access from another machine
use HTTPS, for example from a reverse proxy. With `--http` the server lists attachments, but cannot
upload or download them.

One process can also [host](https://github.com/nikitatsym/mcp-plinth/blob/main/docs/hosting.md) several
instances of the server.

## Use

The operations are in four tools, by the kind of action:

| Tool | What its operations do | Examples |
|---|---|---|
| `jira_read` | Read whatever the account can see; change nothing | `SearchIssues`, `GetIssue`, `ListSprints` |
| `jira_write` | Create and update issues, comments, links, worklogs, attachments; add watchers | `CreateIssue`, `UpdateIssue`, `AddComment` |
| `jira_execute` | Move an issue through its workflow, assign and unassign it | `TransitionIssue`, `AssignIssue` |
| `jira_delete` | Delete issues, comments, links, worklogs, attachments for good; remove watchers | `DeleteIssue`, `DeleteComment` |

The groups sort operations; they do not confine an agent. What a call may see and change, Jira decides
by the account, and with `jira_write` alone an agent can overwrite or empty the fields of an issue. An
agent that has to be limited needs an Atlassian account of its own.

A fifth tool, `jira_version`, tells the version of the server and whose account it uses.

### Calls

```
jira_read(operation="help")                                        # the operations, a line each
jira_read(operation="help", params={"search": "attachment"})       # those that match, with their params
jira_read(operation="schema", params={"op": "SearchIssues"})       # one operation in full
jira_read(operation="SearchIssues", params={"jql": "project = PROJ AND status = Open"})
jira_write(operation="CreateIssue", params={"project_key": "PROJ", "issue_type": "Task", "summary": "Fix login bug", "description": "<brief>Login fails after a password reset</brief>"})
```

An unknown param or a value of a wrong type is an error. Texts are plain: Jira shows markdown as it is
written.

`SearchIssues` goes on page by page. Other lists, such as those of comments and boards, have only the
first rows, as many as `limit` asks for and Jira allows.

### Changes

Jira may answer with success and still ignore or change what was sent. So the server compares what it
sent with what Jira shows. A difference is an error, although the change was made.

- **Fields**, after `CreateIssue`, `UpdateIssue` and `TransitionIssue`: summary, priority, resolution,
  assignee, reporter, parent, due date, labels, components and versions. For descriptions and
  environments, the server checks only whether text was saved or cleared. For other fields it checks
  only that Jira shows them. Read these back if they matter.
- **Raw values**, as in `fields` of a transition: compared by the `id` if it is a text, otherwise by the
  name, the key of a parent or the `accountId`. A value without any of these is not checked.
- **A user that Jira picks itself**, such as the default assignee: not checked.
- **Actions of a transition** other than a single `set`, such as `add`: not checked.
- **The assignee**, after `AssignIssue` and `UnassignIssue`.
- **Who may read a text**, after `AddComment`, `UpdateComment` and `AddWorklog`: the role or the group.
  It does not check whether a comment is an internal note of Jira Service Management.
- **The time of a worklog**, if it was sent as `time_spent_seconds`.
- **A comment on a transition**: Jira drops it if the transition has no screen, so the server refuses
  it then. After the transition it looks for the comment on the issue.

The server never repeats a change. If Jira may have made one before a call failed, the error says so and
names the call that shows it. If the MCP client stops waiting, there is no such error: look before you
repeat the call.

### Files

Attachments do not pass through the context of the agent. Over stdio a file is a `file://` URI on the
machine of the server:

```
jira_write(operation="UploadAttachment", params={"issue_key": "PROJ-1", "attachment": {"file": "file:///home/alice/report.pdf"}})
jira_read(operation="ListAttachments", params={"issue_key": "PROJ-1"})
jira_read(operation="DownloadAttachment", params={"attachment_id": "10001"})
# {"file": "file:///var/tmp/mcp-k3v9/report.pdf", "name": "report.pdf", "bytes": 5120, "sha256": "..."}
```

So an agent can attach any file that the server can read, keys and passwords included. If it must not,
run the server as a user who cannot read them.

A host can pass files [by links](https://github.com/nikitatsym/mcp-plinth/blob/main/docs/files.md)
instead, and then it takes no `file://`.

### Errors

The server starts only if Jira accepts the token, and otherwise ends with the reason.

A refusal says what is wrong: with the params, or an HTTP error of Jira with its text, or that Jira does
not answer. A crash is a bug or an answer that the server cannot read. The agent gets the traceback, with
what looks like a credential masked;
[more on reports](https://github.com/nikitatsym/mcp-plinth/blob/main/docs/errors.md).

## Development

| | |
|---|---|
| `./dev.py check` | ruff, mypy, tackbox and the unit tests, as in CI. It needs no Jira |
| `./dev.py hook` | makes the check the pre-commit hook of the clone |
| `uv run python scripts/bootstrap.py` | checks the sandbox: creates an issue there and deletes it |
| `./dev.py e2e` | the integration tests, which create, change and delete issues in the sandbox |

The sandbox is a Jira project for the tests. `JIRA_URL`, `JIRA_EMAIL`, `JIRA_TOKEN` and
`JIRA_TEST_PROJECT`, the key of the project, name it: all four come from the environment if it has
`JIRA_TEST_PROJECT`, otherwise all four from `tests/.env`, which git ignores. The project needs:

- the issue type Task, with environment, labels, due date and priority on its screens, and with Sprint
  and Time tracking (for the original estimate) on the screen for new issues
- at least two priorities, and the link type Blocks
- a Scrum board with an active or future sprint
- a workflow with a transition to another status without a screen, and with one whose screen has the
  field Resolution and requires nothing else
- an account with the project role Administrators that may assign, be assigned, comment, attach, link,
  log work and delete

`tests/test_swagger_conformance.py` compares the requests of all operations with Atlassian's
specifications in `tests/specs/`, and tells how to update these.

### Releases

A push to `main` is released as soon as the check passes, if it changes `src/`, `tests/`, `docs/`,
`dev.py`, `pyproject.toml`, `package.json` or `.github/workflows/ci.yml`. A push or a pull request that
changes only other files, such as `scripts/` or `uv.lock`, starts no CI, not even the check. The
integration tests run beside the release and do not stop it, so run them before the push.

If a release is on GitHub but not in the package index, start the workflow **Pages** with its version.

Once a week CI runs the integration tests, which shows when Jira changes. These runs do not keep the
sandbox alive: Atlassian turns off a free site that nobody uses in the browser, so log in there now and
then. GitHub disables the workflow after 60 days without activity in the repository. Then a push
releases nothing until somebody enables it under **Actions**.
