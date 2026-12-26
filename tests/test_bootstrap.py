"""scripts/bootstrap.py without a network: where the sandbox comes from, and every way to fail."""

import os
from pathlib import Path

import bootstrap
import httpx2
import pytest
from conftest import EMAIL, TOKEN, URL, Answer, Jira, lost

from jira_mcp import JiraClient, Settings

AUTH = ("GET", "/rest/api/3/myself")
PROJECT = ("GET", "/rest/api/3/project/SBX")
CREATE = ("POST", "/rest/api/3/issue")
DELETE = ("DELETE", "/rest/api/3/issue/SBX-1")


@pytest.fixture(autouse=True)
def env_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(bootstrap, "ENV_FILE", tmp_path / ".env")
    return tmp_path / ".env"


@pytest.fixture
def sandbox(jira: Jira, monkeypatch: pytest.MonkeyPatch) -> Jira:
    """A Jira that allows everything, except what a test tells it."""
    monkeypatch.setenv("JIRA_TEST_PROJECT", "SBX")
    monkeypatch.setenv("JIRA_URL", URL)
    monkeypatch.setenv("JIRA_EMAIL", EMAIL)
    monkeypatch.setenv("JIRA_TOKEN", TOKEN)

    def client(settings: Settings) -> JiraClient:
        return JiraClient(settings=settings, transport=httpx2.MockTransport(jira.respond))

    monkeypatch.setattr(bootstrap, "JiraClient", client)
    jira.on(*AUTH, {"accountId": "a-1", "displayName": "Jane Doe"})
    jira.on(*PROJECT, {"key": "SBX", "name": "Sandbox", "issueTypes": [{"name": "Task"}]})
    jira.on(*CREATE, httpx2.Response(201, json={"key": "SBX-1"}))
    jira.on(*DELETE, httpx2.Response(204))
    return jira


@pytest.fixture
def working_jira(monkeypatch: pytest.MonkeyPatch, env_file: Path) -> None:
    """An environment set up for a working Jira, and a file that describes the sandbox."""
    monkeypatch.setenv("JIRA_URL", "https://work.example")
    monkeypatch.setenv("JIRA_EMAIL", "work@example.com")
    monkeypatch.setenv("JIRA_TOKEN", "work")
    env_file.write_text(
        "# JIRA_EMAIL=commented@example.com\n"
        "\n"
        "JIRA_URL=https://sandbox.example\n"
        "JIRA_EMAIL = sandbox@example.com\n"
        "JIRA_TOKEN=a=b==\n"
        "JIRA_TEST_PROJECT=SBX\n"
    )


def _exit(capsys: pytest.CaptureFixture[str]) -> tuple[pytest.ExceptionInfo[SystemExit], str]:
    with pytest.raises(SystemExit) as ended:
        bootstrap.main()
    return ended, capsys.readouterr().err


@pytest.mark.usefixtures("working_jira")
def test_file_is_not_mixed_with_the_account_of_a_working_jira() -> None:
    assert bootstrap.sandbox_env() == {
        "JIRA_URL": "https://sandbox.example",
        "JIRA_EMAIL": "sandbox@example.com",
        "JIRA_TOKEN": "a=b==",
        "JIRA_TEST_PROJECT": "SBX",
    }
    assert os.environ["JIRA_URL"] == "https://work.example"


