"""Unit tests for `UNSET` plumbing — registry sentinel + end-to-end through
`_build_params_model` + `_coerce_call`.
"""

from __future__ import annotations

import json

from jira_mcp.registry import UNSET, Unset
from jira_mcp.server import _build_params_model, _coerce_call


class TestUnsetSingleton:
    def test_singleton_identity(self):
        assert Unset() is UNSET
        assert Unset() is Unset()

    def test_falsy(self):
        assert not bool(UNSET)

    def test_repr(self):
        assert repr(UNSET) == "UNSET"


class TestUnsetThroughParamsModel:
    """A Pydantic model built from a `default = UNSET` signature preserves
    omission through `model_dump(exclude_unset=True)`.
    """

    def _wired(self, fn):
        fn._params_model = _build_params_model(fn)
        return fn

    def test_omitted_means_unset_at_call_site(self):
        def fn(issue_key: str, assignee: str = UNSET):
            """Test."""
            return assignee

        self._wired(fn)
        # Caller omits the field → fn sees its own UNSET default.
        assert _coerce_call(fn, {"issue_key": "STS-1"}, "Fn") is UNSET

    def test_explicit_value_passes_through(self):
        def fn(issue_key: str, assignee: str = UNSET):
            """Test."""
            return assignee

        self._wired(fn)
        assert _coerce_call(
            fn, {"issue_key": "STS-1", "assignee": "ari"}, "Fn",
        ) == "ari"

    def test_help_does_not_leak_pydantic_undefined(self):
        """JSON Schema must not carry PydanticUndefined for `UNSET`-defaulted
        fields — leaking it would be a discovery bug for agents.
        """
        def fn(issue_key: str, assignee: str = UNSET):
            """Test."""

        model = _build_params_model(fn)
        schema = model.model_json_schema()
        assert "assignee" not in schema.get("required", [])
        dumped = json.dumps(schema, default=str)
        assert "PydanticUndefined" not in dumped
