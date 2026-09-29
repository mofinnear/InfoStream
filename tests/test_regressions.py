from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import app
from collect_rss_batch import blocked, norm_title
from content_rules import contains_any, contains_term, is_blocked
from infostream.connectors.hackernews import tags_for as hacker_news_tags_for
from infostream.connectors.reddit import tags_for as reddit_tags_for


class ContentRuleTests(unittest.TestCase):
    def test_english_block_terms_require_word_boundaries(self) -> None:
        for text, term in (
            ("software award", "war"),
            ("hardware", "war"),
            ("towards a solution", "war"),
            ("scrape a site", "rape"),
            ("patriot", "riot"),
            ("selection", "election"),
            ("model selection", "election"),
        ):
            with self.subTest(text=text, term=term):
                self.assertFalse(contains_term(text, term))
        self.assertTrue(contains_term("A war story", "war"))
        self.assertTrue(contains_term("Prime minister update", "prime minister"))
        self.assertTrue(contains_term("含有战争内容", "战争"))
        for harmless in ("software", "towards", "model selection", "web scrape", "patriot"):
            self.assertFalse(is_blocked(harmless, "rss"))
        for blocked in ("war in a title", "election results", "军事观察"):
            self.assertTrue(is_blocked(blocked, "app"))

    def test_rss_source_suffix_normalisation(self) -> None:
        self.assertEqual(norm_title("Some headline - The Verge"), "someheadline")
        self.assertEqual(norm_title("Some headline — The Verge"), "someheadline")
        self.assertFalse(blocked("Towards a software framework"))
        self.assertTrue(blocked("A story about war"))

    def test_ai_tokens_do_not_match_inside_unrelated_words(self) -> None:
        self.assertNotIn("AI", reddit_tags_for("design", "said again email", ""))
        self.assertNotIn("AI", hacker_news_tags_for("said again email"))
        self.assertIn("AI", reddit_tags_for("MachineLearning", "New AI model", ""))
        self.assertFalse(contains_any("said again email", ("ai",)))

    def test_language_model_is_not_misclassified_as_appearance(self) -> None:
        category = app.classify_category({"title": "New open-weights language model beats GPT"})
        self.assertEqual(category, "ai")
        appearance = app.classify_category({"title": "Fashion model portrait with studio lighting"})
        self.assertEqual(appearance, "appearance")

    def test_platform_names_do_not_match_inside_other_names(self) -> None:
        self.assertEqual(app.canonical_platform("Linux · community"), "Linux")
        self.assertEqual(app.canonical_platform("Netflix · product"), "Netflix")
        self.assertEqual(app.canonical_platform("Alfred · personal source"), "Alfred")
        self.assertEqual(app.canonical_platform("AP · US Markets"), "AP")
        self.assertEqual(app.canonical_platform("社区平台 · X · 为你推荐"), "X")


