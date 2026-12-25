from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    jira_url: str = ""
    jira_email: str = ""
    jira_token: str = ""
    mcp_jira_brief_max: int = 100


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings
