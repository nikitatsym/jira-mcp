from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """The connection may be left empty here: `JiraClient.check` names what is missing."""

    jira_url: str = ""
    jira_email: str = ""
    jira_token: str = ""
