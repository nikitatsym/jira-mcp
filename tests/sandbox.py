"""What the integration tests need and the unit tests can check without a sandbox."""

from typing import Any

from jira_mcp import JiraClient

ISSUES = "/rest/api/3/issue"


class SandboxClient(JiraClient):
    """Keeps the key of each new issue as soon as Jira has answered, before anything checks it.

    The error that an agent gets is a text, so the key could not be taken from there.
    """

    def __init__(self, **options: Any) -> None:
        super().__init__(**options)
        self.created: list[str] = []

    def post_object(self, path: str, **request: Any) -> dict[str, Any]:
        answer = super().post_object(path, **request)
        if path == ISSUES and "key" in answer:
            self.created.append(answer["key"])
        return answer

    def delete_created(self) -> None:
        """Try to delete every issue; the errors, chained, name those that may be left."""
        if not self.created:
            return
        try:
            self.delete(f"{ISSUES}/{self.created.pop()}", look="is it still in the sandbox?")
        finally:
            self.delete_created()
