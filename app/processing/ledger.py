"""Atomic publication ledger for tracking Facebook publishing lifecycle."""

from __future__ import annotations

import json
import logging
import uuid

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.collector.base import Article
from app.ai.models import EditorialPost


LOGGER = logging.getLogger(__name__)

DEFAULT_LEDGER_PATH = (
    Path(__file__).resolve().parents[2]
    / "data"
    / "publication_ledger.json"
)

MAX_LEDGER_ENTRIES = 300
MAX_ERROR_LENGTH = 300


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load_entries(path: Path) -> List[Dict[str, Any]]:
    """Load ledger entries. Raise on malformed data to avoid overwriting it."""
    if not path.exists():
        return []

    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)

    if not isinstance(data, list):
        raise ValueError("Publication ledger must contain a JSON list.")

    if not all(isinstance(item, dict) for item in data):
        raise ValueError("Publication ledger contains an invalid entry.")

    return data


def _save_entries(
    entries: List[Dict[str, Any]],
    path: Path,
) -> None:
    """Atomically persist the newest ledger entries."""
    path.parent.mkdir(parents=True, exist_ok=True)

    temp_file = path.with_suffix(".tmp")

    with open(temp_file, "w", encoding="utf-8") as f:
        json.dump(
            entries[:MAX_LEDGER_ENTRIES],
            f,
            indent=2,
            ensure_ascii=False,
        )

    temp_file.replace(path)


def begin_publication(
    article: Article,
    post: EditorialPost,
    chosen_format: str,
    path: Path = DEFAULT_LEDGER_PATH,
) -> Optional[str]:
    """Record publishing state before contacting Facebook."""
    try:
        entries = _load_entries(path)
        now = _now_iso()
        entry_id = str(uuid.uuid4())

        entry = {
            "id": entry_id,
            "article_url": str(article.url),
            "article_title": str(article.title),
            "article_source": str(article.source),
            "headline": str(post.headline),
            "chosen_format": str(chosen_format),
            "state": "publishing",
            "created_at": now,
            "updated_at": now,
            "publishing_at": now,
            "published_at": None,
            "failed_at": None,
            "unknown_at": None,
            "post_id": None,
            "post_url": None,
            "error": None,
        }

        entries.insert(0, entry)
        _save_entries(entries, path)

        return entry_id

    except Exception as exc:
        LOGGER.exception("Publication ledger: begin_publication failed: %s", exc)
        return None


def _update_entry(
    entry_id: Optional[str],
    updates: Dict[str, Any],
    path: Path,
) -> None:
    """Update one existing entry without creating a replacement record."""
    if not entry_id:
        return

    try:
        entries = _load_entries(path)

        for entry in entries:
            if entry.get("id") == entry_id:
                entry.update(updates)
                entry["updated_at"] = _now_iso()
                _save_entries(entries, path)
                return

        LOGGER.warning(
            "Publication ledger: entry not found for update: %s",
            entry_id,
        )

    except Exception as exc:
        LOGGER.exception("Publication ledger: update failed: %s", exc)


def mark_published(
    entry_id: Optional[str],
    fb_result: Dict[str, Any],
    path: Path = DEFAULT_LEDGER_PATH,
) -> None:
    """Mark a successfully acknowledged Facebook publication."""
    try:
        now = _now_iso()

        _update_entry(
            entry_id,
            {
                "state": "published",
                "published_at": now,
                "post_id": (
                    fb_result.get("post_id")
                    or fb_result.get("id")
                ),
                "post_url": fb_result.get("url"),
                "error": None,
            },
            path,
        )

    except Exception as exc:
        LOGGER.exception("Publication ledger: mark_published failed: %s", exc)


def mark_failed(
    entry_id: Optional[str],
    error: str,
    path: Path = DEFAULT_LEDGER_PATH,
) -> None:
    """Mark a publication attempt that returned no Facebook result."""
    try:
        now = _now_iso()

        _update_entry(
            entry_id,
            {
                "state": "failed",
                "failed_at": now,
                "error": str(error)[:MAX_ERROR_LENGTH],
            },
            path,
        )

    except Exception as exc:
        LOGGER.exception("Publication ledger: mark_failed failed: %s", exc)


def recover_stale_publishing(
    path: Path = DEFAULT_LEDGER_PATH,
) -> List[str]:
    """
    Convert interrupted publishing entries to unknown.

    Return URLs even if persisting the state update fails,
    so the caller can still prevent automatic republishing.
    """
    try:
        entries = _load_entries(path)
        now = _now_iso()
        recovered_urls: List[str] = []
        changed = False

        for entry in entries:
            if entry.get("state") != "publishing":
                continue

            entry["state"] = "unknown"
            entry["unknown_at"] = now
            entry["updated_at"] = now
            entry["error"] = (
                "Previous run ended before publication status was confirmed."
            )

            article_url = str(entry.get("article_url") or "").strip()

            if article_url and article_url not in recovered_urls:
                recovered_urls.append(article_url)

            changed = True

        if changed:
            try:
                _save_entries(entries, path)
            except Exception as exc:
                LOGGER.exception(
                    "Could not persist recovered unknown states: %s",
                    exc,
                )

            LOGGER.warning(
                "Recovered %d interrupted publication(s).",
                len(recovered_urls),
            )

        return recovered_urls

    except Exception as exc:
        LOGGER.exception(
            "Publication ledger: recover_stale_publishing failed: %s",
            exc,
        )
        return []
