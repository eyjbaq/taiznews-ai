# tests/test_facebook_publisher.py
from unittest.mock import Mock, patch

import pytest
import requests

from app.publisher.facebook import (
    FacebookPublisher,
    ReelPublishUnconfirmed,
)

PAGE = "123456"
TOKEN = "fake-token"
VIDEO = "987654"
REELS = f"https://graph.facebook.com/v27.0/{PAGE}/video_reels"
UPLOAD = f"https://rupload.facebook.com/video-upload/v27.0/{VIDEO}"
SCHEDULE = 1900000000


def response(status=200, body=None, *, invalid_json=False):
    r = Mock(status_code=status, text="mock response")
    if invalid_json:
        r.json.side_effect = ValueError("invalid JSON")
    else:
        r.json.return_value = body if body is not None else {}
    return r


@pytest.fixture
def publisher():
    return FacebookPublisher(page_id=PAGE, access_token=TOKEN, dry_run=False)


@pytest.fixture
def media(tmp_path):
    video = tmp_path / "tiny.mp4"
    photo = tmp_path / "tiny.png"
    video.write_bytes(b"fake-video")
    photo.write_bytes(b"fake-image")
    return video, photo


def start():
    return response(body={"video_id": VIDEO, "upload_url": UPLOAD})


@pytest.mark.parametrize("scheduled", [None, SCHEDULE])
def test_reel_success(publisher, media, scheduled):
    with patch("app.publisher.facebook.requests.post", side_effect=[
        start(), response(body={"success": True}),
        response(body={"success": True}),
    ]) as post:
        result = publisher.publish_reel(
            media[0], "caption", title="title",
            scheduled_publish_time=scheduled,
        )

    assert result["id"] == VIDEO
    assert post.call_count == 3
    calls = post.call_args_list
    assert [c.args[0] for c in calls] == [REELS, UPLOAD, REELS]
    assert calls[0].kwargs["json"] == {
        "upload_phase": "start", "access_token": TOKEN,
    }
    assert "json" not in calls[1].kwargs
    finish = calls[2].kwargs["json"]
    assert finish["upload_phase"] == "finish"
    assert finish["is_ai_generated"] is True
    assert finish["video_id"] == VIDEO
    assert finish["video_state"] == ("SCHEDULED" if scheduled else "PUBLISHED")
    if scheduled:
        assert finish["scheduled_publish_time"] == scheduled
    else:
        assert "scheduled_publish_time" not in finish


@pytest.mark.parametrize("scheduled", [None, SCHEDULE])
def test_dry_run(media, scheduled, capsys):
    pub = FacebookPublisher(page_id=PAGE, access_token=TOKEN, dry_run=True)
    with patch("app.publisher.facebook.requests.post") as post:
        result = pub.publish_reel(
            media[0], "caption", title="title",
            scheduled_publish_time=scheduled,
        )
    post.assert_not_called()
    assert result["id"] == "mock_reel_id"
    output = capsys.readouterr().out
    assert "caption" in output and "title" in output
    assert str(media[0]) in output
    if scheduled:
        assert result["scheduled_publish_time"] == scheduled
        assert str(scheduled) in output


@pytest.mark.parametrize("upload_response", [
    response(400, {"error": {"message": "rejected"}}),
    response(302),
])
def test_upload_rejected_before_finish(publisher, media, upload_response):
    with patch("app.publisher.facebook.requests.post", side_effect=[
        start(), upload_response,
    ]) as post:
        assert publisher.publish_reel(media[0], "caption") is None
    assert post.call_count == 2
    assert [c.args[0] for c in post.call_args_list] == [REELS, UPLOAD]


def test_untrusted_upload_url(publisher, media):
    bad = response(body={
        "video_id": VIDEO,
        "upload_url": "https://untrusted.example/video",
    })
    with patch("app.publisher.facebook.requests.post", return_value=bad) as post:
        assert publisher.publish_reel(media[0], "caption") is None
    assert post.call_count == 1
    assert post.call_args.args[0] == REELS


@pytest.mark.parametrize("finish", [
    requests.exceptions.Timeout(),
    response(500, {"success": True}),
    response(200, {"success": "true"}),
    response(200, invalid_json=True),
])
def test_finish_unconfirmed(publisher, media, finish):
    with patch("app.publisher.facebook.requests.post", side_effect=[
        start(), response(body={"success": True}), finish,
    ]) as post:
        with pytest.raises(ReelPublishUnconfirmed):
            publisher.publish_reel(media[0], "caption")
    assert post.call_count == 3
    assert [c.args[0] for c in post.call_args_list] == [REELS, UPLOAD, REELS]
    assert post.call_args_list[2].kwargs["json"]["is_ai_generated"] is True


@pytest.mark.parametrize("kind", ["text", "photo"])
@pytest.mark.parametrize("scheduled", [None, SCHEDULE])
def test_non_reel_unchanged(publisher, media, kind, scheduled):
    with patch("app.publisher.facebook.requests.post",
               return_value=response(body={"id": "123_456"})) as post:
        if kind == "text":
            result = publisher.publish_text("caption", scheduled)
        else:
            result = publisher.publish_photo(media[1], "caption", scheduled)
    assert result
    post.assert_called_once()
    call = post.call_args
    endpoint = "feed" if kind == "text" else "photos"
    assert call.args[0] == f"https://graph.facebook.com/v19.0/{PAGE}/{endpoint}"
    data = call.kwargs["data"]
    assert "is_ai_generated" not in data
    assert data["published"] == ("false" if scheduled else "true")
    if scheduled:
        assert data["scheduled_publish_time"] == str(scheduled)
