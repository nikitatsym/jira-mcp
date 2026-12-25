#!/usr/bin/env python3
"""Verify Jira sandbox access for integration tests.

Takes the sandbox from the process env, then from tests/.env, confirms auth,
checks that the configured test project exists and allows create+delete of a
draft issue. Does NOT create the project - Jira Cloud project creation needs
admin rights and a tenant-specific templateKey, see README.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from jira_mcp.client import APIError, JiraClient
from jira_mcp.config import Settings

ENV_FILE = Path(__file__).resolve().parents[1] / "tests" / ".env"
REQUIRED = ("JIRA_URL", "JIRA_EMAIL", "JIRA_TOKEN", "JIRA_TEST_PROJECT")


def sandbox_env() -> dict[str, str]:
    """The REQUIRED variables; the process env wins over tests/.env."""
    values: dict[str, str] = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            key, assigned, value = line.partition("=")
            if assigned and not key.lstrip().startswith("#"):
                values[key.strip()] = value.strip()
    values |= os.environ
    missing = [key for key in REQUIRED if not values.get(key)]
    if missing:
        raise RuntimeError(f"missing {', '.join(missing)}: edit {ENV_FILE} or export them")
    return {key: values[key] for key in REQUIRED}


def main() -> None:
    try:
        env = sandbox_env()
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    project_key = env["JIRA_TEST_PROJECT"]
    client = JiraClient(
        settings=Settings(
            jira_url=env["JIRA_URL"], jira_email=env["JIRA_EMAIL"], jira_token=env["JIRA_TOKEN"]
        )
    )

    try:
        client.check()
    except APIError as exc:
        print(f"ERROR: auth check failed: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
    print("auth ok")

    try:
        project = client.get(f"/rest/api/3/project/{project_key}")
    except APIError as exc:
        print(f"ERROR: project '{project_key}' not accessible: {exc}", file=sys.stderr)
        print(
            "  Create it manually in the Jira UI (any Kanban template), then re-run.",
            file=sys.stderr,
        )
        raise SystemExit(3) from exc
    issue_types = [t["name"] for t in project.get("issueTypes", [])]
    print(f"project ok: {project['key']} - {project['name']} (types: {issue_types})")

    fields = {
        "project": {"key": project_key},
        "issuetype": {"name": "Task" if "Task" in issue_types else issue_types[0]},
        "summary": "bootstrap probe (auto-deleted)",
    }
    try:
        probe = client.post("/rest/api/3/issue", json={"fields": fields})["key"]
    except APIError as exc:
        print(f"ERROR: cannot create an issue: {exc}", file=sys.stderr)
        raise SystemExit(4) from exc
    # Before the deletion, so that the key is known however the deletion fails.
    print(f"created {probe}")
    try:
        client.delete(f"/rest/api/3/issue/{probe}")
    except APIError as exc:
        print(f"ERROR: cannot delete {probe}, delete it by hand: {exc}", file=sys.stderr)
        raise SystemExit(4) from exc
    print(f"deleted {probe}")

    print("\nready for integration tests:")
    print("  npm run test:integration   # or: uv run pytest tests/ -m integration")


if __name__ == "__main__":
    main()
