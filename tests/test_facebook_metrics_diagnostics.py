# tests/test_facebook_metrics_diagnostics.py

import pytest

from app.diagnostics import facebook_metrics as diagnostics


TEST_TOKEN = "FAKE_TEST_TOKEN_NEVER_REAL"

TEXT_POST = {
    "post_id": "123456_111",
    "post_type": "photo_card",
    "post_url": "https://facebook.com/post/111",
    "headline": "Test card",
    "metrics": {
        "engagement_score": 99,
    },
}

REEL_POST = {
    "post_id": "123456_222",
    "post_type": "standard_reel",
    "post_url": "https://facebook.com/reel/222",
    "headline": "Test reel",
}


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload


class FakePublisher:
    def __init__(self, token=TEST_TOKEN):
        self.access_token = token
        self.dry_run = False

    def fetch_post_metrics(self, post_id):
        raise AssertionError(
            "Diagnostics must never call fetch_post_metrics"
        )


def edge_payload(metric, value):
    if metric == "shares":
        return {"shares": {"count": value}}

    return {
        metric: {
            "summary": {
                "total_count": value,
            }
        }
    }


def success_get(url, params, timeout):
    if url.endswith("/insights"):
        metric = params["metric"]
        return FakeResponse(
            200,
            {
                "data": [
                    {
                        "name": metric,
                        "values": [
                            {"value": 123}
                        ],
                    }
                ]
            },
        )

    metric = params["fields"].split(".")[0]

    values = {
        "reactions": 12,
        "comments": 4,
        "shares": 3,
        "likes": 10,
    }

    return FakeResponse(
        200,
        edge_payload(metric, values[metric]),
    )


def run_single_post(monkeypatch, post, request_handler):
    monkeypatch.setattr(
        diagnostics.requests,
        "get",
        request_handler,
    )

    report = diagnostics.run_diagnostics(
        publisher=FakePublisher(),
        history=[post],
    )

    # run_diagnostics always preserves the fixed sample order:
    # text_card first, then reel. Select the actual requested post.
    return next(
        p for p in report["posts"]
        if p["post_id"] == post["post_id"]
    )


def test_post_metrics_edges_success(monkeypatch):
    post = run_single_post(
        monkeypatch,
        TEXT_POST,
        success_get,
    )

    assert post["role"] == "text_card"

    assert post["edges"]["reactions"] == {
        "value": 12,
        "status": "available",
    }

    assert post["edges"]["comments"] == {
        "value": 4,
        "status": "available",
    }

    assert post["edges"]["shares"] == {
        "value": 3,
        "status": "available",
    }

    assert post["edges"]["likes"] == {
        "value": 10,
        "status": "available",
    }


def test_reel_metrics_edges_success(monkeypatch):
    post = run_single_post(
        monkeypatch,
        REEL_POST,
        success_get,
    )

    assert post["role"] == "reel"

    for metric in diagnostics.EDGE_METRICS:
        assert post["edges"][metric]["status"] == "available"


def test_insights_metrics_are_requested_separately(monkeypatch):
    calls = []

    def fake_get(url, params, timeout):
        calls.append((url, params.copy()))

        if url.endswith("/insights"):
            metric = params["metric"]
            return FakeResponse(
                200,
                {
                    "data": [
                        {
                            "name": metric,
                            "values": [
                                {"value": 50}
                            ],
                        }
                    ]
                },
            )

        metric = params["fields"].split(".")[0]

        return FakeResponse(
            200,
            edge_payload(metric, 1),
        )

    post = run_single_post(
        monkeypatch,
        TEXT_POST,
        fake_get,
    )

    insights_calls = [
        (url, params)
        for url, params in calls
        if url.endswith("/insights")
    ]

    assert len(insights_calls) == len(
        diagnostics.INSIGHTS_METRICS
    )

    requested_metrics = [
        params["metric"]
        for _, params in insights_calls
    ]

    assert requested_metrics == list(
        diagnostics.INSIGHTS_METRICS
    )

    assert len(set(requested_metrics)) == len(
        requested_metrics
    )

    assert all(
        post["insights"][metric]["status"] == "available"
        for metric in diagnostics.INSIGHTS_METRICS
    )

    assert "post_media_view" in requested_metrics


