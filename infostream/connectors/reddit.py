"""Reddit public-community connector."""

from __future__ import annotations

import html
import json
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any
from urllib.request import Request, urlopen

from content_rules import contains_any, is_blocked


def clean(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def iso_time(timestamp: object) -> str:
    if isinstance(timestamp, str) and "T" in timestamp:
        return timestamp
    try:
        return datetime.fromtimestamp(float(timestamp), tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OSError):
        return ""


def fetch_payload(url: str, user_agent: str) -> object:
    request = Request(url, headers={"User-Agent": user_agent, "Accept": "application/json"})
    with urlopen(request, timeout=20) as response:
        body = response.read().decode("utf-8", errors="ignore")
    if body.lstrip().startswith("<"):
        return ET.fromstring(body)
    return json.loads(body)


def read_subreddit(subreddit: str, limit: int, user_agent: str) -> list[dict[str, Any]]:
    json_url = f"https://www.reddit.com/r/{subreddit}/hot.json?limit={limit}&raw_json=1"
    try:
        payload = fetch_payload(json_url, user_agent)
        if isinstance(payload, dict):
            children = payload.get("data", {}).get("children", [])
            return [child.get("data", {}) for child in children if isinstance(child, dict)]
    except Exception:
        pass

    rss_url = f"https://www.reddit.com/r/{subreddit}/.rss?limit={limit}"
    try:
        payload = fetch_payload(rss_url, user_agent)
    except Exception:
        return []
    if not isinstance(payload, ET.Element):
        return []

    entries: list[dict[str, Any]] = []
    for entry in payload.findall("{http://www.w3.org/2005/Atom}entry"):
        def child(name: str) -> str:
            node = entry.find(f"{{http://www.w3.org/2005/Atom}}{name}")
            text = node.text if node is not None else ""
            return clean(html.unescape(re.sub(r"<[^>]+>", " ", text or "")))

        link = entry.find("{http://www.w3.org/2005/Atom}link")
        thumbnail = entry.find("thumbnail")
        entries.append({
            "title": child("title"),
            "permalink": link.attrib.get("href", "") if link is not None else "",
            "published_at": child("published"),
            "selftext": child("content"),
            "author": child("author"),
            "thumbnail": thumbnail.attrib.get("url", "") if thumbnail is not None else "",
            "score": 0,
            "num_comments": 0,
        })
    return entries


def tags_for(subreddit: str, title: str, body: str) -> list[str]:
    value = f"{subreddit} {title} {body}".lower()
    tags = ["Reddit", f"r/{subreddit}"]
    if contains_any(value, ("llm", "language model", "ai", "agent", "openai", "anthropic", "machine learning")):
        tags.append("AI")
    if contains_any(value, ("stable diffusion", "comfyui", "image", "illustration", "photo", "design", "visual")):
        tags.extend(["视觉参考", "美学"])
    if contains_any(value, ("startup", "side project", "saas", "launch", "product", "indie")):
        tags.append("新鲜事物")
    if contains_any(value, ("code", "programming", "developer", "software", "github", "open source")):
        tags.append("技术")
    if contains_any(value, ("market", "stock", "bond", "yield", "finance", "economy", "crypto")):
        tags.append("金融")
    return list(dict.fromkeys(tags))


def make_item(post: dict[str, Any], subreddit: str, scan_date: str, config: dict[str, Any] | None = None) -> dict[str, Any] | None:
    title = clean(post.get("title"))
    filters = (config or {}).get("filters", {})
    if not title or is_blocked(
        f"{title} {post.get('selftext', '')}",
        "reddit",
        block_terms=filters.get("block_terms"),
        source_terms=filters.get("source_terms"),
    ):
        return None
    permalink = clean(post.get("permalink"))
    if not permalink:
        return None
    if not permalink.startswith("http"):
        permalink = f"https://www.reddit.com{permalink}"
    body = clean(post.get("selftext"))
    score = int(post.get("score") or 0)
    comments = int(post.get("num_comments") or 0)
    thumbnail = clean(post.get("thumbnail"))
    media = [{"type": "image", "url": thumbnail, "alt": "Reddit 公开预览图"}] if thumbnail.startswith("http") and "redditstatic.com" not in thumbnail else []
    summary = (
        f"Reddit 社区候选：{title}\n\n"
        "采集说明：来自公开 subreddit 的热门/新帖流；保留社区讨论线索，"
        "具体事实、上下文和原始媒体以原帖为准。"
    )
    if body:
        summary += f"\n帖子摘录：{body[:600]}"
    return {
        "source": f"社区平台 · Reddit · r/{subreddit}",
        "author": clean(post.get("author")),
        "title": title[:140],
        "summary": summary,
        "url": permalink,
        "published_at": iso_time(post.get("published_at") or post.get("created_utc")),
        "engagement": f"{score} points · {comments} comments",
        "tags": tags_for(subreddit, title, body),
        "media": media,
        "verification_status": "Reddit 社区线索；待核实原帖",
        "origin": f"reddit-public:{scan_date}",
    }


def collect(config: dict[str, Any], since: str | None = None) -> list[dict[str, Any]]:
    settings = config.get("connectors", {}).get("reddit", {})
    agent = settings.get("user_agent", {})
    platform = str(agent.get("platform", "web")).strip()
    app_id = str(agent.get("app_id", "InfoStream")).strip()
    version = str(agent.get("version", "1.0")).strip()
    username = str(agent.get("username", "infostream-local-user")).strip().removeprefix("/u/").removeprefix("u/")
    user_agent = f"{platform}:{app_id}:{version} (by /u/{username})"
    subreddits = [str(value) for value in settings.get("subreddits", []) if str(value).strip()]
    per_subreddit = max(1, int(settings.get("per_subreddit", 20)))
    max_items = max(0, int(settings.get("max_items", 80)))
    if max_items == 0 or not subreddits:
        return []
    if not username or username.casefold() == "your_reddit_username":
        raise ValueError("请先在本机配置 connectors.reddit.user_agent.username，再启用 Reddit 采集")
    scan_date = str(config.get("run", {}).get("date") or datetime.now(timezone.utc).date().isoformat())

    collected: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=min(8, max(1, len(subreddits)))) as pool:
        futures = {pool.submit(read_subreddit, name, per_subreddit, user_agent): name for name in subreddits}
        for future in as_completed(futures):
            name = futures[future]
            try:
                posts = future.result()
            except Exception:
                continue
            for post in posts:
                item = make_item(post, name, scan_date, config)
                if item:
                    collected.append(item)

    def numeric_engagement(item: dict[str, Any]) -> tuple[int, int]:
        match = re.match(r"(\d+)\s+points(?:\s*[·.]\s*(\d+)\s+comments)?", str(item.get("engagement", "")))
        return (int(match.group(1)), int(match.group(2) or 0)) if match else (0, 0)

    collected.sort(key=numeric_engagement, reverse=True)
    if since:
        try:
            cutoff = datetime.fromisoformat(since.replace("Z", "+00:00"))
            if cutoff.tzinfo is None:
                cutoff = cutoff.replace(tzinfo=timezone.utc)
            collected = [
                item for item in collected
                if not item.get("published_at")
                or _published_datetime(str(item["published_at"])) >= cutoff
            ]
        except ValueError:
            pass
    return collected[:max_items]


def _published_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
