#!/usr/bin/env python3
"""Trace SZSE disclosure request construction in locally captured JavaScript.

Offline/static only: reads existing capture assets, does not execute JavaScript,
make network requests, or modify any collector.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INPUT = ROOT / "reports" / "szse_js_loader_chain" / "report.json"
DEFAULT_OUTPUT = ROOT / "reports" / "szse_disclosure_callchain"

# Search terms are evidence anchors, not assumptions about the final API.
MARKERS = (
    "disc_path", "/api/disc", "api/disc", "ShowReport/data",
    "CATALOGID", "channelCode", "channel_code",
    "/disclosure/notice/index.html", "/disclosure/listed/bulletinDetail",
    "listedAnnoun", "concatDisc",
)
REQUEST_MARKERS = (
    "$.ajax", "$.get(", "$.post(", "axios.", "XMLHttpRequest",
    "fetch(", ".open(", "url:", "url =",
)
MAX_HITS_PER_FILE = 120
CONTEXT_CHARS = 900


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_report_path(value: Path) -> Path:
    return value if value.is_absolute() else ROOT / value


def load_assets(report_path: Path) -> list[dict[str, Any]]:
    data = json.loads(report_path.read_text(encoding="utf-8"))
    assets: list[dict[str, Any]] = []
    seen: set[Path] = set()

    for item in data.get("assets", []):
        if item.get("status") != "ok" or not item.get("saved_file"):
            continue
        path = Path(item["saved_file"])
        if not path.is_absolute():
            path = ROOT / path
        path = path.resolve()
        if path.is_file() and path not in seen:
            seen.add(path)
            assets.append({"url": item.get("url", ""), "path": path})

    # Include already captured JavaScript files under the known asset directory.
    asset_dir = ROOT / "reports" / "szse_js_loader_chain" / "assets"
    if asset_dir.exists():
        for path in sorted(asset_dir.rglob("*.js")):
            path = path.resolve()
            if path.is_file() and path not in seen:
                seen.add(path)
                assets.append({"url": "local-asset-discovered", "path": path})

    return assets


def occurrences(text: str, terms: tuple[str, ...], limit: int) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    lower = text.lower()
    for term in terms:
        needle = term.lower()
        start = 0
        while len(found) < limit:
            pos = lower.find(needle, start)
            if pos < 0:
                break
            lo = max(0, pos - CONTEXT_CHARS)
            hi = min(len(text), pos + len(term) + CONTEXT_CHARS)
            snippet = text[lo:hi]
            found.append({
                "term": term,
                "offset": pos,
                "line": text.count("\n", 0, pos) + 1,
                "context_start_offset": lo,
                "context_end_offset": hi,
                "context": snippet,
            })
            start = pos + max(1, len(needle))
        if len(found) >= limit:
            break
    return found


def extract_paths(text: str) -> list[str]:
    pattern = re.compile(r"""['"]([^'"]{1,500})['"]""")
    values: list[str] = []
    seen: set[str] = set()
    for match in pattern.finditer(text):
        value = match.group(1)
        low = value.lower()
        if (
            ("/" in value or "?" in value)
            and any(key in low for key in (
                "disc", "showreport", "catalog", "notice", "bulletin",
                "api/", "json", "channel",
            ))
            and value not in seen
        ):
            seen.add(value)
            values.append(value)
            if len(values) >= 300:
                break
    return values


def inspect_asset(item: dict[str, Any]) -> dict[str, Any]:
    path: Path = item["path"]
    source = path.read_text(encoding="utf-8", errors="replace")
    marker_hits = occurrences(source, MARKERS, MAX_HITS_PER_FILE)
    request_hits = occurrences(source, REQUEST_MARKERS, MAX_HITS_PER_FILE)

    # Keep request snippets that are near disclosure-related terms. This is a
    # proximity aid only; it does not prove that a request belongs to notices.
    disclosure_request_contexts = []
    disclosure_offsets = [
        hit["offset"] for hit in marker_hits
        if hit["term"].lower() in {
            "disc_path", "/api/disc", "api/disc", "showreport/data",
            "catalogid", "channelcode", "channel_code",
            "/disclosure/notice/index.html",
            "/disclosure/listed/bulletindetail",
        }
    ]
    for hit in request_hits:
        if any(abs(hit["offset"] - offset) <= 5000 for offset in disclosure_offsets):
            disclosure_request_contexts.append(hit)

    return {
        "file": str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path),
        "source_url": item.get("url", ""),
        "bytes": path.stat().st_size,
        "sha256": sha256(path),
        "line_count": source.count("\n") + 1,
        "marker_hits": marker_hits,
        "request_call_hits": request_hits,
        "nearby_request_contexts": disclosure_request_contexts,
        "relevant_string_paths": extract_paths(source),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Offline static trace of SZSE disclosure JavaScript call sites."
    )
    parser.add_argument("--input-report", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--max-hits-per-file", type=int, default=MAX_HITS_PER_FILE)
    args = parser.parse_args()

    if args.max_hits_per_file < 1 or args.max_hits_per_file > 1000:
        parser.error("--max-hits-per-file must be between 1 and 1000")

    report_path = resolve_report_path(args.input_report)
    output_dir = resolve_report_path(args.output_dir)
    if not report_path.is_file():
        raise FileNotFoundError(f"Input capture report not found: {report_path}")

    global MAX_HITS_PER_FILE
    MAX_HITS_PER_FILE = args.max_hits_per_file

    assets = load_assets(report_path)
    results = [inspect_asset(item) for item in assets]

    summary = {
        "files_inspected": len(results),
        "files_with_disc_path": sum(
            any(h["term"].lower() in {"disc_path", "/api/disc", "api/disc"}
                for h in result["marker_hits"])
            for result in results
        ),
        "files_with_showreport_data": sum(
            any(h["term"].lower() == "showreport/data" for h in result["marker_hits"])
            for result in results
        ),
        "files_with_catalogid": sum(
            any(h["term"].lower() == "catalogid" for h in result["marker_hits"])
            for result in results
        ),
        "files_with_channel_code": sum(
            any(h["term"].lower() in {"channelcode", "channel_code"}
                for h in result["marker_hits"])
            for result in results
        ),
        "nearby_request_context_count": sum(
            len(result["nearby_request_contexts"]) for result in results
        ),
    }

    output = {
        "status": "completed",
        "mode": "offline_static_source_inspection",
        "javascript_execution": False,
        "network_requests": False,
        "existing_collectors_modified": False,
        "input_report": str(report_path),
        "summary": summary,
        "results": results,
        "interpretation_limits": [
            "A path literal is not proof that the current page requests that path.",
            "A nearby request function is a lead, not proof of call/data-flow linkage.",
            "The configured /api/disc prefix is not a confirmed complete endpoint.",
            "Static inspection cannot establish runtime values or dynamically generated parameters.",
        ],
    }

    output_dir.mkdir(parents=True, exist_ok=True)
    output_file = output_dir / "report.json"
    output_file.write_text(
        json.dumps(output, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print("=== SZSE DISCLOSURE REQUEST CALLCHAIN STATIC INSPECTION ===")
    print(f"Assets inspected: {summary['files_inspected']}")
    print(f"Files with /api/disc or disc_path: {summary['files_with_disc_path']}")
    print(f"Files with ShowReport/data: {summary['files_with_showreport_data']}")
    print(f"Files with CATALOGID: {summary['files_with_catalogid']}")
    print(f"Files with channelCode/channel_code: {summary['files_with_channel_code']}")
    print(f"Nearby request-call contexts: {summary['nearby_request_context_count']}")

    for result in results:
        if not (result["marker_hits"] or result["nearby_request_contexts"]):
            continue
        print(f"\n[FILE] {result['file']} ({result['bytes']} bytes)")
        for hit in result["marker_hits"]:
            print(
                f"\n  [MARKER] {hit['term']} "
                f"line={hit['line']} offset={hit['offset']}"
            )
            print(hit["context"])
        for hit in result["nearby_request_contexts"]:
            print(
                f"\n  [NEARBY REQUEST] {hit['term']} "
                f"line={hit['line']} offset={hit['offset']}"
            )
            print(hit["context"])
        for value in result["relevant_string_paths"]:
            print(f"  [STRING PATH] {value}")

    print("\nSUMMARY")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"REPORT: {output_file}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
