
import json
from datetime import datetime, timedelta, timezone

import pytest

from app.diagnostics.weekly_performance import (
    YEMEN_TZ,
    _measurement_age_hours,
    _metric_values,
    build_report,
    load_history,
    main,
)


def make_entry(
    *,
    published_at="2026-12-08T12:00:00+00:00",
    metrics=None,
    metrics_updated_at="2026-12-08T14:00:00+00:00",
    category="مجتمع",
    post_type="photo_card",
    scope="taiz",
    post_url="https://facebook.com/post/123",
):
    return {
        "published_at": published_at,
        "headline": "عنوان اختباري",
        "body": "نص اختباري",
        "category": category,
        "post_type": post_type,
        "voice_id": "",
        "scope": scope,
        "metrics": metrics,
        "metrics_updated_at": metrics_updated_at,
        "article_title": "خبر اختباري",
        "article_url": "https://example.test/news/1",
        "article_source": "مصدر اختباري",
        "post_id": "123_456",
        "photo_id": "",
        "post_url": post_url,
    }


def complete_metrics(reactions=10, comments=2, shares=1):
    return {
        "reactions": reactions,
        "comments": comments,
        "shares": shares,
        # Deliberately unrelated: report must recompute from raw values.
        "engagement_score": 9999,
    }


def test_metric_formula_and_measurement_age():
    entry = make_entry(metrics=complete_metrics())

    report = build_report([entry])

    # 10 + (3 * 2) + (5 * 1) = 21; age = 2 hours; rate = 10.5
    assert "وسيط التفاعل الخام الموزون" in report
    assert "21.0" in report
    assert "10.50" in report
    assert "9999" not in report


def test_measurement_age_uses_published_and_updated_timestamps():
    entry = make_entry(
        published_at="2026-12-08T12:00:00Z",
        metrics=complete_metrics(),
        metrics_updated_at="2026-12-08T18:30:00Z",
    )

    assert _measurement_age_hours(entry) == pytest.approx(6.5)


def test_naive_legacy_timestamps_are_treated_as_utc():
    entry = make_entry(
        published_at="2026-12-08T12:00:00",
        metrics=complete_metrics(),
        metrics_updated_at="2026-12-08T14:00:00",
    )

    assert _measurement_age_hours(entry) == pytest.approx(2.0)


def test_zero_or_negative_measurement_age_is_not_scored():
    entry = make_entry(
        published_at="2026-12-08T14:00:00Z",
        metrics=complete_metrics(),
        metrics_updated_at="2026-12-08T14:00:00Z",
    )

    assert _measurement_age_hours(entry) is None

    report = build_report([entry])
    assert "صالحة لحساب المقياس لكل ساعة:** 0" in report


def test_null_metrics_are_counted_as_missing():
    entries = [
        make_entry(metrics=None, metrics_updated_at=None),
        make_entry(metrics=complete_metrics()),
    ]

    report = build_report(entries)

    assert "بلا كائن مقاييس (`metrics=null` أو مفقود):** 1 (50.0%)" in report
    assert "منشورات بمقاييس مكتملة:** 1" in report


def test_incomplete_metrics_are_not_silently_treated_as_zero():
    incomplete = {
        "reactions": 10,
        "comments": 2,
        # shares intentionally absent
        "engagement_score": 16,
    }

    assert _metric_values(make_entry(metrics=incomplete)) is None

    report = build_report([make_entry(metrics=incomplete)])
    assert "منشورات بمقاييس ناقصة أو غير صالحة:** 1" in report
    assert "صالحة لحساب المقياس لكل ساعة:** 0" in report


def test_negative_boolean_and_fractional_metrics_are_rejected():
    assert _metric_values(
        make_entry(metrics=complete_metrics(reactions=-1))
    ) is None

    assert _metric_values(
        make_entry(metrics=complete_metrics(reactions=True))
    ) is None

    fractional = complete_metrics()
    fractional["shares"] = 1.5
    assert _metric_values(make_entry(metrics=fractional)) is None


