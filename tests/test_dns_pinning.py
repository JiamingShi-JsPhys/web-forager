"""DNS pinning: connect to the address the guard checked, not a second answer."""

from __future__ import annotations

import pytest

from scripts import engine


def test_the_resolver_connects_to_the_pinned_address():
    calls = {}

    class Inner:
        def create_connection(self, address, *args, **kwargs):
            calls["address"] = address
            return "socket"

    resolver = engine._PinnedResolver(Inner())
    engine._clear_pins()
    engine._pin_host("example.test", "192.0.2.10")
    try:
        assert resolver.create_connection(("example.test", 443)) == "socket"
    finally:
        engine._clear_pins()
    assert calls["address"] == ("192.0.2.10", 443)


def test_a_public_answer_is_pinned(monkeypatch):
    monkeypatch.setattr(
        engine,
        "_resolve_public_host",
        lambda host, port: [(2, 1, 6, "", ("93.184.216.34", 443))],
    )
    engine._clear_pins()
    try:
        engine._resolve_and_pin("https://example.test/")
        assert engine._pinned_address("example.test") == "93.184.216.34"
    finally:
        engine._clear_pins()


def test_a_private_answer_is_refused_and_not_pinned(monkeypatch):
    monkeypatch.setattr(
        engine,
        "_resolve_public_host",
        lambda host, port: [(2, 1, 6, "", ("127.0.0.1", 443))],
    )
    engine._clear_pins()
    try:
        with pytest.raises(engine.UnsafeAddress):
            engine._resolve_and_pin("https://example.test/")
        assert engine._pinned_address("example.test") is None
    finally:
        engine._clear_pins()


def test_allow_private_does_not_pin(monkeypatch):
    engine._clear_pins()
    engine._resolve_and_pin("http://127.0.0.1/", allow_private=True)
    assert engine._pinned_address("127.0.0.1") is None


def test_the_guarded_request_pins_only_while_the_getter_runs(monkeypatch):
    monkeypatch.setattr(
        engine,
        "_resolve_public_host",
        lambda host, port: [(2, 1, 6, "", ("93.184.216.34", 80))],
    )
    seen = {}

    class Response:
        status_code = 200
        headers: dict[str, str] = {}

    def getter(url, **kwargs):
        seen["pin"] = engine._pinned_address("example.test")
        return Response()

    engine._clear_pins()
    engine._guarded_request(getter, "http://example.test/")
    assert seen["pin"] == "93.184.216.34"
    assert engine._pinned_address("example.test") is None
