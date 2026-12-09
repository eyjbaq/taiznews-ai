
"""Read-only weekly performance report from stored publication history.

No Facebook API calls, publishing, Gemini calls, or history mutations.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple


LOGGER = logging.getLogger(__name__)

DEFAULT_HISTORY_PATH = (
    Path(__file__).resolve().parent.parent.parent
    / "data"
    / "published_posts.json"
)

YEMEN_TZ = timezone(timedelta(hours=3))
PEAK_START_HOUR = 16
PEAK_END_HOUR = 20  # نافذة الذروة [16:00, 20:00)

REEL_TYPES = {"standard_reel", "map_reel"}
REQUIRED_METRICS = ("reactions", "comments", "shares")


def _parse_datetime(value: Any) -> Optional[datetime]:
    """Parse an ISO timestamp. Naive legacy timestamps are treated as UTC."""
    if not isinstance(value, str) or not value.strip():
        return None

    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        return None

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)

    try:
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def load_history(path: Path = DEFAULT_HISTORY_PATH) -> List[Dict[str, Any]]:
    """Load stored history without modifying it."""
    try:
        with path.open("r", encoding="utf-8") as history_file:
            payload = json.load(history_file)
    except FileNotFoundError:
        LOGGER.warning("Publication history file was not found: %s", path)
        return []
    except (OSError, UnicodeError, json.JSONDecodeError):
        LOGGER.exception("Could not read publication history.")
        raise

    if not isinstance(payload, list):
        raise ValueError("published_posts.json must contain a JSON list.")

    return [item for item in payload if isinstance(item, dict)]


def _post_type(entry: Dict[str, Any]) -> str:
    explicit = str(entry.get("post_type") or "").strip()
    if explicit:
        return explicit

    post_url = str(entry.get("post_url") or "").lower()
    if "/reel/" in post_url or "watch/?v=" in post_url:
        return "standard_reel"

    return "photo_card"


def _group_label(value: Any) -> str:
    if value is None or not str(value).strip():
        return "غير محدد"
    return str(value).strip()


def _metric_values(
    entry: Dict[str, Any],
) -> Optional[Dict[str, int]]:
    """Return complete, non-negative raw metrics; never infer missing values."""
    metrics = entry.get("metrics")
    if not isinstance(metrics, dict):
        return None

    values: Dict[str, int] = {}

    for key in REQUIRED_METRICS:
        value = metrics.get(key)

        # bool is an int subclass, but is not a valid metric count.
        if isinstance(value, bool):
            return None

        try:
            number = int(value)
        except (TypeError, ValueError, OverflowError):
            return None

        if number < 0:
            return None

        # Do not silently accept values such as 2.5 or "2.5".
        if isinstance(value, float) and not value.is_integer():
            return None
        if isinstance(value, str) and value.strip() != str(number):
            return None

        values[key] = number

    return values


def _measurement_age_hours(entry: Dict[str, Any]) -> Optional[float]:
    published = _parse_datetime(entry.get("published_at"))
    measured = _parse_datetime(entry.get("metrics_updated_at"))

    if published is None or measured is None:
        return None

    seconds = (measured - published).total_seconds()
    if seconds <= 0:
        return None

    return seconds / 3600.0


def _prepare_entry(entry: Dict[str, Any]) -> Dict[str, Any]:
    """Derive report-only fields; do not mutate the source entry."""
    published_utc = _parse_datetime(entry.get("published_at"))
    published_yemen = (
        published_utc.astimezone(YEMEN_TZ)
        if published_utc is not None
        else None
    )

    metrics = _metric_values(entry)
    age_hours = _measurement_age_hours(entry) if metrics is not None else None

    weighted_raw = None
    weighted_per_hour = None

    if metrics is not None:
        weighted_raw = (
            metrics["reactions"]
            + 3 * metrics["comments"]
            + 5 * metrics["shares"]
        )

        if age_hours is not None:
            weighted_per_hour = weighted_raw / age_hours

    post_type = _post_type(entry)

    return {
        "category": _group_label(entry.get("category")),
        "post_type": post_type,
        "scope": _group_label(entry.get("scope")),
        "published_hour": (
            published_yemen.hour if published_yemen is not None else None
        ),
        "is_peak": (
            PEAK_START_HOUR <= published_yemen.hour < PEAK_END_HOUR
            if published_yemen is not None
            else None
        ),
        "has_metrics_object": isinstance(entry.get("metrics"), dict),
        "metrics": metrics,
        "measurement_age_hours": age_hours,
        "weighted_raw": weighted_raw,
        "weighted_per_hour": weighted_per_hour,
        "reel_shares_zero": (
            post_type in REEL_TYPES
            and metrics is not None
            and metrics["shares"] == 0
        ),
    }


def _median(values: Iterable[float]) -> Optional[float]:
    collected = list(values)
    if not collected:
        return None
    return float(statistics.median(collected))


def _fmt_number(value: Optional[float], decimals: int = 1) -> str:
    if value is None:
        return "غير متاح"
    return f"{value:,.{decimals}f}"


def _fmt_percent(numerator: int, denominator: int) -> str:
    if denominator <= 0:
        return "غير متاح"
    return f"{100.0 * numerator / denominator:.1f}%"


def _safe_markdown(value: Any) -> str:
    """Prevent stored text from breaking the Markdown table layout."""
    text = str(value)
    return text.replace("|", r"\|").replace("\n", " ").replace("\r", " ")


def _group_stats(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    total = len(rows)
    missing_metrics = sum(not row["has_metrics_object"] for row in rows)
    incomplete_metrics = sum(
        row["has_metrics_object"] and row["metrics"] is None
        for row in rows
    )

    complete_rows = [row for row in rows if row["metrics"] is not None]
    scored_rows = [
        row for row in rows if row["weighted_per_hour"] is not None
    ]

    ages = [
        row["measurement_age_hours"]
        for row in complete_rows
        if row["measurement_age_hours"] is not None
    ]

    reactions = [row["metrics"]["reactions"] for row in complete_rows]
    comments = [row["metrics"]["comments"] for row in complete_rows]
    shares = [row["metrics"]["shares"] for row in complete_rows]

    reel_zero_shares = sum(row["reel_shares_zero"] for row in rows)

    return {
        "total": total,
        "missing_metrics": missing_metrics,
        "incomplete_metrics": incomplete_metrics,
        "complete_count": len(complete_rows),
        "scored_count": len(scored_rows),
        "missing_ratio": _fmt_percent(missing_metrics, total),
        "median_age": _median(ages),
        "median_reactions": _median(reactions),
        "median_comments": _median(comments),
        "median_shares": _median(shares),
        "median_weighted_raw": _median(
            row["weighted_raw"] for row in complete_rows
        ),
        "median_weighted_per_hour": _median(
            row["weighted_per_hour"] for row in scored_rows
        ),
        "reel_shares_zero": reel_zero_shares,
    }


def _group_rows(
    rows: List[Dict[str, Any]],
    key_function,
) -> Dict[str, List[Dict[str, Any]]]:
    grouped: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

    for row in rows:
        key = key_function(row)
        if key is not None:
            grouped[str(key)].append(row)

    return grouped


def _render_group_section(
    title: str,
    grouped: Dict[str, List[Dict[str, Any]]],
) -> List[str]:
    lines = [
        f"### {title}",
        "",
        "| المجموعة | المنشورات | المقاييس المتاحة | بلا مقاييس | مقاييس ناقصة | وسيط عمر القياس (ساعة) | وسيط التفاعل الخام الموزون | وسيط الموزون/ساعة | وسيط التفاعلات | وسيط التعليقات | وسيط المشاركات | ريلز بمشاركات صفر |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]

    for label in sorted(grouped):
        group = grouped[label]
        stats = _group_stats(group)

        lines.append(
            "| "
            + " | ".join([
                _safe_markdown(label),
                str(stats["total"]),
                str(stats["complete_count"]),
                stats["missing_ratio"],
                str(stats["incomplete_metrics"]),
                _fmt_number(stats["median_age"]),
                _fmt_number(stats["median_weighted_raw"]),
                _fmt_number(stats["median_weighted_per_hour"], 2),
                _fmt_number(stats["median_reactions"]),
                _fmt_number(stats["median_comments"]),
                _fmt_number(stats["median_shares"]),
                str(stats["reel_shares_zero"]),
            ])
            + " |"
        )

        if stats["total"] < 10:
            lines.append(
                f"\n> تنبيه: عينة صغيرة في مجموعة "
                f"**{_safe_markdown(label)}** "
                f"({stats['total']} منشورات؛ أقل من 10)."
            )

    if not grouped:
        lines.append("| لا توجد بيانات قابلة للتجميع | 0 | 0 | غير متاح | 0 | غير متاح | غير متاح | غير متاح | غير متاح | غير متاح | غير متاح | 0 |")

    lines.append("")
    return lines


def build_report(history: List[Dict[str, Any]]) -> str:
    """Build the complete Arabic report from stored history."""
    prepared = [_prepare_entry(entry) for entry in history]
    total = len(prepared)

    missing_metrics = sum(not row["has_metrics_object"] for row in prepared)
    incomplete_metrics = sum(
        row["has_metrics_object"] and row["metrics"] is None
        for row in prepared
    )
    complete_metrics = sum(row["metrics"] is not None for row in prepared)
    scored = sum(row["weighted_per_hour"] is not None for row in prepared)

    valid_timestamps = sum(row["published_hour"] is not None for row in prepared)
    age_values = [
        row["measurement_age_hours"]
        for row in prepared
        if row["measurement_age_hours"] is not None
    ]

    lines = [
        "# تقرير أداء المنشورات — تشخيص أسبوعي",
        "",
        "**نوع التقرير:** وصفي، قراءة فقط. لا توصيات ولا قرارات تلقائية.",
        "**مصدر البيانات:** `data/published_posts.json` المخزّن في المستودع.",
        f"**عدد السجلات المقروءة:** {total}",
        f"**منشورات بمقاييس مكتملة:** {complete_metrics}",
        f"**منشورات بلا كائن مقاييس (`metrics=null` أو مفقود):** "
        f"{missing_metrics} ({_fmt_percent(missing_metrics, total)})",
        f"**منشورات بمقاييس ناقصة أو غير صالحة:** {incomplete_metrics}",
        f"**منشورات صالحة لحساب المقياس لكل ساعة:** {scored}",
        f"**سجلات لها ساعة نشر قابلة للتحليل:** {valid_timestamps}",
        f"**وسيط عمر القياس:** {_fmt_number(_median(age_values))} ساعة",
        "",
        "## تعريف المقاييس وحدود المقارنة",
        "",
        "- **التفاعل الخام الموزون:** `reactions + (3 × comments) + (5 × shares)`.",
        "- **المقياس الموزون لكل ساعة:** التفاعل الخام الموزون ÷ "
        "`(metrics_updated_at - published_at)` بالساعات.",
        "- عمر القياس هو الفترة بين وقت النشر ووقت تحديث المقاييس المخزّن، "
        "وليس عمر المنشور عند تشغيل التقرير.",
        "- لا يُستخدم `engagement_score` المخزّن؛ يعاد الحساب من القيم الخام "
        "لتجنب خلط تعريفات مختلفة.",
        "- المنشور الذي تنقصه إحدى القيم الثلاث لا يدخل حساب المقياس الموزون.",
        "- ساعة النشر محسوبة بتوقيت اليمن (UTC+3). نافذة الذروة هي "
        "`16:00` إلى ما قبل `20:00`.",
        "- **مهم بشأن الريلز:** قيمة `shares=0` تُعرض كحالة تحتاج الانتباه؛ "
        "السجل الحالي لا يثبت هل الصفر حقيقي أم أن المشاركات لم تكن متاحة "
        "في مسار القياس. لذلك لا نفترض أنها صفر مؤكّد.",
        "- نسبة «بلا مقاييس» تخص `metrics=null` أو الحقل المفقود. "
        "المقاييس الموجودة لكن غير المكتملة تُعرض في عمود مستقل.",
        "",
        "كل مجموعة يقل حجمها عن 10 منشورات تحمل تنبيهاً صريحاً؛ "
        "ولا ينبغي التعامل مع وسيطها كمقارنة قوية.",
        "",
    ]

    if total == 0:
        lines.extend([
            "> لا توجد سجلات منشورات لعرضها. تحقق من ملف سجل المنشورات.",
            "",
        ])
        return "\n".join(lines)

    lines.extend(
        _render_group_section(
            "حسب الموضوع (category الحالي)",
            _group_rows(prepared, lambda row: row["category"]),
        )
    )

    lines.extend(
        _render_group_section(
            "حسب الصيغة (post_type)",
            _group_rows(prepared, lambda row: row["post_type"]),
        )
    )

    lines.extend(
        _render_group_section(
            "حسب النطاق (scope)",
            _group_rows(prepared, lambda row: row["scope"]),
        )
    )

    lines.extend(
        _render_group_section(
            "حسب ساعة النشر بتوقيت اليمن",
            _group_rows(
                prepared,
                lambda row: (
                    f"{row['published_hour']:02d}:00"
                    if row["published_hour"] is not None
                    else None
                ),
            ),
        )
    )

    lines.extend(
        _render_group_section(
            "حسب نافذة الذروة (16:00–20:00)",
            _group_rows(
                prepared,
                lambda row: (
                    "داخل الذروة"
                    if row["is_peak"] is True
                    else "خارج الذروة"
                    if row["is_peak"] is False
                    else None
                ),
            ),
        )
    )

    lines.extend([
        "---",
        "",
        "_هذا التقرير يصف البيانات المخزّنة فقط. لا يجلب بيانات من Facebook، "
        "ولا يغيّر سجل المنشورات أو أوزان التعلم أو قرارات النشر._",
        "",
    ])

    return "\n".join(lines)


def write_github_summary(
    markdown: str,
    summary_path: Optional[str] = None,
) -> bool:
    """Append report to GitHub Actions step summary, if available."""
    path = summary_path or os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return False

    with open(path, "a", encoding="utf-8") as summary_file:
        summary_file.write(markdown)
        summary_file.write("\n")

    return True


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build a read-only weekly report from published_posts.json."
    )
    parser.add_argument(
        "--history",
        default=str(DEFAULT_HISTORY_PATH),
        help="Path to the stored published-posts JSON file.",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s: %(message)s",
    )

    try:
        history = load_history(Path(args.history))
        markdown = build_report(history)

        # Always print to the workflow log.
        print(markdown)

        # Also populate the GitHub Actions Summary when available.
        if write_github_summary(markdown):
            LOGGER.info("Weekly performance report added to job summary.")
        else:
            LOGGER.info(
                "GITHUB_STEP_SUMMARY unavailable; report printed to log only."
            )

        return 0

    except Exception:
        LOGGER.exception("Weekly performance report failed.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
