#!/usr/bin/env python3
"""Build a conservative, offline evidence report for SZSE notice API routes.

This tool only reads a locally saved JavaScript source file. It never executes
JavaScript, performs network requests, or changes any collector.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def line_number(source: str, offset: int) -> int:
    return source.count("\n", 0, offset) + 1


def find_evidence(source: str, patterns: dict[str, str], context: int) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for key, pattern in patterns.items():
        match = re.search(pattern, source, flags=re.IGNORECASE | re.DOTALL)
        if not match:
            found[key] = {"status": "not_found"}
            continue
        start = max(0, match.start() - context)
        end = min(len(source), match.end() + context)
        found[key] = {
            "status": "found",
            "line": line_number(source, match.start()),
            "matched_text": match.group(0),
            "context": source[start:end],
        }
    return found


def build_report(source_path: Path, prefix: str) -> dict[str, Any]:
    source = source_path.read_text(encoding="utf-8-sig", errors="replace")
    patterns = {
        "search_query_initialization": r".{0,180}searchQuery.{0,260}",
        "latest_list_detailinfo": r".{0,180}detailinfo.{0,260}",
        "history_list_annlist": r".{0,180}annList.{0,260}",
        "history_url_assignment": r"historyUrl\s*:\s*[^,;]{1,300}",
        "latest_url_assignment": r"selfUrl\s*:\s*[^,;]{1,300}",
        "channel_mapping": r"getChannelByCode\s*\([\s\S]{0,500}listedNotice_disc",
        "search_parameter_builder": r"function\s+searchResultCommon\s*\([\s\S]{0,5000}?return\s+s",
        "table_http_method_switch": r"flagObj\.hisFlag\s*\?\s*['\"]POST['\"]\s*:\s*['\"]GET['\"]",
        "history_json_body": r"JSON\.stringify\s*\(\s*a\s*\)",
        "default_paging": r"pageSize\s*:\s*50[\s\S]{0,100}?pageNum\s*:\s*1",
        "initial_ann_type": r"annType\s*:\s*['\"]szse['\"]",
    }
    evidence = find_evidence(source, patterns, context=500)

    # Keep endpoint classification separate from raw matches: a route is only
    # classified when the corresponding literal is present in the input.
    endpoint_specs = [
        ("searchQuery", "GET", "query-form initialization", "annType=szse"),
        ("detailinfo", "GET", "latest notice list", "default paging and plateCode are configured separately"),
        ("annList", "POST", "historical/filtered notice list", "JSON-stringified request body when hisFlag is true"),
    ]
    endpoints = []
    for route, method, purpose, parameter_note in endpoint_specs:
        hit = evidence[
            "search_query_initialization" if route == "searchQuery"
            else "latest_list_detailinfo" if route == "detailinfo"
            else "history_list_annlist"
        ]
        endpoints.append({
            "route": f"{prefix.rstrip('/')}/announcement/{route}",
            "method_from_static_call_path": method,
            "purpose": purpose,
            "parameter_note": parameter_note,
            "source_evidence_status": hit["status"],
            "source_line": hit.get("line"),
        })

    return {
        "status": "completed",
        "mode": "offline_static_source_analysis",
        "source_file": str(source_path),
        "source_sha256": sha256(source_path),
        "source_bytes": source_path.stat().st_size,
        "javascript_executed": False,
        "network_requests_made": False,
        "collectors_modified": False,
        "configured_prefix": prefix,
        "endpoints": endpoints,
        "evidence": evidence,
        "parameter_mapping_notes": {
            "searchQuery": ["annType=szse (initialization request only)"],
            "detailinfo": ["pageSize=50", "pageNum=1", "plateCode=szse (default latest-list state)"],
            "annList": [
                "stock: selected six-digit security code(s)",
                "searchKey: non-numeric code/name/title keyword(s)",
                "bigIndustryCode: industry filter",
                "plateCode or channelCode: depends on query mode",
                "channelCode includes listedNotice_disc for SZSE listed-company notices",
                "seDate: selected date range",
                "bigCategoryId or smallCategoryId: announcement category",
                "sustainable: optional flag",
                "pageSize=50 and pageNum=1 on a fresh query",
            ],
        },
        "interpretation_limits": [
            "This is static source evidence, not a captured runtime request.",
            "A route is not proof that the server currently accepts it.",
            "Actual headers, cookies, response schema, and parameter serialization require an authorized HAR or separately authorized live request.",
            "Parameter fields are conditional on selected filters and query mode; they are not all present in every request.",
            "The /api/disc prefix must be supported by the separately inspected site configuration; this script does not infer or validate it.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Build a read-only SZSE notice API evidence report from local JavaScript."
    )
    parser.add_argument("--source", required=True, type=Path, help="Path to the locally saved JavaScript source")
    parser.add_argument("--disc-prefix", default="/api/disc", help="Configured disclosure API prefix")
    parser.add_argument("--output", type=Path, default=Path("reports/szse_notice_api_evidence/report.json"))
    args = parser.parse_args()

    source_path = args.source.expanduser().resolve()
    output_path = args.output.expanduser().resolve()
    if not source_path.is_file():
        parser.error(f"source file does not exist: {source_path}")
    if not args.disc_prefix.startswith("/") or "://" in args.disc_prefix:
        parser.error("--disc-prefix must be a same-origin path such as /api/disc")

    report = build_report(source_path, args.disc_prefix)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print("=== SZSE NOTICE API STATIC EVIDENCE ===")
    print(f"source: {source_path}")
    print(f"sha256: {report['source_sha256']}")
    for endpoint in report["endpoints"]:
        print(
            f"{endpoint['method_from_static_call_path']} {endpoint['route']} "
            f"purpose={endpoint['purpose']} evidence={endpoint['source_evidence_status']}"
        )
    print(f"report: {output_path}")
    print("network_requests_made: false")
    print("javascript_executed: false")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
