#!/usr/bin/env python3
"""Collect a broad, preference-aware RSS/news candidate batch into InfoStream.

This is intentionally a collector, not a hard filter: it keeps a large pending
pool and labels source quality so the user can make the final decision in the UI.
It uses only public RSS/Atom feeds and Google News RSS search results; it does not
pretend to read a personalised X or Zhihu session.
"""

from __future__ import annotations

import html
import json
import re
import sqlite3
import sys
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

from content_rules import is_blocked
from infostream.config import load_config

ROOT = Path(__file__).resolve().parent
DEFAULT_DB = ROOT / "data" / "infostream-live.db"


def specs(config: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    if config is None:
        config = load_config(root=ROOT)
    configured_feeds = config.get("connectors", {}).get("rss", {}).get("feeds", [])
    return [dict(feed) for feed in configured_feeds if isinstance(feed, dict)]


def text_content(value: str) -> str:
    value = html.unescape(value or "")
    value = re.sub(r"<[^>]+>", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def child_text(node: ET.Element, names: tuple[str, ...]) -> str:
    for child in list(node):
        if local_name(child.tag) in names and child.text:
            return text_content(child.text)
    return ""


def atom_link(node: ET.Element) -> str:
    for child in list(node):
        if local_name(child.tag) == "link":
            href = child.attrib.get("href", "").strip()
            if href:
                return href
            if child.text:
                return child.text.strip()
    return ""


def parse_date(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    try:
        dt = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        dt = None
    if dt is None:
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def fetch_feed(spec: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]], str | None]:
    try:
        request = Request(spec["url"], headers={"User-Agent": "InfoStream/0.1 RSS reader"})
        with urlopen(request, timeout=15) as response:
            body = response.read(1_500_000)
        root = ET.fromstring(body)
    except Exception as error:  # network feeds are optional; one failure must not stop the batch
        return spec, [], f"{type(error).__name__}: {error}"

    entries: list[ET.Element] = []
    if local_name(root.tag) == "rss":
        for node in root.iter():
            if local_name(node.tag) == "item":
                entries.append(node)
    else:
        for node in root.iter():
            if local_name(node.tag) == "entry":
                entries.append(node)

    result: list[dict[str, Any]] = []
    for node in entries[: int(spec.get("limit", 50))]:
        title = child_text(node, ("title",))
        url = child_text(node, ("link",)) or atom_link(node)
        summary = child_text(node, ("description", "summary", "content"))
        author = child_text(node, ("creator", "author", "name"))
        published = child_text(node, ("pubdate", "published", "updated", "date"))
        if not title or not url:
            continue
        result.append({
            "title": title,
            "url": url,
            "summary": summary,
            "author": author,
            "published_at": parse_date(published),
        })
    return spec, result, None


def canonical_url(value: str) -> str:
    try:
        parsed = urlparse(value.strip())
        query = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if not k.lower().startswith("utm_") and k.lower() not in {"oc", "ved", "cvid"}]
        return urlunparse((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path.rstrip("/"), "", urlencode(query), "")).lower()
    except ValueError:
        return value.strip().lower()


def norm_title(value: str) -> str:
    value = re.sub(r"\s+", " ", text_content(value)).lower()
    value = re.sub(r"\s[-–—|]\s[^-–—|]+$", "", value)
    return re.sub(r"[^\w\u4e00-\u9fff]+", "", value)


def blocked(text: str, config: dict[str, Any] | None = None) -> bool:
    filters = config.get("filters", {}) if config else {}
    return is_blocked(
        text,
        "rss",
        block_terms=filters.get("block_terms"),
        source_terms=filters.get("source_terms"),
    )


def trim_summary(value: str, title: str) -> str:
    value = text_content(value)
    if len(value) > 700:
        value = value[:697].rstrip() + "..."
    if not value:
        value = "RSS/Atom条目未提供摘要，请打开原文查看。"
    return value


def build_item(
    spec: dict[str, Any],
    entry: dict[str, Any],
    scan_date: str,
    config: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    title = text_content(entry["title"])
    summary = trim_summary(entry.get("summary", ""), title)
    combined = f"{title} {summary}"
    if blocked(combined, config):
        return None
    kind = str(spec.get("kind", "rss"))
    if kind == "official":
        verification = "待复核：官方RSS/博客条目"
    elif kind == "arxiv":
        verification = "可追溯：arXiv RSS摘要，建议查看论文原文"
    elif kind == "community":
        verification = "待复核：社区RSS条目"
    elif kind == "aggregator":
        verification = "待复核：Google News公开聚合结果"
    else:
        verification = "待复核：公开RSS条目"
    tags = list(dict.fromkeys([str(tag) for tag in spec.get("tags", [])] + ["近7日候选", "待评分"]))
    detail = f"\n\n采集说明：{verification}；本轮先保留候选，由用户评分决定后续权重。"
    return {
        "source": spec["source"],
        "author": entry.get("author", ""),
        "title": title,
        "summary": summary + detail,
        "url": entry["url"].strip(),
        "published_at": entry.get("published_at", ""),
        "engagement": "RSS/公开聚合条目",
        "tags": tags,
        "verification_status": verification,
        "tone": "normal",
        "status": "pending",
        "origin": f"rss-scan:{scan_date}",
    }


def load_existing(db_path: Path) -> tuple[set[str], set[str]]:
    if not db_path.exists():
        return set(), set()
    with sqlite3.connect(db_path) as db:
        rows = db.execute("SELECT url, title FROM items").fetchall()
    return {canonical_url(str(url)) for url, _ in rows if url}, {norm_title(str(title)) for _, title in rows if title}


def import_batches(server: str, items: list[dict[str, Any]], batch_size: int = 100) -> list[int]:
    import urllib.request

    ids: list[int] = []
    for start in range(0, len(items), batch_size):
        batch = items[start : start + batch_size]
        payload = json.dumps({"items": batch}, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            f"{server.rstrip('/')}/api/import",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            result = json.loads(response.read().decode("utf-8"))
        ids.extend(int(value) for value in result.get("item_ids", []))
    return ids


def main() -> None:
    from infostream.collect import main as collect_main

    collect_main(["rss", *sys.argv[1:]])


if __name__ == "__main__":
    main()
