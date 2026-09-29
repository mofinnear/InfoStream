#!/usr/bin/env python3
"""Back up the local database and rebuild preference weights from feedback."""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app
from infostream.config import configured_path, load_config
from tools.migration_utils import backup_database


def rebuild_database(database: Path) -> Path:
    backup = backup_database(database, "pre-weight-rebuild")
    app.init_db(database)
    with app.connect(database) as db:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS weights_legacy_v1 (
                feature TEXT PRIMARY KEY,
                weight REAL NOT NULL DEFAULT 0,
                samples INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            )
            """
        )
        db.execute(
            """
            INSERT OR IGNORE INTO weights_legacy_v1(feature, weight, samples, updated_at)
            SELECT feature, weight, samples, updated_at FROM weights
            """
        )
        app.rebuild_weights_from_feedback(db)
        db.execute(
            "INSERT INTO app_meta(key, value) VALUES ('weight_model_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (app.WEIGHT_MODEL_VERSION,),
        )
    return backup


def main() -> None:
    parser = argparse.ArgumentParser(description="备份并按每条信息的最新反馈重建权重")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--db", type=Path, default=None)
    args = parser.parse_args()
    config = load_config(args.config, root=app.ROOT)
    app.set_app_config(config)
    database = args.db or configured_path(config, "database", root=app.ROOT)
    backup = rebuild_database(database)
    with app.connect(database) as db:
        count = int(db.execute("SELECT COUNT(*) FROM weights").fetchone()[0])
    print(f"权重重建完成；权重特征数：{count}；数据库备份：{backup}")


if __name__ == "__main__":
    main()
