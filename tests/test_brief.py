"""The <brief> that a description has to have; what lists show of it is in test_reads.py."""

import importlib
import sys

import pytest
from conftest import Agent, Jira, agent_of
from test_saved_fields import PARAMS, shows, writes

TOLD = "Include a <brief>summary</brief> of at most 100 characters, which lists show."
MISSING = "must contain a <brief>summary</brief> of at most 100 characters"


@pytest.fixture(autouse=True)
def accepting(jira: Jira) -> None:
    shows(jira, {"description": {}})


@writes
@pytest.mark.parametrize(
    ("description", "why"),
    [
        ("no tag", MISSING),
        ("", MISSING),
        (f"<brief>{'x' * 101}</brief>", "the <brief> has 101 characters, at most 100 are allowed"),
    ],
)
def test_a_description_without_a_short_brief_is_refused_before_any_request(
    jira: Jira, agent: Agent, operation: str, description: str, why: str
) -> None:
    params = PARAMS[operation] | {"description": description}
    assert f"  - description - {why} (got " in agent.refusal("jira_write", operation, **params)
    assert jira.requests == []


@writes
def test_a_description_may_be_omitted_and_its_brief_is_explained(
    jira: Jira, agent: Agent, operation: str
) -> None:
    longest = {"description": f"<brief>{'x' * 100}</brief>"}
    for params in (PARAMS[operation], PARAMS[operation] | longest):
        agent.call("jira_write", operation, **params)
    sent = [body["fields"] for body in jira.sent("POST") + jira.sent("PUT")]
    assert ["description" in fields for fields in sent] == [False, True]

    schema = agent.call("jira_write", "schema", op=operation)
    assert schema["properties"]["description"]["description"].endswith(TOLD)
    assert TOLD in agent.text("jira_write", "help", {"search": operation})


@writes
def test_the_limit_is_that_of_the_process(
    jira: Jira, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    monkeypatch.setenv("MCP_BRIEF_MAX", "0")
    for name in [name for name in sys.modules if name.partition(".")[0] == "jira_mcp"]:
        monkeypatch.delitem(sys.modules, name)
    server = importlib.import_module("jira_mcp.tools").server
    with agent_of(jira.client(), server) as agent:
        agent.call("jira_write", operation, **PARAMS[operation], description="no tag")
