"""Wall-clock budgets: a tool call must stop, not hang, when time runs out.

A search fans out across engines, redirects and retry/back-off sleeps.  Without
an absolute deadline one slow origin held an MCP tool call open for half an
hour.  These tests pin the three halves of the fix: the HTTP client refuses to
start past the deadline, research returns an explicit partial result, and the
MCP server answers the caller itself when a worker overruns.
"""

from __future__ import annotations

import json
import os
import subprocess
import time

import pytest

import mcp_server
import run
from scripts import engine, research


def _expired() -> engine.FetchConfig:
    return engine.FetchConfig(
        delay=0.0, timeout=5.0, deadline=time.monotonic() - 1.0
    )


def test_a_fetch_with_no_budget_left_never_touches_the_network():
    fetcher = engine.HttpFetcher(_expired())
    try:
        with pytest.raises(engine.BudgetExceeded):
            fetcher.fetch("http://127.0.0.1:1/never")
    finally:
        fetcher.close()


def test_research_returns_an_explicit_empty_result_when_time_is_gone():
    result = research.research("prompt injection defenses", _expired())
    assert result["evidence"] == []
    assert result["budget_exhausted"] is True
    assert result["answerability"]["level"] == "none"
    assert result["answerability"]["diagnosis"] == "budget_exhausted"
    assert any("wall-clock" in warning for warning in result["warnings"])


def test_an_unrelated_pool_is_not_fetched(monkeypatch):
    """Rows the engine itself ranked as off-topic must not become focus reads."""

    def fake_search(query, config, **kwargs):
        return [
            {
                "title": "RC beam-column joints",
                "url": "https://example.org/concrete",
                "snippet": "reinforcement techniques for monolithic joints",
                "relevance": 0.0,
                "authority_tier": "academic",
            }
        ]

    def explode(*args, **kwargs):
        raise AssertionError("an unrelated row must not be fetched")

    monkeypatch.setattr(engine, "search", fake_search)
    monkeypatch.setattr(engine, "fetch_page", explode)
    monkeypatch.setattr(engine, "search_quality", lambda *a, **k: {"relevant": 0})

    result = research.research(
        "zzzqx unrelated topic",
        engine.FetchConfig(delay=0.0, timeout=5.0),
    )
    assert result["evidence"] == []
    assert result["seeds"] == []


def test_mcp_watchdog_answers_when_a_tool_hangs(monkeypatch):
    monkeypatch.setenv("WEB_FORAGER_TEST_CHILD_SLEEP", "0.6")
    monkeypatch.setenv("WEB_FORAGER_TOOL_TIMEOUT", "0.05")
    request = {
        "jsonrpc": "2.0",
        "id": 7,
        "method": "tools/call",
        "params": {"name": "web_fetch", "arguments": {}},
    }

    started = time.monotonic()
    response = mcp_server._handle_with_budget(request)
    elapsed = time.monotonic() - started

    assert elapsed < 5.0
    assert response["id"] == 7
    assert response["result"]["isError"] is True
    payload = json.loads(response["result"]["content"][0]["text"])
    assert payload["error"]["code"] == "tool_timeout"


def test_a_trickling_body_stops_at_the_deadline():
    """A server that sends one byte per read defeats a per-read timeout."""

    class Trickle:
        def iter_content(self, chunk_size=65_536):
            yield b"a" * 10
            time.sleep(0.01)
            yield b"b" * 10

    with pytest.raises(engine.BudgetExceeded):
        engine._read_at_most(Trickle(), 1024, time.monotonic() - 0.001)


def test_a_bounded_read_stops_at_the_byte_limit():
    class Trickle:
        def iter_content(self, chunk_size=65_536):
            yield b"a" * 10
            yield b"b" * 10
            yield b"c" * 10

    raw = engine._read_at_most(Trickle(), 25, time.monotonic() + 5)
    assert raw == b"a" * 10 + b"b" * 10 + b"c" * 5


def test_cli_config_carries_a_deadline():
    parser = run.build_parser()
    args = parser.parse_args(
        ["--action", "fetch", "--url", "https://example.org", "--budget", "5"]
    )
    config = run.build_config(args)
    assert config.deadline > time.monotonic()

    off = parser.parse_args(
        ["--action", "fetch", "--url", "https://example.org", "--budget", "0"]
    )
    assert run.build_config(off).deadline == 0.0


def test_process_worker_is_terminated_on_timeout(monkeypatch):
    import multiprocessing

    monkeypatch.setenv("WEB_FORAGER_TEST_CHILD_SLEEP", "10")
    monkeypatch.setenv("WEB_FORAGER_TOOL_TIMEOUT", "0.3")
    request = {
        "jsonrpc": "2.0",
        "id": 5,
        "method": "tools/call",
        "params": {"name": "web_fetch", "arguments": {}},
    }
    started = time.monotonic()
    response = mcp_server._handle_with_budget(request)
    elapsed = time.monotonic() - started
    payload = json.loads(response["result"]["content"][0]["text"])
    assert payload["error"]["code"] == "tool_timeout"
    assert elapsed < 5.0

    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if not any(child.is_alive() for child in multiprocessing.active_children()):
            break
        time.sleep(0.05)
    assert not [
        child for child in multiprocessing.active_children() if child.is_alive()
    ]


def _pid_alive(pid):
    if os.name == "nt":
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True,
            text=True,
        )
        return str(pid) in (result.stdout or "")
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def test_process_timeout_kills_the_worker_tree(monkeypatch, tmp_path):
    pidfile = tmp_path / "grandchild.pid"
    monkeypatch.setenv("WEB_FORAGER_TEST_CHILD_GRANDCHILD_PIDFILE", str(pidfile))
    monkeypatch.setenv("WEB_FORAGER_TEST_CHILD_SLEEP", "60")
    monkeypatch.setenv("WEB_FORAGER_TOOL_TIMEOUT", "6.0")
    request = {
        "jsonrpc": "2.0",
        "id": 6,
        "method": "tools/call",
        "params": {"name": "web_fetch", "arguments": {}},
    }
    response = mcp_server._handle_with_budget(request)
    payload = json.loads(response["result"]["content"][0]["text"])
    assert payload["error"]["code"] == "tool_timeout"

    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and not pidfile.exists():
        time.sleep(0.05)
    assert pidfile.exists(), "the child did not start its grandchild"
    pid = int(pidfile.read_text(encoding="utf-8").strip())
    try:
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and _pid_alive(pid):
            time.sleep(0.1)
        assert not _pid_alive(pid), "the grandchild survived the worker timeout"
    finally:
        if _pid_alive(pid):
            try:
                os.kill(pid, 9)
            except Exception:
                pass


def test_tool_state_carries_the_last_call_time(monkeypatch):
    monkeypatch.setattr(mcp_server, "_LAST_CALL_AT", 123.0, raising=False)
    state = mcp_server._capture_tool_state()
    assert state["_LAST_CALL_AT"] == 123.0
    mcp_server._apply_tool_state({**state, "_LAST_CALL_AT": 0.0})
    assert mcp_server._LAST_CALL_AT == 0.0


def test_windows_worker_uses_a_job_object():
    if os.name != "nt":
        pytest.skip("Windows only")
    import multiprocessing

    context = multiprocessing.get_context("spawn")
    process, connection, job = mcp_server._ensure_tool_worker(context)
    try:
        assert job is not None
        assert job.handle
    finally:
        mcp_server._stop_tool_worker()
