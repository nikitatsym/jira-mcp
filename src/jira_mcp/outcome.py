"""What an error tells about a write besides its reason."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager

import httpx2
from mcp_plinth import APIError, ToolError, error_text
from mcp_plinth.errors import is_refusal


@contextmanager
def explained(hint_for: Callable[[Exception], str]) -> Iterator[None]:
    """Add a hint to an error: to the text of a refusal, or to a crash, which keeps its stack.

    An error for which `hint_for` returns an empty text stays as it is.
    """
    try:
        yield
    except (ToolError, APIError, httpx2.RequestError, ValueError) as exc:
        hint = hint_for(exc)
        if not hint:
            raise
        if not is_refusal(exc):
            exc.add_note(hint)
            raise
        raise ToolError(f"{error_text(exc)}\n{hint}") from exc
