
"""Unit tests for non-invasive RSS source health monitoring."""

import json
import os
import tempfile
import unittest

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, MagicMock

from app.monitoring import source_health as health
from app.collector import rss


UTC = timezone.utc
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def result(name="Test Source", status="ok", **kwargs):
    return health.build_result(
        name=name,
        status=status,
        **kwargs,
    )


class TestBuildResult(unittest.TestCase):

    def test_build_result_defaults(self):
        item = result("Source", "ok")

        self.assertEqual(item["name"], "Source")
        self.assertEqual(item["status"], "ok")
        self.assertIsNone(item["http_status"])
        self.assertEqual(item["raw_items_count"], 0)
        self.assertIsNone(item["latest_item_age_hours"])

    def test_build_result_normalizes_values(self):
        item = result(
            "Source",
            "ok",
            response_time_ms=123.456,
            raw_items_count=5,
            articles_count=3,
            duplicate_urls_count=2,
        )

        self.assertEqual(item["response_time_ms"], 123.46)
        self.assertEqual(item["raw_items_count"], 5)
        self.assertEqual(item["articles_count"], 3)
        self.assertEqual(item["duplicate_urls_count"], 2)


class TestClassification(unittest.TestCase):

    def test_all_failure_statuses(self):
        failure_statuses = (
            "http_error",
            "html_instead_of_xml",
            "empty_feed",
            "exception",
            "timeout",
        )

        for status in failure_statuses:
            with self.subTest(status=status):
                item = result("Source", status)
                classification = health.classify(
                    item,
                    {},
                    NOW,
                )
                self.assertEqual(
                    classification["health"],
                    "failing",
                )

    def test_failure_becomes_dead_after_six_hours(self):
        state = {
            "state": "failing",
            "first_failed_at": (
                NOW - timedelta(hours=6)
            ).isoformat(),
        }

        classification = health.classify(
            result("Source", "timeout"),
            state,
            NOW,
        )

        self.assertEqual(classification["health"], "dead")

    def test_failure_is_not_dead_before_six_hours(self):
        state = {
            "state": "failing",
            "first_failed_at": (
                NOW - timedelta(hours=5, minutes=59)
            ).isoformat(),
        }

        classification = health.classify(
            result("Source", "http_error"),
            state,
            NOW,
        )

        self.assertEqual(classification["health"], "failing")

    def test_stale_source(self):
        classification = health.classify(
            result(
                "Source",
                "ok",
                latest_item_age_hours=49,
            ),
            {},
            NOW,
        )

        self.assertIn("stale", classification["warnings"])

    def test_source_not_stale_at_48_hours(self):
        classification = health.classify(
            result(
                "Source",
                "ok",
                latest_item_age_hours=48,
            ),
            {},
            NOW,
        )

        self.assertNotIn("stale", classification["warnings"])

    def test_slow_source(self):
        classification = health.classify(
            result(
                "Source",
                "ok",
                response_time_ms=10001,
            ),
            {},
            NOW,
        )

        self.assertIn("slow", classification["warnings"])

    def test_all_items_filtered(self):
        classification = health.classify(
            result(
                "Source",
                "ok",
                raw_items_count=10,
                articles_count=0,
            ),
            {},
            NOW,
        )

        self.assertEqual(classification["health"], "ok")
        self.assertIn(
            "all_items_filtered",
            classification["warnings"],
        )

    def test_duplicate_urls_warning(self):
        classification = health.classify(
            result(
                "Source",
                "ok",
                duplicate_urls_count=2,
            ),
            {},
            NOW,
        )

        self.assertIn(
            "duplicate_urls",
            classification["warnings"],
        )

    def test_missing_age_does_not_mean_stale(self):
        classification = health.classify(
            result("Source", "ok", latest_item_age_hours=None),
            {},
            NOW,
        )

        self.assertNotIn("stale", classification["warnings"])


