from unittest.mock import patch

import pytest
import requests

from app.publisher.facebook import FacebookPublisher

PAGE = "123456"
TOKEN = "fake-token"
CAPTION = "خبر محلي\n\n#تعز #اليمن"
TITLE = "عنوان الخبر"
SCHEDULE = 1893456000
REELS = f"https://graph.facebook.com/v27.0/{PAGE}/video_reels"
VIDEOS = f"https://graph.facebook.com/v19.0/{PAGE}/videos"
UPLOAD = "https://example.invalid/upload/video-123"
POST = "app.publisher.facebook.requests.post"

def response(status, body):
    class Response:
        status_code = status
        text = str(body)

        def json(self):
            return body

    return Response()

@pytest.fixture
def video(tmp_path):
    path = tmp_path / "reel.mp4"
    path.write_bytes(b"fake-video")
    return path

@pytest.fixture
def publisher():
    return FacebookPublisher(
        page_id=PAGE, access_token=TOKEN, dry_run=False
    )

def start():
    return response(200, {"video_id": "vid1", "upload_url": UPLOAD})

@pytest.mark.parametrize("when", [None, SCHEDULE])
def test_native_reel_disclosure(publisher, video, when):
    with patch(POST, side_effect=[
        start(),
        response(200, {"success": True}),
        response(200, {"success": True}),
    ]) as post:
        result = publisher.publish_reel(video, CAPTION, TITLE, when)

    assert post.call_count == 3
    init, upload, finish = post.call_args_list
    assert init.args[0] == finish.args[0] == REELS
    assert init.kwargs["json"] == {
        "upload_phase": "start",
        "access_token": TOKEN,
    }
    assert upload.args[0] == UPLOAD
    assert upload.kwargs["headers"] == {
        "Authorization": f"OAuth {TOKEN}",
        "file_size": str(len(b"fake-video")),
        "offset": "0",
        "Content-Type": "application/octet-stream",
    }

    payload = finish.kwargs["json"]
    assert payload["is_ai_generated"] is True
    expected = {
        "upload_phase": "finish",
        "video_id": "vid1",
        "description": CAPTION,
        "title": TITLE,
        "access_token": TOKEN,
        "is_ai_generated": True,
        "video_state": "SCHEDULED" if when else "PUBLISHED",
    }
    expected_result = {
        "id": "vid1",
        "post_id": "vid1",
        "url": "https://www.facebook.com/reel/vid1",
    }
    if when:
        expected["scheduled_publish_time"] = when
        expected_result["scheduled_publish_time"] = when

    assert payload == expected
    assert result == expected_result

@pytest.mark.parametrize("failure", ["init", "finish", "timeout"])
@pytest.mark.parametrize("when", [None, SCHEDULE])
@pytest.mark.parametrize("fallback_ok", [True, False])
def test_existing_fallback(publisher, video, failure, when, fallback_ok):
    if failure == "init":
        steps = [response(400, {"error": {"message": "rejected"}})]
    else:
        steps = [
            start(),
            response(200, {"success": True}),
            requests.exceptions.Timeout("ambiguous finish")
            if failure == "timeout"
            else response(400, {"error": {"message": "rejected"}}),
        ]

    fallback_body = (
        {"id": "fallback1"}
        if fallback_ok
        else {"error": {"code": 100, "message": "fallback rejected"}}
    )
    with patch(
        POST,
        side_effect=steps + [response(200 if fallback_ok else 400,
                                      fallback_body)],
    ) as post:
        result = publisher.publish_reel(video, CAPTION, TITLE, when)

    assert post.call_count == len(steps) + 1
    assert post.call_args_list[0].args[0] == REELS
    if failure != "init":
        finish = post.call_args_list[2]
        assert finish.args[0] == REELS
        assert finish.kwargs["json"]["is_ai_generated"] is True
        assert finish.kwargs["json"]["description"] == CAPTION

    call = post.call_args_list[-1]
    assert call.args[0] == VIDEOS
    assert "json" not in call.kwargs
    expected = {
        "description": CAPTION,
        "title": TITLE,
        "access_token": TOKEN,
    }
    if when:
        expected.update(
            published="false",
            scheduled_publish_time=str(when),
        )
    assert call.kwargs["data"] == expected
    filename, _, mime = call.kwargs["files"]["source"]
    assert (filename, mime) == (video.name, "video/mp4")
    assert call.kwargs["timeout"] == 180

    if fallback_ok:
        expected_result = {
            "id": "fallback1",
            "url": "https://www.facebook.com/watch/?v=fallback1",
        }
        if when:
            expected_result["scheduled_publish_time"] = when
        assert result == expected_result
        assert publisher.last_error_code is None
        assert publisher.last_error_message is None
    else:
        assert result is None
        assert publisher.last_error_code == 100
        assert publisher.last_error_message == "fallback rejected"

@pytest.mark.parametrize("when", [None, SCHEDULE])
def test_dry_run(video, when):
    publisher = FacebookPublisher(
        page_id=PAGE, access_token=TOKEN, dry_run=True
    )
    with patch(POST) as post:
        result = publisher.publish_reel(video, CAPTION, TITLE, when)

    post.assert_not_called()
    expected = {
        "id": "mock_reel_id",
        "post_id": f"{PAGE}_mock_reel_post_id",
        "url": "https://www.facebook.com/reel/mock_reel_id",
    }
    if when:
        expected["scheduled_publish_time"] = when
    assert result == expected
