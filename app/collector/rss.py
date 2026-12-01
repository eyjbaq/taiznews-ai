"""RSS/Atom collector for configured Yemeni news sources."""

from __future__ import annotations

import calendar
import logging
import re
import time
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import feedparser
import requests
import yaml
from dateutil import parser as date_parser

from .base import Article, article_id_for_url

LOGGER = logging.getLogger(__name__)
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "sources.yaml"
RSS_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*;q=0.8",
}

# Monitoring is optional and must never prevent RSS collection.
try:
    from app.monitoring.source_health import build_result, record_run
except ImportError:
    try:
        from ..monitoring.source_health import build_result, record_run
    except ImportError:
        build_result = None
        record_run = None


def load_sources(config_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Load and validate the RSS source list from YAML."""

    path = Path(config_path or DEFAULT_CONFIG_PATH)
    with path.open("r", encoding="utf-8") as config_file:
        config = yaml.safe_load(config_file) or {}

    sources = config.get("sources", [])
    if not isinstance(sources, list):
        raise ValueError("sources.yaml must contain a list named 'sources'")

    valid_sources = []
    for source in sources:
        if not isinstance(source, dict) or not source.get("name") or not source.get("feed_url"):
            LOGGER.warning("Skipping malformed RSS source configuration: %r", source)
            continue
        valid_sources.append(source)
    return valid_sources


def load_settings(config_path: Optional[Path] = None) -> Dict[str, Any]:
    """Load the optional settings section from the source configuration."""

    path = Path(config_path or DEFAULT_CONFIG_PATH)
    with path.open("r", encoding="utf-8") as config_file:
        config = yaml.safe_load(config_file) or {}
    return config.get("settings", {})


def _published_datetime(entry: Any) -> datetime:
    """Extract an aware UTC datetime from a feed entry."""

    for parsed_field in ("published_parsed", "updated_parsed", "created_parsed"):
        parsed_value = getattr(entry, parsed_field, None)
        if parsed_value:
            return datetime.fromtimestamp(calendar.timegm(parsed_value), tz=timezone.utc)

    for text_field in ("published", "updated", "created", "date"):
        text_value = getattr(entry, text_field, None)
        if text_value:
            try:
                parsed_date = date_parser.parse(str(text_value))
                return parsed_date.replace(tzinfo=timezone.utc) if parsed_date.tzinfo is None else parsed_date.astimezone(timezone.utc)
            except (TypeError, ValueError, OverflowError):
                LOGGER.debug("Could not parse feed date %r", text_value)

    return datetime.now(timezone.utc)


def _raw_entry_datetime(entry: Any) -> Optional[datetime]:
    """Read a real feed timestamp without using the now() fallback."""

    for parsed_field in (
        "published_parsed",
        "updated_parsed",
        "created_parsed",
    ):
        parsed_value = getattr(entry, parsed_field, None)
        if parsed_value:
            try:
                return datetime.fromtimestamp(
                    calendar.timegm(parsed_value),
                    tz=timezone.utc,
                )
            except (TypeError, ValueError, OverflowError, OSError):
                pass

    for text_field in ("published", "updated", "created", "date"):
        text_value = getattr(entry, text_field, None)
        if text_value:
            try:
                parsed = date_parser.parse(str(text_value))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                return parsed.astimezone(timezone.utc)
            except (TypeError, ValueError, OverflowError, OSError):
                pass

    return None


def _source_health_metrics(
    entries: List[Any],
) -> Dict[str, Any]:
    """Calculate raw feed metrics independently of article conversion."""

    now = datetime.now(timezone.utc)
    valid_dates = []

    urls = []
    for entry in entries:
        try:
            url = str(getattr(entry, "link", "") or "").strip()
            if url:
                urls.append(url)
        except Exception:
            pass

        try:
            published = _raw_entry_datetime(entry)
            if published is not None and published <= now:
                valid_dates.append(published)
        except Exception:
            # A monitoring-only failure must not affect RSS parsing.
            continue

    latest_age = None
    if valid_dates:
        latest_date = max(valid_dates)
        latest_age = max(
            0.0,
            (now - latest_date).total_seconds() / 3600.0,
        )

    duplicate_count = len(urls) - len(set(urls))

    return {
        "raw_items_count": len(entries),
        "latest_item_age_hours": latest_age,
        "duplicate_urls_count": duplicate_count,
    }


def _entry_image_url(entry: Any) -> Optional[str]:
    """Find a usable image URL across common RSS/Atom extensions."""

    for field_name in ("media_content", "media_thumbnail"):
        media_items = getattr(entry, field_name, None) or []
        if media_items and isinstance(media_items, list):
            candidate = media_items[0].get("url")
            if candidate:
                return str(candidate)

    for enclosure in getattr(entry, "enclosures", None) or []:
        candidate = enclosure.get("href") or enclosure.get("url")
        media_type = str(enclosure.get("type", ""))
        if candidate and (media_type.startswith("image/") or not media_type):
            return str(candidate)

    return None


def _has_non_arabic_foreign_script(text: str) -> bool:
    """Detect non-Arabic, non-ASCII-Latin scripts (e.g., CJK / Cyrillic) in outlet names."""
    for ch in text:
        code = ord(ch)
        if code <= 127:
            continue
        is_arabic = (0x0600 <= code <= 0x06FF) or (0x0750 <= code <= 0x077F) or (0x08A0 <= code <= 0x08FF)
        is_common_punct = ch in "«»–—’‘“”•…"
        if not is_arabic and not is_common_punct:
            return True
    return False


def _entry_to_article(entry: Any, source_name: str) -> Optional[Article]:
    title = str(getattr(entry, "title", "")).strip()
    url = str(getattr(entry, "link", "")).strip()
    if not title or not url:
        return None

    # Clean trailing " - <Publisher>" appended by Google News; reject foreign non-Arabic/non-Latin outlets
    if "جوجل نيوز" in source_name and " - " in title:
        headline_part, publisher_part = title.rsplit(" - ", 1)
        publisher_clean = publisher_part.strip()
        if publisher_clean and _has_non_arabic_foreign_script(publisher_clean):
            LOGGER.debug("Skipping Google News article from foreign-script publisher '%s': %s", publisher_clean, title)
            return None
        if headline_part.strip():
            title = headline_part.strip()
    elif _has_non_arabic_foreign_script(title):
        return None

    title = re.sub(r"^(?:\(وسائط متعددة\)\s*)+", "", title).strip()
    if not title:
        return None

    description = getattr(entry, "summary", None) or getattr(entry, "description", None) or ""
    return Article(
        id=article_id_for_url(url),
        title=title,
        url=url,
        source=source_name,
        published_at=_published_datetime(entry),
        description=str(description),
        language="ar",
        image_url=_entry_image_url(entry),
    )


def fetch_rss_articles(
    config_path: Optional[Path] = None,
    timeout: int = 15,
    max_entries_per_source: int = 30,
) -> List[Article]:
    """Fetch configured RSS feeds concurrently and map entries to Article objects."""

    sources = load_sources(config_path)
    articles: List[Article] = []

    monitoring_results: List[Dict[str, Any]] = []
    monitoring_lock = threading.Lock()

    def _fetch_source(source: Dict[str, Any]) -> List[Article]:
        source_name = str(source["name"])
        feed_url = str(source["feed_url"])

        started_at = time.monotonic()
        response_status = None
        status = "exception"
        error = None
        raw_items_count = 0
        articles_count = 0
        latest_item_age_hours = None
        duplicate_urls_count = 0

        try:
            response = requests.get(feed_url, headers=RSS_HEADERS, timeout=timeout)
            response_status = response.status_code

            if response.status_code != 200:
                status = "http_error"
                LOGGER.warning("RSS source failed (%s): HTTP status %d", source_name, response.status_code)
                return []

            text_prefix = response.text.lstrip("\ufeff \t\r\n")[:100].lower()
            if text_prefix.startswith("<!doctype html") or text_prefix.startswith("<html"):
                status = "html_instead_of_xml"
                LOGGER.warning("RSS source skipped (%s): HTML response received instead of XML", source_name)
                return []

            parsed_feed = feedparser.parse(response.content)

            entries = getattr(parsed_feed, "entries", [])
            raw_items_count = len(entries)

            # Metrics are isolated from article conversion.
            try:
                metrics = _source_health_metrics(entries)
                latest_item_age_hours = metrics["latest_item_age_hours"]
                duplicate_urls_count = metrics["duplicate_urls_count"]
            except Exception as metrics_exc:
                LOGGER.warning(
                    "RSS monitoring metrics failed (%s): %s",
                    source_name,
                    metrics_exc,
                )

            if getattr(parsed_feed, "bozo", False) and not entries:
                raise ValueError(f"invalid or empty feed ({parsed_feed.bozo_exception})")

            if not entries:
                status = "empty_feed"
                return []

            source_articles = []
            for entry in entries[:max_entries_per_source]:
                article = _entry_to_article(entry, source_name)
                if article:
                    source_articles.append(article)

            articles_count = len(source_articles)
            status = "ok"

            LOGGER.info("RSS source %s: %d articles", source_name, len(source_articles))
            return source_articles

        except requests.Timeout as exc:
            status = "timeout"
            error = str(exc)
            LOGGER.warning("RSS source failed (%s): %s", source_name, exc)
            return []

        except (requests.RequestException, ValueError, UnicodeError) as exc:
            status = "exception"
            error = str(exc)
            LOGGER.warning("RSS source failed (%s): %s", source_name, exc)
            return []

        finally:
            # Recording is deliberately isolated from the collector's behavior.
            try:
                if build_result is not None:
                    elapsed_ms = (time.monotonic() - started_at) * 1000.0

                    result = build_result(
                        name=source_name,
                        status=status,
                        http_status=response_status,
                        response_time_ms=elapsed_ms,
                        raw_items_count=raw_items_count,
                        articles_count=articles_count,
                        latest_item_age_hours=latest_item_age_hours,
                        duplicate_urls_count=duplicate_urls_count,
                        error=error,
                    )

                    with monitoring_lock:
                        monitoring_results.append(result)

            except Exception as monitoring_exc:
                LOGGER.warning(
                    "Could not record RSS source health (%s): %s",
                    source_name,
                    monitoring_exc,
                )

    from concurrent.futures import ThreadPoolExecutor, as_completed

    with ThreadPoolExecutor(max_workers=min(len(sources), 8)) as executor:
        futures = [executor.submit(_fetch_source, s) for s in sources]
        for future in as_completed(futures):
            try:
                articles.extend(future.result())
            except Exception as e:
                LOGGER.warning("Error fetching RSS source: %s", e)

    # Persist monitoring results only after all source workers have completed.
    try:
        if record_run is not None:
            record_run(monitoring_results)
    except Exception as exc:
        LOGGER.warning("RSS source health recording failed safely: %s", exc)

    return articles