class LocalSafetyTests(unittest.TestCase):
    def test_only_http_urls_are_retained(self) -> None:
        self.assertEqual(app.safe_http_url("https://example.com/story"), "https://example.com/story")
        self.assertEqual(app.safe_http_url("javascript:alert(1)"), "")
        self.assertEqual(app.safe_http_url("data:text/html,<script>alert(1)</script>"), "")
        self.assertEqual(app.safe_http_url("file:///etc/passwd"), "")
        item = app.normalise_item(
            {
                "title": "candidate",
                "url": "javascript:alert(1)",
                "media": [{"type": "image", "url": "javascript:alert(1)"}],
            }
        )
        self.assertEqual(item["url"], "")
        self.assertEqual(item["media"], [])

    def test_x_media_resolution_is_disabled_by_default_and_exposed_as_a_safe_feature(self) -> None:
        config = {"categories": [], "connectors": {"x": {"resolve_media": False}, "reddit": {"token": "private"}}}
        self.assertFalse(app.x_media_resolution_enabled(config))
        self.assertEqual(
            app.browser_config(config),
            {"categories": [], "features": {"resolve_x_media": False}},
        )

    def test_disabled_x_media_endpoint_never_resolves_the_remote_page(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "server.db"
            app.init_db(db_path)
            previous_config = app.APP_CONFIG
            app.set_app_config({"connectors": {"x": {"resolve_media": False}}})
            server = app.AppServer(("127.0.0.1", 0), db_path, Path(directory) / "feedback.md", Path(directory))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            endpoint = f"http://127.0.0.1:{server.server_address[1]}/api/media/resolve"
            request = Request(
                endpoint,
                data=json.dumps({"url": "https://x.com/user/status/123/photo/1"}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with self.assertRaises(HTTPError) as caught:
                    urlopen(request, timeout=3)
                self.assertEqual(caught.exception.code, 403)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=3)
                app.set_app_config(previous_config)

    def test_local_request_guard(self) -> None:
        good = {
            "Host": "127.0.0.1:8787",
            "Origin": "http://127.0.0.1:8787",
            "Sec-Fetch-Site": "same-origin",
            "Content-Type": "application/json; charset=utf-8",
        }
        self.assertTrue(app.trusted_local_request(good, "127.0.0.1", 8787, require_json=True))
        self.assertFalse(app.trusted_local_request({**good, "Origin": "https://attacker.example"}, "127.0.0.1", 8787, require_json=True))
        self.assertFalse(app.trusted_local_request({**good, "Content-Type": "text/plain"}, "127.0.0.1", 8787, require_json=True))
        self.assertFalse(app.trusted_local_request(good, "203.0.113.9", 8787, require_json=True))
        self.assertFalse(app.trusted_local_request({**good, "Host": "attacker.example:8787"}, "127.0.0.1", 8787))

    def test_post_endpoint_rejects_cross_origin_and_simple_form_posts(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "server.db"
            app.init_db(db_path)
            server = app.AppServer(("127.0.0.1", 0), db_path, Path(directory) / "feedback.md", Path(directory))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            endpoint = f"http://127.0.0.1:{server.server_address[1]}/api/import"
            payload = json.dumps([{"title": "safe candidate", "url": "https://example.com"}]).encode()
            try:
                for headers in (
                    {"Origin": "https://attacker.example", "Content-Type": "application/json"},
                ):
                    request = Request(endpoint, data=payload, headers=headers, method="POST")
                    with self.assertRaises(HTTPError) as caught:
                        urlopen(request, timeout=3)
                    self.assertEqual(caught.exception.code, 403)

                request = Request(endpoint, data=payload, headers={"Content-Type": "text/plain"}, method="POST")
                with self.assertRaises(HTTPError) as caught:
                    urlopen(request, timeout=3)
                self.assertEqual(caught.exception.code, 415)

                request = Request(
                    endpoint,
                    headers={"Host": "attacker.example"},
                    method="GET",
                )
                with self.assertRaises(HTTPError) as caught:
                    urlopen(request, timeout=3)
                self.assertEqual(caught.exception.code, 403)

                request = Request(endpoint, data=payload, headers={"Content-Type": "application/json"}, method="POST")
                with urlopen(request, timeout=3) as response:
                    self.assertEqual(response.status, 201)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=3)


class FeedbackWeightTests(unittest.TestCase):
    def test_latest_feedback_replaces_earlier_signal_and_action_wins(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "test.db"
            app.init_db(db_path)
            with app.connect(db_path) as db:
                item_id = app.insert_item(
                    db,
                    {"source": "知乎", "title": "New language model", "tags": ["AI"], "url": "https://example.com/ai"},
                )
                features = app.feature_keys(app.row_to_item(db.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()))
                key = "category:ai"

                item = app.row_to_item(db.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone())
                for score in (5, 5):
                    db.execute(
                        "INSERT INTO feedback(item_id, action, score, reason, created_at) VALUES (?, 'score', ?, '', ?)",
                        (item_id, score, app.now_iso()),
                    )
                    app.apply_feedback_delta(db, item, "score", score)
                self.assertAlmostEqual(app.load_weights(db)[key], 0.12)

                db.execute(
                    "INSERT INTO feedback(item_id, action, score, reason, created_at) VALUES (?, 'score', 1, '', ?)",
                    (item_id, app.now_iso()),
                )
                app.apply_feedback_delta(db, item, "score", 1)
                self.assertAlmostEqual(app.load_weights(db)[key], -0.072)

                db.execute(
                    "INSERT INTO feedback(item_id, action, score, reason, created_at) VALUES (?, 'discard', 5, '', ?)",
                    (item_id, app.now_iso()),
                )
                app.apply_feedback_delta(db, item, "discard", 5)
                self.assertAlmostEqual(app.load_weights(db)[key], -0.12)
                samples = db.execute("SELECT samples FROM weights WHERE feature=?", (key,)).fetchone()[0]
                self.assertEqual(samples, 1)
                self.assertIn("category:ai", features)

    def test_weight_migration_is_explicit_and_makes_a_backup(self) -> None:
        from tools.rebuild_weights import rebuild_database

        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "legacy.db"
            app.init_db(db_path)
            with app.connect(db_path) as db:
                item_id = app.insert_item(db, {"source": "X", "title": "AI tools", "tags": ["AI"]})
                for score in (5, 1):
                    db.execute(
                        "INSERT INTO feedback(item_id, action, score, reason, created_at) VALUES (?, 'score', ?, '', ?)",
                        (item_id, score, app.now_iso()),
                    )
                db.execute(
                    "INSERT INTO weights(feature, weight, samples, updated_at) VALUES ('category:ai', 0.048, 2, ?)",
                    (app.now_iso(),),
                )
                db.execute(
                    "UPDATE app_meta SET value='2' WHERE key='weight_model_version'"
                )

            app.init_db(db_path)
            with app.connect(db_path) as db:
                self.assertAlmostEqual(app.load_weights(db)["category:ai"], 0.048)
                self.assertFalse(app.weight_model_ready(db))

            backup = rebuild_database(db_path)
            self.assertTrue(backup.is_file())
            with app.connect(backup) as db:
                old_weight = db.execute(
                    "SELECT weight, samples FROM weights WHERE feature='category:ai'"
                ).fetchone()
                self.assertAlmostEqual(old_weight["weight"], 0.048)
            with app.connect(db_path) as db:
                self.assertAlmostEqual(app.load_weights(db)["category:ai"], -0.072)
                self.assertTrue(app.weight_model_ready(db))
                legacy = db.execute("SELECT weight, samples FROM weights_legacy_v1 WHERE feature='category:ai'").fetchone()
                self.assertAlmostEqual(legacy["weight"], 0.048)
                self.assertEqual(legacy["samples"], 2)


class ImportStateTests(unittest.TestCase):
    def test_reimport_releases_items_previously_blocked_by_a_rule(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "test.db"
            app.init_db(db_path)
            with app.connect(db_path) as db:
                item_id = app.insert_item(
                    db,
                    {"source": "RSS", "title": "Election policy update", "url": "https://example.com/story"},
                )
                self.assertEqual(db.execute("SELECT status FROM items WHERE id=?", (item_id,)).fetchone()[0], "blocked")
                app.insert_item(
                    db,
                    {"source": "RSS", "title": "Software selection update", "url": "https://example.com/story"},
                )
                self.assertEqual(db.execute("SELECT status FROM items WHERE id=?", (item_id,)).fetchone()[0], "pending")

    def test_reimport_does_not_overwrite_a_user_blocked_status(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "test.db"
            app.init_db(db_path)
            with app.connect(db_path) as db:
                item_id = app.insert_item(
                    db,
                    {"source": "RSS", "title": "A normal story", "url": "https://example.com/story"},
                )
                db.execute(
                    "UPDATE items SET status='blocked', verification_status='用户手动拦截' WHERE id=?",
                    (item_id,),
                )
                app.insert_item(
                    db,
                    {"source": "RSS", "title": "A revised normal story", "url": "https://example.com/story"},
                )
                row = db.execute(
                    "SELECT status, verification_status FROM items WHERE id=?", (item_id,)
                ).fetchone()
                self.assertEqual(row["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
