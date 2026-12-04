#!/usr/bin/env python3
"""Scan existing local SZSE JavaScript captures for notice-control implementations.

Offline/static only: this script reads files already on disk. It does not fetch
assets, execute JavaScript, make HTTP requests, or modify collectors. Matches
are source leads; context proximity is not proof of runtime call/data flow.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SCAN_DIR = ROOT / "reports" / "szse_js_loader_chain" / "assets"
DEFAULT_OUTPUT = ROOT / "reports" / "szse_notice_asset_scan" / "report.json"
TERMS = (
    "DisclosureTable",
    "DisclosureQuery",
    "searchResultCommon",
    "refreshListContent",
    "getChannelByCode",
    "listedNotice_disc",
    "JSON.stringify",
    "ajaxRequest",
)
MAX_CONTEXTS_PER_TERM = 8
CONTEXT_CHARS = 700


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def scan_file(path: Path) -> dict[str, Any]:
    source = path.read_text(encoding="utf-8-sig", errors="replace")
    lower = source.lower()
    matches: dict[str, list[dict[str, Any]]] = {}
    for term in TERMS:
        positions: list[dict[str, Any]] = []
        start = 0
        needle = term.lower()
        while len(positions) < MAX_CONTEXTS_PER_TERM:
            offset = lower.find(needle, start)
            if offset < 0:
                break
            lo = max(0, offset - CONTEXT_CHARS)
            hi = min(len(source), offset + len(term) + CONTEXT_CHARS)
            positions.append({
                "offset": offset,
                "line": source.count("\n", 0, offset) + 1,
                "context": source[lo:hi],
            })
            start = offset + len(needle)
        if positions:
            matches[term] = positions

    try:
        display_path = str(path.resolve().relative_to(ROOT))
    except ValueError:
        display_path = str(path.resolve())

    return {
        "file": display_path,
        "bytes": path.stat().st_size,
        "sha256": sha256(path),
        "matches": matches,
        "matched_terms": list(matches),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Scan already-downloaded SZSE JavaScript assets for notice request implementation."
    )
    parser.add_argument(
        "--scan-dir", type=Path, default=DEFAULT_SCAN_DIR,
        help="Directory of previously downloaded JS assets; no downloading is performed",
    )
    parser.add_argument(
        "--source", action="append", default=[],
        help="Additional existing JS source file; may be supplied more than once",
    )
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()

    scan_dir = args.scan_dir.expanduser().resolve()
    output = args.output.expanduser().resolve()
    files: dict[Path, None] = {}

    if scan_dir.is_dir():
        for path in scan_dir.rglob("*.js"):
            if path.is_file():
                files[path.resolve()] = None

    for raw in args.source:
        path = Path(raw).expanduser().resolve()
        if not path.is_file():
            parser.error(f"source file does not exist: {path}")
        files[path] = None

    if not files:
        parser.error(
            f"no existing .js files found; scan directory does not exist or is empty: {scan_dir}"
        )

    results = [scan_file(path) for path in sorted(files)]
    term_file_counts = {
        term: sum(term in item["matched_terms"] for item in results)
        for term in TERMS
    }
    report = {
        "status": "completed",
        "mode": "offline_static_scan_of_existing_assets",
        "scan_directory": str(scan_dir),
        "files_scanned": len(results),
        "javascript_executed": False,
        "network_requests_made": False,
        "assets_downloaded": False,
        "collectors_modified": False,
        "term_file_counts": term_file_counts,
        "results": results,
        "interpretation_limits": [
            "Only files already present in the selected local directory or explicit source arguments are scanned.",
            "This script does not download missing SZSE assets.",
            "A string match or nearby code context is a lead, not proof of a complete call chain or runtime data flow.",
            "No live endpoint, request headers, cookies, response schema, or server acceptance is tested.",
        ],
    }

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print("=== SZSE EXISTING JS ASSET STATIC SCAN ===")
    print(f"files_scanned: {len(results)}")
    for term, count in term_file_counts.items():
        print(f"{term}: files={count}")
    for item in results:
        if item["matched_terms"]:
            print(f"\n[FILE] {item['file']} ({item['bytes']} bytes)")
            print("matches: " + ", ".join(item["matched_terms"]))
    print(f"report: {output}")
    print("assets_downloaded: false")
    print("network_requests_made: false")
    print("javascript_executed: false")
    print("collectors_modified: false")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
