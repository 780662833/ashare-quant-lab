#!/usr/bin/env python3
"""Offline static audit of existing SZSE notice JavaScript evidence.

This is deliberately a text-only audit. It never downloads assets, executes
JavaScript, opens network connections, or edits collector code. Extracted
relationships are leads unless the source contains an explicit local call path.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SCAN_DIRS = (
    ROOT / "reports" / "szse_js_loader_chain" / "assets",
    ROOT / "reports" / "szse_notice_api_evidence",
)
ENDPOINT_RE = re.compile(r"""["'](/api/disc/[^"']+)["']""", re.I)
DISC_PATH_RE = re.compile(r"""disc_path\s*\+\s*["']([^"']+)["']""", re.I)
PARAM_RE = re.compile(r"""\b(stock|seDate|channelCode|pageSize|pageNum|plateCode|bigIndustryCode|bigCategoryId|smallCategoryId|searchKey|annType)\b""")
TERMS = (
    "DisclosureTable", "DisclosureQuery", "searchResultCommon",
    "refreshListContent", "ajaxRequest", "queryClickFun", "inputEnter",
    "historyUrl", "selfUrl", "dataUrl", "templateUrl", "hisFlag",
    "JSON.stringify", "listedNotice_disc",
)
CONTEXT = 900
MAX_HITS_PER_TERM = 30


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def excerpt(source: str, offset: int, width: int = CONTEXT) -> str:
    left = max(0, offset - width)
    right = min(len(source), offset + width)
    return source[left:right]


def scan_source(path: Path, root: Path) -> dict[str, Any]:
    raw = path.read_bytes()
    source = raw.decode("utf-8-sig", errors="replace")
    relative = str(path.resolve().relative_to(root)) if path.resolve().is_relative_to(root) else str(path)
    term_hits: dict[str, list[dict[str, Any]]] = {}
    for term in TERMS:
        hits = []
        start = 0
        while len(hits) < MAX_HITS_PER_TERM:
            pos = source.lower().find(term.lower(), start)
            if pos < 0:
                break
            hits.append({
                "line": source.count("\n", 0, pos) + 1,
                "offset": pos,
                "context": excerpt(source, pos),
            })
            start = pos + len(term)
        if hits:
            term_hits[term] = hits

    endpoint_hits = []
    for pattern, evidence_class in ((ENDPOINT_RE, "literal_endpoint_string"), (DISC_PATH_RE, "disc_path_relative_endpoint")):
        for match in pattern.finditer(source):
            suffix = match.group(1)
            candidate = suffix if suffix.startswith("/api/disc/") else "/api/disc" + (suffix if suffix.startswith("/") else "/" + suffix)
            endpoint_hits.append({
                "candidate_url": candidate,
                "source_expression": match.group(0),
                "line": source.count("\\n", 0, match.start()) + 1,
                "context": excerpt(source, match.start(), 500),
                "evidence_class": evidence_class,
            })

    parameter_hits: dict[str, list[dict[str, Any]]] = {}
    for match in PARAM_RE.finditer(source):
        key = match.group(1)
        bucket = parameter_hits.setdefault(key, [])
        if len(bucket) < 30:
            bucket.append({
                "line": source.count("\n", 0, match.start()) + 1,
                "context": excerpt(source, match.start(), 350),
            })

    return {
        "file": relative,
        "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "endpoint_hits": endpoint_hits,
        "parameter_hits": parameter_hits,
        "term_hits": term_hits,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Audit existing SZSE notice JS assets without network or JS execution."
    )
    parser.add_argument("--scan-dir", action="append", default=[],
                        help="Existing directory to scan; repeatable. Defaults to known SZSE evidence directories.")
    parser.add_argument("--source", action="append", default=[],
                        help="Existing JS file to include explicitly; repeatable.")
    parser.add_argument("--output-dir", type=Path,
                        default=ROOT / "reports" / "szse_notice_request_protocol_v2")
    args = parser.parse_args()

    scan_dirs = [Path(p).expanduser().resolve() for p in args.scan_dir] if args.scan_dir else list(DEFAULT_SCAN_DIRS)
    output_dir = args.output_dir.expanduser().resolve()
    files: set[Path] = set()
    scanned_dirs = []
    for directory in scan_dirs:
        scanned_dirs.append(str(directory))
        if directory.is_dir():
            files.update(p.resolve() for p in directory.rglob("*.js") if p.is_file())
    for raw_path in args.source:
        path = Path(raw_path).expanduser().resolve()
        if not path.is_file():
            parser.error(f"source file does not exist: {path}")
        if path.suffix.lower() not in {".js", ".mjs", ".cjs"}:
            parser.error(f"source is not a JavaScript file: {path}")
        files.add(path)
    if not files:
        parser.error("No existing JavaScript files found. Supply --scan-dir or --source.")

    results = [scan_source(path, ROOT) for path in sorted(files)]
    endpoints: dict[str, list[dict[str, Any]]] = {}
    parameters: dict[str, list[dict[str, Any]]] = {}
    for item in results:
        for hit in item["endpoint_hits"]:
            endpoints.setdefault(hit["candidate_url"], []).append({
                "file": item["file"], **hit
            })
        for key, hits in item["parameter_hits"].items():
            parameters.setdefault(key, []).extend([
                {"file": item["file"], **hit} for hit in hits
            ])

    endpoint_matrix = []
    for url, evidence in sorted(endpoints.items()):
        endpoint_matrix.append({
            "candidate_url": url,
            "static_evidence_count": len(evidence),
            "evidence": evidence,
            "method": "unresolved_by_literal_scan",
            "request_body": "unresolved_by_literal_scan",
            "runtime_verified": False,
        })

    parameter_mapping = {
        "parameters": [
            {
                "name": name,
                "occurrence_count": len(hits),
                "evidence": hits,
                "mapping_status": "candidate_only_context_requires_manual_call_chain_review",
            }
            for name, hits in sorted(parameters.items())
        ],
        "known_from_prior_report_not_reverified_by_this_script": [
            "stock", "seDate", "channelCode", "pageSize", "pageNum",
            "plateCode", "bigIndustryCode", "bigCategoryId",
            "smallCategoryId", "searchKey", "annType",
        ],
    }

    unresolved = [
        {
            "item": "DisclosureTable HTTP method selection",
            "reason": "A text match does not establish the active branch or runtime options object.",
        },
        {
            "item": "queryClickFun and inputEnter parameter propagation",
            "reason": "Requires manual tracing across function definitions and call sites.",
        },
        {
            "item": "detailinfo request parameters and response schema",
            "reason": "The prior evidence identified the static endpoint but did not provide an independent live response capture; this audit makes no request.",
        },
        {
            "item": "annList POST method and serialized body",
            "reason": "Keep the prior static-call-path conclusion separate from the recorded HTTP 200 probe unless the original capture explicitly records the method.",
        },
        {
            "item": "industry, plate, and announcement-category value mapping",
            "reason": "Parameter-name occurrences alone do not prove the UI-to-request value mapping.",
        },
        {
            "item": "runtime request headers, cookies, and server behavior",
            "reason": "Intentionally outside this offline static audit.",
        },
    ]

    report = {
        "status": "completed",
        "mode": "offline_static_text_audit",
        "files_scanned": len(results),
        "scan_directories": scanned_dirs,
        "javascript_executed": False,
        "network_requests_made": False,
        "assets_downloaded": False,
        "collectors_modified": False,
        "endpoint_candidate_count": len(endpoint_matrix),
        "parameter_name_count": len(parameter_mapping["parameters"]),
        "files": results,
        "limitations": [
            "Only existing JavaScript files under the selected directories and explicit source paths are read.",
            "No JavaScript parser, browser, HTTP client, or dynamic execution is used.",
            "String proximity is not proof of control flow, request method, payload shape, or runtime behavior.",
            "The script does not revalidate previously captured HTTP 200 responses.",
        ],
    }

    output_dir.mkdir(parents=True, exist_ok=True)
    outputs = {
        "report.json": report,
        "endpoint_matrix.json": {"endpoints": endpoint_matrix},
        "parameter_mapping.json": parameter_mapping,
        "unresolved_evidence.json": {"unresolved": unresolved},
    }
    for filename, payload in outputs.items():
        (output_dir / filename).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    print("=== SZSE NOTICE REQUEST PROTOCOL V2: OFFLINE STATIC AUDIT ===")
    print(f"files_scanned: {len(results)}")
    print(f"endpoint_candidates: {len(endpoint_matrix)}")
    print(f"parameter_names: {len(parameter_mapping['parameters'])}")
    print(f"unresolved_items: {len(unresolved)}")
    print(f"output_dir: {output_dir}")
    print("javascript_executed: false")
    print("network_requests_made: false")
    print("assets_downloaded: false")
    print("collectors_modified: false")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
