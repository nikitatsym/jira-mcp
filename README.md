# jira-mcp

MCP server for Jira Cloud — issue tracking, comments, transitions, attachments.

## Install

```json
{
  "mcpServers": {
    "jira": {
      "command": "uvx",
      "args": ["--refresh", "--extra-index-url", "https://nikitatsym.github.io/jira-mcp/simple", "jira-mcp"],
      "env": {
        "JIRA_URL": "https://myteam.atlassian.net",
        "JIRA_EMAIL": "you@example.com",
        "JIRA_TOKEN": "your-api-token",
        "MCP_JIRA_BRIEF_MAX": "100"
      }
    }
  }
}
```

Get an API token at https://id.atlassian.com/manage-profile/security/api-tokens

### HTTP

`jira-mcp --http` serves streamable HTTP at `http://127.0.0.1:8000/mcp` (`--host`, `--port`) instead of stdio, same environment variables. No authentication: put a gateway in front.

The package can also be imported: `mcp`, `Settings`, the client class, and `client_var` (a `ContextVar` the host sets per request) let one process serve several instances.

## Groups

| Tool | Description |
|------|-------------|
| `jira_read` | Search, list projects/boards/sprints, fetch issues/comments/transitions (read-only) |
| `jira_write` | Create/update issues, comments, links, worklogs, attachments (non-destructive) |
| `jira_execute` | Trigger state changes: transition, assign, unassign |
| `jira_delete` | Delete issues, comments, links, attachments (destructive) |

Call any group with `operation="help"` to list operations and their typed signatures; `operation="schema"` returns JSON Schema for one op (`params={"op": "OpName"}`).

A call that fails (wrong parameters, an unreadable file, an error from Jira, no connection) returns a failed tool result (`isError`) with the reason in its text. Credentials and URL queries are cut out of that text.

## Environment

| Var | Required | Default | Purpose |
|---|---|---|---|
| `JIRA_URL` | yes | — | Atlassian site URL, e.g. `https://myteam.atlassian.net` |
| `JIRA_EMAIL` | yes | — | Atlassian account email (basic-auth pair with token) |
| `JIRA_TOKEN` | yes | — | API token from id.atlassian.com |
| `MCP_JIRA_BRIEF_MAX` | no | `100` | Max length of `<brief>` summary on issue descriptions. `0` disables enforcement |

## Gotchas

**`parent_key` vs Epic Link customfield.** Team-managed (next-gen) projects accept `parent_key="STS-1"` and turn it into `fields.parent={"key": "STS-1"}`. Company-managed (classic) projects with Epic Link enabled require `custom_fields={"customfield_NNNNN": "STS-1"}` where `NNNNN` is the Epic Link field id (varies per site — see `jira_read.ListFields`). `parent_key` will not error in this case but the link won't be drawn either; the brief idea is to use `custom_fields` when working with classic projects.

**ADF.** `description`, `environment`, and comment bodies are converted from plain text to Atlassian Document Format. **No markdown is rendered** — `*bold*` stays literal. Roundtrip is lossy (the `body` returned by Jira is normalized ADF, not your input text), so the verify pass does not compare a comment's `body`.

**accountId vs username/email.** Jira Cloud accepts only `accountId` (e.g. `5e9c3a99...`) for `assignee`/`reporter`/etc. Email or username will be silently rewritten or rejected. Look up accountIds with `jira_read.SearchUsers`.

**`<brief>` requirement on `create_issue.description`.** When `MCP_JIRA_BRIEF_MAX > 0` (default 100), the description must contain `<brief>one-line summary</brief>`. Set `MCP_JIRA_BRIEF_MAX=0` in env to disable. Brief is enforced on `description` only (not on comment bodies).

**Verify-writes.** After every write that returns a resource, jira-mcp does either zero extra RTT (`update_issue` uses `?returnIssue=true`, comment ops use the POST response) or one slim follow-up GET (`create_issue`/`transition_issue`/`assign_issue`/`unassign_issue`, with `?fields=<sent keys>`). The verify pass catches *dropped* fields — Jira silently ignored what we sent. It does NOT catch *substituted* values — if Jira swaps an invalid `priority="Highest"` for the project default, the key is present but the value differs. What is compared by value: the due date, the assignee of `assign_issue`/`unassign_issue`, and the `visibility` of a comment or worklog.

**Resolution on update.** `update_issue` rejects `resolution` in `custom_fields` because most workflow screens drop it silently. Use `jira_execute.TransitionIssue(..., resolution=...)`. If the workflow screen still rejects the `fields.resolution` shape with a 400, retry passing the value via the `update=` parameter: `update={"resolution": [{"set": {"name": "Done"}}]}`.

**`upload_attachment` reads any local file.** The op passes `file_path` straight to `open(...)`. An agent with this tool can read and POST any file the MCP process can read. Treat reach as equivalent to the process's filesystem scope; do not run jira-mcp with elevated privileges or wider filesystem access than you'd grant the model.

**`download_attachment` path-traversal hardening.** The `path is None` branch sanitizes the server-supplied `filename` via `os.path.basename(...) or f"attachment_<id>"`, caps it at 255 chars, and saves into a fresh per-call `mkdtemp("jira_mcp_")` directory. Explicit `path=...` is the caller's responsibility.

## Development

Tested against a real Jira Cloud sandbox. Unit tests use `httpx.MockTransport` (no network). Integration tests create, change and delete issues in the sandbox project, so `pytest` leaves them out unless asked, and they fail if the sandbox is not configured. CI runs them weekly and on pushes and pull requests that touch the code.

`tests/test_swagger_conformance.py` reads every registered op off its own AST and asserts method, path, query-param names and top-level body-field names against Atlassian's published OpenAPI documents, vendored gzipped under `tests/specs/`. It needs neither network nor credentials; its module docstring carries the refresh commands for the vendored copies.

```bash
uv sync
python3 dev.py hook        # install the pre-commit hook; it and CI run the check
python3 dev.py check       # ruff, mypy, tackbox and the unit tests
npm run test               # unit tests, no network
npm run jira:bootstrap     # verify the sandbox: creates and deletes one issue
npm run test:integration   # end-to-end against real Jira
```

The sandbox is `JIRA_URL`/`JIRA_EMAIL`/`JIRA_TOKEN`/`JIRA_TEST_PROJECT`: all four from the environment if it has `JIRA_TEST_PROJECT`, otherwise all four from `tests/.env` (gitignored). CI takes them from the secrets of the repo.

The sandbox project needs the issue type Task with environment, labels, due date and priority on its screens, at least two priorities, a transition to another status without required fields, the link type Relates, and an account that may assign, comment, attach, link and delete.
