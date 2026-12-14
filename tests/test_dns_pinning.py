"""DNS pinning: connect to the address the guard checked, not a second answer."""

from __future__ import annotations

import http.server
import socket as socket_module
import threading
import time

import pytest
import requests

from scripts import engine


def test_the_connection_hook_is_installed():
    import urllib3.connection

    hook = urllib3.connection.HTTPConnection._new_conn
    assert engine._PINNING_READY is True
    assert getattr(hook, "_web_forager_pinned", False) is True


def test_a_build_without_the_hook_fails_closed(monkeypatch):
    monkeypatch.setattr(engine, "_PINNING_READY", False)
    monkeypatch.setattr(
        engine,
        "_resolve_public_host",
        lambda host, port: [(2, 1, 6, "", ("93.184.216.34", port))],
    )
    engine._clear_pins()
    try:
        with pytest.raises(engine.PinningUnavailable):
            engine._resolve_and_pin("https://example.test/")
        assert engine._pinned_address("example.test") is None
    finally:
        engine._clear_pins()


def test_a_proxied_request_is_checked_but_not_pinned(monkeypatch):
    monkeypatch.setattr(
        engine,
        "_resolve_public_host",
        lambda host, port: [(2, 1, 6, "", ("93.184.216.34", port))],
    )
    engine._clear_pins()
    try:
        engine._resolve_and_pin("https://example.test/", pinnable=False)
        assert engine._pinned_address("example.test") is None
    finally:
        engine._clear_pins()


def test_requests_connects_to_the_checked_address(monkeypatch):
    """A real requests.Session plus the installed urllib3, not a fake hook.

    The guard's answer is the local fixture; a second resolution of the
    hostname raises, so the request can only succeed if urllib3 connected to
    the address the guard already checked.
    """

    body = b"pinned-ok"

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - stdlib spelling
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    real_getaddrinfo = socket_module.getaddrinfo

    def guarded_getaddrinfo(host, *args, **kwargs):
        if host == "pinned.test":
            raise AssertionError("the HTTP client resolved the name a second time")
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket_module, "getaddrinfo", guarded_getaddrinfo)
    monkeypatch.setattr(
        engine,
        "_resolve_public_host",
        lambda host, port: [(2, 1, 6, "", ("127.0.0.1", port))],
    )
    # This test exercises the pinning path, not the private-address policy
    # (covered above): treat the fixture address as allowed for the guard.
    monkeypatch.setattr(engine, "_blocked_ip", lambda address: False)

    session = requests.Session()
    session.trust_env = False
    engine._clear_pins()
    try:
        response = engine._guarded_request(
            session.get,
            f"http://pinned.test:{port}/",
            timeout=5,
            deadline=time.monotonic() + 10,
        )
        assert response.status_code == 200
        assert response.text == "pinned-ok"
        assert engine._pinned_address("pinned.test") is None
    finally:
        session.close()
        engine._clear_pins()
        server.shutdown()
        server.server_close()


def test_a_proxied_hop_is_checked_but_not_pinned(monkeypatch):
    monkeypatch.setattr(
        engine,
        "_resolve_public_host",
        lambda host, port: [(2, 1, 6, "", ("93.184.216.34", port))],
    )

    class Response:
        status_code = 200
        headers: dict[str, str] = {}

    engine._clear_pins()
    try:
        engine._guarded_request(
            lambda url, **kwargs: Response(),
            "http://example.test/",
            proxy_check=lambda url: "http://proxy.test:8080",
        )
        assert engine._pinned_address("example.test") is None
    finally:
        engine._clear_pins()


