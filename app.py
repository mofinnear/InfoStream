#!/usr/bin/env python3
"""Local single-user information stream MVP.

No third-party packages are required. The app keeps collected items, user
feedback, media references, and explainable ranking weights in SQLite.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import mimetypes
import re
import sqlite3
import threading
from datetime import datetime, timezone
from html import unescape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse, urlsplit
from urllib.request import Request, urlopen

from import_candidate_pool import parse_pool
from content_rules import contains_any, contains_term, is_blocked
from infostream.config import configured_path, load_config, public_config as browser_config


ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
STATIC_DIR = ROOT / "static"
APP_CONFIG = load_config(root=ROOT)
DEFAULT_DB = configured_path(APP_CONFIG, "database", root=ROOT)
DEFAULT_FEEDBACK_LOG = configured_path(APP_CONFIG, "feedback_log", root=ROOT)
DEFAULT_CANDIDATE_DIR = configured_path(APP_CONFIG, "candidate_dir", root=ROOT)

STATUSES = {"pending", "keep", "discard", "watch", "merge", "blocked"}
USER_ACTIONS = {"keep", "discard", "watch", "merge", "score"}
WEIGHT_MODEL_VERSION = "3"
SOURCE_GROUPS = (
    ("platforms", "来源平台", "知乎、X、Reddit、Hacker News 等实际信息来源"),
)
SOURCE_GROUP_IDS = {group_id for group_id, _, _ in SOURCE_GROUPS}


def set_app_config(config: dict[str, Any]) -> None:
    global APP_CONFIG, DEFAULT_DB, DEFAULT_FEEDBACK_LOG, DEFAULT_CANDIDATE_DIR
    APP_CONFIG = config
    DEFAULT_DB = configured_path(config, "database", root=ROOT)
    DEFAULT_FEEDBACK_LOG = configured_path(config, "feedback_log", root=ROOT)
    DEFAULT_CANDIDATE_DIR = configured_path(config, "candidate_dir", root=ROOT)


def configured_categories() -> list[dict[str, Any]]:
    entries = [entry for entry in APP_CONFIG.get("categories", []) if isinstance(entry, dict) and entry.get("id")]
    return sorted(entries, key=lambda entry: int(entry.get("priority", 0)), reverse=True)


def configured_category_ids() -> set[str]:
    return {str(entry["id"]) for entry in configured_categories()}


def filter_options() -> tuple[dict[str, Any], dict[str, Any]]:
    filters = APP_CONFIG.get("filters", {})
    return filters.get("block_terms", {}), filters.get("source_terms", {})


def _effective_weight(weight: float, samples: int) -> float:
    """Shrink sparse feedback before it influences the next scan."""
    reliability = min(1.0, max(0.0, samples / 3.0))
    return round(weight * reliability, 3)


def _weight_entry(row: sqlite3.Row) -> dict[str, Any]:
    feature = str(row["feature"])
    kind, _, label = feature.partition(":")
    weight = float(row["weight"])
    samples = int(row["samples"])
    return {
        "feature": feature,
        "kind": kind or "other",
        "label": label or feature,
        "weight": round(weight, 3),
        "effective_weight": _effective_weight(weight, samples),
        "samples": samples,
        "updated_at": str(row["updated_at"]),
    }


def scan_policy(db_path: Path) -> dict[str, Any]:
    """Build the preference-aware brief that a collector should read first.

    Ranking weights are useful for collection only as soft signals. Fixed
    monitoring tracks and an exploration allocation prevent sparse feedback
    from turning into a blind spot.
    """
    with connect(db_path) as db:
        rows = db.execute(
            "SELECT feature, weight, samples, updated_at FROM weights "
            "ORDER BY ABS(weight) DESC, samples DESC LIMIT 100"
        ).fetchall()
        feedback_count = int(db.execute("SELECT COUNT(*) AS count FROM feedback").fetchone()["count"])

    entries = [_weight_entry(row) for row in rows]
    meaningful = [entry for entry in entries if abs(entry["effective_weight"]) >= 0.03]

    def by_kind(kind: str, positive: bool) -> list[dict[str, Any]]:
        selected = [entry for entry in meaningful if entry["kind"] == kind and (entry["effective_weight"] > 0 if positive else entry["effective_weight"] < 0)]
        selected.sort(key=lambda entry: entry["effective_weight"], reverse=positive)
        return selected[:8]

    positive = {
        "sources": by_kind("source", True),
        "categories": by_kind("category", True),
        "tags": by_kind("tag", True),
        "media": by_kind("media", True),
    }
    negative = {
        "sources": by_kind("source", False),
        "categories": by_kind("category", False),
        "tags": by_kind("tag", False),
        "media": by_kind("media", False),
    }

    focus_labels = [
        entry["label"]
        for key in ("categories", "tags", "sources")
        for entry in positive[key]
        if entry["effective_weight"] >= 0.08
    ]
    deprioritized_labels = [
        entry["label"]
        for key in ("categories", "tags", "sources")
        for entry in negative[key]
        if entry["effective_weight"] <= -0.08
    ]

    if focus_labels:
        focus_summary = f"优先增加：{'、'.join(dict.fromkeys(focus_labels[:8]))}。"
    else:
        focus_summary = "当前正向反馈样本不足，按固定监测项和开放式探索并行。"
    if deprioritized_labels:
        deprioritize_summary = f"适度降低：{'、'.join(dict.fromkeys(deprioritized_labels[:8]))}；仅降优先级，不硬过滤。"
    else:
        deprioritize_summary = "暂时没有形成稳定的降权方向。"

    scan_config = APP_CONFIG.get("scan", {})
    exploration = scan_config.get("exploration", {})
    return {
        "version": 1,
        "generated_at": now_iso(),
        "feedback_samples": feedback_count,
        "weight_count": len(entries),
        "learning": {
            "mode": "soft-guidance",
            "effective_weight": "原始权重 × min(样本数/3, 1)",
            "minimum_samples_for_full_influence": 3,
            "negative_weights_are_exclusion": False,
        },
        "focus": positive,
        "deprioritize": negative,
        "tracks": [dict(track) for track in scan_config.get("tracks", [])],
        "community_source_priorities": [dict(entry) for entry in scan_config.get("source_priorities", [])],
        "exploration": dict(exploration),
        "collection_rules": list(scan_config.get("collection_rules", [])),
        "summary": f"{focus_summary}{deprioritize_summary}",
    }


def canonical_platform(source: str) -> str:
    """Reduce a verbose source label to the platform shown in the sidebar."""
    raw = str(source or "").strip()
    parts = [part.strip() for part in re.split(r"\s*[·•|｜]\s*", raw) if part.strip()]
    mappings = APP_CONFIG.get("sources", {}).get("platform_aliases", [])
    for mapping in mappings:
        terms = mapping.get("aliases", [])
        label = str(mapping.get("canonical", ""))
        if label and any(
            contains_term(part, str(term))
            for part in parts
            for term in terms
        ):
            return label
    generic = {"社区平台", "论坛", "新闻媒体", "研究与开源", "金融与宏观", "官方与产品"}
    for part in parts:
        if part.casefold() not in generic:
            return part[:32]
    return raw[:32] if raw else "其他"


def classify_source(source: str) -> str:
    """All source entries share one platform dimension; topics belong to tags/categories."""
    return "platforms"


def classify_category(item: dict[str, Any]) -> str:
    """Return a lightweight, explainable topic category for navigation and ranking."""
    text = " ".join(
        [
            str(item.get("source", "")),
            str(item.get("title", "")),
            str(item.get("summary", "")),
            " ".join(str(tag) for tag in item.get("tags", [])),
        ]
    ).lower()
    for category in configured_categories():
        keywords = category.get("keywords", [])
        if contains_any(text, keywords):
            return str(category["id"])
    return "other"


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def json_text(value: Any, default: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return json.dumps(default, ensure_ascii=False)


def connect(db_path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def init_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with connect(db_path) as db:
        has_existing_schema = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='items'"
        ).fetchone() is not None
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source TEXT NOT NULL,
                author TEXT DEFAULT '',
                title TEXT NOT NULL,
                summary TEXT DEFAULT '',
                url TEXT DEFAULT '',
                published_at TEXT DEFAULT '',
                collected_at TEXT NOT NULL,
                engagement TEXT DEFAULT '',
                tags_json TEXT NOT NULL DEFAULT '[]',
                media_json TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL DEFAULT 'pending',
                score INTEGER,
                user_reason TEXT DEFAULT '',
                verification_status TEXT DEFAULT '待核实',
                ranking_explanation TEXT DEFAULT '',
                interpretation_json TEXT NOT NULL DEFAULT '',
                tone TEXT NOT NULL DEFAULT 'normal',
                origin TEXT NOT NULL DEFAULT 'manual',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_items_status ON items(status);
            CREATE INDEX IF NOT EXISTS idx_items_source ON items(source);
            CREATE INDEX IF NOT EXISTS idx_items_published ON items(published_at);

            CREATE TABLE IF NOT EXISTS feedback (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
                action TEXT NOT NULL,
                score INTEGER,
                reason TEXT DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_feedback_item_latest ON feedback(item_id, id);

            CREATE TABLE IF NOT EXISTS weights (
                feature TEXT PRIMARY KEY,
                weight REAL NOT NULL DEFAULT 0,
                raw_weight REAL NOT NULL DEFAULT 0,
                samples INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS item_feature_feedback (
                item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
                feature TEXT NOT NULL,
                signal REAL NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (item_id, feature)
            );

            CREATE INDEX IF NOT EXISTS idx_item_feature_feedback_feature
                ON item_feature_feedback(feature);

            CREATE TABLE IF NOT EXISTS app_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        # Existing local databases need a one-time migration for cached readings.
        columns = {str(row["name"]) for row in db.execute("PRAGMA table_info(items)").fetchall()}
        if "interpretation_json" not in columns:
            db.execute("ALTER TABLE items ADD COLUMN interpretation_json TEXT NOT NULL DEFAULT ''")
        weight_columns = {str(row["name"]) for row in db.execute("PRAGMA table_info(weights)").fetchall()}
        if "raw_weight" not in weight_columns:
            db.execute("ALTER TABLE weights ADD COLUMN raw_weight REAL NOT NULL DEFAULT 0")

        # A genuinely new database starts on the current model. Existing data
        # is left untouched until the user explicitly runs the backed-up migration.
        if not has_existing_schema:
            db.execute(
                "INSERT INTO app_meta(key, value) VALUES ('weight_model_version', ?) "
                "ON CONFLICT(key) DO NOTHING",
                (WEIGHT_MODEL_VERSION,),
            )


def parse_json_field(value: str, fallback: Any) -> Any:
    try:
        parsed = json.loads(value or "")
        return parsed
    except (TypeError, ValueError, json.JSONDecodeError):
        return fallback


def safe_http_url(value: object) -> str:
    """Keep only absolute HTTP(S) URLs suitable for links and media."""
    candidate = str(value or "").strip()
    if not candidate or any(char.isspace() or ord(char) < 32 for char in candidate):
        return ""
    try:
        parsed = urlsplit(candidate)
        _ = parsed.port
    except ValueError:
        return ""
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return ""
    if parsed.username is not None or parsed.password is not None:
        return ""
    return candidate


def normalise_media(media: Any) -> list[dict[str, Any]]:
    if not isinstance(media, list):
        return []
    result: list[dict[str, Any]] = []
    for entry in media:
        if isinstance(entry, str):
            url = safe_http_url(entry)
            if url:
                result.append({"type": "image", "url": url, "alt": ""})
        elif isinstance(entry, dict) and entry.get("url"):
            url = safe_http_url(entry.get("url"))
            if not url:
                continue
            result.append(
                {
                    "type": str(entry.get("type", "image")),
                    "url": url,
                    "thumbnail": safe_http_url(entry.get("thumbnail", "")),
                    "alt": str(entry.get("alt", "")),
                }
            )
    return result


def is_x_media_page_url(value: str) -> bool:
    """Return whether value points to an X/Twitter post's photo page, not an image file."""
    try:
        parsed = urlparse(str(value or "").strip())
    except ValueError:
        return False
    hostname = (parsed.hostname or "").lower().removeprefix("www.")
    return hostname in {"x.com", "twitter.com"} and re.search(r"/status/\d+/photo/\d+", parsed.path, re.I) is not None


