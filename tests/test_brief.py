import importlib
import sys

import pytest
from conftest import Agent, Jira, agent_of
from test_create_issue import adf
from test_saved_fields import PARAMS, shows, writes

TOLD = "Include a <brief>summary</brief> of at most 100 characters"


@pytest.fixture(autouse=True)
def accepting(jira: Jira) -> None:
    shows(jira, {"description": {}})


@writes
@pytest.mark.parametrize("description", ["", "no tag", f"<brief>{'x' * 101}</brief>"])
def test_a_description_without_a_short_brief_is_refused_before_any_request(
    jira: Jira, agent: Agent, operation: str, description: str
) -> None:
    text = agent.refusal("jira_write", operation, **PARAMS[operation], description=description)
    assert "  - description - " in text
    assert "<brief>" in text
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

    assert TOLD in agent.text("jira_write", "help", {"search": operation})


@writes
def test_with_a_limit_of_0_a_description_needs_no_brief(
    jira: Jira, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    # The limit is read when the server is imported.
    monkeypatch.setenv("MCP_BRIEF_MAX", "0")
    for name in [name for name in sys.modules if name.partition(".")[0] == "jira_mcp"]:
        monkeypatch.delitem(sys.modules, name)
    server = importlib.import_module("jira_mcp.tools").server

    with agent_of(jira.client(), server) as agent:
        agent.call("jira_write", operation, **PARAMS[operation], description="no tag")

    [sent] = jira.sent("POST") + jira.sent("PUT")
    assert sent["fields"]["description"] == adf("no tag")
