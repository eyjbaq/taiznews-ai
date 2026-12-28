
import json
from datetime import datetime

import pytest

import app.brain.central_brain as brain_module
from app.brain.central_brain import CentralBrain, YEMEN_TZ


def make_plan(
    tmp_path,
    monkeypatch,
    hour,
    minute=0,
    *,
    photos=2,
    standard_reels=0,
    map_reels=0,
    satire=0,
    yemen_trends=0,
    last_post="",
    last_video="",
):
    memory_path = tmp_path / "memory.json"
    history_path = tmp_path / "history.json"

    history_path.write_text("[]", encoding="utf-8")

    brain = CentralBrain(
        memory_path=memory_path,
        history_path=history_path,
        voice_state_path=tmp_path / "voice.json",
    )

    counts = {
        "photo_card": photos,
        "standard_reel": standard_reels,
        "map_reel": map_reels,
        "text_satire": satire,
        "total_reels": standard_reels + map_reels,
        "yemen_trend_count": yemen_trends,
    }

    monkeypatch.setattr(
        brain_module,
        "get_today_publish_counts",
        lambda path: counts.copy(),
    )

    monkeypatch.setattr(
        brain,
        "_read_recent_history_context",
        lambda: (last_post, last_video),
    )

    now = datetime(
        2026, 12, 28, hour, minute, tzinfo=YEMEN_TZ
    )

    return brain.plan_hourly_run(now)


@pytest.mark.parametrize(
    ("hour", "minute", "photos", "expected"),
    [
        (13, 59, 2, ["photo_card"]),
        (14, 0, 2, ["map_reel", "photo_card"]),
        (20, 59, 2, ["map_reel", "photo_card", "text_satire"]),
        (21, 0, 2, ["photo_card"]),
        (2, 40, 2, ["photo_card"]),
    ],
)
def test_video_window_boundaries(
    tmp_path, monkeypatch, hour, minute, photos, expected
):
    plan = make_plan(
        tmp_path, monkeypatch, hour, minute, photos=photos
    )

    assert plan["allowed_formats"] == expected


@pytest.mark.parametrize(
    ("hour", "minute"),
    [
        (13, 59),
        (21, 0),
        (2, 40),
    ],
)
def test_no_video_outside_window(
    tmp_path, monkeypatch, hour, minute
):
    plan = make_plan(tmp_path, monkeypatch, hour, minute)

    assert not (
        {"standard_reel", "map_reel"}
        & set(plan["allowed_formats"])
    )


def test_photo_after_previous_photo_outside_window(
    tmp_path, monkeypatch
):
    plan = make_plan(
        tmp_path,
        monkeypatch,
        13,
        59,
        last_post="photo_card",
        last_video="map_reel",
    )

    assert plan["allowed_formats"] == ["photo_card"]
    assert plan["should_run"] is True
    assert plan["decision"] == "PUBLISH"


def test_photo_cap_exhausted_never_falls_back_to_video(
    tmp_path, monkeypatch
):
    plan = make_plan(
        tmp_path,
        monkeypatch,
        13,
        59,
        photos=16,
    )

    assert plan["allowed_formats"] == []
    assert plan["should_run"] is False
    assert plan["decision"] == "SKIP"


def test_quiet_hours_preserve_urgent_only_semantics(
    tmp_path, monkeypatch
):
    plan = make_plan(
        tmp_path,
        monkeypatch,
        2,
        40,
        last_post="photo_card",
    )

    assert plan["allowed_formats"] == ["photo_card"]
    assert plan["should_run"] is False
    assert plan["decision"] == "URGENT_ONLY"
    assert plan["allow_urgent_override"] is True
    assert plan["allow_yemen_trend"] is False
    assert plan["is_quiet_hour"] is True
    assert plan["min_importance_score"] == 85


def test_quiet_hours_skip_when_photo_cap_exhausted(
    tmp_path, monkeypatch
):
    plan = make_plan(
        tmp_path,
        monkeypatch,
        2,
        40,
        photos=16,
    )

    assert plan["allowed_formats"] == []
    assert plan["should_run"] is False
    assert plan["decision"] == "SKIP"
    assert plan["allow_urgent_override"] is False
    assert plan["allow_yemen_trend"] is False


def test_text_satire_preserved_outside_video_window(
    tmp_path, monkeypatch
):
    plan = make_plan(
        tmp_path,
        monkeypatch,
        21,
        0,
        photos=3,
    )

    assert plan["allowed_formats"] == [
        "photo_card",
        "text_satire",
    ]
    assert plan["should_run"] is True
    assert plan["decision"] == "PUBLISH"


def test_text_satire_preserved_when_photo_cap_exhausted(
    tmp_path, monkeypatch
):
    plan = make_plan(
        tmp_path,
        monkeypatch,
        21,
        0,
        photos=16,
    )

    assert plan["allowed_formats"] == ["text_satire"]
    assert plan["should_run"] is True
    assert plan["decision"] == "PUBLISH"


def test_mandatory_photo_rule_still_forces_card(
    tmp_path, monkeypatch
):
    plan = make_plan(
        tmp_path,
        monkeypatch,
        20,
        59,
        photos=1,
        last_post="standard_reel",
        last_video="standard_reel",
    )

    assert plan["allowed_formats"] == ["photo_card"]
    assert plan["should_run"] is True


@pytest.mark.parametrize(
    ("hour", "minute", "expected"),
    [
        (13, 59, True),
        (14, 0, True),
        (20, 59, True),
        (21, 0, True),
        (2, 40, False),
    ],
)
def test_peak_hour_meaning_unchanged(
    tmp_path, monkeypatch, hour, minute, expected
):
    plan = make_plan(tmp_path, monkeypatch, hour, minute)

    assert plan["is_peak_hour"] is expected


def test_video_rotation_unchanged_inside_window(
    tmp_path, monkeypatch
):
    after_standard = make_plan(
        tmp_path,
        monkeypatch,
        14,
        0,
        photos=3,
        last_post="standard_reel",
        last_video="standard_reel",
    )

    after_map = make_plan(
        tmp_path,
        monkeypatch,
        14,
        0,
        photos=3,
        last_post="map_reel",
        last_video="map_reel",
    )

    assert after_standard["allowed_formats"][0] == "map_reel"
    assert after_map["allowed_formats"][0] == "standard_reel"
