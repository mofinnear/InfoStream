"""Small-supplement Hacker News connector."""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any
from urllib.request import Request, urlopen

from content_rules import contains_any, is_blocked


API = "https://hacker-news.firebaseio.com/v0"


def fetch_json(url: str) -> Any:
    request = Request(url, headers={"User-Agent": "InfoStream/1.0"})
    with urlopen(request, timeout=15) as response:
        return json.loads(response.read().decode("utf-8"))


def iso_time(timestamp: int | None) -> str:
    if not timestamp:
        return ""
    return datetime.fromtimestamp(int(timestamp), tz=timezone.utc).isoformat()


def tags_for(title: str, text: str = "") -> list[str]:
    value = f"{title} {text}".lower()
    tags = ["Hacker News", "论坛热帖"]
    if contains_any(value, ("ai", "llm", "language model", "agent", "openai", "anthropic", "gemini", "machine learning")):
        tags.append("AI")
    if contains_any(value, ("startup", "founder", "saas", "business", "product launch", "indie hacker")):
        tags.append("新生事物")
    if contains_any(value, ("design", "ui", "ux", "visual", "font", "photography", "image")):
        tags.extend(["美学", "视觉参考"])
    if contains_any(value, ("market", "stock", "bond", "yield", "finance", "economy", "bitcoin", "crypto")):
        tags.append("金融")
    if contains_any(value, ("security", "privacy", "browser", "database", "compiler", "linux", "cloud", "software", "programming", "github", "web")):
        tags.append("技术")
    if contains_any(value, ("science", "research", "space", "biology", "physics", "health")):
        tags.append("科学")
    return list(dict.fromkeys(tags))


def clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def make_item(raw: dict[str, Any], scan_date: str, config: dict[str, Any] | None = None) -> dict[str, Any] | None:
    if raw.get("type") != "story" or raw.get("dead") or raw.get("deleted"):
        return None
    title = clean_text(str(raw.get("title", "")))
    filters = (config or {}).get("filters", {})
    if not title or is_blocked(
        f"{title} {raw.get('text', '')}",
        "hackernews",
        block_terms=filters.get("block_terms"),
        source_terms=filters.get("source_terms"),
    ):
        return None
    story_id = int(raw.get("id", 0))
    url = str(raw.get("url") or f"https://news.ycombinator.com/item?id={story_id}")
    points = int(raw.get("score") or 0)
    comments = int(raw.get("descendants") or 0)
    text = clean_text(str(raw.get("text", "")))
    summary = (
        f"Hacker News 社区热门候选：{title}\n\n"
        "采集说明：来自论坛热帖榜/新帖榜；保留社区讨论热度作为线索，"
        "不把排名视为事实判断，具体内容以原帖和评论上下文为准。"
    )
    if text:
        summary += f"\n帖子摘录：{text[:500]}"
    return {
        "source": "论坛 · Hacker News · 热门/新帖",
        "author": str(raw.get("by", "")),
        "title": title[:140],
        "summary": summary,
        "url": url,
        "published_at": iso_time(raw.get("time")),
        "engagement": f"{points} points · {comments} comments",
        "tags": tags_for(title, text),
        "media": [],
        "verification_status": "论坛热帖线索；待核实原文",
        "origin": f"forum-hackernews:{scan_date}",
    }


def collect(config: dict[str, Any], since: str | None = None) -> list[dict[str, Any]]:
    settings = config.get("connectors", {}).get("hackernews", {})
    limit = max(1, int(settings.get("id_limit", 60)))
    max_items = max(0, int(settings.get("max_items", 3)))
    if max_items == 0:
        return []
    top_ids = fetch_json(f"{API}/topstories.json") or []
    new_ids = fetch_json(f"{API}/newstories.json") or []
    ids = list(dict.fromkeys([*top_ids[:limit], *new_ids[:limit]]))
    raw_items: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=min(32, max(1, len(ids)))) as pool:
        futures = [pool.submit(fetch_json, f"{API}/item/{story_id}.json") for story_id in ids]
        for future in as_completed(futures):
            try:
                item = future.result()
            except Exception:
                continue
            if isinstance(item, dict):
                raw_items.append(item)
    raw_items.sort(key=lambda item: (int(item.get("score") or 0), int(item.get("time") or 0)), reverse=True)
    scan_date = str(config.get("run", {}).get("date") or datetime.now(timezone.utc).date().isoformat())
    cutoff = None
    if since:
        try:
            cutoff = datetime.fromisoformat(since.replace("Z", "+00:00"))
            if cutoff.tzinfo is None:
                cutoff = cutoff.replace(tzinfo=timezone.utc)
        except ValueError:
            cutoff = None
    collected: list[dict[str, Any]] = []
    for raw in raw_items:
        published = datetime.fromtimestamp(int(raw.get("time") or 0), tz=timezone.utc)
        if cutoff and published < cutoff:
            continue
        item = make_item(raw, scan_date, config)
        if item:
            collected.append(item)
        if len(collected) >= max_items:
            break
    return collected
