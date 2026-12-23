"""Python render route-guard policy: read-only methods and upload ceiling."""

from __future__ import annotations

import pytest

from scripts import engine


class FakeRequest:
    def __init__(self, method: str, headers=None, body: bytes | None = None) -> None:
        self.method = method
        self.headers = headers or {}
        self._body = body

    def post_data_buffer(self):
        return self._body


def test_render_method_and_upload_defaults(monkeypatch):
    monkeypatch.delenv("WEB_FORAGER_BROWSER_ALLOW_METHODS", raising=False)
    monkeypatch.delenv("WEB_FORAGER_BROWSER_MAX_REQUEST_BYTES", raising=False)
    methods = engine._render_allowed_methods()
    limit = engine._render_max_request_bytes()
    assert methods == frozenset({"GET", "HEAD"})
    assert limit == 1024 * 1024
    assert engine._render_request_allowed(FakeRequest("GET"), methods, limit)
    assert engine._render_request_allowed(FakeRequest("HEAD"), methods, limit)
    assert not engine._render_request_allowed(
        FakeRequest("POST", {}, b"x"), methods, limit
    )


def test_render_method_opt_in_and_upload_checks(monkeypatch):
    monkeypatch.setenv("WEB_FORAGER_BROWSER_ALLOW_METHODS", "POST")
    monkeypatch.setenv("WEB_FORAGER_BROWSER_MAX_REQUEST_BYTES", "8")
    methods = engine._render_allowed_methods()
    limit = engine._render_max_request_bytes()
    assert methods is not None and limit == 8
    assert engine._render_request_allowed(
        FakeRequest("POST", {"content-length": "8"}, b"12345678"), methods, limit
    )
    assert not engine._render_request_allowed(
        FakeRequest("POST", {"content-length": "9"}, b"12345678"), methods, limit
    )
    assert not engine._render_request_allowed(
        FakeRequest("POST", {}, b"123456789"), methods, limit
    )
    assert not engine._render_request_allowed(
        FakeRequest("PUT", {}, b"x"), methods, limit
    )
    assert not engine._render_request_allowed(
        FakeRequest("POST", {"content-length": "not-a-number"}, b"x"), methods, limit
    )


@pytest.mark.parametrize("raw", ["CONNECT", "TRACE", "POST,CONNECT", ","])
def test_invalid_render_method_config_fails_closed(monkeypatch, raw: str):
    monkeypatch.setenv("WEB_FORAGER_BROWSER_ALLOW_METHODS", raw)
    assert engine._render_allowed_methods() is None


@pytest.mark.parametrize("raw", ["abc", "0", "-1", "NaN", "Infinity"])
def test_invalid_render_upload_config_fails_closed(monkeypatch, raw: str):
    monkeypatch.setenv("WEB_FORAGER_BROWSER_MAX_REQUEST_BYTES", raw)
    assert engine._render_max_request_bytes() is None