@pytest.mark.usefixtures("working_jira")
def test_environment_that_names_a_test_project_is_taken_whole(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JIRA_TEST_PROJECT", "CI")
    assert bootstrap.sandbox_env()["JIRA_URL"] == "https://work.example"

    monkeypatch.delenv("JIRA_TOKEN")
    with pytest.raises(RuntimeError, match="missing JIRA_TOKEN in the environment"):
        bootstrap.sandbox_env()


def test_missing_variables_are_named_before_any_request(
    sandbox: Jira, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("JIRA_TEST_PROJECT", "")
    monkeypatch.setenv("JIRA_EMAIL", "")

    ended, err = _exit(capsys)

    assert ended.value.code == 1
    assert "missing JIRA_EMAIL, JIRA_TEST_PROJECT in" in err
    assert sandbox.requests == []


@pytest.mark.parametrize("types", [[], [{"name": "Story"}]])
def test_project_without_tasks_is_refused_before_the_probe(
    sandbox: Jira, capsys: pytest.CaptureFixture[str], types: list[dict[str, str]]
) -> None:
    sandbox.on(*PROJECT, {"key": "SBX", "name": "S", "issueTypes": types})

    ended, err = _exit(capsys)

    assert ended.value.code == 3
    assert "no issue type Task" in err
    assert {method for method, _ in sandbox.calls} == {"GET"}


def test_without_the_project_the_kind_that_the_tests_need_is_named(
    sandbox: Jira, capsys: pytest.CaptureFixture[str]
) -> None:
    sandbox.on(*PROJECT, httpx2.Response(404, text="No project could be found"))
    _, err = _exit(capsys)
    assert "from the Scrum template, with an active or future sprint, the field Time tracking" in err


def test_probe_is_created_and_deleted(sandbox: Jira, capsys: pytest.CaptureFixture[str]) -> None:
    bootstrap.main()
    bootstrap.main()

    assert sandbox.calls == [AUTH, PROJECT, CREATE, DELETE] * 2
    assert "Jane Doe" not in capsys.readouterr().out
    summaries = {body["fields"]["summary"] for body in sandbox.sent("POST")}
    assert len(summaries) == 2, "a lost probe could not be told from that of another run"


def test_the_probe_is_named_before_it_is_created(
    sandbox: Jira, capsys: pytest.CaptureFixture[str]
) -> None:
    printed = []

    def created(_: httpx2.Request) -> httpx2.Response:
        printed.append(capsys.readouterr().out)
        return httpx2.Response(201, json={"key": "SBX-1"})

    sandbox.on(*CREATE, created)
    bootstrap.main()
    [sent] = sandbox.sent("POST")
    assert sent["fields"]["summary"] in printed[0]


STEPS = [
    (AUTH, 2, "auth check failed"),
    (PROJECT, 3, "project 'SBX' not accessible"),
    (CREATE, 4, "cannot create an issue"),
    (DELETE, 4, "cannot delete SBX-1, delete it by hand"),
]


@pytest.mark.parametrize(("step", "code", "message"), STEPS)
@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (httpx2.Response(403, json={"errorMessages": ["not allowed"]}), "not allowed"),
        (httpx2.Response(200, text="<html>"), "Expecting value"),
        (lost(httpx2.ConnectError, "refused"), "ConnectError: refused"),
    ],
    ids=["refused", "broken", "unreachable"],
)
def test_failed_step_has_its_exit_code_reason_and_cause(
    sandbox: Jira,
    capsys: pytest.CaptureFixture[str],
    step: tuple[str, str],
    code: int,
    message: str,
    answer: Answer,
    reason: str,
) -> None:
    sandbox.on(*step, answer)

    ended, err = _exit(capsys)

    assert ended.value.code == code
    assert ended.value.__cause__ is not None
    assert message in err
    assert reason in err
    assert TOKEN not in err


@pytest.mark.parametrize("url", ["https://jira.example:port", "jira.example"])
def test_an_address_that_is_none_ends_the_auth_step(
    sandbox: Jira, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], url: str
) -> None:
    monkeypatch.setattr(bootstrap, "JiraClient", JiraClient)
    monkeypatch.setenv("JIRA_URL", url)

    ended, err = _exit(capsys)

    assert ended.value.code == 2
    assert "auth check failed" in err
    assert TOKEN not in err


def test_the_probe_can_be_found_if_the_connection_breaks(
    sandbox: Jira, capsys: pytest.CaptureFixture[str]
) -> None:
    sandbox.on(*DELETE, lost(httpx2.ReadError, "connection lost"))
    with pytest.raises(SystemExit):
        bootstrap.main()
    assert "created SBX-1" in capsys.readouterr().out

    sandbox.on(*CREATE, lost(httpx2.ReadError, "connection lost"))
    _, err = _exit(capsys)
    assert sandbox.sent("POST")[-1]["fields"]["summary"] in err
