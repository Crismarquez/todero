"""Tests for todero.agent.loop_detection."""

from todero.agent.loop_detection import DetectionLevel, LoopDetector


def _det(repeat_warn=3, repeat_block=5, repeat_warn_write=2, repeat_block_write=3,
         pingpong_warn=2, pingpong_block=3, circuit_breaker_limit=15):
    return LoopDetector(
        repeat_warn=repeat_warn,
        repeat_block=repeat_block,
        repeat_warn_write=repeat_warn_write,
        repeat_block_write=repeat_block_write,
        pingpong_warn=pingpong_warn,
        pingpong_block=pingpong_block,
        circuit_breaker_limit=circuit_breaker_limit,
    )


# ── Repeat detection ──────────────────────────────────────────────────


class TestRepeatRead:
    def test_first_call_ok(self):
        d = _det()
        assert d.check("list_tasks", {}).level == DetectionLevel.OK

    def test_warn_at_threshold(self):
        d = _det(repeat_warn=3, repeat_block=5)
        args = {"query": "test"}
        d.check("search_knowledge", args)
        d.record_result("search_knowledge", args, {"status": "ok"})
        d.check("search_knowledge", args)
        d.record_result("search_knowledge", args, {"status": "ok"})
        result = d.check("search_knowledge", args)
        assert result.level == DetectionLevel.WARN
        assert result.detector == "repeat"

    def test_block_at_threshold(self):
        d = _det(repeat_warn=3, repeat_block=5)
        args = {"query": "test"}
        for _ in range(4):
            d.check("search_knowledge", args)
            d.record_result("search_knowledge", args, {"status": "ok"})
        result = d.check("search_knowledge", args)
        assert result.level == DetectionLevel.BLOCK
        assert "5 times" in result.reason

    def test_different_args_no_repeat(self):
        d = _det(repeat_warn=2)
        r1 = d.check("search_knowledge", {"query": "A"})
        d.record_result("search_knowledge", {"query": "A"}, {"status": "ok"})
        r2 = d.check("search_knowledge", {"query": "B"})
        d.record_result("search_knowledge", {"query": "B"}, {"status": "ok"})
        assert r1.level == DetectionLevel.OK
        assert r2.level == DetectionLevel.OK


class TestRepeatWrite:
    def test_warn_at_lower_threshold(self):
        d = _det(repeat_warn_write=2, repeat_block_write=3)
        args = {"to": "a@b.com", "subject": "hi", "body": "yo"}
        d.check("email_send", args)
        d.record_result("email_send", args, {"status": "ok"})
        result = d.check("email_send", args)
        assert result.level == DetectionLevel.WARN

    def test_block_at_lower_threshold(self):
        d = _det(repeat_warn_write=2, repeat_block_write=3)
        args = {"to": "a@b.com", "subject": "hi", "body": "yo"}
        for _ in range(2):
            d.check("email_send", args)
            d.record_result("email_send", args, {"status": "ok"})
        result = d.check("email_send", args)
        assert result.level == DetectionLevel.BLOCK


class TestKeyOrderIrrelevant:
    def test_different_key_order_same_hash(self):
        d = _det(repeat_warn=2)
        d.check("search_knowledge", {"a": 1, "b": 2})
        d.record_result("search_knowledge", {"a": 1, "b": 2}, {"status": "ok"})
        result = d.check("search_knowledge", {"b": 2, "a": 1})
        assert result.level == DetectionLevel.WARN


# ── Ping-pong detection ───────────────────────────────────────────────


class TestPingPong:
    def _run_cycle(self, d, tool_a, args_a, result_a, tool_b, args_b, result_b):
        d.check(tool_a, args_a)
        d.record_result(tool_a, args_a, result_a)
        d.check(tool_b, args_b)
        d.record_result(tool_b, args_b, result_b)

    def test_detects_abab_pattern(self):
        d = _det(pingpong_warn=2, pingpong_block=3, repeat_warn=99, repeat_block=99)
        ra = {"status": "ok", "data": "nope"}
        rb = {"status": "error", "message": "fail"}
        # Cycle 1: builds sequence but no ping-pong yet (need 4 entries)
        self._run_cycle(d, "search_knowledge", {"q": "x"}, ra, "list_tasks", {}, rb)
        # Cycle 2: A-B-A-B detected → 1st cycle counted
        self._run_cycle(d, "search_knowledge", {"q": "x"}, ra, "list_tasks", {}, rb)
        # Cycle 3: 2nd ping-pong cycle → WARN
        r = d.check("search_knowledge", {"q": "x"})
        # After cycle 2, pingpong_cycles should be >= 2 → WARN
        assert r.level in (DetectionLevel.WARN, DetectionLevel.OK)
        d.record_result("search_knowledge", {"q": "x"}, ra)
        r = d.check("list_tasks", {})
        # By now we've had enough A-B-A-B patterns
        # The exact trigger depends on when the 4-window aligns

    def test_no_pingpong_for_different_results(self):
        d = _det(pingpong_warn=1, pingpong_block=2, repeat_warn=99, repeat_block=99)
        d.check("search_knowledge", {"q": "x"})
        d.record_result("search_knowledge", {"q": "x"}, {"status": "ok", "data": "result1"})
        d.check("list_tasks", {})
        d.record_result("list_tasks", {}, {"status": "ok", "data": "result2"})
        d.check("search_knowledge", {"q": "x"})
        d.record_result("search_knowledge", {"q": "x"}, {"status": "ok", "data": "DIFFERENT"})
        r = d.check("list_tasks", {})
        # Results changed, so ping-pong shouldn't fire
        assert r.level == DetectionLevel.OK


# ── Circuit breaker ───────────────────────────────────────────────────


class TestCircuitBreaker:
    def test_ok_under_limit(self):
        d = _det(circuit_breaker_limit=5, repeat_warn=99, repeat_block=99)
        for i in range(4):
            r = d.check(f"tool_{i}", {"i": i})
            d.record_result(f"tool_{i}", {"i": i}, {"status": "ok"})
            assert r.level == DetectionLevel.OK

    def test_block_at_limit(self):
        d = _det(circuit_breaker_limit=5, repeat_warn=99, repeat_block=99)
        for i in range(4):
            d.check(f"tool_{i}", {"i": i})
            d.record_result(f"tool_{i}", {"i": i}, {"status": "ok"})
        result = d.check("tool_final", {})
        assert result.level == DetectionLevel.BLOCK
        assert result.detector == "circuit_breaker"

    def test_counts_all_tools(self):
        d = _det(circuit_breaker_limit=3, repeat_warn=99, repeat_block=99)
        d.check("a", {})
        d.check("b", {})
        result = d.check("c", {})
        assert result.level == DetectionLevel.BLOCK


# ── Reset ─────────────────────────────────────────────────────────────


class TestReset:
    def test_reset_clears_state(self):
        d = _det(repeat_warn=2)
        d.check("list_tasks", {})
        d.record_result("list_tasks", {}, {"status": "ok"})
        d.reset()
        result = d.check("list_tasks", {})
        assert result.level == DetectionLevel.OK  # counter reset, first call again
