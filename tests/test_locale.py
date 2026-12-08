"""The request language follows the query, not the machine's locale."""

from __future__ import annotations

import mcp_server
import run
from scripts import engine


def test_accept_language_follows_the_query():
    assert engine.accept_language_for_query("杭州西湖").startswith("zh-CN")
    assert engine.accept_language_for_query("reinforcement learning").startswith(
        "en-US"
    )


def test_fetcher_uses_the_config_header():
    fetcher = engine.HttpFetcher(
        engine.FetchConfig(accept_language="de-DE,de;q=0.9")
    )
    try:
        assert fetcher.session.headers["Accept-Language"] == "de-DE,de;q=0.9"
    finally:
        fetcher.close()


def test_fetcher_defaults_to_english():
    fetcher = engine.HttpFetcher(engine.FetchConfig())
    try:
        assert fetcher.session.headers["Accept-Language"].startswith("en-US")
    finally:
        fetcher.close()


def test_cli_header_follows_query_and_flag():
    parser = run.build_parser()
    zh = parser.parse_args(["--action", "fetch", "--query", "杭州西湖"])
    assert run.build_config(zh).accept_language.startswith("zh-CN")

    en = parser.parse_args(["--action", "fetch", "--query", "rust async"])
    assert run.build_config(en).accept_language.startswith("en-US")

    forced = parser.parse_args(
        ["--action", "fetch", "--query", "杭州", "--accept-language", "fr-FR"]
    )
    assert run.build_config(forced).accept_language == "fr-FR"


def test_cli_env_override(monkeypatch):
    monkeypatch.setenv("WEB_FORAGER_ACCEPT_LANGUAGE", "ja-JP")
    parser = run.build_parser()
    args = parser.parse_args(["--action", "fetch", "--query", "rust"])
    assert run.build_config(args).accept_language == "ja-JP"


def test_mcp_header_follows_query_and_env(monkeypatch):
    monkeypatch.delenv("WEB_FORAGER_ACCEPT_LANGUAGE", raising=False)
    assert mcp_server._config({"query": "杭州西湖"}).accept_language.startswith(
        "zh-CN"
    )
    monkeypatch.setenv("WEB_FORAGER_ACCEPT_LANGUAGE", "pt-BR")
    assert mcp_server._config({"query": "rust"}).accept_language == "pt-BR"
