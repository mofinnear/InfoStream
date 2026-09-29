#!/usr/bin/env python3
"""Preview, and optionally restore, items blocked only by old text rules."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app
from content_rules import is_blocked
from infostream.config import configured_path, load_config
from tools.migration_utils import backup_database


def releasable_items(database: Path) -> list[dict[str, object]]:
    with app.connect(database) as db:
        rows = db.execute(
            """
            SELECT id, source, title, summary, tags_json, verification_status
            FROM items
            WHERE status='blocked' AND verification_status='按和谐度偏好拦截'
            ORDER BY id
            """
        ).fetchall()
    candidates: list[dict[str, object]] = []
    for row in rows:
        tags = app.parse_json_field(str(row["tags_json"]), [])
        text = " ".join(
            [str(row["source"]), str(row["title"]), str(row["summary"]), *(str(tag) for tag in tags)]
        )
        filters = app.APP_CONFIG.get("filters", {})
        if not is_blocked(
            text,
            "app",
            block_terms=filters.get("block_terms"),
            source_terms=filters.get("source_terms"),
        ):
            candidates.append({"id": int(row["id"]), "source": str(row["source"]), "title": str(row["title"])})
    return candidates


def apply_recheck(database: Path, item_ids: list[int]) -> int:
    if not item_ids:
        return 0
    placeholders = ",".join("?" for _ in item_ids)
    with app.connect(database) as db:
        cursor = db.execute(
            f"""
            UPDATE items
            SET status='pending', tone='normal', verification_status='待核实', updated_at=?
            WHERE status='blocked' AND verification_status='按和谐度偏好拦截'
              AND id IN ({placeholders})
            """,
            [app.now_iso(), *item_ids],
        )
        return int(cursor.rowcount)


def main() -> None:
    parser = argparse.ArgumentParser(description="预览或恢复因旧屏蔽词规则拦截的条目")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--db", type=Path, default=None)
    parser.add_argument("--apply", action="store_true", help="确认写入恢复；默认仅预览")
    args = parser.parse_args()
    config = load_config(args.config, root=app.ROOT)
    app.set_app_config(config)
    database = args.db or configured_path(config, "database", root=app.ROOT)
    candidates = releasable_items(database)
    if args.apply and candidates:
        backup = backup_database(database, "pre-rule-recheck")
        updated = apply_recheck(database, [int(item["id"]) for item in candidates])
    else:
        backup = None
        updated = 0
    print(json.dumps(
        {
            "mode": "apply" if args.apply else "preview",
            "candidate_count": len(candidates),
            "updated_count": updated,
            "backup": str(backup) if backup else None,
            "items": candidates,
        },
        ensure_ascii=False,
        indent=2,
    ))


if __name__ == "__main__":
    main()
