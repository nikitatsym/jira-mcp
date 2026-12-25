"""Unit tests for `_dispatch` structured expected-failure results.

These exercise the shared MCP dispatch boundary directly so validation and
upstream errors remain useful tool data instead of collapsing into generic
execution failures.
"""

from __future__ import annotations

from jira_mcp.server import _dispatch


class TestDispatchWrongGroup:
    def test_op_in_other_group_returns_pointer(self, synthetic_ops):
        # `TransitionThing` belongs to `test_execute`, not `test_write`.
        result = _dispatch("TransitionThing", "test_write", {})
        msg = result["error"]
        assert "TransitionThing" in msg
        assert "test_execute" in msg
        assert "test_write" in msg


class TestDispatchUnknownOp:
    def test_unknown_op_returns_hint(self, synthetic_ops):
        result = _dispatch("Nonexistent", "test_read", {})
        msg = result["error"]
        assert "Nonexistent" in msg
        assert "test_read" in msg
        # Tells the agent how to discover.
        assert "help" in msg or "schema" in msg


class TestDispatchValidArgsCallsFn:
    def test_normal_dispatch_runs(self, synthetic_ops):
        result = _dispatch("ListThings", "test_read", {"owner": "o", "repo": "r"})
        assert result == {"owner": "o", "repo": "r"}

    def test_unknown_param_returns_field_level_error(self, synthetic_ops):
        result = _dispatch(
            "ListThings",
            "test_read",
            {"owner": "o", "repo": "r", "parent_key": "STS-1"},
        )
        msg = result["error"]
        assert "parent_key" in msg
        # Field-level Pydantic message — not the old lump.
        assert "Extra inputs are not permitted" in msg
