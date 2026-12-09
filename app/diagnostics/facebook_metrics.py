# app/diagnostics/facebook_metrics.py

"""Read-only diagnostics for Facebook post-edge and Insights metrics."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

from app.processing.history import (
    DEFAULT_HISTORY_PATH,
    infer_post_type,
    load_published_history,
)
from app.publisher.facebook import FacebookPublisher, GRAPH_API_VERSION


LOGGER = logging.getLogger(__name__)

GRAPH_BASE_URL = f"https://graph.facebook.com/{GRAPH_API_VERSION}"

EDGE_METRICS = (
    "reactions",
    "comments",
    "shares",
    "likes",
)

INSIGHTS_METRICS = (
    "post_impressions",
    "post_impressions_unique",
    "post_engaged_users",
    "post_media_view",
    "post_video_views",
)

REEL_TYPES = {
    "standard_reel",
    "map_reel",
}

TEXT_CARD_TYPES = {
    "text_satire",
    "photo_card",
}

VALID_STATUSES = {
    "available",
    "permission_denied",
    "unsupported_metric",
    "temporary_error",
    "not_yet_available",
    "not_requested",
}

REQUEST_TIMEOUT = 15


def _empty_result(status: str = "not_requested") -> Dict[str, Any]:
    """Create a result without inventing a metric value."""
    return {
        "value": None,
        "status": status,
    }


def _classify_error(
    http_status: Optional[int],
    payload: Any,
) -> str:
    """Classify Graph API errors without exposing their messages."""

    if http_status is not None:
        if http_status == 429 or http_status >= 500:
            return "temporary_error"

    error = payload.get("error", {}) if isinstance(payload, dict) else {}

    code = error.get("code")
    error_subcode = error.get("error_subcode")

    try:
        code = int(code) if code is not None else None
        error_subcode = (
            int(error_subcode) if error_subcode is not None else None
        )
    except (TypeError, ValueError):
        code = None
        error_subcode = None

    if code in (10, 200, 294):
        return "permission_denied"

    if code in (12, 100):
        return "unsupported_metric"

    if code == 190:
        return "permission_denied"

    if error_subcode in (33, 2108006):
        return "unsupported_metric"

    if http_status is not None and http_status >= 400:
        return "temporary_error"

    return "temporary_error"


def _safe_request(
    url: str,
    params: Dict[str, Any],
) -> tuple[Optional[Dict[str, Any]], Optional[int], Optional[str]]:
    """Execute one Graph API request without logging secrets or raw bodies."""

    try:
        response = requests.get(
            url,
            params=params,
            timeout=REQUEST_TIMEOUT,
        )

        http_status = response.status_code

        try:
            payload = response.json()
        except (ValueError, TypeError):
            return None, http_status, "temporary_error"

        if not isinstance(payload, dict):
            return None, http_status, "temporary_error"

        if http_status == 200 and "error" not in payload:
            return payload, http_status, None

        status = _classify_error(http_status, payload)
        return None, http_status, status

    except requests.RequestException:
        return None, None, "temporary_error"
    except Exception:
        # Never include exception text: it may contain request details.
        return None, None, "temporary_error"


def _extract_edge_value(
    metric: str,
    payload: Dict[str, Any],
) -> Optional[int]:
    """Extract one edge metric, preserving a genuine zero."""

    if metric == "shares":
        shares = payload.get("shares")

        if not isinstance(shares, dict):
            return None

        value = shares.get("count")

    else:
        edge = payload.get(metric)

        if not isinstance(edge, dict):
            return None

        summary = edge.get("summary")

        if not isinstance(summary, dict):
            return None

        value = summary.get("total_count")

    if value is None:
        return None

    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _extract_insights_value(
    payload: Dict[str, Any],
) -> Optional[Any]:
    """Extract the first Insights value without converting missing data to 0."""

    rows = payload.get("data")

    if not isinstance(rows, list) or not rows:
        return None

    first = rows[0]

    if not isinstance(first, dict):
        return None

    values = first.get("values")

    if isinstance(values, list):
        if not values:
            return None

        first_value = values[0]

        if not isinstance(first_value, dict):
            return None

        return first_value.get("value")

    if "value" in first:
        return first["value"]

    return None


def _probe_edge(
    post_id: str,
    metric: str,
    token: str,
) -> Dict[str, Any]:
    """Probe exactly one post-edge metric."""

    result = _empty_result()

    url = f"{GRAPH_BASE_URL}/{post_id}"

    if metric == "shares":
        field = "shares"
    else:
        field = f"{metric}.summary(true)"

    payload, http_status, error_status = _safe_request(
        url,
        {
            "fields": field,
            "access_token": token,
        },
    )

    if error_status:
        result["status"] = error_status
        return result

    if payload is None:
        result["status"] = "temporary_error"
        return result

    value = _extract_edge_value(metric, payload)

    if value is None:
        result["status"] = "not_yet_available"
        return result

    result["value"] = value
    result["status"] = "available"

    return result


def _probe_insight(
    post_id: str,
    metric: str,
    token: str,
) -> Dict[str, Any]:
    """Request exactly one Insights metric."""

    result = _empty_result()

    url = f"{GRAPH_BASE_URL}/{post_id}/insights"

    payload, http_status, error_status = _safe_request(
        url,
        {
            "metric": metric,
            "access_token": token,
        },
    )

    if error_status:
        result["status"] = error_status
        return result

    if payload is None:
        result["status"] = "temporary_error"
        return result

    value = _extract_insights_value(payload)

    if value is None:
        result["status"] = "not_yet_available"
        return result

    result["value"] = value
    result["status"] = "available"

    return result


def _valid_post_id(entry: Dict[str, Any]) -> str:
    post_id = str(entry.get("post_id") or "").strip()

    if not post_id or "mock" in post_id.lower():
        return ""

    return post_id


def select_sample_posts(
    history: List[Dict[str, Any]],
) -> Dict[str, Optional[Dict[str, Any]]]:
    """Select one existing text/card post and one existing Reel."""

    selected: Dict[str, Optional[Dict[str, Any]]] = {
        "text_card": None,
        "reel": None,
    }

    for entry in history:
        if not isinstance(entry, dict):
            continue

        if not _valid_post_id(entry):
            continue

        post_type = infer_post_type(entry)

        if (
            selected["reel"] is None
            and post_type in REEL_TYPES
        ):
            selected["reel"] = entry

        elif (
            selected["text_card"] is None
            and post_type in TEXT_CARD_TYPES
        ):
            selected["text_card"] = entry

        if all(selected.values()):
            break

    return selected


def _not_requested_post(
    entry: Optional[Dict[str, Any]],
    role: str,
) -> Dict[str, Any]:

    return {
        "role": role,
        "post_id": _valid_post_id(entry or {}),
        "post_type": (
            infer_post_type(entry)
            if entry else None
        ),
        "edges": {
            metric: _empty_result()
            for metric in EDGE_METRICS
        },
        "insights": {
            metric: _empty_result()
            for metric in INSIGHTS_METRICS
        },
        "paths": {
            "primary": "not_requested",
            "fallback": "not_requested",
        },
    }


def _diagnose_post(
    entry: Dict[str, Any],
    role: str,
    token: str,
) -> Dict[str, Any]:

    post_id = _valid_post_id(entry)

    report = _not_requested_post(entry, role)

    if not post_id or not token:
        return report

    report["paths"]["primary"] = (
        f"GET /{post_id} (one edge field per request)"
    )

    for metric in EDGE_METRICS:
        report["edges"][metric] = _probe_edge(
            post_id,
            metric,
            token,
        )

    report["paths"]["fallback"] = (
        f"GET /{post_id} (independent likes probe)"
    )

    for metric in INSIGHTS_METRICS:
        report["insights"][metric] = _probe_insight(
            post_id,
            metric,
            token,
        )

    return report


def run_diagnostics(
    publisher: Optional[FacebookPublisher] = None,
    history: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Run read-only diagnostics against existing published posts."""

    if publisher is None:
        publisher = FacebookPublisher(dry_run=False)

    if history is None:
        history = load_published_history(DEFAULT_HISTORY_PATH)

    if not isinstance(history, list):
        history = []

    samples = select_sample_posts(history)

    token = str(
        getattr(publisher, "access_token", "") or ""
    ).strip()

    report: Dict[str, Any] = {
        "diagnostic": "facebook_metrics",
        "read_only": True,
        "history_path": str(DEFAULT_HISTORY_PATH),
        "posts": [],
    }

    for role, entry in samples.items():
        if entry is None:
            report["posts"].append(
                _not_requested_post(None, role)
            )
            continue

        post_report = _diagnose_post(
            entry,
            role,
            token,
        )

        report["posts"].append(post_report)

    if not token:
        report["token_status"] = "missing"
    else:
        report["token_status"] = "present"

    for post in report["posts"]:
        LOGGER.info(
            "Facebook diagnostics [%s]: primary=%s",
            post["role"],
            post["paths"]["primary"],
        )

        LOGGER.info(
            "Facebook diagnostics [%s]: fallback=%s",
            post["role"],
            post["paths"]["fallback"],
        )

        LOGGER.info(
            "Facebook diagnostics [%s]: shares_status=%s",
            post["role"],
            post["edges"]["shares"]["status"],
        )

    return report