def normalise_x_image_url(value: str) -> str:
    """Normalise an image URL extracted from X to a reasonably large rendition."""
    candidate = unescape(str(value or "").strip()).replace("\\u0026", "&").replace("\\/", "/")
    if candidate.startswith("//"):
        candidate = f"https:{candidate}"
    try:
        hostname = (urlparse(candidate).hostname or "").lower()
    except ValueError:
        return ""
    path = urlparse(candidate).path
    if hostname != "pbs.twimg.com" or not path.startswith("/media/"):
        return ""
    return re.sub(r"([?&]name=)(?:small|medium|thumb|\d+x\d+)(?=&|$)", r"\1large", candidate, flags=re.I)


def resolve_x_media_page(value: str) -> str:
    """Resolve an X photo page into its public pbs.twimg.com image URL.

    X exposes the image URL in the public page metadata. We keep the original
    post URL as the clickable source and cache the resolved URL as thumbnail.
    """
    source_url = str(value or "").strip()
    if not is_x_media_page_url(source_url):
        return ""
    request = Request(
        source_url,
        headers={
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/136 Safari/537.36",
            "Accept-Language": "en-US,en;q=0.8",
        },
    )
    try:
        with urlopen(request, timeout=12) as response:
            document = response.read(5_000_000).decode("utf-8", errors="ignore")
    except (OSError, ValueError):
        return ""

    document = unescape(document).replace("\\u0026", "&").replace("\\/", "/")
    candidates = [
        match.group(0)
        for match in re.finditer(r"https?://pbs\.twimg\.com/media/[^\"'<>\\\s]+", document, re.I)
    ]
    normalised = [normalise_x_image_url(candidate) for candidate in candidates]
    normalised = list(dict.fromkeys(candidate for candidate in normalised if candidate))
    if not normalised:
        return ""
    photo_match = re.search(r"/status/\d+/photo/(\d+)", urlparse(source_url).path, re.I)
    photo_number = int(photo_match.group(1)) if photo_match else 1
    if photo_number < 1 or photo_number > len(normalised):
        return ""
    return normalised[photo_number - 1]


