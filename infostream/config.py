"""Standard-library configuration loading for InfoStream."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "default.json"


def resolve_user_config_path(
    explicit: str | Path | None = None,
    *,
    root: Path = PROJECT_ROOT,
    environ: dict[str, str] | None = None,
) -> Path:
    environment = os.environ if environ is None else environ
    selected = explicit or environment.get("INFOSTREAM_CONFIG") or (root / "data" / "config.json")
    return Path(selected).expanduser().resolve()


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        current = merged.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            merged[key] = deep_merge(current, value)
        else:
            merged[key] = value
    return merged


def _read_object(path: Path, *, required: bool = False) -> dict[str, Any]:
    if not path.exists():
        if required:
            raise FileNotFoundError(f"配置文件不存在：{path}")
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"无法读取 JSON 配置 {path}: {error}") from error
    if not isinstance(value, dict):
        raise ValueError(f"配置文件顶层必须是 JSON 对象：{path}")
    return value


def load_config(
    explicit: str | Path | None = None,
    *,
    root: Path = PROJECT_ROOT,
    environ: dict[str, str] | None = None,
) -> dict[str, Any]:
    default_path = root / "config" / "default.json"
    user_path = resolve_user_config_path(explicit, root=root, environ=environ)
    defaults = _read_object(default_path, required=True)
    user = _read_object(user_path)
    return deep_merge(defaults, user)


def configured_path(config: dict[str, Any], key: str, *, root: Path = PROJECT_ROOT) -> Path:
    value = config.get("paths", {}).get(key)
    if not value:
        fallbacks = {
            "database": "data/infostream-live.db",
            "feedback_log": "data/feedback.md",
            "candidate_dir": "data/candidates",
        }
        value = fallbacks[key]
    path = Path(str(value)).expanduser()
    return path if path.is_absolute() else (root / path).resolve()


def public_config(config: dict[str, Any]) -> dict[str, Any]:
    """Return only settings that are safe and useful for the browser UI."""
    categories = config.get("categories", [])
    return {
        "categories": [
            {
                "id": str(category.get("id", "")),
                "label": str(category.get("label", category.get("name", ""))),
                "description": str(category.get("description", "")),
                "priority": int(category.get("priority", 0)),
            }
            for category in categories
            if isinstance(category, dict) and category.get("id")
        ],
        "features": {
            "resolve_x_media": bool(config.get("connectors", {}).get("x", {}).get("resolve_media", False))
        },
    }
