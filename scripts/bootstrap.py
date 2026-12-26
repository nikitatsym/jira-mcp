#!/usr/bin/env python3
"""Verify Jira sandbox access for integration tests.

Confirms auth, checks that the configured test project exists, has the issue
type Task and allows create+delete of a draft issue. Does NOT create the
project - Jira Cloud project creation needs admin rights and a tenant-specific
templateKey. What else the tests need from it, such as a Scrum board with a sprint
and the field for the estimate, is in the README, Development.
"""

import os
import sys
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

import httpx2
from mcp_plinth import APIError, ToolError, error_text

from jira_mcp import JiraClient, Settings

ENV_FILE = Path(__file__).resolve().parents[1] / "tests" / ".env"
REQUIRED = ("JIRA_URL", "JIRA_EMAIL", "JIRA_TOKEN", "JIRA_TEST_PROJECT")


def sandbox_env(environ: Mapping[str, str] = os.environ) -> dict[str, str]:
    """The REQUIRED variables: from `environ` if it names a test project, else from tests/.env.

    Never from both: that could pair the account of a working Jira with the test project.
    """
    if "JIRA_TEST_PROJECT" in environ:
        source, values = "the environment", environ
    else:
        source, values = str(ENV_FILE), _read_env_file()
    missing = [key for key in REQUIRED if not values.get(key)]
    if missing:
        raise RuntimeError(f"missing {', '.join(missing)} in {source}")
    return {key: values[key] for key in REQUIRED}


def sandbox_settings(env: Mapping[str, str]) -> Settings:
    return Settings(
        jira_url=env["JIRA_URL"], jira_email=env["JIRA_EMAIL"], jira_token=env["JIRA_TOKEN"]
    )


def _read_env_file() -> dict[str, str]:
    values: dict[str, str] = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            key, assigned, value = line.partition("=")
            if assigned and not key.lstrip().startswith("#"):
                values[key.strip()] = value.strip()
    return values


@contextmanager
def _step(code: int, failure: str) -> Iterator[None]:
    """End the script with `code` if Jira refuses this step, breaks it or does not answer."""
    try:
        yield
    except (ToolError, APIError, httpx2.HTTPError, httpx2.InvalidURL, ValueError) as exc:
        print(f"ERROR: {failure}: {error_text(exc)}", file=sys.stderr)
        raise SystemExit(code) from exc


def main() -> None:
    try:
        env = sandbox_env()
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    project_key = env["JIRA_TEST_PROJECT"]

    with _step(2, "auth check failed"):
        client = JiraClient(settings=sandbox_settings(env))
        client.check()
    print(f"auth ok: {env['JIRA_URL']}")

    if_missing = (
        "if there is none, create it in the Jira UI from the Scrum template, with an active or future "
        "sprint, the field Time tracking for the estimate and what else the README, Development, lists"
    )
    with _step(3, f"project '{project_key}' not accessible; {if_missing}"):
        project = client.get(f"/rest/api/3/project/{project_key}")
    issue_types = [t["name"] for t in project.get("issueTypes", [])]
    if "Task" not in issue_types:
        print(f"ERROR: project '{project_key}' has no issue type Task", file=sys.stderr)
        raise SystemExit(3)
    print(f"project ok: {project['key']} - {project['name']} (types: {issue_types})")

    # If the answer is lost, only this summary tells the probe from the issues of others.
    summary = f"bootstrap probe {uuid.uuid4()} (auto-deleted)"
    print(f"creating the issue {summary!r}", flush=True)
    fields = {"project": {"key": project_key}, "issuetype": {"name": "Task"}, "summary": summary}
    look = f"if the project has an issue {summary!r} now, delete it by hand"
    with _step(4, "cannot create an issue"):
        probe = client.post_object("/rest/api/3/issue", json={"fields": fields}, look=look)["key"]
    # Before the deletion, so that the key is known however the deletion fails.
    print(f"created {probe}")
    with _step(4, f"cannot delete {probe}, delete it by hand"):
        client.delete(f"/rest/api/3/issue/{probe}", look=f"is {probe} still in the project?")
    print(f"deleted {probe}")

    print("\nthe project takes issues; to run the integration tests:")
    print("  npm run test:integration   # or: uv run pytest tests/ -m integration")


if __name__ == "__main__":
    main()
