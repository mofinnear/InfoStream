"""Small, standard-library-only helpers for user-run database migrations."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path


def backup_database(database: Path, label: str) -> Path:
    """Create a consistent SQLite backup next to the source database."""
    source_path = database.expanduser().resolve()
    if not source_path.is_file():
        raise FileNotFoundError(f"数据库不存在：{source_path}")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup_path = source_path.with_name(f"{source_path.name}.{label}.{stamp}.bak")
    with sqlite3.connect(source_path) as source, sqlite3.connect(backup_path) as target:
        source.backup(target)
    return backup_path
