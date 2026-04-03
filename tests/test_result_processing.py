"""Tests for todero.agent.result_processing."""

import json

from todero.agent.result_processing import truncate_result


# ── String data ───────────────────────────────────────────────────────


class TestStringData:
    def test_short_string_unchanged(self):
        r = {"status": "ok", "data": "hello world"}
        out = truncate_result(r)
        assert out["data"] == "hello world"
        assert "truncated" not in out

    def test_long_string_truncated(self):
        r = {"status": "ok", "data": "x" * 10_000}
        out = truncate_result(r, max_data_chars=8000)
        assert len(out["data"]) <= 8000
        assert out["truncated"] is True
        assert "10000 chars total" in out["data"]

    def test_custom_limit(self):
        r = {"status": "ok", "data": "x" * 200}
        out = truncate_result(r, max_data_chars=100)
        assert len(out["data"]) <= 100
        assert out["truncated"] is True


# ── List data ─────────────────────────────────────────────────────────


class TestListData:
    def test_short_list_unchanged(self):
        items = [{"id": i} for i in range(3)]
        r = {"status": "ok", "data": items}
        out = truncate_result(r)
        assert out["data"] == items
        assert "truncated" not in out

    def test_long_list_truncated(self):
        items = [{"id": i, "payload": "x" * 100} for i in range(200)]
        r = {"status": "ok", "data": items}
        out = truncate_result(r, max_data_chars=2000)
        assert out["truncated"] is True
        assert isinstance(out["data"], dict)
        assert out["data"]["count"] == 200
        assert out["data"]["shown"] < 200
        assert len(out["data"]["items"]) == out["data"]["shown"]

    def test_at_least_one_item_shown(self):
        items = [{"payload": "x" * 10_000}]
        r = {"status": "ok", "data": items}
        out = truncate_result(r, max_data_chars=100)
        assert out["truncated"] is True
        assert out["data"]["shown"] == 1


# ── Dict data ─────────────────────────────────────────────────────────


class TestDictData:
    def test_small_dict_unchanged(self):
        d = {"key": "value"}
        r = {"status": "ok", "data": d}
        out = truncate_result(r)
        assert out["data"] == d
        assert "truncated" not in out

    def test_large_dict_truncated(self):
        d = {f"k{i}": "x" * 100 for i in range(200)}
        r = {"status": "ok", "data": d}
        out = truncate_result(r, max_data_chars=1000)
        assert out["truncated"] is True
        assert isinstance(out["data"], str)
        assert len(out["data"]) <= 1000


# ── Error messages ────────────────────────────────────────────────────


class TestErrorMessage:
    def test_short_error_unchanged(self):
        r = {"status": "error", "message": "Oops"}
        out = truncate_result(r)
        assert out["message"] == "Oops"
        assert "truncated" not in out

    def test_long_error_truncated(self):
        r = {"status": "error", "message": "e" * 1000}
        out = truncate_result(r, max_error_chars=400)
        assert len(out["message"]) <= 400
        assert out["truncated"] is True
        assert "[truncated]" in out["message"]


# ── Edge cases ────────────────────────────────────────────────────────


class TestEdgeCases:
    def test_missing_data_key(self):
        r = {"status": "ok"}
        out = truncate_result(r)
        assert out == {"status": "ok"}

    def test_none_data(self):
        r = {"status": "ok", "data": None}
        out = truncate_result(r)
        assert out["data"] is None

    def test_numeric_data_unchanged(self):
        r = {"status": "ok", "data": 42}
        out = truncate_result(r)
        assert out["data"] == 42

    def test_original_not_mutated(self):
        original_data = "x" * 10_000
        r = {"status": "ok", "data": original_data}
        truncate_result(r, max_data_chars=100)
        assert r["data"] == original_data  # original unchanged
        assert "truncated" not in r
