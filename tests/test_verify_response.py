"""Unit tests for verify_response."""

from __future__ import annotations

import pytest

from jira_mcp.prepare import verify_response


class TestVerifyResponseHappyPath:
    def test_all_keys_present(self):
        verify_response({"summary": "x"}, {"fields": {"summary": "x"}})

    def test_extra_received_keys_ignored(self):
        verify_response(
            {"summary": "x"},
            {"fields": {"summary": "x", "extra": 1}},
        )

    def test_skip_set_honored(self):
        verify_response(
            {"summary": "x", "project": "X"},
            {"fields": {"summary": "x"}},
            skip={"project"},
        )

    def test_empty_sent_is_noop(self):
        verify_response({}, None)
        verify_response({}, {"weird": "shape"})


class TestVerifyResponseFailures:
    def test_silent_drop(self):
        with pytest.raises(ValueError) as exc:
            verify_response(
                {"summary": "x", "duedate": "2026-12-01"},
                {"fields": {"summary": "x"}},
            )
        assert "duedate" in str(exc.value)
        assert "silently dropped" in str(exc.value)

    def test_empty_dict_raises(self):
        """Empty dict triggers the empty-or-non-dict branch (truthiness)."""
        with pytest.raises(ValueError) as exc:
            verify_response({"summary": "x"}, {})
        assert "empty" in str(exc.value)

    def test_missing_fields_key_raises(self):
        with pytest.raises(ValueError) as exc:
            verify_response({"summary": "x"}, {"id": "1", "key": "MCPT-1"})
        msg = str(exc.value)
        assert "fields" in msg

    def test_none_received_raises(self):
        with pytest.raises(ValueError) as exc:
            verify_response({"summary": "x"}, None)
        assert "empty" in str(exc.value) or "did not include" in str(exc.value)

    def test_empty_fields_raises(self):
        with pytest.raises(ValueError):
            verify_response({"summary": "x"}, {"fields": {}})