def test_reel_with_zero_shares_is_explicitly_flagged():
    entry = make_entry(
        post_type="standard_reel",
        metrics=complete_metrics(shares=0),
    )

    report = build_report([entry])

    assert "shares=0" in report
    assert "لا يثبت هل الصفر حقيقي" in report
    assert "ريلز بمشاركات صفر" in report


def test_yemen_hour_and_peak_window_are_used():
    # 14:00 UTC = 17:00 Yemen time, inside the peak window.
    peak = make_entry(
        published_at="2026-12-08T14:00:00Z",
        metrics=complete_metrics(),
    )

    # 10:00 UTC = 13:00 Yemen time, outside the peak window.
    off_peak = make_entry(
        published_at="2026-12-08T10:00:00Z",
        metrics=complete_metrics(),
    )

    report = build_report([peak, off_peak])

    assert "17:00" in report
    assert "13:00" in report
    assert "داخل الذروة" in report
    assert "خارج الذروة" in report


def test_legacy_post_type_is_inferred_from_reel_url():
    legacy = make_entry(
        post_type="",
        post_url="https://facebook.com/reel/987654",
        metrics=complete_metrics(),
    )

    report = build_report([legacy])

    assert "standard_reel" in report


def test_small_groups_are_warned_about():
    entries = [
        make_entry(
            category="أمن",
            metrics=complete_metrics(),
        )
        for _ in range(3)
    ]

    report = build_report(entries)

    assert "عينة صغيرة" in report
    assert "3 منشورات؛ أقل من 10" in report


def test_empty_history_returns_readable_report():
    report = build_report([])

    assert "تقرير أداء المنشورات" in report
    assert "لا توجد سجلات منشورات" in report


def test_old_or_invalid_timestamp_does_not_crash_report():
    entries = [
        make_entry(
            published_at="not-a-date",
            metrics=complete_metrics(),
        ),
        make_entry(
            published_at=None,
            metrics=None,
            metrics_updated_at=None,
        ),
    ]

    report = build_report(entries)

    assert "تقرير أداء المنشورات" in report
    assert "سجلات لها ساعة نشر قابلة للتحليل:** 0" in report


def test_load_history_reads_json_list_without_mutating_file(tmp_path):
    path = tmp_path / "published_posts.json"
    entries = [
        make_entry(metrics=complete_metrics()),
        make_entry(metrics=None, metrics_updated_at=None),
    ]

    original = json.dumps(entries, ensure_ascii=False, indent=2)
    path.write_text(original, encoding="utf-8")

    loaded = load_history(path)

    assert len(loaded) == 2
    assert path.read_text(encoding="utf-8") == original


def test_load_history_ignores_non_dict_legacy_items(tmp_path):
    path = tmp_path / "published_posts.json"
    path.write_text(
        json.dumps([
            make_entry(metrics=complete_metrics()),
            None,
            "invalid-entry",
            123,
        ]),
        encoding="utf-8",
    )

    loaded = load_history(path)

    assert len(loaded) == 1
    assert isinstance(loaded[0], dict)


def test_load_history_rejects_non_list_json(tmp_path):
    path = tmp_path / "published_posts.json"
    path.write_text('{"unexpected": "object"}', encoding="utf-8")

    with pytest.raises(ValueError):
        load_history(path)


def test_main_prints_report_and_writes_github_summary(
    tmp_path,
    monkeypatch,
    capsys,
):
    history_path = tmp_path / "published_posts.json"
    summary_path = tmp_path / "summary.md"

    history_path.write_text(
        json.dumps([
            make_entry(metrics=complete_metrics()),
        ]),
        encoding="utf-8",
    )

    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_path))

    result = main(["--history", str(history_path)])

    captured = capsys.readouterr()

    assert result == 0
    assert "تقرير أداء المنشورات" in captured.out
    assert "تقرير أداء المنشورات" in summary_path.read_text(
        encoding="utf-8"
    )


def test_report_does_not_change_input_objects():
    entry = make_entry(metrics=complete_metrics())
    before = json.dumps(entry, ensure_ascii=False, sort_keys=True)

    build_report([entry])

    after = json.dumps(entry, ensure_ascii=False, sort_keys=True)
    assert after == before
