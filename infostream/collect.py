"""Unified candidate collection entry point for InfoStream connectors."""

from __future__ import annotations

import argparse
import importlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen

import app
from content_rules import is_blocked
from infostream.config import configured_path, load_config


CONNECTORS = {
    "rss": "infostream.connectors.rss",
    "hackernews": "infostream.connectors.hackernews",
    "reddit": "infostream.connectors.reddit",
    "markdown_pool": "infostream.connectors.markdown_pool",
}


def canonical_url(value: str) -> str:
    try:
        parsed = urlsplit(value.strip())
        query = [
            (key, item)
            for key, item in parse_qsl(parsed.query, keep_blank_values=True)
            if not key.casefold().startswith("utm_")
        ]
        return urlunsplit((parsed.scheme.casefold(), parsed.netloc.casefold(), parsed.path.rstrip("/"), urlencode(query), ""))
    except ValueError:
        return ""


def normalized_title(value: str) -> str:
    return re.sub(r"[^\w\u4e00-\u9fff]+", "", value.casefold())


def require_local_server(value: str) -> str:
    parsed = urlsplit(value)
    try:
        _ = parsed.port
    except ValueError as error:
        raise ValueError("导入目标端口无效") from error
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "localhost"}
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("导入目标必须是本机 InfoStream 地址（http://127.0.0.1:端口 或 http://localhost:端口）")
    return value.rstrip("/")


def _source_rule_key(connector: str) -> str:
    return connector if connector in {"rss", "reddit", "hackernews"} else "app"


def filter_and_dedupe(
    connector: str,
    candidates: list[dict[str, Any]],
    config: dict[str, Any],
    existing_urls: set[str],
    existing_titles: set[str],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    filters = config.get("filters", {})
    blocked_count = 0
    duplicate_count = 0
    seen_urls = set(existing_urls)
    seen_titles = set(existing_titles)
    results: list[dict[str, Any]] = []
    for candidate in candidates:
        item = app.normalise_item(candidate)
        source_key = _source_rule_key(connector)
        source_text = " ".join(
            [item["source"], item["title"], item["summary"], " ".join(item["tags"])]
        )
        if item["status"] == "blocked" or is_blocked(
            source_text,
            source_key,
            block_terms=filters.get("block_terms"),
            source_terms=filters.get("source_terms"),
        ):
            blocked_count += 1
            continue
        url_key = canonical_url(item["url"])
        title_key = normalized_title(item["title"])
        if (url_key and url_key in seen_urls) or (title_key and title_key in seen_titles):
            duplicate_count += 1
            continue
        if url_key:
            seen_urls.add(url_key)
        if title_key:
            seen_titles.add(title_key)
        results.append(item)
    return results, {"blocked": blocked_count, "duplicate": duplicate_count}


def existing_keys(database: Path) -> tuple[set[str], set[str]]:
    with app.connect(database) as db:
        rows = db.execute("SELECT url, title FROM items").fetchall()
    return (
        {canonical_url(str(row["url"])) for row in rows if row["url"]},
        {normalized_title(str(row["title"])) for row in rows if row["title"]},
    )


def import_batches(server: str, items: list[dict[str, Any]], batch_size: int = 100) -> int:
    imported = 0
    for start in range(0, len(items), batch_size):
        payload = json.dumps({"items": items[start : start + batch_size]}, ensure_ascii=False).encode("utf-8")
        request = Request(
            f"{server}/api/import",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(request, timeout=60) as response:
            result = json.loads(response.read().decode("utf-8"))
        imported += int(result.get("imported", 0))
    return imported


def collect_candidates(connector: str, config: dict[str, Any], since: str | None) -> list[dict[str, Any]]:
    module = importlib.import_module(CONNECTORS[connector])
    collect_function = getattr(module, "collect", None)
    if not callable(collect_function):
        raise RuntimeError(f"连接器 {connector} 没有实现 collect(config, since)")
    candidates = collect_function(config, since)
    return [item for item in candidates if isinstance(item, dict)]


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="通过可插拔来源连接器采集 InfoStream 候选")
    parser.add_argument("connector", choices=sorted(CONNECTORS))
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--db", type=Path, default=None)
    parser.add_argument("--server", default="http://127.0.0.1:8787")
    parser.add_argument("--since", default=None, help="只考虑此 ISO 日期/时间之后的信息")
    parser.add_argument("--date", default=None, help="覆盖本轮采集日期，格式 YYYY-MM-DD")
    parser.add_argument("--limit", "--target", "--max-items", type=int, default=None, dest="limit", help="覆盖连接器单轮候选数量上限")
    parser.add_argument("--source-limit", type=int, default=None, help="覆盖每个社区或来源的抓取数量")
    parser.add_argument("--input", type=Path, default=None, help="markdown_pool 可指定 Markdown 文件")
    parser.add_argument("--artifact", type=Path, default=None, help="覆盖本轮候选 JSON 文件位置")
    parser.add_argument("--dry-run", action="store_true", help="仅生成本地候选文件，不导入数据库")
    args = parser.parse_args(argv)

    try:
        server = require_local_server(args.server)
    except ValueError as error:
        parser.error(str(error))

    config = load_config(args.config, root=app.ROOT)
    app.set_app_config(config)
    if args.date:
        try:
            datetime.strptime(args.date, "%Y-%m-%d")
        except ValueError:
            parser.error("--date 必须是 YYYY-MM-DD")
        config.setdefault("run", {})["date"] = args.date
    if args.limit is not None:
        key = "target" if args.connector == "rss" else "max_items"
        config.setdefault("connectors", {}).setdefault(args.connector, {})[key] = max(0, args.limit)
    if args.source_limit is not None:
        key = "per_subreddit" if args.connector == "reddit" else "id_limit"
        if args.connector in {"reddit", "hackernews"}:
            config.setdefault("connectors", {}).setdefault(args.connector, {})[key] = max(1, args.source_limit)
    if args.input and args.connector == "markdown_pool":
        config.setdefault("paths", {})["candidate_dir"] = str(args.input.expanduser().resolve())
    database = args.db or configured_path(config, "database", root=app.ROOT)
    app.init_db(database)

    try:
        candidates = collect_candidates(args.connector, config, args.since)
    except (OSError, ValueError, URLError, HTTPError, TimeoutError) as error:
        raise SystemExit(f"采集失败：{error}") from error
    urls, titles = existing_keys(database)
    items, skipped = filter_and_dedupe(args.connector, candidates, config, urls, titles)

    scan_date = str(config.get("run", {}).get("date") or datetime.now(timezone.utc).date().isoformat())
    artifact = args.artifact or app.ROOT / "data" / "scans" / f"{scan_date}-{datetime.now().astimezone().strftime('%H%M%S')}-{args.connector}.json"
    artifact = artifact.expanduser().resolve()
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_text(
        json.dumps({"connector": args.connector, "since": args.since, "items": items}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    imported = 0 if args.dry_run else import_batches(server, items)
    print(json.dumps(
        {
            "connector": args.connector,
            "fetched": len(candidates),
            "ready": len(items),
            "imported": imported,
            "skipped": skipped,
            "dry_run": args.dry_run,
            "artifact": str(artifact),
        },
        ensure_ascii=False,
    ))


if __name__ == "__main__":
    main()