class TestStateTransitions(unittest.TestCase):

    def test_healthy_to_failing(self):
        previous = {
            "version": 1,
            "sources": {
                "Source": {
                    "state": "ok",
                    "first_failed_at": None,
                    "last_ok_at": "2026-12-01T08:00:00Z",
                    "last_error": None,
                    "last_http_status": 200,
                }
            },
        }

        updated, changed = health.update_state(
            previous,
            [result(
                "Source",
                "http_error",
                http_status=503,
                error="HTTP 503",
            )],
            NOW,
        )

        self.assertTrue(changed)

        entry = updated["sources"]["Source"]
        self.assertEqual(entry["state"], "failing")
        self.assertEqual(
            entry["first_failed_at"],
            "2026-12-01T12:00:00Z",
        )
        self.assertEqual(entry["last_ok_at"], "2026-12-01T08:00:00Z")
        self.assertEqual(entry["last_error"], "HTTP 503")
        self.assertEqual(entry["last_http_status"], 503)

    def test_failing_to_healthy(self):
        previous = {
            "version": 1,
            "sources": {
                "Source": {
                    "state": "failing",
                    "first_failed_at": "2026-12-01T06:00:00Z",
                    "last_ok_at": "2026-11-30T12:00:00Z",
                    "last_error": "HTTP 503",
                    "last_http_status": 503,
                }
            },
        }

        updated, changed = health.update_state(
            previous,
            [result("Source", "ok", http_status=200)],
            NOW,
        )

        self.assertTrue(changed)

        entry = updated["sources"]["Source"]
        self.assertEqual(entry["state"], "ok")
        self.assertIsNone(entry["first_failed_at"])
        self.assertEqual(entry["last_ok_at"], "2026-12-01T12:00:00Z")
        self.assertIsNone(entry["last_error"])
        self.assertEqual(entry["last_http_status"], 200)

    def test_repeated_failure_does_not_change_state(self):
        previous = {
            "version": 1,
            "sources": {
                "Source": {
                    "state": "failing",
                    "first_failed_at": "2026-12-01T06:00:00Z",
                    "last_ok_at": "2026-11-30T12:00:00Z",
                    "last_error": "HTTP 503",
                    "last_http_status": 503,
                }
            },
        }

        updated, changed = health.update_state(
            previous,
            [result(
                "Source",
                "timeout",
                error="Read timeout",
            )],
            NOW,
        )

        self.assertFalse(changed)
        self.assertEqual(
            updated["sources"]["Source"],
            previous["sources"]["Source"],
        )

    def test_repeated_success_does_not_change_state(self):
        previous = {
            "version": 1,
            "sources": {
                "Source": {
                    "state": "ok",
                    "first_failed_at": None,
                    "last_ok_at": "2026-12-01T06:00:00Z",
                    "last_error": None,
                    "last_http_status": 200,
                }
            },
        }

        updated, changed = health.update_state(
            previous,
            [result("Source", "ok", http_status=200)],
            NOW,
        )

        self.assertFalse(changed)
        self.assertEqual(
            updated["sources"]["Source"],
            previous["sources"]["Source"],
        )

    def test_first_failure_starts_timer(self):
        updated, changed = health.update_state(
            health._empty_state(),
            [result("Source", "timeout")],
            NOW,
        )

        self.assertTrue(changed)
        entry = updated["sources"]["Source"]
        self.assertEqual(entry["state"], "failing")
        self.assertEqual(
            entry["first_failed_at"],
            "2026-12-01T12:00:00Z",
        )

    def test_initial_success(self):
        updated, changed = health.update_state(
            health._empty_state(),
            [result("Source", "ok", http_status=200)],
            NOW,
        )

        self.assertTrue(changed)
        self.assertEqual(updated["sources"]["Source"]["state"], "ok")

    def test_removed_source_is_preserved(self):
        previous = {
            "version": 1,
            "sources": {
                "Removed Source": {
                    "state": "ok",
                    "first_failed_at": None,
                    "last_ok_at": "2026-12-01T08:00:00Z",
                    "last_error": None,
                    "last_http_status": 200,
                }
            },
        }

        updated, changed = health.update_state(
            previous,
            [result("Another Source", "ok")],
            NOW,
        )

        self.assertIn("Removed Source", updated["sources"])
        self.assertTrue(changed)


