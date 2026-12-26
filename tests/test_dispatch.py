"""Unit tests for `_dispatch`: routing, and errors that point the agent to the right call.

How an error reaches the agent is covered in test_error_boundary.py.
"""

from __future__ import annotations

import pytest

from jira_mcp.server import _dispatch


class TestDispatchWrongGroup:
    def test_op_in_other_group_returns_pointer(self, synthetic_ops):
        # `TransitionThing` belongs to `test_execute`, not `test_write`.
        with pytest.raises(ValueError) as exc:
            _dispatch("TransitionThing", "test_write", {})
        msg = str(exc.value)
        assert "TransitionThing" in msg
        assert "test_execute" in msg
        assert "test_write" in msg


class TestDispatchUnknownOp:
    def test_unknown_op_returns_hint(self, synthetic_ops):
        with pytest.raises(ValueError) as exc:
            _dispatch("Nonexistent", "test_read", {})
        msg = str(exc.value)
        assert "Nonexistent" in msg
        assert "test_read" in msg
        # Tells the agent how to discover.
        assert "help" in msg or "schema" in msg


class TestDispatchValidArgsCallsFn:
    def test_normal_dispatch_runs(self, synthetic_ops):
        result = _dispatch("ListThings", "test_read", {"owner": "o", "repo": "r"})
        assert result == {"owner": "o", "repo": "r"}

    def test_unknown_param_returns_field_level_error(self, synthetic_ops):
        with pytest.raises(ValueError) as exc:
            _dispatch(
                "ListThings",
                "test_read",
                {"owner": "o", "repo": "r", "parent_key": "STS-1"},
            )
        msg = str(exc.value)
        assert "parent_key" in msg
        assert "Extra inputs are not permitted" in msg


@pytest.mark.parametrize(
    ("operation", "params", "message"),
    [
        ("help", {"search": 1}, "search: Input should be a valid string"),
        ("help", {"serch": "x"}, "serch: Extra inputs are not permitted (got 'x')\nhelp takes only"),
        ("schema", {"op": ["ListThings"]}, "op: Input should be a valid string"),
        ("schema", {"name": "x"}, "name: Extra inputs are not permitted (got 'x')\nschema takes"),
    ],
)
def test_help_and_schema_reject_wrong_params(synthetic_ops, operation, params, message):
    with pytest.raises(ValueError) as exc:
        _dispatch(operation, "test_read", params)
    assert message in str(exc.value)
