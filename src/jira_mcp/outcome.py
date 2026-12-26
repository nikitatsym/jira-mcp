"""What an error tells about a write besides its reason."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager

import httpx2
from mcp_plinth import APIError, ToolError, error_text
from mcp_plinth.errors import is_refusal

_FAILURES = (ToolError, APIError, httpx2.RequestError, ValueError)


@contextmanager
def explained(hint_for: Callable[[Exception], str]) -> Iterator[None]:
    """Add a hint to an error: to the text of a refusal, or to a crash, which keeps its stack.

    An error for which `hint_for` returns an empty text stays as it is.
    """
    try:
        yield
    except _FAILURES as exc:
        hint = hint_for(exc)
        if not hint:
            raise
        if not is_refusal(exc):
            exc.add_note(hint)
            raise
        raise ToolError(f"{error_text(exc)}\n{hint}") from exc


def check_both(first: Callable[[], None], second: Callable[[], None]) -> None:
    """Run the second check also if the first one fails, and tell of both failures in one error.

    A crash stays the error that it is, with its stack, and gets the other failure as a note.
    """
    try:
        first()
    except _FAILURES as exc:
        try:
            second()
        except _FAILURES as other:
            # The text or the note tells the other one, so no traceback has to repeat it.
            exc.__suppress_context__ = other.__suppress_context__ = True
            if is_refusal(exc) and is_refusal(other):
                raise ToolError(f"{error_text(exc)}\n{error_text(other)}") from other
            crash, rest = (other, exc) if is_refusal(exc) else (exc, other)
            crash.add_note(error_text(rest))
            raise crash
        raise
    second()
