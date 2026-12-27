"""The <brief> that a description has to have; what lists show of it is in test_reads.py."""

import os
import subprocess
import sys

import pytest
from conftest import Agent, Jira
from test_saved_fields import PARAMS, shows, writes

TOLD = "Include a <brief>summary</brief> of at most 100 characters"


@pytest.fixture(autouse=True)
def accepting(jira: Jira) -> None:
    shows(jira, {"description": {}})


@writes
@pytest.mark.parametrize("description", ["no tag", f"<brief>{'x' * 101}</brief>"])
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


def test_the_limit_is_that_of_the_process() -> None:
    show = (
        "from jira_mcp.tools import server\n"
        "for operation in server.operations:\n"
        "    if 'description' in operation.params.model_fields:\n"
        "        print(operation.params.model_fields['description'].description)\n"
    )
    env = os.environ | {"MCP_BRIEF_MAX": "7"}
    done = subprocess.run([sys.executable, "-c", show], env=env, check=True, capture_output=True, text=True)
    descriptions = done.stdout.splitlines()
    assert len(descriptions) == 2
    assert all("at most 7 characters" in description for description in descriptions)
