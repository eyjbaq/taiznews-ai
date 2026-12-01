
"""Non-invasive RSS source health monitoring.

Monitoring must never affect news collection, filtering, or publishing.
Persistent state changes only when a source changes state.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

LOGGER = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_STATE_PATH = PROJECT_ROOT / "data" / "source_health.json"

STATE_VERSION = 1
DEAD_AFTER = timedelta(hours=6)
STALE_AFTER_HOURS = 48
SLOW_AFTER_MS = 10_000


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _normalize_datetime(value: Optional[datetime]) -> datetime:
    """Return an aware UTC datetime."""
    value = value or _utc_now()
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _isoformat(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    return _normalize_datetime(value).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_datetime(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        return _normalize_datetime(parsed)
    except (TypeError, ValueError, OverflowError):
        return None


def build_result(
    name: str,
    status: str,
    http_status: Optional[int] = None,
    response_time_ms: Optional[float] = None,
    raw_items_count: int = 0,
    articles_count: int = 0,
    latest_item_age_hours: Optional[float] = None,
    duplicate_urls_count: int = 0,
    error: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a normalized, serializable result for one source."""

    return {
        "name": str(name),
        "status": status,
        "http_status": http_status,
        "response_time_ms": (
            round(float(response_time_ms), 2)
            if response_time_ms is not None
            else None
        ),
        "raw_items_count": max(0, int(raw_items_count or 0)),
        "articles_count": max(0, int(articles_count or 0)),
        "latest_item_age_hours": (
            round(float(latest_item_age_hours), 2)
            if latest_item_age_hours is not None
            else None
        ),
        "duplicate_urls_count": max(0, int(duplicate_urls_count or 0)),
        "error": str(error)[:500] if error else None,
    }


