from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from infostream.config import deep_merge, load_config, public_config, resolve_user_config_path


class ConfigurationTests(unittest.TestCase):
    def test_deep_merge_keeps_unspecified_defaults(self) -> None:
        merged = deep_merge(
            {"paths": {"database": "data/live.db", "candidate_dir": "data/candidates"}, "scan": {"limit": 3}},
            {"paths": {"candidate_dir": "/mnt/research"}},
        )
        self.assertEqual(merged["paths"]["database"], "data/live.db")
        self.assertEqual(merged["paths"]["candidate_dir"], "/mnt/research")
        self.assertEqual(merged["scan"]["limit"], 3)

    def test_config_source_precedence_is_explicit_then_environment_then_data(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            explicit = root / "explicit.json"
            environment = root / "environment.json"
            data_config = root / "data" / "config.json"
            self.assertEqual(
                resolve_user_config_path(explicit, root=root, environ={"INFOSTREAM_CONFIG": str(environment)}),
                explicit.resolve(),
            )
            self.assertEqual(
                resolve_user_config_path(None, root=root, environ={"INFOSTREAM_CONFIG": str(environment)}),
                environment.resolve(),
            )
            self.assertEqual(resolve_user_config_path(None, root=root, environ={}), data_config.resolve())

    def test_user_override_merges_with_default_json(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "config").mkdir()
            (root / "data").mkdir()
            (root / "config" / "default.json").write_text(
                json.dumps({"paths": {"database": "data/main.db", "candidate_dir": "data/candidates"}, "scan": {"tracks": [1]}}),
                encoding="utf-8",
            )
            (root / "data" / "config.json").write_text(
                json.dumps({"paths": {"candidate_dir": "/mnt/candidates"}}),
                encoding="utf-8",
            )
            config = load_config(root=root, environ={})
            self.assertEqual(config["paths"]["database"], "data/main.db")
            self.assertEqual(config["paths"]["candidate_dir"], "/mnt/candidates")
            self.assertEqual(config["scan"]["tracks"], [1])

    def test_public_config_contains_only_browser_category_metadata(self) -> None:
        published = public_config(
            {
                "categories": [{"id": "ai", "label": "AI", "description": "models", "priority": 4, "keywords": ["secret"]}],
                "connectors": {"private_key": "must not leak"},
            }
        )
        self.assertEqual(
            published,
            {
                "categories": [{"id": "ai", "label": "AI", "description": "models", "priority": 4}],
                "features": {"resolve_x_media": False},
            },
        )


if __name__ == "__main__":
    unittest.main()
