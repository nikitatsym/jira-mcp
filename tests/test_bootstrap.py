"""scripts/bootstrap.py without a network: where the sandbox comes from, and every way to fail."""

from __future__ import annotations

import os

import bootstrap
import httpx
import pytest

from jira_mcp.client import APIError

AUTH = ("GET", "/rest/api/3/myself")
PROJECT = ("GET", "/rest/api/3/project/SBX")
CREATE = ("POST", "/rest/api/3/issue")
DELETE = ("DELETE", "/rest/api/3/issue/SBX-1")

ANSWERS = {
    AUTH: httpx.Response(200, json={"displayName": "Jane Doe"}),
    PROJECT: httpx.Response(
        200, json={"key": "SBX", "name": "Sandbox", "issueTypes": [{"name": "Task"}]}
    ),
    CREATE: httpx.Response(201, json={"key": "SBX-1"}),
    DELETE: httpx.Response(204),
}


@pytest.fixture(autouse=True)
def env_file(monkeypatch, tmp_path):
    monkeypatch.setattr(bootstrap, "ENV_FILE", tmp_path / ".env")
    return tmp_path / ".env"


@pytest.fixture
def sandbox(mock_jira, monkeypatch):
    """A Jira that allows everything, except what a test puts into the returned dict."""
    monkeypatch.setenv("JIRA_TEST_PROJECT", "SBX")
    answers = dict(ANSWERS)
    mock_jira.handler(lambda request: answers[request.method, request.url.path])
    return answers


def test_process_env_wins_over_the_file_and_stays_untouched(monkeypatch, env_file):
    for key in bootstrap.REQUIRED:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("JIRA_URL", "https://env.example")
    env_file.write_text(
        "# JIRA_EMAIL=commented@example.com\n"
        "\n"
        "JIRA_URL=https://file.example\n"
        "JIRA_EMAIL = file@example.com\n"
        "JIRA_TOKEN=a=b==\n"
        "JIRA_TEST_PROJECT=SBX\n"
    )

    assert bootstrap.sandbox_env() == {
        "JIRA_URL": "https://env.example",
        "JIRA_EMAIL": "file@example.com",
        "JIRA_TOKEN": "a=b==",
        "JIRA_TEST_PROJECT": "SBX",
    }
    assert "JIRA_TOKEN" not in os.environ


def test_missing_variables_are_named_before_any_request(mock_jira, monkeypatch, capsys):
    monkeypatch.delenv("JIRA_TEST_PROJECT", raising=False)
    monkeypatch.setenv("JIRA_EMAIL", "")

    with pytest.raises(SystemExit) as exc:
        bootstrap.main()

    assert exc.value.code == 1
    assert "missing JIRA_EMAIL, JIRA_TEST_PROJECT:" in capsys.readouterr().err
    assert mock_jira.requests == []


def test_probe_is_created_and_deleted(sandbox, mock_jira, capsys):
    bootstrap.main()

    calls = [(r.method, r.url.path) for r in mock_jira.requests]
    assert calls == [AUTH, PROJECT, CREATE, DELETE]
    assert "Jane Doe" not in capsys.readouterr().out


@pytest.mark.parametrize(
    ("step", "code", "message"),
    [
        (AUTH, 2, "auth check failed"),
        (PROJECT, 3, "project 'SBX' not accessible"),
        (CREATE, 4, "cannot create an issue"),
        (DELETE, 4, "cannot delete SBX-1, delete it by hand"),
    ],
)
def test_refused_step_has_its_exit_code_reason_and_cause(sandbox, capsys, step, code, message):
    sandbox[step] = httpx.Response(403, json={"errorMessages": ["not allowed"]})

    with pytest.raises(SystemExit) as exc:
        bootstrap.main()

    assert exc.value.code == code
    assert isinstance(exc.value.__cause__, APIError)
    err = capsys.readouterr().err
    assert message in err
    assert "not allowed" in err
    assert "mock-token" not in err


def test_key_of_the_probe_is_known_when_the_connection_breaks(mock_jira, sandbox, capsys):
    def broken_deletion(request):
        if request.method == "DELETE":
            raise httpx.ConnectError("connection lost")

    mock_jira.handlers.insert(0, broken_deletion)

    with pytest.raises(httpx.ConnectError):
        bootstrap.main()

    assert "created SBX-1" in capsys.readouterr().out
