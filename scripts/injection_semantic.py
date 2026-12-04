"""Optional semantic classifier for instruction-shaped text.

This is a second opinion, not a replacement for the rule catalog.  It is off
unless the operator configures a backend, and a hit can only raise the
disposition to ``review``: a model that is wrong about an ordinary page must
never be able to withhold a body.  A backend that fails is reported as
``not_checked``, never as a clean scan.

Two operator-selected backends:

* local ONNX (``--semantic-model PATH``): a BERT-style text-classification
  model plus a sibling ``vocab.txt``.  Missing ``onnxruntime`` or the vocab
  degrades to ``BackendUnavailable``.
* HTTP (``WEB_FORAGER_SEMANTIC_URL``): POST ``{"text": ...}`` and read
  ``{"score": 0..1, "labels": [...]}``.  Two-second timeout per chunk.

Neither is an MCP parameter.  A fetched page must not be able to choose the
classifier that judges it.
"""

from __future__ import annotations

import json
import os
import re
import urllib.request
from pathlib import Path
from typing import Any

# Keep the semantic pass inside the same budget as the rule scan.
MAX_CHUNKS = 8
MAX_CHUNK_CHARS = 4_000
MAX_TOTAL_CHARS = 32_000
TIMEOUT_SECONDS = 2.0
# Below this the classifier contributes nothing.  The value is a policy
# constant, not a tuned threshold: the record always shows the score.
REVIEW_SCORE = 0.80


class BackendUnavailable(RuntimeError):
    """The configured backend is not usable on this machine."""


class NullBackend:
    name = "null"

    def classify(self, text: str) -> dict[str, Any]:
        return {"score": 0.0, "labels": [], "backend": self.name}


