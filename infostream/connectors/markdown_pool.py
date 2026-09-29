"""Adapter for candidate items saved as InfoStream-compatible Markdown."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from import_candidate_pool import parse_pool
from infostream.config import configured_path


def collect(config: dict[str, Any], since: str | None = None) -> list[dict[str, Any]]:
    del since
    candidate_dir = configured_path(config, "candidate_dir")
    if candidate_dir.is_file():
        return parse_pool(candidate_dir)
    if not candidate_dir.is_dir():
        return []
    candidates = sorted(candidate_dir.glob("*.md"), key=lambda path: path.stat().st_mtime, reverse=True)
    if not candidates:
        return []
    return parse_pool(candidates[0])
