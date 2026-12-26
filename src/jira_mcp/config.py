from pydantic import Field
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """The connection may be left empty here: `JiraClient.check` names what is missing."""

    jira_url: str = ""
    jira_email: str = ""
    jira_token: str = ""
    # Belongs to the instance, so the schemas explain the rule and only a refusal names the limit.
    mcp_jira_brief_max: int = Field(default=100, ge=0)
