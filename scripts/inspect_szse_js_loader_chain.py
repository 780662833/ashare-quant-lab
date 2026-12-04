#!/usr/bin/env python3
"""Inspect the SZSE disclosure page's same-origin JavaScript loading chain.

Static-resource diagnostic only: fetches discovered same-origin .js assets,
never executes JavaScript, never requests API/business endpoints, and does not
modify existing announcement collectors.

Run: python scripts/inspect_szse_js_loader_chain.py
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

PAGE_URL = "https://www.szse.cn/disclosure/listed/notice/index.html"
SEED_URLS = [
    "https://www.szse.cn/common/js/concatversion.js?random=",
    "https://www.szse.cn/common/js/first.js?random=",
    "https://www.szse.cn/common/js/toggleBig5.js",
    "https://www.szse.cn/modules/disclosure/js/concatDisc.js",
    "https://www.szse.cn/modules/disclosure/js/disclosure_common.js",
    "https://www.szse.cn/modules/disclosure/js/disclosure_query.js",
    "https://www.szse.cn/modules/disclosure/js/disclosure_table.js",
    "https://www.szse.cn/modules/disclosure/js/modules/listedAnnoun.js",
    "https://www.szse.cn/modules/disclosure/js/selectedtips.js",
    "https://www.szse.cn/modules/disclosure/js/selectexsearch.js",
    "https://www.szse.cn/szsePath.js?random=",
]
TARGETS = {
    "channel_code": ["channelCode", "channel_code"],
    "api_path_markers": ["disc_path", "/api/disc", "api/disc"],
    "dynamic_loader": ["createElement", "appendChild", "document.write", ".src", "setAttribute"],
    "webpack_loader": ["webpack", "publicPath", "chunk", "__webpack_require__"],
}
QUOTED_JS_RE = re.compile(
    r"""["']([^"'\\\s<>]{1,2000}?\.js(?:\?[^"'\\\s<>]*)?)["']""",
    re.IGNORECASE,
)
USER_AGENT = "Mozilla/5.0 (compatible; SZSEStaticJSInspector/1.0)"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def safe_asset_url(candidate: str, base_url: str, allowed_host: str) -> str | None:
    candidate = candidate.strip().strip("\"'")
    if not candidate or candidate.startswith(("data:", "javascript:", "#")):
        return None
    absolute = urljoin(base_url, candidate)
    parsed = urlparse(absolute)
    if parsed.scheme not in ("http", "https") or parsed.hostname != allowed_host:
        return None
    if not parsed.path.lower().endswith(".js") or parsed.username or parsed.password:
        return None
    return absolute


def fetch_bytes(url: str, timeout: int, max_bytes: int) -> tuple[bytes | None, dict[str, Any]]:
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    started = time.monotonic()
    try:
        with urlopen(request, timeout=timeout) as response:
            data = response.read(max_bytes + 1)
            info = {
                "status": "ok" if len(data) <= max_bytes else "skipped_too_large",
                "http_status": getattr(response, "status", None),
                "content_type": response.headers.get("Content-Type", ""),
                "elapsed_seconds": round(time.monotonic() - started, 3),
                "bytes": min(len(data), max_bytes + 1),
            }
            if len(data) > max_bytes:
                info["limit_bytes"] = max_bytes
                return None, info
            return data, info
    except HTTPError as exc:
        return None, {"status": "http_error", "http_status": exc.code, "error": str(exc)}
    except (URLError, TimeoutError, OSError) as exc:
        return None, {"status": "request_error", "error": f"{type(exc).__name__}: {exc}"}


def extract_candidates(text: str, current_url: str, allowed_host: str) -> list[str]:
    found = []
    for match in QUOTED_JS_RE.finditer(text):
        candidate = safe_asset_url(match.group(1), current_url, allowed_host)
        if candidate:
            found.append(candidate)
    return list(dict.fromkeys(found))