def classify(
    result: Dict[str, Any],
    state_entry: Optional[Dict[str, Any]] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Classify a source result and return independent warning labels."""

    now = _normalize_datetime(now)
    state_entry = state_entry or {}

    status = result.get("status", "exception")
    warnings: List[str] = []

    if status != "ok":
        first_failed = _parse_datetime(state_entry.get("first_failed_at"))
        if first_failed and now - first_failed >= DEAD_AFTER:
            health = "dead"
        else:
            health = "failing"
    else:
        health = "ok"

    age = result.get("latest_item_age_hours")
    if age is not None:
        try:
            if float(age) > STALE_AFTER_HOURS:
                warnings.append("stale")
        except (TypeError, ValueError):
            pass

    response_time = result.get("response_time_ms")
    if response_time is not None:
        try:
            if float(response_time) > SLOW_AFTER_MS:
                warnings.append("slow")
        except (TypeError, ValueError):
            pass

    raw_count = result.get("raw_items_count", 0)
    article_count = result.get("articles_count", 0)

    if status == "ok" and raw_count > 0 and article_count == 0:
        warnings.append("all_items_filtered")

    if result.get("duplicate_urls_count", 0) > 0:
        warnings.append("duplicate_urls")

    return {
        "health": health,
        "status": status,
        "warnings": warnings,
    }


def _empty_state() -> Dict[str, Any]:
    return {
        "version": STATE_VERSION,
        "sources": {},
    }


def update_state(
    previous_state: Optional[Dict[str, Any]],
    results: List[Dict[str, Any]],
    now: Optional[datetime] = None,
) -> Tuple[Dict[str, Any], bool]:
    """Update persistent state only when a source changes state."""

    now = _normalize_datetime(now)

    if not isinstance(previous_state, dict):
        previous_state = _empty_state()

    previous_sources = previous_state.get("sources", {})
    if not isinstance(previous_sources, dict):
        previous_sources = {}

    new_state = {
        "version": STATE_VERSION,
        "sources": {
            name: dict(entry)
            for name, entry in previous_sources.items()
            if isinstance(name, str) and isinstance(entry, dict)
        },
    }

    for result in results:
        if not isinstance(result, dict):
            continue

        name = str(result.get("name", "")).strip()
        if not name:
            continue

        status = result.get("status", "exception")
        is_ok = status == "ok"

        previous = new_state["sources"].get(name, {})
        previous_status = previous.get("state")

        # No previous state: establish the initial observation.
        if previous_status not in ("ok", "failing"):
            if is_ok:
                new_state["sources"][name] = {
                    "state": "ok",
                    "first_failed_at": None,
                    "last_ok_at": _isoformat(now),
                    "last_error": None,
                    "last_http_status": result.get("http_status"),
                }
            else:
                new_state["sources"][name] = {
                    "state": "failing",
                    "first_failed_at": _isoformat(now),
                    "last_ok_at": None,
                    "last_error": result.get("error") or status,
                    "last_http_status": result.get("http_status"),
                }
            continue

        # Same state: preserve all persistent values.
        if (previous_status == "ok") == is_ok:
            continue

        if is_ok:
            new_state["sources"][name] = {
                "state": "ok",
                "first_failed_at": None,
                "last_ok_at": _isoformat(now),
                "last_error": None,
                "last_http_status": result.get("http_status"),
            }
        else:
            new_state["sources"][name] = {
                "state": "failing",
                "first_failed_at": _isoformat(now),
                "last_ok_at": previous.get("last_ok_at"),
                "last_error": result.get("error") or status,
                "last_http_status": result.get("http_status"),
            }

    old_json = json.dumps(
        previous_state,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    new_json = json.dumps(
        new_state,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )

    return new_state, old_json != new_json


def load_state(
    state_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Load persistent state; missing or corrupt files start empty."""

    path = Path(state_path) if state_path else DEFAULT_STATE_PATH

    try:
        with path.open("r", encoding="utf-8") as file:
            data = json.load(file)

        if (
            not isinstance(data, dict)
            or not isinstance(data.get("sources"), dict)
            or data.get("version") != STATE_VERSION
        ):
            LOGGER.warning("Invalid source health state; starting fresh")
            return _empty_state()

        return data

    except FileNotFoundError:
        return _empty_state()
    except (OSError, ValueError, TypeError) as exc:
        LOGGER.warning("Could not load source health state: %s", exc)
        return _empty_state()


def save_state_atomic(
    state: Dict[str, Any],
    state_path: Optional[Path] = None,
) -> bool:
    """Atomically save state, skipping writes when serialized content is equal."""

    path = Path(state_path) if state_path else DEFAULT_STATE_PATH

    try:
        serialized = json.dumps(
            state,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        ) + "\n"

        if path.exists():
            try:
                existing = path.read_text(encoding="utf-8")
                existing_data = json.loads(existing)
                existing_normalized = json.dumps(
                    existing_data,
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                ) + "\n"

                if existing_normalized == serialized:
                    return False
            except (OSError, ValueError, TypeError):
                pass

        path.parent.mkdir(parents=True, exist_ok=True)

        fd, temporary_name = tempfile.mkstemp(
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=str(path.parent),
        )

        try:
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                file.write(serialized)
                file.flush()
                os.fsync(file.fileno())

            os.replace(temporary_name, path)
        except Exception:
            try:
                os.unlink(temporary_name)
            except OSError:
                pass
            raise

        return True

    except Exception as exc:
        LOGGER.warning("Could not save source health state: %s", exc)
        return False


def render_summary_markdown(
    results: List[Dict[str, Any]],
    state: Dict[str, Any],
    now: Optional[datetime] = None,
) -> str:
    """Render a concise GitHub Actions step summary."""

    now = _normalize_datetime(now)
    sources = state.get("sources", {}) if isinstance(state, dict) else {}

    rows = []
    counts = {
        "ok": 0,
        "failing": 0,
        "dead": 0,
    }

    warning_lines: List[str] = []

    for result in results:
        name = str(result.get("name", "Unknown"))
        state_entry = sources.get(name, {})
        classification = classify(result, state_entry, now)

        health = classification["health"]
        counts[health] = counts.get(health, 0) + 1

        labels = {
            "ok": "سليم",
            "failing": "فشل قيد المراقبة",
            "dead": "متعطل",
        }

        status = result.get("status", "exception")
        http_status = result.get("http_status")
        elapsed = result.get("response_time_ms")
        raw = result.get("raw_items_count", 0)
        articles = result.get("articles_count", 0)
        age = result.get("latest_item_age_hours")
        duplicates = result.get("duplicate_urls_count", 0)

        elapsed_text = f"{elapsed:.0f} ms" if elapsed is not None else "—"
        age_text = f"{age:.1f} ساعة" if age is not None else "غير متاح"
        http_text = str(http_status) if http_status is not None else "—"

        rows.append(
            f"| {name} | {labels[health]} | {status} | "
            f"{http_text} | {elapsed_text} | {raw} | "
            f"{articles} | {age_text} | {duplicates} |"
        )

        for warning in classification["warnings"]:
            warning_names = {
                "stale": "راكد تحريرياً",
                "slow": "استجابة بطيئة",
                "all_items_filtered": "جميع العناصر مفلترة",
                "duplicate_urls": "روابط مقالات مكررة",
            }
            warning_lines.append(
                f"- **{name}:** {warning_names.get(warning, warning)}"
            )

        if health in ("failing", "dead"):
            first_failed = _parse_datetime(
                state_entry.get("first_failed_at")
            )
            duration = (
                now - first_failed
                if first_failed and now >= first_failed
                else None
            )
            duration_text = (
                f"{duration.total_seconds() / 3600:.1f} ساعة"
                if duration is not None
                else "غير معروف"
            )
            warning_lines.append(
                f"- **{name}:** فشل مستمر منذ {duration_text}"
            )

        if result.get("error"):
            error = str(result["error"]).replace("\n", " ")[:180]
            if health != "ok":
                warning_lines.append(f"  - التفاصيل: `{error}`")

    lines = [
        "## RSS Source Health",
        "",
        f"وقت الفحص: `{_isoformat(now)}`",
        "",
        (
            f"**النتائج:** {counts['ok']} سليم، "
            f"{counts['failing']} فشل قيد المراقبة، "
            f"{counts['dead']} متعطل."
        ),
        "",
        "| المصدر | الصحة | نتيجة الفحص | HTTP | الزمن | الخام | المقالات | عمر أحدث مقال | المكرر |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|",
    ]

    lines.extend(rows)

    if warning_lines:
        lines.extend(["", "### التحذيرات", ""])
        lines.extend(warning_lines)
    else:
        lines.extend(["", "لا توجد تحذيرات إضافية."])

    return "\n".join(lines) + "\n"


def write_step_summary(markdown: str) -> bool:
    """Append Markdown to GitHub Actions summary when available."""

    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path:
        return False

    try:
        with open(summary_path, "a", encoding="utf-8") as file:
            file.write(markdown)
            file.write("\n")
        return True
    except Exception as exc:
        LOGGER.warning("Could not write source health step summary: %s", exc)
        return False


def record_run(
    results: List[Dict[str, Any]],
    state_path: Optional[Path] = None,
    now: Optional[datetime] = None,
) -> None:
    """Record one monitoring run. This function must never raise."""

    try:
        now = _normalize_datetime(now)
        previous = load_state(state_path)
        updated, changed = update_state(previous, results, now)

        if changed:
            save_state_atomic(updated, state_path)

        markdown = render_summary_markdown(results, updated, now)
        write_step_summary(markdown)

    except Exception as exc:
        LOGGER.warning("Source health monitoring failed safely: %s", exc)

