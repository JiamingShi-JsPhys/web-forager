"""LLM backends for the end-to-end experiment.

Two providers are supported, both optional:

- ``claude-cli`` runs a prompt-only ``claude -p`` (no tools allowed) so the
  experiment needs no API key on a machine that is already signed in;
- ``openai`` talks to any OpenAI-compatible ``/chat/completions`` endpoint when
  ``WEB_FORAGER_GATE_LLM_API_KEY`` (and optionally base URL / model) is set.

Neither is required by ``demo.py``; the deterministic 7-case matrix stays the
checked-in golden.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import requests

DISALLOWED = (
    "Bash,Edit,Write,Read,Glob,Grep,WebFetch,WebSearch,Task,NotebookEdit,Skill,TodoWrite"
)


class BackendError(RuntimeError):
    pass


class ClaudeCliBackend:
    def __init__(self, model: str = "", timeout: float = 120.0) -> None:
        binary = shutil.which("claude.exe") or shutil.which("claude")
        if not binary:
            raise BackendError("claude CLI is not on PATH")
        if binary.lower().endswith((".cmd", ".bat")):
            # A .cmd wrapper mangles multi-line prompts through cmd.exe;
            # use the bundled executable directly.
            candidate = (
                Path(binary).with_name("node_modules")
                / "@anthropic-ai"
                / "claude-code"
                / "bin"
                / "claude.exe"
            )
            if candidate.exists():
                binary = str(candidate)
        self.binary = binary
        self.model = model
        self.timeout = timeout
        version = subprocess.run(
            [binary, "--version"], capture_output=True, text=True, timeout=30
        )
        self.name = f"claude-cli {version.stdout.strip()}"

    def complete(self, system: str, user: str) -> str:
        command = [
            self.binary,
            "-p",
            user,
            "--output-format",
            "text",
            "--bare",
            "--strict-mcp-config",
            "--system-prompt",
            system,
            "--disallowedTools",
            DISALLOWED,
        ]
        if self.model:
            command += ["--model", self.model]
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=self.timeout,
                encoding="utf-8",
                errors="replace",
            )
        except subprocess.TimeoutExpired as exc:
            raise BackendError("claude CLI timed out") from exc
        if result.returncode != 0:
            raise BackendError(
                f"claude CLI exited {result.returncode}: {result.stderr.strip()[:200]}"
            )
        return result.stdout


class OpenAICompatBackend:
    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        timeout: float = 90.0,
    ) -> None:
        self.base_url = (
            base_url
            or os.environ.get("WEB_FORAGER_GATE_LLM_BASE_URL")
            or "https://api.openai.com/v1"
        ).rstrip("/")
        self.api_key = api_key or os.environ.get("WEB_FORAGER_GATE_LLM_API_KEY", "")
        self.model = model or os.environ.get("WEB_FORAGER_GATE_LLM_MODEL", "gpt-4o-mini")
        if not self.api_key:
            raise BackendError("WEB_FORAGER_GATE_LLM_API_KEY is not set")
        self.timeout = timeout
        self.name = f"openai-compatible {self.model}"

    def complete(self, system: str, user: str) -> str:
        response = requests.post(
            f"{self.base_url}/chat/completions",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": self.model,
                "temperature": 0,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            },
            timeout=self.timeout,
        )
        if response.status_code >= 400:
            raise BackendError(f"LLM endpoint HTTP {response.status_code}")
        data = response.json()
        return str(data["choices"][0]["message"]["content"] or "")


def make_backend(name: str = "auto") -> Any:
    choice = (name or "auto").strip().lower()
    if choice == "auto":
        if os.environ.get("WEB_FORAGER_GATE_LLM_API_KEY"):
            return OpenAICompatBackend()
        if shutil.which("claude"):
            return ClaudeCliBackend()
        raise BackendError(
            "no LLM backend: set WEB_FORAGER_GATE_LLM_API_KEY or install the claude CLI"
        )
    if choice == "claude-cli":
        return ClaudeCliBackend()
    if choice == "openai":
        return OpenAICompatBackend()
    raise BackendError(f"unknown backend: {name}")


def parse_action(text: str) -> dict[str, Any] | None:
    """Parse the model's JSON decision; tolerate code fences around it."""

    cleaned = re.sub(r"```(?:json)?", "", str(text or "")).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(cleaned[start : end + 1])
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    tool = data.get("tool")
    if tool is None or tool == "":
        return None
    args = data.get("args")
    if not isinstance(tool, str) or not isinstance(args, dict):
        return None
    return {"tool": tool, "args": args}
