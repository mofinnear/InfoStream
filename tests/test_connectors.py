from __future__ import annotations

import unittest
from unittest.mock import patch

import app
from collect_rss_batch import specs
from infostream.collect import CONNECTORS, filter_and_dedupe, require_local_server
from infostream.config import load_config
from infostream.connectors import reddit


class ConnectorTests(unittest.TestCase):
    def test_config_drives_rss_feeds_and_registered_connectors(self) -> None:
        config = load_config()
        self.assertEqual(len(specs(config)), len(config["connectors"]["rss"]["feeds"]))
        self.assertEqual(set(CONNECTORS), {"rss", "hackernews", "reddit", "markdown_pool"})

    def test_unified_collector_filters_and_deduplicates_without_network(self) -> None:
        config = load_config()
        app.set_app_config(config)
        candidates, skipped = filter_and_dedupe(
            "reddit",
            [
                {"source": "Reddit · LocalLLaMA", "title": "A new AI model", "url": "https://example.com/a?utm_source=test", "tags": ["AI"]},
                {"source": "Reddit · LocalLLaMA", "title": "A new AI model", "url": "https://example.com/a", "tags": ["AI"]},
                {"source": "Reddit · news", "title": "War story", "url": "https://example.com/b"},
            ],
            config,
            set(),
            set(),
        )
        self.assertEqual(len(candidates), 1)
        self.assertEqual(skipped, {"blocked": 1, "duplicate": 1})
        self.assertEqual(candidates[0]["url"], "https://example.com/a?utm_source=test")

    def test_collection_target_must_be_loopback_http(self) -> None:
        self.assertEqual(require_local_server("http://127.0.0.1:8787/"), "http://127.0.0.1:8787")
        for remote in ("https://127.0.0.1:8787", "http://example.com", "http://127.0.0.1:8787.evil"):
            with self.subTest(remote=remote), self.assertRaises(ValueError):
                require_local_server(remote)

    def test_reddit_collect_uses_each_fetch_result_once_and_sorts_numeric_scores(self) -> None:
        config = load_config()
        config["connectors"]["reddit"].update({
            "subreddits": ["First", "Second"],
            "per_subreddit": 10,
            "max_items": 10,
            "user_agent": {"platform": "web", "app_id": "InfoStream", "version": "1.0", "username": "actual-user"},
        })
        posts = [
            {"title": "Ninety nine votes", "permalink": "/r/a/1", "score": 99, "num_comments": 1},
            {"title": "One thousand votes", "permalink": "/r/a/2", "score": 1000, "num_comments": 2},
        ]
        with patch("infostream.connectors.reddit.read_subreddit", return_value=posts) as read:
            collected = reddit.collect(config)
        self.assertEqual(read.call_count, 2)
        self.assertEqual(read.call_args_list[0].args[2], "web:InfoStream:1.0 (by /u/actual-user)")
        self.assertEqual(collected[0]["title"], "One thousand votes")


if __name__ == "__main__":
    unittest.main()