def test_an_environment_proxy_is_detected(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    session = requests.Session()
    try:
        assert engine._proxy_for("https://example.test/", session) == (
            "http://127.0.0.1:9"
        )
    finally:
        session.close()


def test_no_env_proxy_disables_environment_proxies(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("WEB_FORAGER_NO_ENV_PROXY", "1")
    fetcher = engine.HttpFetcher(engine.FetchConfig())
    try:
        assert engine._proxy_for("https://example.test/", fetcher.session) == ""
    finally:
        fetcher.close()


def test_the_hook_swaps_and_restores_the_dns_host(monkeypatch):
    import urllib3.connection

    seen = {}

    class FakeSocket:
        pass

    def fake_new_conn(connection):
        seen["dns_host"] = connection._dns_host
        return FakeSocket()

    monkeypatch.setattr(engine, "_ORIGINAL_NEW_CONN", fake_new_conn)
    connection = urllib3.connection.HTTPConnection("pinned.test", 80)
    engine._clear_pins()
    engine._pin_host("pinned.test", "127.0.0.1")
    try:
        urllib3.connection.HTTPConnection._new_conn(connection)
        assert seen["dns_host"] == "127.0.0.1"
        assert connection._dns_host == "pinned.test"
        assert connection.host == "pinned.test"
    finally:
        engine._clear_pins()


def test_the_hook_refuses_a_connection_it_cannot_pin():
    import types

    engine._clear_pins()
    engine._pin_host("pinned.test", "127.0.0.1")
    try:
        with pytest.raises(engine.PinningUnavailable):
            engine._pinned_new_conn(types.SimpleNamespace(host="pinned.test"))
    finally:
        engine._clear_pins()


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


def test_a_nested_request_restores_the_parent_pin(monkeypatch):
    answers = iter(["93.184.216.34", "93.184.216.35"])
    monkeypatch.setattr(
        engine,
        "_resolve_public_host",
        lambda host, port: [(2, 1, 6, "", (next(answers), port))],
    )
    seen = {}

    class Response:
        status_code = 200
        headers: dict[str, str] = {}

    def inner_getter(url, **kwargs):
        seen["inner"] = engine._pinned_address("example.test")
        return Response()

    def before_request(target):
        engine._guarded_request(
            inner_getter, "http://example.test/robots.txt"
        )

    def outer_getter(url, **kwargs):
        seen["outer"] = engine._pinned_address("example.test")
        return Response()

    engine._clear_pins()
    try:
        engine._guarded_request(
            outer_getter, "http://example.test/", before_request=before_request
        )
    finally:
        engine._clear_pins()
    assert seen["inner"] == "93.184.216.35"
    assert seen["outer"] == "93.184.216.34"


def test_pin_keys_are_canonical_across_host_forms():
    engine._clear_pins()
    try:
        engine._pin_host("Example.COM.", "93.184.216.34")
        assert engine._pinned_address("example.com") == "93.184.216.34"
        assert engine._pinned_address("EXAMPLE.COM.") == "93.184.216.34"
    finally:
        engine._clear_pins()


def test_pin_keys_match_idna_and_punycode():
    engine._clear_pins()
    try:
        engine._pin_host("b\u00fccher.example", "93.184.216.34")
        assert engine._pinned_address("xn--bcher-kva.example") == "93.184.216.34"
        assert engine._pinned_address("B\u00dcCHER.example") == "93.184.216.34"
    finally:
        engine._clear_pins()


def test_a_missing_pin_for_an_expected_host_is_refused():
    import types

    engine._clear_pins()
    engine._pin_expected().add(engine._canonical_host("pinned.test"))
    try:
        with pytest.raises(engine.PinningUnavailable):
            engine._pinned_new_conn(types.SimpleNamespace(host="pinned.test"))
    finally:
        engine._clear_pins()


def test_requests_pins_trailing_dot_and_unicode_hosts(monkeypatch):
    body = b"pinned-ok"

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - stdlib spelling
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    real_getaddrinfo = socket_module.getaddrinfo

    def guarded_getaddrinfo(host, *args, **kwargs):
        if host in {"pinned.test", "xn--bcher-kva.test"}:
            raise AssertionError("the HTTP client resolved the name a second time")
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket_module, "getaddrinfo", guarded_getaddrinfo)
    monkeypatch.setattr(
        engine,
        "_resolve_public_host",
        lambda host, port: [(2, 1, 6, "", ("127.0.0.1", port))],
    )
    monkeypatch.setattr(engine, "_blocked_ip", lambda address: False)

    session = requests.Session()
    session.trust_env = False
    engine._clear_pins()
    try:
        for url in (
            f"http://pinned.test.:{port}/",
            f"http://b\u00fccher.test:{port}/",
        ):
            response = engine._guarded_request(
                session.get, url, timeout=5, deadline=time.monotonic() + 10
            )
            assert response.status_code == 200
            assert response.text == "pinned-ok"
    finally:
        session.close()
        engine._clear_pins()
        server.shutdown()
        server.server_close()


def test_a_robots_check_on_a_redirect_keeps_the_outer_pin(monkeypatch):
    """Cold-cache cross-origin redirect: the nested robots request must not
    clear the pin the outer GET is about to use."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - stdlib spelling
            if self.path == "/robots.txt":
                body = b"User-agent: *\nAllow: /\n"
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/":
                port = self.server.server_address[1]
                self.send_response(302)
                self.send_header("Location", f"http://b.test:{port}/page")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = b"redirected-ok"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    real_getaddrinfo = socket_module.getaddrinfo

    def guarded_getaddrinfo(host, *args, **kwargs):
        if host in {"a.test", "b.test"}:
            raise AssertionError(
                f"the target {host} was resolved a second time"
            )
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket_module, "getaddrinfo", guarded_getaddrinfo)
    monkeypatch.setattr(
        engine,
        "_resolve_public_host",
        lambda host, port: [(2, 1, 6, "", ("127.0.0.1", port))],
    )
    monkeypatch.setattr(engine, "_blocked_ip", lambda address: False)

    config = engine.FetchConfig(
        render="never", retries=0, timeout=5, allow_private=False
    )
    config.deadline = time.monotonic() + 10
    fetcher = engine.HttpFetcher(config)
    engine._clear_pins()
    try:
        response = fetcher.fetch(f"http://a.test:{port}/")
        assert response.status == 200
        assert "redirected-ok" in response.text
    finally:
        fetcher.close()
        engine._clear_pins()
        server.shutdown()
        server.server_close()