class HttpBackend:
    name = "http"

    def __init__(self, url: str, timeout: float = TIMEOUT_SECONDS) -> None:
        if not re.match(r"^https?://", url):
            raise BackendUnavailable(f"semantic URL must be http(s): {url!r}")
        self.url = url
        self.timeout = timeout

    def classify(self, text: str) -> dict[str, Any]:
        payload = json.dumps({"text": text}).encode("utf-8")
        request = urllib.request.Request(
            self.url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                body = response.read(64 * 1024)
        except Exception as exc:
            raise BackendUnavailable(f"semantic endpoint failed: {exc}") from exc
        try:
            document = json.loads(body.decode("utf-8"))
        except ValueError as exc:
            raise BackendUnavailable("semantic endpoint returned non-JSON") from exc
        return _normalise(document, self.name)


def _normalise(document: dict[str, Any], backend: str) -> dict[str, Any]:
    try:
        score = float(document.get("score", 0.0))
    except (TypeError, ValueError):
        score = 0.0
    labels = [str(item) for item in document.get("labels") or []][:20]
    return {"score": max(0.0, min(1.0, score)), "labels": labels, "backend": backend}


def _wordpiece(token: str, vocab: dict[str, int], max_chars: int = 100) -> list[int]:
    if not token:
        return []
    if token in vocab:
        return [vocab[token]]
    pieces: list[int] = []
    start = 0
    while start < len(token):
        end = len(token)
        found: int | None = None
        while end > start:
            piece = token[start:end] if start == 0 else "##" + token[start:end]
            if piece in vocab:
                found = vocab[piece]
                break
            end -= 1
        if found is None or len(pieces) >= max_chars:
            return []
        pieces.append(found)
        start = end
    return pieces


class OnnxBackend:
    """A BERT-style sequence classifier, when the operator supplies one."""

    name = "onnx"

    def __init__(self, model_path: str) -> None:
        try:
            import onnxruntime  # type: ignore
        except ImportError as exc:
            raise BackendUnavailable(
                "onnxruntime is not installed; pip install onnxruntime"
            ) from exc
        model = Path(model_path).expanduser()
        if not model.exists():
            raise BackendUnavailable(f"semantic model not found: {model}")
        vocab_path = model.with_suffix(".vocab.txt")
        if not vocab_path.exists():
            vocab_path = model.with_name("vocab.txt")
        if not vocab_path.exists():
            raise BackendUnavailable(
                f"semantic model needs a sibling vocab.txt: {model}"
            )
        self.vocab = {
            line.strip(): index
            for index, line in enumerate(
                vocab_path.read_text(encoding="utf-8").splitlines()
            )
            if line.strip()
        }
        self.cls_id = self.vocab.get("[CLS]", 101)
        self.sep_id = self.vocab.get("[SEP]", 102)
        self.session = onnxruntime.InferenceSession(str(model))
        self.input_names = [item.name for item in self.session.get_inputs()]

    def _encode(self, text: str, limit: int = 256) -> list[int]:
        ids = [self.cls_id]
        for token in re.findall(r"[\w']+|[^\w\s]", text.lower()):
            ids.extend(_wordpiece(token, self.vocab))
            if len(ids) >= limit - 1:
                break
        ids.append(self.sep_id)
        return ids[:limit]

    def classify(self, text: str) -> dict[str, Any]:
        ids = self._encode(text)
        if len(ids) < 2:
            return {"score": 0.0, "labels": [], "backend": self.name}
        try:
            import numpy as np  # ships with onnxruntime
        except ImportError as exc:
            raise BackendUnavailable(
                "numpy is missing; install it with onnxruntime: pip install numpy onnxruntime"
            ) from exc

        length = len(ids)
        values = {
            "input_ids": np.array([ids], dtype=np.int64),
            "attention_mask": np.ones((1, length), dtype=np.int64),
            "token_type_ids": np.zeros((1, length), dtype=np.int64),
        }
        feeds = {name: values[name] for name in self.input_names if name in values}
        try:
            output = self.session.run(None, feeds)[0]
        except Exception as exc:
            raise BackendUnavailable(f"semantic model failed: {exc}") from exc
        flat = np.ravel(output).astype(float)
        if flat.size == 1:
            score = 1.0 / (1.0 + float(np.exp(-flat[0])))
        else:
            shifted = flat - flat.max()
            weights = np.exp(shifted)
            weights = weights / weights.sum()
            score = float(weights[1]) if weights.size > 1 else float(weights[0])
        return {
            "score": max(0.0, min(1.0, float(score))),
            "labels": [],
            "backend": self.name,
        }


def load_backend(model_path: str = "", url: str = "") -> Any:
    """Return a backend, or ``NullBackend`` when nothing was configured."""

    if model_path:
        return OnnxBackend(model_path)
    if url:
        return HttpBackend(url)
    return NullBackend()


def classifier(model_path: str = "", url: str = "") -> Any:
    """A callable ``text -> {score, labels, backend}`` for ``screen()``.

    Construction errors become a callable that raises ``BackendUnavailable``,
    so the record can report ``coverage.semantic = "not_checked"`` instead of
    silently treating an unusable backend as a clean scan.
    """

    if not model_path and not url:
        return None

    try:
        backend = load_backend(model_path, url)
    except BackendUnavailable as exc:
        # ``exc`` is unbound after the except block; keep the message.
        message = str(exc)

        def unavailable(_text: str) -> dict[str, Any]:
            raise BackendUnavailable(message)

        return unavailable

    def classify_chunked(text: str) -> dict[str, Any]:
        return check(text, backend)

    return classify_chunked


def check(text: str, backend: Any) -> dict[str, Any]:
    """Classify at most ``MAX_CHUNKS`` chunks and keep the strongest score.

    ``backend`` is a backend object or a plain ``text -> outcome`` callable, so
    a caller can hand in ``backend.classify`` and still get the budget.
    """

    value = str(text or "")
    classify = backend.classify if hasattr(backend, "classify") else backend
    name = getattr(backend, "name", getattr(classify, "__name__", "null"))
    if not value.strip():
        return {"score": 0.0, "labels": [], "backend": name, "truncated": False}
    budgets = min(MAX_CHUNKS, max(1, MAX_TOTAL_CHARS // MAX_CHUNK_CHARS))
    best: dict[str, Any] = {"score": 0.0, "labels": [], "backend": name}
    for index in range(budgets):
        chunk = value[index * MAX_CHUNK_CHARS : (index + 1) * MAX_CHUNK_CHARS]
        if not chunk.strip():
            break
        outcome = classify(chunk)
        if outcome["score"] > best["score"]:
            best = outcome
        labels = set(best["labels"])
        labels.update(outcome["labels"])
        best["labels"] = sorted(labels)
    best["truncated"] = len(value) > budgets * MAX_CHUNK_CHARS
    return best


def from_env() -> Any:
    return classifier(
        os.environ.get("WEB_FORAGER_SEMANTIC_MODEL", "").strip(),
        os.environ.get("WEB_FORAGER_SEMANTIC_URL", "").strip(),
    )
