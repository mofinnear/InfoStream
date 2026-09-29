"""RSS/Atom source adapter. Network and parsing helpers remain testable in the legacy module."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from typing import Any

from collect_rss_batch import blocked, build_item, fetch_feed, norm_title, specs


def _since_timestamp(value: str | None, default_days: int) -> float:
    if value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.timestamp()
        except ValueError:
            pass
    return (datetime.now(timezone.utc) - timedelta(days=default_days)).timestamp()


def collect(config: dict[str, Any], since: str | None = None) -> list[dict[str, Any]]:
    rss_config = config.get("connectors", {}).get("rss", {})
    feed_specs = specs(config)
    fetched: list[tuple[dict[str, Any], dict[str, Any]]] = []
    with ThreadPoolExecutor(max_workers=min(12, max(1, len(feed_specs)))) as pool:
        futures = [pool.submit(fetch_feed, spec) for spec in feed_specs]
        for future in as_completed(futures):
            spec, entries, error = future.result()
            if error:
                continue
            fetched.extend((spec, entry) for entry in entries)

    cutoff = _since_timestamp(since, int(rss_config.get("max_age_days", 7)))
    scan_date = str(config.get("run", {}).get("date") or datetime.now().astimezone().date().isoformat())
    target = max(0, int(rss_config.get("target", 520)))
    if target == 0:
        return []
    candidates: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    for spec, entry in sorted(
        fetched,
        key=lambda pair: (str(pair[0].get("source", "")), str(pair[1].get("published_at", ""))),
        reverse=True,
    ):
        published = str(entry.get("published_at", ""))
        if published:
            try:
                published_at = datetime.fromisoformat(published.replace("Z", "+00:00"))
                if published_at.tzinfo is None:
                    published_at = published_at.replace(tzinfo=timezone.utc)
                if published_at.timestamp() < cutoff:
                    continue
            except ValueError:
                pass
        if blocked(f"{entry.get('title', '')} {entry.get('summary', '')}", config):
            continue
        key = norm_title(str(entry.get("title", "")))
        url = str(entry.get("url", "")).strip()
        if not url or not key or url in seen_urls or key in seen_titles:
            continue
        item = build_item(spec, entry, scan_date, config)
        if item is None:
            continue
        seen_urls.add(url)
        seen_titles.add(key)
        candidates.append(item)
        if len(candidates) >= target:
            break
    return candidates