def render_markdown(report: Dict[str, Any]) -> str:
    """Render a safe, token-free GitHub Actions summary."""

    labels = {
        "available": "متاح",
        "permission_denied": "رفض صلاحيات",
        "unsupported_metric": "مقياس غير مدعوم",
        "temporary_error": "خطأ مؤقت",
        "not_yet_available": "غير متاح حالياً",
        "not_requested": "لم يُطلب",
    }

    lines = [
        "## Facebook Metrics Diagnostics",
        "",
        "**Mode:** Read-only",
        "",
        "**History:** `data/published_posts.json`",
        "",
        f"**Token:** {report.get('token_status', 'unknown')}",
        "",
    ]

    for post in report.get("posts", []):
        role = post.get("role", "unknown")

        title = (
            "منشور نصي / بطاقة"
            if role == "text_card"
            else "ريلز"
        )

        lines.extend([
            f"### {title}",
            "",
            f"- Post ID: `{post.get('post_id') or 'غير موجود'}`",
            f"- Post type: `{post.get('post_type') or 'غير معروف'}`",
            "",
            "| النوع | المقياس | القيمة | الحالة |",
            "|---|---|---:|---|",
        ])

        for metric, result in post.get("edges", {}).items():
            status = result.get("status", "not_requested")
            value = result.get("value")

            lines.append(
                f"| Edge | `{metric}` | "
                f"{value if value is not None else 'null'} | "
                f"{labels.get(status, status)} |"
            )

        for metric, result in post.get("insights", {}).items():
            status = result.get("status", "not_requested")
            value = result.get("value")

            lines.append(
                f"| Insights | `{metric}` | "
                f"{value if value is not None else 'null'} | "
                f"{labels.get(status, status)} |"
            )

        # Translate shares status exactly like the table statuses.
        shares_status = post["edges"]["shares"]["status"]

        lines.extend([
            "",
            f"- Primary path: `{post['paths']['primary']}`",
            f"- Fallback path: `{post['paths']['fallback']}`",
            f"- Shares status: "
            f"`{labels.get(shares_status, shares_status)}`",
            "",
        ])

    lines.extend([
        "---",
        "",
        "_This report does not modify publishing history, "
        "engagement scores, or learning weights._",
    ])

    return "\n".join(lines)


def write_github_summary(
    report: Dict[str, Any],
    summary_path: Optional[str] = None,
) -> bool:
    """Append the diagnostic report to GITHUB_STEP_SUMMARY only."""

    path = summary_path or os.environ.get("GITHUB_STEP_SUMMARY")

    if not path:
        return False

    markdown = render_markdown(report)

    with open(path, "a", encoding="utf-8") as summary_file:
        summary_file.write(markdown)
        summary_file.write("\n")

    return True


def main() -> int:
    """GitHub Actions entry point."""

    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s: %(message)s",
    )

    try:
        report = run_diagnostics()
        written = write_github_summary(report)

        if not written:
            LOGGER.error(
                "GITHUB_STEP_SUMMARY is not available."
            )
            return 1

        return 0

    except Exception:
        LOGGER.error("Facebook diagnostics failed.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
