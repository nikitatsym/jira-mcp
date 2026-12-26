from .client import JiraClient
from .config import Settings
from .tools import server

__all__ = ["JiraClient", "Settings", "client_var", "main", "mcp"]

mcp = server.build()
client_var = server.client_var
main = server.main
