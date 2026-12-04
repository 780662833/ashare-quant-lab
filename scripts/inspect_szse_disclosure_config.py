#!/usr/bin/env python3
"""Inspect locally captured SZSE disclosure configuration and loader source.

This is a static, offline inspection only. It does not make HTTP requests,
execute JavaScript, or modify any collector.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REPORT = ROOT / "reports" / "szse_js_loader_chain" / "report.json"
DEFAULT_OUTPUT = ROOT / "reports" / "szse_disclosure_config_inspection"

MARKERS = (
    "disc_path", "/api/disc", "channelCode", "channel_code",
    "disclosure", "listedAnnoun", "concatDisc", "jshref",
    "linkhref", "concatversion", "random="
)
PATH_RE = re.compile(
    r"""(?P<quote>['"])(?P<value>(?:/|https?://)[^'"]{1,300}?)(?P=quote)""",
    re.IGNORECASE,
)
ASSIGN_RE = re.compile(
    r"""(?P<lhs>[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*)\s*[:=]\s*(['"])(?P<rhs>[^'"]{1,500})(['"])"""
)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_assets(report_path: Path) -> list[dict[str, Any]]:
    data = json.loads(report_path.read_text(encoding="utf-8"))
    result = []
    for item in data.get("assets", []):
        if item.get("status") != "ok" or not item.get("saved_file"):
            continue
        p = ROOT / item["saved_file"]
        if p.is_file():
            result.append({"url": item.get("url", ""), "path": p})
    return result


def inspect_file(path: Path) -> dict[str, Any]:
    raw = path.read_text(encoding="utf-8", errors="replace")
    lines = raw.splitlines()
    hits = []
    for i, line in enumerate(lines, 1):
        low = line.lower()
        found = [m for m in MARKERS if m.lower() in low]
        if found:
            hits.append({
                "line": i,
                "markers": found,
                "text": line[:1800],
            })

    assignments = []
    for m in ASSIGN_RE.finditer(raw):
        lhs, rhs = m.group("lhs"), m.group("rhs")
        if any(x in (lhs + " " + rhs).lower() for x in
               ("disc", "api", "channel", "path", "url", "concat", "js")):
            assignments.append({"name": lhs, "value": rhs[:500]})

    paths = []
    seen = set()
    for m in PATH_RE.finditer(raw):
        value = m.group("value")
        if any(x in value.lower() for x in
               ("disc", "api", "js", "json", "channel", "notice")):
            if value not in seen:
                seen.add(value)
                paths.append(value)

    # Include adjacent source lines around the most useful configuration markers.
    context = []
    for i, line in enumerate(lines):
        if any(x in line.lower() for x in ("disc_path", "/api/disc", "channelcode")):
            lo, hi = max(0, i - 5), min(len(lines), i + 7)
            context.append({
                "start_line": lo + 1,
                "end_line": hi,
                "text": "\n".join(f"{n + 1}: {lines[n]}" for n in range(lo, hi)),
            })

    return {
        "file": str(path.relative_to(ROOT)),
        "bytes": path.stat().st_size,
        "sha256": sha256(path),
        "line_count": len(lines),
        "marker_hits": hits,
        "relevant_assignments": assignments[:300],
        "relevant_path_literals": paths[:300],
        "config_context": context,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()

    report_path = args.report if args.report.is_absolute() else ROOT / args.report
    output_dir = args.output_dir if args.output_dir.is_absolute() else ROOT / args.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)

    files = load_assets(report_path)
    # Also inspect the original captured inline scripts, if they are present.
    inline_dir = ROOT / "reports" / "szse_inline_script_loader"
    if inline_dir.exists():
        for p in sorted(inline_dir.rglob("*.js")):
            if p.is_file() and all(x["path"] != p for x in files):
                files.append({"url": "captured-inline-script", "path": p})

    results = []
    for item in files:
        result = inspect_file(item["path"])
        result["source_url"] = item["url"]
        results.append(result)

    # Highlight the three most relevant source files without assuming their contents.
    priority = []
    for result in results:
        name = Path(result["file"]).name.lower()
        if any(token in name for token in ("concatversion", "szsepath", "concatjs")):
            priority.append(result)

    output = {
        "status": "completed",
        "mode": "offline_static_analysis",
        "javascript_execution": False,
        "network_requests": False,
        "existing_collectors_modified": False,
        "input_report": str(report_path),
        "files_inspected": len(results),
        "priority_files": [x["file"] for x in priority],
        "results": results,
        "interpretation_limits": [
            "A configured path such as /api/disc is not proof of the final request URL.",
            "Static string matches do not prove runtime parameter values.",
            "No API or business endpoint was requested."
        ],
    }
    out = output_dir / "report.json"
    out.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=== SZSE DISCLOSURE CONFIG STATIC INSPECTION ===")
    print(f"Files inspected: {len(results)}")
    print(f"Priority files: {len(priority)}")
    for item in priority:
        print(f"\n[FILE] {item['file']} ({item['bytes']} bytes)")
        for hit in item["marker_hits"]:
            print(f"  line {hit['line']} markers={','.join(hit['markers'])}")
            print(f"    {hit['text'][:500]}")
        for ctx in item["config_context"]:
            print(f"  [CONFIG CONTEXT] lines {ctx['start_line']}-{ctx['end_line']}")
            print(ctx["text"])
        for value in item["relevant_path_literals"]:
            print(f"  [PATH] {value}")
    print("\nSUMMARY")
    print(json.dumps({
        "files_inspected": len(results),
        "priority_files": len(priority),
        "files_with_disc_path": sum(
            any("disc_path" in h["markers"] for h in x["marker_hits"])
            for x in results
        ),
        "files_with_channel_code": sum(
            any("channelCode" in h["markers"] or "channel_code" in h["markers"]
                for h in x["marker_hits"])
            for x in results
        ),
    }, ensure_ascii=False, indent=2))
    print(f"REPORT: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
