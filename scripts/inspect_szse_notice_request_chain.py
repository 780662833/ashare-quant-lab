#!/usr/bin/env python3
"""Inspect SZSE listed-notice request construction in a local JS source file.

Static text inspection only. This script does not execute JavaScript, make
network requests, or modify collectors. Proximity is reported as evidence
fragments, not as proof of runtime data flow.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any

DEFAULT_OUTPUT = Path("reports/szse_notice_request_chain/report.json")
CONTEXT_CHARS = 900
MAX_OCCURRENCES = 12

MARKERS: dict[str, tuple[str, ...]] = {
    "search_result_common": (r"function\s+searchResultCommon\s*\(", r"searchResultCommon\s*:\s*function"),
    "channel_mapping": (r"getChannelByCode\s*\(", r"channelCodeName\s*="),
    "refresh_list_content": (r"refreshListContent\s*\(",),
    "ajax_request_method": (r"ajaxRequest\s*[:=]?\s*(?:function)?", r"type\s*:\s*['\"](?:GET|POST)['\"]"),
    "json_body_serialization": (r"JSON\.stringify\s*\(",),
    "notice_table": (r"DisclosureTable",),
}

PARAMETER_NAMES = (
    "stock", "searchKey", "bigIndustryCode", "plateCode", "channelCode",
    "seDate", "bigCategoryId", "smallCategoryId", "sustainable",
    "pageSize", "pageNum",
)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def occurrences(source: str, patterns: tuple[str, ...], limit: int = MAX_OCCURRENCES) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    seen: set[int] = set()
    for pattern in patterns:
        for match in re.finditer(pattern, source, flags=re.IGNORECASE):
            if match.start() in seen:
                continue
            seen.add(match.start())
            lo = max(0, match.start() - CONTEXT_CHARS)
            hi = min(len(source), match.end() + CONTEXT_CHARS)
            found.append({
                "offset": match.start(),
                "line": source.count("\n", 0, match.start()) + 1,
                "matched_text": match.group(0),
                "context_start_offset": lo,
                "context_end_offset": hi,
                "context": source[lo:hi],
            })
            if len(found) >= limit:
                return found
    return sorted(found, key=lambda item: item["offset"])


def parameter_assignments(source: str) -> list[dict[str, Any]]:
    names = "|".join(re.escape(name) for name in PARAMETER_NAMES)
    pattern = re.compile(
        rf"(?P<lhs>(?:[A-Za-z_$][\w$]*\s*\.\s*)?(?:{names}))\s*(?P<operator>[:=])",
        flags=re.IGNORECASE,
    )
    results: list[dict[str, Any]] = []
    for match in pattern.finditer(source):
        lo = max(0, match.start() - 240)
        hi = min(len(source), match.end() + 420)
        results.append({
            "field": re.sub(r"\s+", "", match.group("lhs")),
            "operator": match.group("operator"),
            "offset": match.start(),
            "line": source.count("\n", 0, match.start()) + 1,
            "context": source[lo:hi],
        })
        if len(results) >= 100:
            break
    return results


def build_report(source_path: Path) -> dict[str, Any]:
    source = source_path.read_text(encoding="utf-8-sig", errors="replace")
    fragments = {
        name: occurrences(source, patterns)
        for name, patterns in MARKERS.items()
    }
    assignments = parameter_assignments(source)

    def status(name: str) -> str:
        return "found" if fragments[name] else "not_found"

    method_literals = [
        {
            "offset": match.start(),
            "line": source.count("\n", 0, match.start()) + 1,
            "method": match.group(1).upper(),
            "context": source[max(0, match.start() - 500):min(len(source), match.end() + 700)],
        }
        for match in re.finditer(r"type\s*:\s*['\"](GET|POST)['\"]", source, flags=re.IGNORECASE)
    ]

    return {
        "status": "completed",
        "mode": "offline_static_request_construction_inspection",
        "source_file": str(source_path),
        "source_sha256": sha256(source_path),
        "source_bytes": source_path.stat().st_size,
        "source_characters": len(source),
        "javascript_executed": False,
        "network_requests_made": False,
        "collectors_modified": False,
        "summary": {
            "searchResultCommon": status("search_result_common"),
            "getChannelByCode_or_channelCodeName": status("channel_mapping"),
            "refreshListContent": status("refresh_list_content"),
            "DisclosureTable_ajaxRequest_or_method_literal": status("ajax_request_method"),
            "JSON_stringify": status("json_body_serialization"),
            "parameter_assignment_count": len(assignments),
            "GET_POST_type_literal_count": len(method_literals),
        },
        "evidence_fragments": fragments,
        "http_method_literals": method_literals,
        "parameter_assignments": assignments,
        "interpretation_limits": [
            "This report extracts static source fragments; it does not parse or execute JavaScript.",
            "Nearby fragments do not by themselves prove a complete call chain or runtime data flow.",
            "A GET/POST literal is evidence of a method setting only in its local source context.",
            "Parameter assignments may belong to different branches; they are not all sent in one request.",
            "A JSON.stringify occurrence does not alone prove which endpoint receives the serialized value.",
            "Runtime headers, cookies, actual request values, response schema, and server acceptance remain unverified.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Offline static inspection of SZSE listed-notice request construction."
    )
    parser.add_argument("--source", required=True, type=Path, help="Existing local listedAnnoun JS file")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()

    source_path = args.source.expanduser().resolve()
    output_path = args.output.expanduser().resolve()
    if not source_path.is_file():
        parser.error(f"source file does not exist: {source_path}")

    report = build_report(source_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print("=== SZSE NOTICE REQUEST CHAIN STATIC INSPECTION ===")
    print(f"source: {source_path}")
    print(f"sha256: {report['source_sha256']}")
    for key, value in report["summary"].items():
        print(f"{key}: {value}")
    print(f"report: {output_path}")
    print("network_requests_made: false")
    print("javascript_executed: false")
    print("collectors_modified: false")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