class TestStateFiles(unittest.TestCase):

    def test_corrupt_file_starts_empty(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "source_health.json"
            path.write_text("{invalid json", encoding="utf-8")

            state = health.load_state(path)

            self.assertEqual(state, health._empty_state())

    def test_missing_file_starts_empty(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "missing.json"

            state = health.load_state(path)

            self.assertEqual(state, health._empty_state())

    def test_atomic_save_and_reload(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "source_health.json"
            state = {
                "version": 1,
                "sources": {
                    "Source": {
                        "state": "ok",
                        "first_failed_at": None,
                        "last_ok_at": "2026-12-01T12:00:00Z",
                        "last_error": None,
                        "last_http_status": 200,
                    }
                },
            }

            self.assertTrue(health.save_state_atomic(state, path))
            self.assertEqual(health.load_state(path), state)

    def test_unchanged_serialized_content_skips_write(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "source_health.json"
            state = health._empty_state()

            health.save_state_atomic(state, path)

            with patch.object(
                health.os,
                "replace",
                side_effect=AssertionError("Should not write"),
            ):
                saved = health.save_state_atomic(state, path)

            self.assertFalse(saved)

    def test_record_run_does_not_save_unchanged_state(self):
        previous = {
            "version": 1,
            "sources": {
                "Source": {
                    "state": "ok",
                    "first_failed_at": None,
                    "last_ok_at": "2026-12-01T06:00:00Z",
                    "last_error": None,
                    "last_http_status": 200,
                }
            },
        }

        with patch.object(health, "load_state", return_value=previous):
            with patch.object(health, "save_state_atomic") as save:
                with patch.object(health, "write_step_summary"):
                    health.record_run(
                        [result("Source", "ok", http_status=200)],
                        now=NOW,
                    )

        save.assert_not_called()

    def test_write_failure_does_not_raise(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "source_health.json"
            state = {
                "version": 1,
                "sources": {},
            }

            with patch.object(
                health.os,
                "replace",
                side_effect=OSError("disk failure"),
            ):
                saved = health.save_state_atomic(state, path)

            self.assertFalse(saved)

    def test_record_run_survives_save_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "source_health.json"

            with patch.object(
                health.os,
                "replace",
                side_effect=OSError("disk failure"),
            ):
                with patch.object(health, "write_step_summary") as summary:
                    health.record_run(
                        [result("Source", "ok")],
                        state_path=path,
                        now=NOW,
                    )

            summary.assert_called_once()


class TestRawDates(unittest.TestCase):

    def test_missing_date_returns_none(self):
        entry = SimpleNamespace()

        self.assertIsNone(rss._raw_entry_datetime(entry))

    def test_invalid_date_returns_none(self):
        entry = SimpleNamespace(
            published="not-a-real-date",
            updated=None,
            created=None,
            date=None,
        )

        self.assertIsNone(rss._raw_entry_datetime(entry))

    def test_valid_date_is_parsed(self):
        entry = SimpleNamespace(
            published="2026-12-01T10:00:00+00:00",
        )

        parsed = rss._raw_entry_datetime(entry)

        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.hour, 10)
        self.assertEqual(parsed.tzinfo, UTC)

    def test_future_date_is_excluded_from_age(self):
        future = (NOW + timedelta(hours=3)).isoformat()

        entry = SimpleNamespace(
            published=future,
            link="https://example.com/article",
        )

        metrics = rss._source_health_metrics([entry])

        self.assertIsNone(metrics["latest_item_age_hours"])
        self.assertEqual(metrics["raw_items_count"], 1)

    def test_missing_and_invalid_dates_have_null_age(self):
        entries = [
            SimpleNamespace(link="https://example.com/1"),
            SimpleNamespace(
                published="invalid",
                link="https://example.com/2",
            ),
        ]

        metrics = rss._source_health_metrics(entries)

        self.assertIsNone(metrics["latest_item_age_hours"])


class TestRSSMonitoringIntegration(unittest.TestCase):

    def test_duplicate_urls_are_counted(self):
        entries = [
            SimpleNamespace(
                link="https://example.com/ArticleID/18",
            ),
            SimpleNamespace(
                link="https://example.com/ArticleID/18",
            ),
            SimpleNamespace(
                link="https://example.com/another",
            ),
        ]

        metrics = rss._source_health_metrics(entries)

        self.assertEqual(metrics["duplicate_urls_count"], 1)
        self.assertEqual(metrics["raw_items_count"], 3)

    def test_fetch_returns_same_articles_when_monitoring_fails(self):
        article = MagicMock()

        response = SimpleNamespace(
            status_code=200,
            text="<rss></rss>",
            content=b"<rss></rss>",
        )

        parsed_feed = SimpleNamespace(
            entries=[
                SimpleNamespace(
                    title="Test article",
                    link="https://example.com/article",
                )
            ],
            bozo=False,
        )

        with patch.object(
            rss,
            "load_sources",
            return_value=[
                {
                    "name": "Test Source",
                    "feed_url": "https://example.com/feed",
                }
            ],
        ):
            with patch.object(
                rss.requests,
                "get",
                return_value=response,
            ):
                with patch.object(
                    rss.feedparser,
                    "parse",
                    return_value=parsed_feed,
                ):
                    with patch.object(
                        rss,
                        "_entry_to_article",
                        return_value=article,
                    ):
                        with patch.object(
                            rss,
                            "record_run",
                            side_effect=RuntimeError("monitoring failure"),
                        ):
                            articles = rss.fetch_rss_articles()

        self.assertEqual(articles, [article])
        self.assertIs(articles[0], article)

    def test_timeout_is_recorded_as_timeout(self):
        with patch.object(
            rss,
            "load_sources",
            return_value=[
                {
                    "name": "Test Source",
                    "feed_url": "https://example.com/feed",
                }
            ],
        ):
            with patch.object(
                rss.requests,
                "get",
                side_effect=rss.requests.Timeout("timed out"),
            ):
                with patch.object(rss, "record_run") as recorder:
                    articles = rss.fetch_rss_articles()

        self.assertEqual(articles, [])
        recorded = recorder.call_args.args[0]
        self.assertEqual(recorded[0]["status"], "timeout")

    def test_http_error_is_recorded(self):
        response = SimpleNamespace(
            status_code=503,
            text="Unavailable",
            content=b"",
        )

        with patch.object(
            rss,
            "load_sources",
            return_value=[
                {
                    "name": "Test Source",
                    "feed_url": "https://example.com/feed",
                }
            ],
        ):
            with patch.object(
                rss.requests,
                "get",
                return_value=response,
            ):
                with patch.object(rss, "record_run") as recorder:
                    articles = rss.fetch_rss_articles()

        self.assertEqual(articles, [])
        self.assertEqual(
            recorder.call_args.args[0][0]["status"],
            "http_error",
        )

    def test_html_response_is_recorded(self):
        response = SimpleNamespace(
            status_code=200,
            text="<html><body>Error</body></html>",
            content=b"<html></html>",
        )

        with patch.object(
            rss,
            "load_sources",
            return_value=[
                {
                    "name": "Test Source",
                    "feed_url": "https://example.com/feed",
                }
            ],
        ):
            with patch.object(
                rss.requests,
                "get",
                return_value=response,
            ):
                with patch.object(rss, "record_run") as recorder:
                    rss.fetch_rss_articles()

        self.assertEqual(
            recorder.call_args.args[0][0]["status"],
            "html_instead_of_xml",
        )

    def test_empty_feed_is_recorded(self):
        response = SimpleNamespace(
            status_code=200,
            text="<rss></rss>",
            content=b"<rss></rss>",
        )

        parsed_feed = SimpleNamespace(
            entries=[],
            bozo=False,
        )

        with patch.object(
            rss,
            "load_sources",
            return_value=[
                {
                    "name": "Test Source",
                    "feed_url": "https://example.com/feed",
                }
            ],
        ):
            with patch.object(
                rss.requests,
                "get",
                return_value=response,
            ):
                with patch.object(
                    rss.feedparser,
                    "parse",
                    return_value=parsed_feed,
                ):
                    with patch.object(rss, "record_run") as recorder:
                        rss.fetch_rss_articles()

        self.assertEqual(
            recorder.call_args.args[0][0]["status"],
            "empty_feed",
        )

    def test_all_filtered_is_still_ok(self):
        response = SimpleNamespace(
            status_code=200,
            text="<rss></rss>",
            content=b"<rss></rss>",
        )

        parsed_feed = SimpleNamespace(
            entries=[
                SimpleNamespace(
                    title="Invalid article",
                    link="https://example.com/article",
                )
            ],
            bozo=False,
        )

        with patch.object(
            rss,
            "load_sources",
            return_value=[
                {
                    "name": "Test Source",
                    "feed_url": "https://example.com/feed",
                }
            ],
        ):
            with patch.object(
                rss.requests,
                "get",
                return_value=response,
            ):
                with patch.object(
                    rss.feedparser,
                    "parse",
                    return_value=parsed_feed,
                ):
                    with patch.object(
                        rss,
                        "_entry_to_article",
                        return_value=None,
                    ):
                        with patch.object(rss, "record_run") as recorder:
                            articles = rss.fetch_rss_articles()

        self.assertEqual(articles, [])
        recorded = recorder.call_args.args[0][0]

        self.assertEqual(recorded["status"], "ok")
        self.assertEqual(recorded["raw_items_count"], 1)
        self.assertEqual(recorded["articles_count"], 0)


if __name__ == "__main__":
    unittest.main()