def test_permission_denied_is_not_zero(monkeypatch):
    def fake_get(url, params, timeout):
        return FakeResponse(
            403,
            {
                "error": {
                    "code": 200,
                    "message": "Permission denied",
                }
            },
        )

    post = run_single_post(
        monkeypatch,
        TEXT_POST,
        fake_get,
    )

    result = post["edges"]["reactions"]

    assert result["status"] == "permission_denied"
    assert result["value"] is None


def test_unsupported_metric_is_reported(monkeypatch):
    def fake_get(url, params, timeout):
        if url.endswith("/insights"):
            return FakeResponse(
                400,
                {
                    "error": {
                        "code": 100,
                        "message": "Unsupported metric",
                    }
                },
            )

        metric = params["fields"].split(".")[0]

        return FakeResponse(
            200,
            edge_payload(metric, 1),
        )

    post = run_single_post(
        monkeypatch,
        TEXT_POST,
        fake_get,
    )

    result = post["insights"]["post_media_view"]

    assert result["status"] == "unsupported_metric"
    assert result["value"] is None


def test_temporary_error_is_reported(monkeypatch):
    def fake_get(url, params, timeout):
        return FakeResponse(
            503,
            {
                "error": {
                    "message": "Temporary server failure",
                }
            },
        )

    post = run_single_post(
        monkeypatch,
        REEL_POST,
        fake_get,
    )

    result = post["edges"]["shares"]

    assert result["status"] == "temporary_error"
    assert result["value"] is None


def test_no_token_or_raw_response_in_summary(monkeypatch, tmp_path):
    raw_secret = "RAW_GRAPH_RESPONSE_SECRET"
    fake_token = "FAKE_ACCESS_TOKEN_SECRET"

    def fake_get(url, params, timeout):
        return FakeResponse(
            403,
            {
                "error": {
                    "code": 200,
                    "message": raw_secret,
                }
            },
        )

    monkeypatch.setattr(
        diagnostics.requests,
        "get",
        fake_get,
    )

    publisher = FakePublisher(token=fake_token)

    report = diagnostics.run_diagnostics(
        publisher=publisher,
        history=[TEXT_POST],
    )

    summary_path = tmp_path / "summary.md"

    assert diagnostics.write_github_summary(
        report,
        str(summary_path),
    )

    content = summary_path.read_text(encoding="utf-8")

    assert fake_token not in content
    assert raw_secret not in content

    assert fake_token not in str(report)
    assert raw_secret not in str(report)

    assert "permission_denied" not in content
    assert "رفض صلاحيات" in content


def test_diagnostic_mode_does_not_change_engagement_score(monkeypatch):
    original_post = {
        **TEXT_POST,
        "metrics": {
            "reactions": 10,
            "comments": 5,
            "shares": 2,
            "engagement_score": 35,
        },
    }

    original_metrics = dict(original_post["metrics"])

    def fake_get(url, params, timeout):
        metric = params.get("fields", "").split(".")[0]

        if url.endswith("/insights"):
            return FakeResponse(
                200,
                {
                    "data": [
                        {
                            "values": [
                                {"value": 100}
                            ]
                        }
                    ]
                },
            )

        return FakeResponse(
            200,
            edge_payload(metric, 999),
        )

    monkeypatch.setattr(
        diagnostics.requests,
        "get",
        fake_get,
    )

    report = diagnostics.run_diagnostics(
        publisher=FakePublisher(),
        history=[original_post],
    )

    assert original_post["metrics"] == original_metrics

    assert original_post["metrics"]["engagement_score"] == 35

    assert report["read_only"] is True