def collect_matches(text: str) -> dict[str, list[dict[str, Any]]]:
    results = {}
    for category, needles in TARGETS.items():
        hits = []
        for line_no, line in enumerate(text.splitlines(), start=1):
            matched = [needle for needle in needles if needle.lower() in line.lower()]
            if matched:
                hits.append({"line": line_no, "needles": matched, "context": line.strip()[:1200]})
        results[category] = hits
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", default="reports/szse_js_loader_chain")
    parser.add_argument("--max-assets", type=int, default=80)
    parser.add_argument("--max-asset-bytes", type=int, default=8 * 1024 * 1024)
    parser.add_argument("--timeout", type=int, default=25)
    args = parser.parse_args()
    if min(args.max_assets, args.max_asset_bytes, args.timeout) < 1:
        parser.error("all limits must be positive integers")

    allowed_host = urlparse(PAGE_URL).hostname or ""
    output_dir = Path(args.output_dir)
    assets_dir = output_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    queue = deque(SEED_URLS)
    queued = set(SEED_URLS)
    visited: set[str] = set()
    assets = []
    edges = []
    target_matches = []

    while queue and len(visited) < args.max_assets:
        url = queue.popleft()
        if url in visited:
            continue
        visited.add(url)
        data, fetch_info = fetch_bytes(url, args.timeout, args.max_asset_bytes)
        record = {"url": url, **fetch_info}
        if data is None:
            assets.append(record)
            print(f"[SKIP] {url} :: {fetch_info['status']}")
            continue

        digest = sha256(data)
        basename = Path(urlparse(url).path).name or "asset.js"
        saved_path = assets_dir / f"{digest[:16]}_{basename}"
        saved_path.write_bytes(data)
        record.update({"sha256": digest, "saved_file": str(saved_path)})
        assets.append(record)

        source = data.decode("utf-8", errors="replace")
        matches = collect_matches(source)
        hit_count = sum(len(rows) for rows in matches.values())
        if hit_count:
            target_matches.append({"url": url, "saved_file": str(saved_path), "matches": matches})

        children = extract_candidates(source, url, allowed_host)
        for child in children:
            edges.append({"from": url, "to": child})
            if child not in queued and child not in visited:
                queued.add(child)
                queue.append(child)
        print(f"[OK] {url} :: {len(data)} bytes :: new_js_refs={len(children)} :: target_hits={hit_count}")

    summary = {
        "seed_assets": len(SEED_URLS),
        "assets_attempted": len(visited),
        "assets_downloaded": sum(row.get("status") == "ok" for row in assets),
        "assets_failed_or_skipped": sum(row.get("status") != "ok" for row in assets),
        "dependency_edges": len(edges),
        "files_with_target_matches": len(target_matches),
        "channel_code_hits": sum(len(row["matches"]["channel_code"]) for row in target_matches),
        "api_path_marker_hits": sum(len(row["matches"]["api_path_markers"]) for row in target_matches),
        "remaining_queue": len(queue),
    }
    report = {
        "status": "completed" if not queue else "asset_limit_reached",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "page_url": PAGE_URL,
        "policy": {
            "same_origin_only": True,
            "allowed_host": allowed_host,
            "javascript_execution": False,
            "api_requests": False,
            "business_endpoint_requests": False,
            "existing_collectors_modified": False,
        },
        "limits": {
            "max_assets": args.max_assets,
            "max_asset_bytes": args.max_asset_bytes,
            "timeout_seconds": args.timeout,
        },
        "summary": summary,
        "assets": assets,
        "dependency_edges": edges,
        "target_matches": target_matches,
        "notes": [
            "A channelCode occurrence alone does not prove its definition or runtime value.",
            "Only complete same-origin .js references are fetched; computed paths require manual review.",
            "API/business endpoint strings are recorded as text matches and are never requested.",
        ],
    }
    report_path = output_dir / "report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== SUMMARY ===")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"\nREPORT: {report_path.resolve()}")
    print(f"ASSETS: {assets_dir.resolve()}")
    return 0 if summary["assets_downloaded"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