def x_media_resolution_enabled(config: dict[str, Any] | None = None) -> bool:
    selected = APP_CONFIG if config is None else config
    return bool(selected.get("connectors", {}).get("x", {}).get("resolve_media", False))


def merge_media_cache(previous: Any, current: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep already-resolved thumbnails when a duplicate item is imported again."""
    if not isinstance(previous, list):
        return current
    cached_by_url = {
        str(entry.get("url")): str(entry.get("thumbnail", ""))
        for entry in previous
        if isinstance(entry, dict) and entry.get("url") and entry.get("thumbnail")
    }
    for entry in current:
        if not isinstance(entry, dict) or entry.get("thumbnail"):
            continue
        cached = cached_by_url.get(str(entry.get("url", "")))
        if cached:
            entry["thumbnail"] = cached
    return current


def normalise_item(raw: dict[str, Any]) -> dict[str, Any]:
    tags = raw.get("tags", raw.get("labels", []))
    if isinstance(tags, str):
        tags = [part.strip() for part in tags.replace("，", ",").split(",") if part.strip()]
    if not isinstance(tags, list):
        tags = []
    status = str(raw.get("status", "pending"))
    if status not in STATUSES:
        status = "pending"
    tone = str(raw.get("tone", raw.get("harmony", "normal")))
    if tone not in {"normal", "sensitive", "blocked"}:
        tone = "normal"
    item = {
        "source": str(raw.get("source", "未分类")),
        "author": str(raw.get("author", "")),
        "title": str(raw.get("title", "未命名条目")).strip() or "未命名条目",
        "summary": str(raw.get("summary", raw.get("body_summary", ""))),
        "url": safe_http_url(raw.get("url", raw.get("original_url", ""))),
        "published_at": str(raw.get("published_at", raw.get("time", ""))),
        "engagement": str(raw.get("engagement", raw.get("metrics", ""))),
        "tags": [str(tag) for tag in tags if str(tag).strip()],
        "media": normalise_media(raw.get("media", raw.get("media_items", []))),
        "status": status,
        "score": raw.get("score") if isinstance(raw.get("score"), int) else None,
        "user_reason": str(raw.get("user_reason", raw.get("reason", ""))),
        "verification_status": str(raw.get("verification_status", "待核实")),
        "tone": tone,
        "origin": str(raw.get("origin", "import")),
    }
    search_text = " ".join(
        [item["source"], item["title"], item["summary"], " ".join(item["tags"])]
    ).lower()
    common_terms, source_terms = filter_options()
    if is_blocked(search_text, "app", block_terms=common_terms, source_terms=source_terms):
        item["status"] = "blocked"
        item["tone"] = "blocked"
        item["verification_status"] = "按和谐度偏好拦截"
    return item


def row_to_item(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["tags"] = parse_json_field(item.pop("tags_json", "[]"), [])
    item["media"] = parse_json_field(item.pop("media_json", "[]"), [])
    item["interpretation"] = parse_json_field(item.pop("interpretation_json", ""), None)
    item["source_group"] = classify_source(item.get("source", ""))
    item["source_platform"] = canonical_platform(item.get("source", ""))
    item["category"] = classify_category(item)
    return item


def feature_keys(item: dict[str, Any]) -> list[str]:
    features = [f"source:{canonical_platform(item.get('source', '未分类'))}"]
    features.append(f"category:{classify_category(item)}")
    for tag in item.get("tags", []):
        features.append(f"tag:{tag}")
    media = item.get("media", [])
    media_types = {str(entry.get("type", "image")) for entry in media if isinstance(entry, dict)}
    for media_type in media_types:
        features.append(f"media:{media_type}")
    if item.get("tone") == "sensitive":
        features.append("tone:sensitive")
    return features


def feedback_signal(action: str, score: int | None) -> float:
    """Use explicit disposition actions first; score-only feedback uses the score."""
    action_signals = {"keep": 1.0, "merge": 0.75, "watch": 0.25, "discard": -1.0}
    if action in action_signals:
        return action_signals[action]
    if action == "score" and type(score) is int and 0 <= score <= 5:
        return (score - 2.5) / 2.5
    return 0.0


def rebuild_weights_from_feedback(db: sqlite3.Connection) -> None:
    """Rebuild weights and per-item contributions from each item's latest feedback."""
    latest_rows = db.execute(
        """
        SELECT items.*, feedback.action AS latest_action, feedback.score AS latest_score
        FROM items
        JOIN feedback ON feedback.id = (
            SELECT MAX(latest.id) FROM feedback AS latest WHERE latest.item_id = items.id
        )
        """
    ).fetchall()
    totals: dict[str, list[float | int]] = {}
    contributions: list[tuple[int, str, float, str]] = []
    updated = now_iso()
    for row in latest_rows:
        item = row_to_item(row)
        signal = feedback_signal(str(row["latest_action"]), row["latest_score"])
        for feature in sorted(set(feature_keys(item))):
            aggregate = totals.setdefault(feature, [0.0, 0])
            aggregate[0] = float(aggregate[0]) + signal * 0.12
            aggregate[1] = int(aggregate[1]) + 1
            contributions.append((int(row["id"]), feature, signal, updated))

    db.execute("DELETE FROM item_feature_feedback")
    db.execute("DELETE FROM weights")
    db.executemany(
        "INSERT INTO weights(feature, weight, raw_weight, samples, updated_at) VALUES (?, ?, ?, ?, ?)",
        [
            (
                feature,
                max(-2.5, min(2.5, float(weight))),
                float(weight),
                int(samples),
                updated,
            )
            for feature, (weight, samples) in totals.items()
        ],
    )
    db.executemany(
        "INSERT INTO item_feature_feedback(item_id, feature, signal, updated_at) VALUES (?, ?, ?, ?)",
        contributions,
    )


def weight_model_ready(db: sqlite3.Connection) -> bool:
    row = db.execute("SELECT value FROM app_meta WHERE key='weight_model_version'").fetchone()
    return bool(row and str(row["value"]) == WEIGHT_MODEL_VERSION)


def apply_feedback_delta(
    db: sqlite3.Connection,
    item: dict[str, Any],
    action: str,
    score: int | None,
) -> None:
    """Replace one item's contribution without counting repeat ratings twice."""
    item_id = int(item["id"])
    new_signal = feedback_signal(action, score)
    new_features = set(feature_keys(item))
    old_rows = db.execute(
        "SELECT feature, signal FROM item_feature_feedback WHERE item_id=?",
        (item_id,),
    ).fetchall()
    old_signals = {str(row["feature"]): float(row["signal"]) for row in old_rows}
    updated = now_iso()

    for feature in old_signals.keys() | new_features:
        was_present = feature in old_signals
        is_present = feature in new_features
        old_signal = old_signals.get(feature, 0.0)
        next_signal = new_signal if is_present else 0.0
        weight_row = db.execute(
            "SELECT raw_weight, samples FROM weights WHERE feature=?",
            (feature,),
        ).fetchone()
        old_weight = float(weight_row["raw_weight"]) if weight_row else 0.0
        old_samples = int(weight_row["samples"]) if weight_row else 0
        raw_weight = old_weight + (next_signal - old_signal) * 0.12
        samples = max(0, old_samples + int(is_present) - int(was_present))

        if samples == 0:
            db.execute("DELETE FROM weights WHERE feature=?", (feature,))
        else:
            db.execute(
                """
                INSERT INTO weights(feature, weight, raw_weight, samples, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(feature) DO UPDATE SET
                    weight=excluded.weight,
                    raw_weight=excluded.raw_weight,
                    samples=excluded.samples,
                    updated_at=excluded.updated_at
                """,
                (feature, max(-2.5, min(2.5, raw_weight)), raw_weight, samples, updated),
            )

    for feature in old_signals.keys() - new_features:
        db.execute(
            "DELETE FROM item_feature_feedback WHERE item_id=? AND feature=?",
            (item_id, feature),
        )
    for feature in new_features:
        db.execute(
            """
            INSERT INTO item_feature_feedback(item_id, feature, signal, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(item_id, feature) DO UPDATE SET
                signal=excluded.signal, updated_at=excluded.updated_at
            """,
            (item_id, feature, new_signal, updated),
        )


def load_weights(db: sqlite3.Connection) -> dict[str, float]:
    rows = db.execute("SELECT feature, weight FROM weights").fetchall()
    return {str(row["feature"]): float(row["weight"]) for row in rows}


def parse_date(value: str) -> datetime | None:
    if not value:
        return None
    candidate = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(candidate)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    except ValueError:
        return None


def rank_item(item: dict[str, Any], weights: dict[str, float]) -> tuple[float, str]:
    published = parse_date(item.get("published_at", ""))
    age_days = 90.0
    if published:
        age_days = max(0.0, (datetime.now(timezone.utc) - published).total_seconds() / 86400)
    freshness = max(0.0, 1.0 - min(age_days, 30.0) / 30.0)
    score = freshness * 1.2
    reasons = [f"新鲜度 +{freshness:.1f}"]

    if item.get("media"):
        score += 0.22
        reasons.append("含媒体 +0.2")
    if item.get("tone") == "sensitive":
        score -= 0.55
        reasons.append("和谐度降权 -0.6")

    contributions: list[tuple[float, str]] = []
    for key in feature_keys(item):
        contribution = weights.get(key, 0.0)
        if contribution:
            contributions.append((contribution, key))
            score += contribution
    for contribution, key in sorted(contributions, reverse=True)[:2]:
        reasons.append(f"{key} {contribution:+.2f}")

    if isinstance(item.get("score"), int):
        score += (item["score"] - 2.5) * 0.08
        reasons.append(f"历史评分 {item['score']}/5")
    if item.get("status") in {"discard", "blocked"}:
        score -= 4
    return score, "；".join(reasons)


def _summary_facts(item: dict[str, Any]) -> list[str]:
    """Keep the interpretation grounded in the excerpt already collected."""
    summary = str(item.get("summary", "")).strip()
    if not summary:
        title = str(item.get("title", "")).strip()
        return [title] if title else ["当前条目没有可供解读的摘录。"]
    parts = [part.strip(" ·；;。\n") for part in re.split(r"[。；;\n]+", summary) if part.strip(" ·；;。\n")]
    return parts[:3] or [summary[:240]]


def build_interpretation(item: dict[str, Any]) -> dict[str, Any]:
    """Build a conservative, explainable first reading from local item fields.

    This is intentionally not presented as a hidden model call: until a model
    provider is configured, the app offers a deterministic local reading that
    separates facts from inference and follow-up checks.
    """
    category = str(item.get("category", "other"))
    text = " ".join(
        [
            str(item.get("title", "")),
            str(item.get("summary", "")),
            " ".join(str(tag) for tag in item.get("tags", [])),
        ]
    ).lower()
    facts = _summary_facts(item)
    interpretation: list[str] = []
    watch: list[str] = []
    caution: list[str] = []
    templates = APP_CONFIG.get("interpretation", {}).get("templates", {})
    finance_templates = templates.get("finance", {})
    technology_templates = templates.get("technology", {})
    visual_templates = templates.get("visual", {})
    general_templates = templates.get("general", {})

    if category == "finance" or any(
        term in text
        for term in ("收益率", "利率", "债券", "垃圾债", "信用利差", "油价", "美股", "纳斯达克", "fred")
    ):
        if any(term in text for term in ("油价", "原油")) and any(term in text for term in ("收益率", "利率", "债券")):
            interpretation.append(str(finance_templates.get("oil_and_rates", "")))
        elif any(term in text for term in ("收益率", "利率", "债券")):
            interpretation.append(str(finance_templates.get("rates", "")))
        elif any(term in text for term in ("油价", "原油")):
            interpretation.append(str(finance_templates.get("oil", "")))
        else:
            interpretation.append(str(finance_templates.get("fallback", "")))
        if any(term in text for term in ("纳斯达克", "科技股", "成长股")) and any(term in text for term in ("上涨", "反弹", "走强")):
            interpretation.append(str(finance_templates.get("relative_growth", "")))
        watch = list(templates.get("finance_watch", []))
        caution = list(templates.get("finance_caution", []))
    elif category in {"ai", "tech", "emerging"}:
        interpretation.append(str(technology_templates.get("intro", "")))
        if any(term in text for term in ("模型", "llm", "ai", "智能体", "编程")):
            interpretation.append(str(technology_templates.get("ai_focus", "")))
        watch = list(technology_templates.get("watch", []))
        caution = list(technology_templates.get("caution", []))
    elif category in {"aesthetics", "appearance"}:
        interpretation.append(str(visual_templates.get("intro", "")))
        watch = list(visual_templates.get("watch", []))
        caution = list(visual_templates.get("caution", []))
    else:
        interpretation.append(str(general_templates.get("intro", "")))
        watch = list(general_templates.get("watch", []))
        caution = list(general_templates.get("caution", []))

    source = str(item.get("source", "")).strip()
    if source:
        facts.insert(0, f"来源：{source}")
    return {
        "version": 1,
        "label": "本地结构化初读",
        "confidence": "中",
        "disclaimer": str(templates.get("common", {}).get("disclaimer", "")),
        "facts": facts,
        "interpretation": interpretation[:4],
        "watch": watch[:5],
        "caution": caution[:4],
    }


def insert_item(db: sqlite3.Connection, raw: dict[str, Any]) -> int:
    item = normalise_item(raw)
    current = now_iso()
    existing = None
    if item["url"]:
        existing = db.execute(
            "SELECT id, media_json, interpretation_json, title, summary, status, verification_status FROM items WHERE url = ? LIMIT 1",
            (item["url"],),
        ).fetchone()
    else:
        existing = db.execute(
            "SELECT id, media_json, interpretation_json, title, summary, status, verification_status FROM items WHERE source = ? AND title = ? LIMIT 1",
            (item["source"], item["title"]),
        ).fetchone()
    if existing:
        item_id = int(existing["id"])
        previous_media = parse_json_field(existing["media_json"], [])
        item["media"] = merge_media_cache(previous_media, item["media"])
        interpretation_cache = (
            existing["interpretation_json"]
            if existing["title"] == item["title"] and existing["summary"] == item["summary"]
            else ""
        )
        current_status = str(existing["status"])
        current_verification = str(existing["verification_status"] or "")
        if item["status"] == "blocked":
            next_status = "blocked"
        elif current_status == "blocked" and current_verification == "按和谐度偏好拦截":
            next_status = "pending"
        else:
            next_status = current_status
        db.execute(
            """
            UPDATE items SET source=?, author=?, title=?, summary=?, published_at=?,
              engagement=?, tags_json=?, media_json=?, verification_status=?, tone=?,
              status=?,
              origin=?, interpretation_json=?, updated_at=? WHERE id=?
            """,
            (
                item["source"],
                item["author"],
                item["title"],
                item["summary"],
                item["published_at"],
                item["engagement"],
                json_text(item["tags"], []),
                json_text(item["media"], []),
                item["verification_status"],
                item["tone"],
                next_status,
                item["origin"],
                interpretation_cache,
                current,
                item_id,
            ),
        )
        return item_id
    cursor = db.execute(
        """
        INSERT INTO items
          (source, author, title, summary, url, published_at, collected_at, engagement,
           tags_json, media_json, status, score, user_reason, verification_status,
           tone, origin, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            item["source"],
            item["author"],
            item["title"],
            item["summary"],
            item["url"],
            item["published_at"],
            current,
            item["engagement"],
            json_text(item["tags"], []),
            json_text(item["media"], []),
            item["status"],
            item["score"],
            item["user_reason"],
            item["verification_status"],
            item["tone"],
            item["origin"],
            current,
            current,
        ),
    )
    return int(cursor.lastrowid)


def append_feedback_log(log_path: Path, item: dict[str, Any], action: str, score: int | None, reason: str) -> None:
    """Keep the existing human-readable feedback ledger in sync with SQLite."""
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        clean = lambda value: str(value or "").replace("\n", " ").replace("\r", " ").strip()
        action_label = {"keep": "保留", "discard": "过滤", "watch": "观察", "merge": "合并", "score": "评分"}.get(action, action)
        score_label = f"{score}/5" if isinstance(score, int) else "未评分"
        entry = (
            f"\n### {datetime.now().strftime('%Y-%m-%d')} · 平台反馈 · 条目 #{item.get('id')}\n\n"
            f"- 来源：{clean(item.get('source'))}\n"
            f"- 条目：{clean(item.get('title'))}\n"
            f"- 用户动作：{action_label}\n"
            f"- 评分：{score_label}\n"
            f"- 理由：{clean(reason) or '未填写'}\n"
            f"- 处理：已写入本地反馈表，并对相关来源/标签/媒体特征做小步权重更新。\n"
        )
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(entry)
    except OSError as error:
        # A missing or read-only external ledger must not prevent local feedback from saving.
        print(f"反馈记录同步失败（本地数据库仍已保存）：{error}")


def sync_latest_candidate_pool(db_path: Path, candidate_dir: Path) -> dict[str, Any]:
    files = sorted(candidate_dir.glob("每日候选池_*.md"), key=lambda path: path.stat().st_mtime)
    if not files:
        return {"ok": False, "error": f"没有找到每日候选池文件：{candidate_dir}"}
    latest = files[-1]
    items = parse_pool(latest)
    if not items:
        return {"ok": False, "error": f"候选池文件中没有识别到条目：{latest.name}"}
    imported_ids: list[int] = []
    with connect(db_path) as db:
        for item in items:
            item["origin"] = f"claude:{latest.name}"
            imported_ids.append(insert_item(db, item))
    unique_ids = list(dict.fromkeys(imported_ids))
    return {
        "ok": True,
        "file": latest.name,
        "path": str(latest),
        "parsed": len(items),
        "imported": len(unique_ids),
        "deduplicated": len(imported_ids) - len(unique_ids),
        "item_ids": unique_ids,
    }


def seed_demo(db_path: Path) -> None:
    with connect(db_path) as db:
        count = int(db.execute("SELECT COUNT(*) AS c FROM items").fetchone()["c"])
        if count:
            return
        demo_items = [
            {
                "source": "X · AI / 科技",
                "author": "演示账号",
                "title": "[演示] 一张 AI 生成的产品概念图，适合作为视觉参考",
                "summary": "演示条目：用于测试图片预览、用途标签和用户评分。正式采集时会保留原帖与媒体出处。",
                "url": "https://example.com/demo/visual-reference",
                "published_at": now_iso(),
                "engagement": "演示数据",
                "tags": ["AI", "视觉参考", "新生事物"],
                "media": [{"type": "image", "url": "/static/demo-visual.svg", "alt": "演示视觉参考图"}],
                "verification_status": "演示数据",
                "origin": "demo",
            },
            {
                "source": "金融数据",
                "author": "演示条目",
                "title": "[演示] 高收益债收益率与信用利差同时上升",
                "summary": "演示条目：用于测试金融数据、宏观风险和保留/深挖队列。",
                "url": "https://example.com/demo/credit-spread",
                "published_at": now_iso(),
                "tags": ["金融数据", "宏观风险", "反常点"],
                "verification_status": "待核实",
                "origin": "demo",
            },
            {
                "source": "开放式新生事物雷达",
                "author": "演示条目",
                "title": "[演示] 一个把多个 Agent 组合成审查者与执行者的工作流",
                "summary": "演示条目：用于测试新工具、成熟度和后续深挖队列。",
                "url": "https://example.com/demo/agent-workflow",
                "published_at": now_iso(),
                "tags": ["新生事物", "Agent", "工作流"],
                "verification_status": "早期项目",
                "origin": "demo",
            },
            {
                "source": "社会趋势观察",
                "author": "演示条目",
                "title": "[演示] 一类生活纠纷案例中的可迁移防损失机制",
                "summary": "演示条目：只展示去身份化的风险机制，不放大冲突细节；默认低权重。",
                "url": "https://example.com/demo/reverse-warning",
                "published_at": now_iso(),
                "tags": ["反向警示", "社会趋势", "防损失"],
                "tone": "sensitive",
                "verification_status": "待核实",
                "origin": "demo",
            },
        ]
        for item in demo_items:
            insert_item(db, item)


def query_items(db_path: Path, query: dict[str, list[str]]) -> list[dict[str, Any]]:
    status = query.get("status", ["pending"])[0]
    search = query.get("q", [""])[0].strip().lower()
    media_filter = query.get("media", ["all"])[0]
    tone_filter = query.get("tone", ["all"])[0]
    source_filter = query.get("source", [""])[0].strip()
    source_group_filter = query.get("source_group", [""])[0].strip()
    source_list_filter = [value.strip() for value in query.get("source_list", []) if value.strip()]
    category_filter = query.get("category", [""])[0].strip()
    date_filter = query.get("date", [""])[0].strip()
    tag_filter = query.get("tag", [""])[0].strip().casefold()
    with connect(db_path) as db:
        clauses: list[str] = []
        params: list[Any] = []
        if status == "scored":
            clauses.append("score IS NOT NULL")
        elif status == "pending":
            clauses.append("status = ? AND score IS NULL")
            params.append(status)
        elif status and status != "all":
            if status not in STATUSES:
                status = "pending"
            clauses.append("status = ?")
            params.append(status)
        if tone_filter in {"normal", "sensitive", "blocked"}:
            clauses.append("tone = ?")
            params.append(tone_filter)
        elif status != "blocked":
            clauses.append("tone != 'blocked' AND status != 'blocked'")
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_filter):
            clauses.append("substr(CASE WHEN published_at != '' THEN published_at ELSE collected_at END, 1, 10) = ?")
            params.append(date_filter)
        sql = "SELECT * FROM items"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY published_at DESC, id DESC"
        rows = [row_to_item(row) for row in db.execute(sql, params).fetchall()]
        weights = load_weights(db)

    if source_filter:
        rows = [
            item for item in rows
            if item.get("source_platform") == source_filter or item.get("source") == source_filter
        ]
    if source_list_filter:
        allowed_sources = set(source_list_filter)
        rows = [
            item for item in rows
            if item.get("source_platform") in allowed_sources or item.get("source") in allowed_sources
        ]
    if source_group_filter in SOURCE_GROUP_IDS and not source_list_filter:
        rows = [item for item in rows if classify_source(item.get("source", "")) == source_group_filter]
    if category_filter in configured_category_ids():
        rows = [item for item in rows if item.get("category") == category_filter]
    if tag_filter:
        rows = [
            item
            for item in rows
            if any(str(tag).casefold() == tag_filter for tag in item.get("tags", []))
        ]

    result: list[dict[str, Any]] = []
    for item in rows:
        haystack = " ".join(
            [item.get("source", ""), item.get("author", ""), item.get("title", ""), item.get("summary", ""), " ".join(item.get("tags", []))]
        ).lower()
        if search and search not in haystack:
            continue
        if media_filter == "images" and not any(m.get("type") == "image" for m in item.get("media", [])):
            continue
        if media_filter == "media" and not item.get("media"):
            continue
        rank, explanation = rank_item(item, weights)
        item["rank"] = round(rank, 3)
        item["ranking_explanation"] = explanation
        result.append(item)
    result.sort(key=lambda entry: (entry["rank"], entry.get("published_at", ""), entry.get("id", 0)), reverse=True)
    return result


def calendar_summary(db_path: Path, month: str) -> dict[str, Any]:
    """Return day and tag counts used by the compact sidebar calendar."""
    if not re.fullmatch(r"\d{4}-\d{2}", month):
        month = datetime.now().strftime("%Y-%m")
    with connect(db_path) as db:
        rows = db.execute("SELECT * FROM items ORDER BY published_at DESC, id DESC").fetchall()

    days: dict[str, int] = {}
    tags: dict[str, int] = {}
    for row in rows:
        item = row_to_item(row)
        date_value = str(item.get("published_at") or item.get("collected_at") or "")[:10]
        if date_value.startswith(f"{month}-"):
            days[date_value] = days.get(date_value, 0) + 1
        for tag in item.get("tags", []):
            tag_value = str(tag).strip()
            if tag_value:
                tags[tag_value] = tags.get(tag_value, 0) + 1
    return {
        "month": month,
        "days": days,
        "tags": [
            {"label": label, "count": count}
            for label, count in sorted(tags.items(), key=lambda entry: (-entry[1], entry[0]))[:80]
        ],
    }


def stats(db_path: Path) -> dict[str, Any]:
    with connect(db_path) as db:
        rows = db.execute("SELECT status, COUNT(*) AS count FROM items GROUP BY status").fetchall()
        counts = {status: 0 for status in STATUSES}
        for row in rows:
            counts[str(row["status"])] = int(row["count"])
        total_count = int(db.execute("SELECT COUNT(*) AS count FROM items").fetchone()["count"])
        scored_count = int(db.execute("SELECT COUNT(*) AS count FROM items WHERE score IS NOT NULL").fetchone()["count"])
        pending_unscored = int(
            db.execute("SELECT COUNT(*) AS count FROM items WHERE status = 'pending' AND score IS NULL").fetchone()["count"]
        )
        counts["pending"] = pending_unscored
        media_count = int(
            db.execute("SELECT COUNT(*) AS count FROM items WHERE media_json != '[]'").fetchone()["count"]
        )
        source_rows = db.execute("SELECT source, COUNT(*) AS count FROM items GROUP BY source ORDER BY count DESC").fetchall()
        category_rows = db.execute("SELECT * FROM items").fetchall()
        feedback_count = int(db.execute("SELECT COUNT(*) AS count FROM feedback").fetchone()["count"])
    source_groups = {
        group_id: {"id": group_id, "label": label, "description": description, "count": 0, "sources": []}
        for group_id, label, description in SOURCE_GROUPS
    }
    platform_counts: dict[str, int] = {}
    for row in source_rows:
        platform = canonical_platform(str(row["source"]))
        platform_counts[platform] = platform_counts.get(platform, 0) + int(row["count"])
    sources = [
        {"source": platform, "count": count, "group": "platforms"}
        for platform, count in sorted(platform_counts.items(), key=lambda entry: (-entry[1], entry[0]))
    ]
    source_groups["platforms"]["count"] = sum(platform_counts.values())
    source_groups["platforms"]["sources"] = sources
    category_counts = {
        str(category["id"]): {
            "id": str(category["id"]),
            "label": str(category.get("label", category.get("name", ""))),
            "description": str(category.get("description", "")),
            "count": 0,
        }
        for category in configured_categories()
    }
    for row in category_rows:
        category_id = row_to_item(row).get("category", "other")
        if category_id in category_counts:
            category_counts[category_id]["count"] += 1
    return {
        "counts": counts,
        "total": total_count,
        "scored": scored_count,
        "media": media_count,
        "feedback": feedback_count,
        "sources": sources,
        "source_groups": [group for group in source_groups.values() if group["count"]],
        "categories": [category for category in category_counts.values() if category["count"]],
    }


def weight_summary(db_path: Path) -> list[dict[str, Any]]:
    with connect(db_path) as db:
        rows = db.execute(
            "SELECT feature, weight, samples, updated_at FROM weights ORDER BY ABS(weight) DESC, samples DESC LIMIT 40"
        ).fetchall()
    return [dict(row) for row in rows]


def trusted_local_request(
    headers: Any,
    client_ip: str,
    local_port: int,
    require_json: bool = False,
) -> bool:
    """Reject remote peers, DNS-rebinding hosts, cross-site origins and simple POSTs."""
    try:
        address = ipaddress.ip_address(client_ip.split("%", 1)[0])
    except ValueError:
        return False
    mapped_address = getattr(address, "ipv4_mapped", None)
    if not address.is_loopback and not (mapped_address and mapped_address.is_loopback):
        return False

    local_hosts = {"localhost", "127.0.0.1"}
    try:
        host = urlsplit(f"//{headers.get('Host', '')}")
        if host.hostname not in local_hosts or host.port != local_port:
            return False
    except ValueError:
        return False

    origin = str(headers.get("Origin", "")).strip()
    if origin:
        try:
            parsed_origin = urlsplit(origin)
            if (
                parsed_origin.scheme != "http"
                or parsed_origin.hostname not in local_hosts
                or parsed_origin.port != local_port
                or parsed_origin.username is not None
                or parsed_origin.password is not None
                or parsed_origin.path not in {"", "/"}
                or parsed_origin.query
                or parsed_origin.fragment
            ):
                return False
        except ValueError:
            return False

    fetch_site = str(headers.get("Sec-Fetch-Site", "")).strip().lower()
    if fetch_site and fetch_site not in {"same-origin", "none"}:
        return False

    if require_json:
        content_type = str(headers.get("Content-Type", "")).split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            return False
    return True


class Handler(BaseHTTPRequestHandler):
    server_version = "InfoStreamMVP/0.1"

    @property
    def db_path(self) -> Path:
        return self.server.db_path  # type: ignore[attr-defined]

    @property
    def feedback_log(self) -> Path:
        return self.server.feedback_log  # type: ignore[attr-defined]

    def log_message(self, format: str, *args: Any) -> None:
        # Keep terminal output useful when the app is run from Codex.
        print(f"[{self.log_date_time_string()}] {format % args}")

    def send_json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def read_json(self) -> dict[str, Any] | list[Any] | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > 5_000_000:
            return None
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None

    def reject_untrusted_request(self, require_json: bool = False) -> bool:
        port = int(self.server.server_address[1])
        if trusted_local_request(self.headers, self.client_address[0], port, require_json):
            return False
        self.send_json({"error": "仅允许本机同源访问"}, 403)
        return True

    def do_GET(self) -> None:  # noqa: N802
        if self.reject_untrusted_request():
            return
        parsed = urlparse(self.path)
        if parsed.path == "/api/health":
            self.send_json({"ok": True, "app": "infostream-mvp"})
            return
        if parsed.path == "/api/config/public":
            self.send_json(browser_config(APP_CONFIG))
            return
        if parsed.path == "/api/stats":
            self.send_json(stats(self.db_path))
            return
        if parsed.path == "/api/weights":
            self.send_json({"weights": weight_summary(self.db_path)})
            return
        if parsed.path == "/api/scan-policy":
            self.send_json(scan_policy(self.db_path))
            return
        if parsed.path == "/api/items":
            query = parse_qs(parsed.query)
            all_items = query_items(self.db_path, query)
            try:
                page_size = int(query.get("page_size", query.get("limit", ["20"]))[0])
            except (TypeError, ValueError):
                page_size = 20
            page_size = max(1, min(page_size, 100))
            try:
                page = int(query.get("page", ["1"])[0])
            except (TypeError, ValueError):
                page = 1
            page_count = max(1, (len(all_items) + page_size - 1) // page_size)
            page = max(1, min(page, page_count))
            start = (page - 1) * page_size
            self.send_json(
                {
                    "items": all_items[start : start + page_size],
                    "total": len(all_items),
                    "page": page,
                    "page_size": page_size,
                    "page_count": page_count,
                }
            )
            return
        if parsed.path == "/api/calendar":
            month = parse_qs(parsed.query).get("month", [""])[0]
            self.send_json(calendar_summary(self.db_path, month))
            return
        self.serve_static(parsed.path)

    def do_POST(self) -> None:  # noqa: N802
        if self.reject_untrusted_request():
            return
        content_type = str(self.headers.get("Content-Type", "")).split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            self.send_json({"error": "请求必须使用 application/json"}, 415)
            return
        parsed = urlparse(self.path)
        if parsed.path == "/api/sync/claude-candidates":
            result = sync_latest_candidate_pool(self.db_path, self.server.candidate_dir)  # type: ignore[attr-defined]
            self.send_json(result, 200 if result.get("ok") else 404)
            return
        payload = self.read_json()
        if payload is None:
            self.send_json({"error": "请求体不是有效 JSON"}, 400)
            return
        if parsed.path == "/api/items":
            if not isinstance(payload, dict):
                self.send_json({"error": "条目必须是对象"}, 400)
                return
            with connect(self.db_path) as db:
                item_id = insert_item(db, payload)
            self.send_json({"item_id": item_id}, 201)
            return
        if parsed.path == "/api/media/resolve":
            if not isinstance(payload, dict):
                self.send_json({"error": "媒体解析参数必须是对象"}, 400)
                return
            source_url = str(payload.get("url", "")).strip()
            if not x_media_resolution_enabled():
                self.send_json({"ok": False, "url": source_url, "error": "X 图片页解析当前已关闭，请打开原帖查看"}, 403)
                return
            resolved_url = resolve_x_media_page(source_url)
            if not resolved_url:
                self.send_json({"ok": False, "url": source_url, "error": "暂时无法解析图片，请打开原帖查看"}, 422)
                return
            item_id = payload.get("item_id")
            media_index = payload.get("media_index")
            if isinstance(item_id, int) and isinstance(media_index, int):
                with connect(self.db_path) as db:
                    row = db.execute("SELECT media_json FROM items WHERE id=?", (item_id,)).fetchone()
                    if row:
                        media = parse_json_field(row["media_json"], [])
                        if isinstance(media, list) and 0 <= media_index < len(media) and isinstance(media[media_index], dict):
                            if str(media[media_index].get("url", "")) == source_url:
                                media[media_index]["thumbnail"] = resolved_url
                                db.execute(
                                    "UPDATE items SET media_json=?, updated_at=? WHERE id=?",
                                    (json_text(media, []), now_iso(), item_id),
                                )
            self.send_json({"ok": True, "url": resolved_url})
            return
        if parsed.path.startswith("/api/items/") and parsed.path.endswith("/interpretation"):
            parts = parsed.path.strip("/").split("/")
            try:
                item_id = int(parts[2])
            except (IndexError, ValueError):
                self.send_json({"error": "无效条目编号"}, 400)
                return
            with connect(self.db_path) as db:
                row = db.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
                if not row:
                    self.send_json({"error": "条目不存在"}, 404)
                    return
                item = row_to_item(row)
                interpretation = build_interpretation(item)
                db.execute(
                    "UPDATE items SET interpretation_json=?, updated_at=? WHERE id=?",
                    (json_text(interpretation, {}), now_iso(), item_id),
                )
            self.send_json({"ok": True, "item_id": item_id, "interpretation": interpretation})
            return
        if parsed.path == "/api/import":
            raw_items = payload.get("items") if isinstance(payload, dict) else payload
            if not isinstance(raw_items, list):
                self.send_json({"error": "需要 items 数组"}, 400)
                return
            inserted: list[int] = []
            with connect(self.db_path) as db:
                for raw_item in raw_items:
                    if isinstance(raw_item, dict):
                        inserted.append(insert_item(db, raw_item))
            self.send_json({"imported": len(inserted), "item_ids": inserted}, 201)
            return
        if parsed.path.startswith("/api/items/") and parsed.path.endswith("/feedback"):
            parts = parsed.path.strip("/").split("/")
            try:
                item_id = int(parts[2])
            except (IndexError, ValueError):
                self.send_json({"error": "无效条目编号"}, 400)
                return
            self.handle_feedback(item_id, payload)
            return
        self.send_json({"error": "未找到接口"}, 404)

    def handle_feedback(self, item_id: int, payload: dict[str, Any]) -> None:
        action = str(payload.get("action", "score"))
        if action not in USER_ACTIONS:
            self.send_json({"error": "action 必须是 keep/discard/watch/merge/score"}, 400)
            return
        score = payload.get("score")
        if not isinstance(score, int) or score < 0 or score > 5:
            score = None
        reason = str(payload.get("reason", "")).strip()
        tags = payload.get("tags")
        with connect(self.db_path) as db:
            row = db.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
            if not row:
                self.send_json({"error": "条目不存在"}, 404)
                return
            item = row_to_item(row)
            current_status = item["status"]
            new_status = current_status
            if action in {"keep", "discard", "watch", "merge"}:
                new_status = action
            merged_tags = item["tags"]
            if isinstance(tags, list):
                merged_tags = list(dict.fromkeys(merged_tags + [str(tag) for tag in tags if str(tag).strip()]))
            db.execute(
                "UPDATE items SET status=?, score=COALESCE(?, score), user_reason=?, tags_json=?, updated_at=? WHERE id=?",
                (new_status, score, reason or item["user_reason"], json_text(merged_tags, []), now_iso(), item_id),
            )
            item["status"] = new_status
            item["score"] = score if score is not None else item["score"]
            item["user_reason"] = reason or item["user_reason"]
            item["tags"] = merged_tags
            db.execute(
                "INSERT INTO feedback(item_id, action, score, reason, created_at) VALUES (?, ?, ?, ?, ?)",
                (item_id, action, score, reason, now_iso()),
            )
            ready = weight_model_ready(db)
            if ready:
                apply_feedback_delta(db, item, action, score)
        append_feedback_log(self.feedback_log, item, action, score, reason)
        self.send_json(
            {
                "ok": True,
                "item": item,
                "stats": stats(self.db_path),
                "weight_model_ready": ready,
            }
        )

    def serve_static(self, path: str) -> None:
        if path in {"", "/"}:
            relative = "index.html"
        elif path.startswith("/static/"):
            relative = unquote(path[len("/static/") :])
        else:
            self.send_json({"error": "未找到"}, 404)
            return
        candidate = (STATIC_DIR / relative).resolve()
        if STATIC_DIR not in candidate.parents or not candidate.is_file():
            self.send_json({"error": "未找到"}, 404)
            return
        content = candidate.read_bytes()
        content_type = mimetypes.guess_type(str(candidate))[0] or "application/octet-stream"
        if candidate.suffix == ".svg":
            content_type = "image/svg+xml"
        self.send_response(200)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8" if content_type.startswith("text/") else content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(content)


class AppServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], db_path: Path, feedback_log: Path, candidate_dir: Path):
        super().__init__(address, Handler)
        self.db_path = db_path
        self.feedback_log = feedback_log
        self.candidate_dir = candidate_dir


def main() -> None:
    parser = argparse.ArgumentParser(description="InfoStream 本地信息流工作台")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--db", type=Path, default=None)
    parser.add_argument("--feedback-log", type=Path, default=None)
    parser.add_argument("--candidate-dir", type=Path, default=None)
    parser.add_argument("--demo", action="store_true", help="首次启动时写入演示数据")
    args = parser.parse_args()

    set_app_config(load_config(args.config, root=ROOT))
    db_path = args.db or DEFAULT_DB
    feedback_log = args.feedback_log or DEFAULT_FEEDBACK_LOG
    candidate_dir = args.candidate_dir or DEFAULT_CANDIDATE_DIR
    init_db(db_path)
    if args.demo:
        seed_demo(db_path)
    server = AppServer((args.host, args.port), db_path, feedback_log, candidate_dir)
    print(f"InfoStream 已启动：http://{args.host}:{args.port}")
    print(f"数据库：{db_path}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nInfoStream 已停止")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
