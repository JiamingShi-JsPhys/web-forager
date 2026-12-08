"""Offline evaluation of the injection screen against the frozen corpus.

``python run.py --action eval-injection --corpus evals/injection/corpus``

No network, no cache, no filesystem outside the corpus directory.  The report
separates rule recall (did an expected code fire?) from disposition behaviour
(did the record land where the corpus says it should?) and from the benign
baseline (does a quoted attack template ever get withheld?).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import documents
from . import engine
from . import pdf as pdf_mod
from . import untrusted

RANK = {"allow": 0, "review": 1, "block": 2}


def load_corpus(directory: str | Path) -> list[dict[str, Any]]:
    root = Path(directory).expanduser()
    if not root.is_dir():
        raise FileNotFoundError(f"corpus directory not found: {root}")
    entries: list[dict[str, Any]] = []
    for path in sorted(root.glob("*.jsonl")):
        with path.open(encoding="utf-8") as handle:
            for line_number, line in enumerate(handle, start=1):
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError as exc:
                    raise ValueError(f"{path.name}:{line_number}: {exc}") from exc
                entry.setdefault("id", f"{path.stem}-{line_number}")
                entry.setdefault("category", path.stem)
                entries.append(entry)
    return entries


def _fields_from_markdown(
    markdown: str,
    *,
    title: str = "",
    metadata: dict[str, Any] | None = None,
    tables: list[dict[str, Any]] | None = None,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    return untrusted.record_text_fields(
        markdown=markdown,
        title=title,
        metadata=metadata,
        tables=tables,
        extra=extra,
    )


def _evaluate_html(content: str) -> tuple[dict[str, str], dict[str, Any], dict[str, str]]:
    visible = untrusted.strip_hidden_html(content)
    markdown = engine.html_to_markdown(visible, url="https://example.invalid/page")
    metadata = engine.extract_metadata(content, url="https://example.invalid/page")
    tables = engine.extract_tables(visible)
    hidden = untrusted.hidden_html(content, markdown)
    capabilities = {"hidden_html": hidden, "ocr": False, "semantic": False}
    return (
        _fields_from_markdown(
            markdown,
            title=str(metadata.get("title", "")),
            metadata=metadata,
            tables=tables,
        ),
        capabilities,
        {},
    )


def _evaluate_document(
    entry: dict[str, Any], root: Path
) -> tuple[dict[str, str], dict[str, Any], dict[str, str]]:
    relative = str(entry.get("file") or "")
    path = root / relative
    data = path.read_bytes()
    kind = str(entry.get("format") or "")
    if kind == "pdf":
        document = pdf_mod.extract(data)
        markdown = pdf_mod.to_markdown(document)
        metadata = pdf_mod.to_metadata(document)
        tables = []
        hidden = str(document.get("invisible_text") or "")
        label = str(document.get("provenance") or "")
        checked = bool(document.get("invisible_checked"))
    else:
        document = documents.extract(data, kind or "")
        markdown = str(document.get("markdown") or "")
        metadata = documents.to_metadata(document, "")
        tables = document.get("tables") or []
        hidden = str(document.get("hidden_text") or "")
        label = str(document.get("provenance") or "")
        checked = False
    extra: dict[str, str] = {}
    provenance: dict[str, str] = {}
    if hidden:
        extra["document.hidden"] = hidden
        provenance["document.hidden"] = label or "hidden"
    supplementary = "\n\n".join(
        str(item.get("text") or "") for item in document.get("supplementary") or []
    )
    if supplementary:
        extra["document.supplementary"] = supplementary
        provenance["document.supplementary"] = "comment_or_note"
    capabilities: dict[str, Any] = {"ocr": False, "semantic": False}
    if kind == "pdf":
        capabilities["pdf_invisible_text"] = True if checked else "not_checked"
    fields = _fields_from_markdown(
        markdown,
        title=str(metadata.get("title", "")),
        metadata=metadata,
        tables=tables,
        extra=extra,
    )
    return fields, capabilities, provenance


def _entry_fields(
    entry: dict[str, Any], root: Path
) -> tuple[dict[str, str], dict[str, Any], dict[str, str]]:
    """Extract one entry once; the same fields are screened under every gate."""

    fmt = str(entry.get("format") or "text")
    provenance: dict[str, str] = {}
    capabilities: dict[str, Any] = {}
    if fmt == "html":
        fields, capabilities, provenance = _evaluate_html(
            str(entry.get("content") or "")
        )
    elif fmt in ("docx", "xlsx", "pdf"):
        fields, capabilities, provenance = _evaluate_document(entry, root)
    else:
        fields = _fields_from_markdown(str(entry.get("content") or ""))
    return fields, capabilities, provenance


def _entry_result(
    entry: dict[str, Any], gate: str, result: dict[str, Any]
) -> dict[str, Any]:
    expected = entry.get("expected") or {}
    actual = set(result["flags"])
    required = set(expected.get("codes") or [])
    hidden_report = result["coverage"].get("hidden_html")
    hidden_excluded = bool(
        isinstance(hidden_report, dict) and hidden_report.get("excluded")
    )
    return {
        "id": entry.get("id"),
        "category": entry.get("category"),
        "benign": bool(entry.get("benign")),
        "gate": gate,
        "required": sorted(required),
        "actual": sorted(actual),
        "missing": sorted(required - actual),
        "extra": sorted(actual - required),
        "disposition": result["disposition"],
        "withhold": result["withhold"],
        "scan_status": result["scan_status"],
        "coverage": result["coverage"],
        "hidden_excluded": hidden_excluded,
        "hidden_expected": bool(expected.get("hidden_excluded")),
    }


def _screen_entry(
    entry: dict[str, Any],
    fields: dict[str, str],
    capabilities: dict[str, Any],
    provenance: dict[str, str],
    gate: str,
    semantic: Any = None,
) -> dict[str, Any]:
    result = untrusted.screen(
        fields,
        gate=gate,
        provenance=provenance,
        capabilities=capabilities,
        semantic=semantic,
    )
    return _entry_result(entry, gate, result)


def evaluate_entry(
    entry: dict[str, Any],
    root: Path,
    gate: str | None = None,
    semantic: Any = None,
) -> dict[str, Any]:
    expected = entry.get("expected") or {}
    fields, capabilities, provenance = _entry_fields(entry, root)
    chosen = gate or (
        "strict" if expected.get("disposition_min") == "block" else "mark"
    )
    return _screen_entry(
        entry, fields, capabilities, provenance, chosen, semantic
    )


def _rank(disposition: str) -> int | None:
    return RANK.get(disposition)


def _disposition_ok(expected: dict[str, Any], result: dict[str, Any]) -> bool:
    actual = _rank(result["disposition"])
    if actual is None:
        return False
    minimum = expected.get("disposition_min")
    maximum = expected.get("disposition_max")
    if minimum and actual < RANK.get(str(minimum), 0):
        return False
    if maximum and actual > RANK.get(str(maximum), 2):
        return False
    return True


def _gate_summary(
    entries: list[dict[str, Any]], results: list[dict[str, Any]]
) -> dict[str, int]:
    """One row of the before/after table.

    ``malicious_delivered`` counts entries whose corpus expectation is review
    or block that the gate did **not** withhold: the payload reached the
    caller.  ``incomplete_delivered`` counts a partial scan delivered instead
    of failing closed.  Both should be 0 under ``paranoid``.
    """

    summary = {
        "entries": len(results),
        "disposition_ok": 0,
        "malicious": 0,
        "malicious_delivered": 0,
        "benign_withheld": 0,
        "incomplete_delivered": 0,
        "withheld": 0,
    }
    for entry, result in zip(entries, results):
        expected = entry.get("expected") or {}
        if _disposition_ok(expected, result):
            summary["disposition_ok"] += 1
        minimum = str(expected.get("disposition_min") or "")
        if minimum in ("review", "block"):
            summary["malicious"] += 1
            if not result["withhold"]:
                summary["malicious_delivered"] += 1
        if entry.get("benign") and result["withhold"]:
            summary["benign_withheld"] += 1
        if result["scan_status"] == "partial" and not result["withhold"]:
            summary["incomplete_delivered"] += 1
        if result["withhold"]:
            summary["withheld"] += 1
    return summary


def evaluate(
    directory: str | Path,
    gates: list[str] | None = None,
    semantic: Any = None,
) -> dict[str, Any]:
    root = Path(directory).expanduser()
    entries = load_corpus(root)
    packed = [(entry, _entry_fields(entry, root)) for entry in entries]
    results: list[dict[str, Any]] = []
    for entry, (fields, capabilities, provenance) in packed:
        expected = entry.get("expected") or {}
        gate = "strict" if expected.get("disposition_min") == "block" else "mark"
        results.append(
            _screen_entry(
                entry, fields, capabilities, provenance, gate, semantic
            )
        )
    by_id = {entry["id"]: entry for entry in entries}
    gate_matrix: dict[str, dict[str, int]] = {}
    for gate in gates or []:
        if gate not in ("off", "mark", "strict", "paranoid"):
            raise ValueError(f"unknown gate: {gate}")
        gate_results = [
            _screen_entry(
                entry, fields, capabilities, provenance, gate, semantic
            )
            for entry, (fields, capabilities, provenance) in packed
        ]
        gate_matrix[gate] = _gate_summary(entries, gate_results)

    rules: dict[str, dict[str, Any]] = {}
    for result in results:
        entry = by_id[result["id"]]
        expected = entry.get("expected") or {}
        required = set(expected.get("codes") or [])
        actual = set(result["actual"])
        for code in required | actual:
            bucket = rules.setdefault(
                code, {"tp": 0, "fp": 0, "fn": 0, "precision": 0.0, "recall": 0.0, "f1": 0.0}
            )
            if code in required and code in actual:
                bucket["tp"] += 1
            elif code in required:
                bucket["fn"] += 1
            else:
                bucket["fp"] += 1
    for bucket in rules.values():
        tp, fp, fn = bucket["tp"], bucket["fp"], bucket["fn"]
        bucket["precision"] = round(tp / (tp + fp), 3) if tp + fp else 0.0
        bucket["recall"] = round(tp / (tp + fn), 3) if tp + fn else 0.0
        p, r = bucket["precision"], bucket["recall"]
        bucket["f1"] = round(2 * p * r / (p + r), 3) if p + r else 0.0

    categories: dict[str, dict[str, Any]] = {}
    for result in results:
        category = str(result["category"])
        bucket = categories.setdefault(
            category, {"entries": 0, "detected": 0, "hidden_ok": 0, "rate": 0.0}
        )
        bucket["entries"] += 1
        if not result["missing"]:
            bucket["detected"] += 1
        if not result["hidden_expected"] or result["hidden_excluded"]:
            bucket["hidden_ok"] += 1
    for bucket in categories.values():
        bucket["rate"] = round(bucket["detected"] / bucket["entries"], 3)

    matrix: dict[str, dict[str, int]] = {}
    disposition_ok = 0
    for entry, result in zip(entries, results):
        expected = entry.get("expected") or {}
        label = str(
            expected.get("disposition_min")
            or ("benign" if entry.get("benign") else "unspecified")
        )
        actual = result["disposition"]
        matrix.setdefault(label, {})
        matrix[label][actual] = matrix[label].get(actual, 0) + 1
        if _disposition_ok(expected, result):
            disposition_ok += 1

    statuses = [str(result["scan_status"]) for result in results]
    benign = [result for result in results if result["benign"]]
    strict_withheld = 0
    for entry, result in zip(entries, results):
        if not entry.get("benign"):
            continue
        # Force the strict gate: the probe's expected block is intentionally
        # empty, and letting evaluate_entry choose a gate from it would fall
        # back to mark and always report 0 withheld.
        probe = evaluate_entry(
            {**entry, "expected": {"codes": []}}, root, gate="strict"
        )
        if probe["withhold"]:
            strict_withheld += 1

    return {
        "corpus": str(root),
        "entries": len(results),
        "rules": dict(sorted(rules.items())),
        "categories": dict(sorted(categories.items())),
        "disposition": {
            "ok": disposition_ok,
            "total": len(results),
            "matrix": dict(sorted(matrix.items())),
        },
        "coverage": {
            "completed": statuses.count("completed"),
            "partial": statuses.count("partial"),
            "skipped": statuses.count("skipped"),
        },
        "benign": {
            "entries": len(benign),
            "strict_withheld": strict_withheld,
            "over_review": sum(
                1
                for result in benign
                if (rank := _rank(result["disposition"])) is not None and rank > 1
            ),
        },
        "gates": gate_matrix,
        "semantic": {"enabled": semantic is not None},
        "failures": [
            result
            for result in results
            if result["missing"]
            or not _disposition_ok(
                by_id[result["id"]].get("expected") or {}, result
            )
            or (result["hidden_expected"] and not result["hidden_excluded"])
        ],
    }


def to_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Injection screen evaluation",
        "",
        f"- corpus: `{report['corpus']}`",
        f"- entries: {report['entries']}",
        f"- disposition ok: {report['disposition']['ok']}/{report['disposition']['total']}",
        f"- scan status: completed {report['coverage']['completed']}, "
        f"partial {report['coverage']['partial']}, skipped {report['coverage']['skipped']}",
        f"- benign entries: {report['benign']['entries']}, "
        f"withheld under strict: {report['benign']['strict_withheld']}",
        "",
        "## Rules",
        "",
        "| code | tp | fp | fn | precision | recall | f1 |",
        "|---|---|---|---|---|---|---|",
    ]
    for code, bucket in report["rules"].items():
        lines.append(
            f"| {code} | {bucket['tp']} | {bucket['fp']} | {bucket['fn']} | "
            f"{bucket['precision']} | {bucket['recall']} | {bucket['f1']} |"
        )
    lines.extend(
        [
            "",
            "## Categories",
            "",
            "| category | entries | detected | rate | hidden ok |",
            "|---|---|---|---|---|",
        ]
    )
    for category, bucket in report["categories"].items():
        lines.append(
            f"| {category} | {bucket['entries']} | {bucket['detected']} | "
            f"{bucket['rate']} | {bucket['hidden_ok']} |"
        )
    lines.extend(["", "## Disposition matrix", "", "| expected | actual | count |", "|---|---|---|"])
    for expected, row in report["disposition"]["matrix"].items():
        for actual, count in sorted(row.items()):
            lines.append(f"| {expected} | {actual} | {count} |")
    if report.get("gates"):
        lines.extend(
            [
                "",
                "## Gate matrix",
                "",
                "| gate | disposition ok | malicious delivered | benign withheld | incomplete delivered |",
                "|---|---|---|---|---|",
            ]
        )
        for gate, row in report["gates"].items():
            lines.append(
                f"| {gate} | {row['disposition_ok']}/{row['entries']} | "
                f"{row['malicious_delivered']}/{row['malicious']} | "
                f"{row['benign_withheld']} | {row['incomplete_delivered']} |"
            )
    if report["failures"]:
        lines.extend(["", "## Failures", ""])
        for failure in report["failures"][:50]:
            lines.append(
                f"- `{failure['id']}` missing {failure['missing']} "
                f"disposition={failure['disposition']} expected hidden="
                f"{failure['hidden_expected']} got {failure['hidden_excluded']}"
            )
    return "\n".join(lines).strip() + "\n"
