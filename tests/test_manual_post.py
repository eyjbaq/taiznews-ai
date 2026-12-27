import io
from unittest.mock import Mock

from PIL import Image, UnidentifiedImageError
import pytest

from app import manual_post as m


@pytest.fixture
def env(monkeypatch, tmp_path):
    values = {
        "MANUAL_CAPTION": r"خبر أول\n#تعز 😊",
        "MANUAL_IMAGE": "",
        "MANUAL_DRY_RUN": "false",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_REPOSITORY": "owner/repo",
        "GITHUB_SHA": "a" * 40,
        "GITHUB_TOKEN": "test",
        "FACEBOOK_PAGE_ID": "test",
        "FACEBOOK_PAGE_ACCESS_TOKEN": "test",
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(m, "ROOT", tmp_path)
    (tmp_path / "assets/manual").mkdir(parents=True, exist_ok=True)
    return tmp_path


@pytest.fixture
def fb(monkeypatch):
    from app.publisher import facebook

    publisher = Mock()
    publisher.publish_text.return_value = {
        "id": "1", "url": "https://example.com/post"
    }
    factory = Mock(return_value=publisher)
    monkeypatch.setattr(facebook, "FacebookPublisher", factory)
    return publisher, factory


def encoded(fmt, size=(32, 24)):
    buf = io.BytesIO()
    Image.new("RGB", size, "white").save(buf, format=fmt)
    return buf.getvalue()


def asset(root, name, data):
    path = root / "assets/manual" / name
    path.write_bytes(data)
    return f"assets/manual/{name}"


@pytest.mark.parametrize("fmt,suffix", [("PNG", ".png"), ("JPEG", ".jpg")])
def test_real_image(env, fmt, suffix):
    data = encoded(fmt)
    result, ext = m.image_bytes(asset(env, "image", data))
    assert result == data and ext == suffix
    assert m.image_status(result) == f"{fmt}, 32 x 24, {len(data)/1000:.1f} KB"


@pytest.mark.parametrize("fmt", ["PNG", "JPEG"])
def test_truncated(env, fmt):
    data = encoded(fmt)
    with pytest.raises((OSError, SyntaxError, ValueError)):
        m.image_bytes(asset(env, "bad", data[:len(data)//2]))


def test_oversized(env):
    data = encoded("PNG")
    data += b"x" * (m.MAX_BYTES + 1 - len(data))
    with pytest.raises(ValueError, match="too large"):
        m.image_bytes(asset(env, "big.png", data))


def test_pixel_cap(env, monkeypatch):
    data = encoded("PNG", (32, 24))
    monkeypatch.setattr(m, "MAX_PIXELS", 100)
    with pytest.raises(ValueError, match="pixel cap"):
        m.image_bytes(asset(env, "pixels.png", data))


def test_bomb_warning(env, monkeypatch):
    data = encoded("PNG", (32, 24))
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 500)
    with pytest.raises(Image.DecompressionBombWarning):
        m.image_bytes(asset(env, "bomb.png", data))


def test_gif(env):
    with pytest.raises(UnidentifiedImageError):
        m.image_bytes(asset(env, "bad.gif", encoded("GIF")))


def test_path_escape(env):
    outside = env / "outside.png"
    outside.write_bytes(encoded("PNG"))
    (env / "assets/manual/link.png").symlink_to(outside)
    for path in ("assets/manual/../../outside.png", "assets/manual/link.png",
                 str(outside)):
        with pytest.raises(ValueError, match="under assets/manual"):
            m.image_bytes(path)


def test_preview(env, fb, monkeypatch):
    monkeypatch.setenv("MANUAL_DRY_RUN", "true")
    request = Mock(return_value=Mock(status_code=404))
    monkeypatch.setattr(m, "github_request", request)
    m.main()
    report = (env / "summary").read_text()
    assert "Image: none" in report
    assert "خبر أول\n    #تعز 😊" in report
    assert "FACEBOOK_PAGE_ID: non-empty" in report
    assert "FACEBOOK_PAGE_ACCESS_TOKEN: non-empty" in report
    assert "Lock tag: not found" in report
    request.assert_called_once()
    assert request.call_args.args[0] == "GET"
    fb[1].assert_not_called()


def test_preview_image_and_blockers(env, fb, monkeypatch):
    monkeypatch.setenv("MANUAL_DRY_RUN", "true")
    monkeypatch.setenv("MANUAL_IMAGE", asset(env, "ok.png", encoded("PNG")))
    monkeypatch.setenv("FACEBOOK_PAGE_ACCESS_TOKEN", "")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/other")
    monkeypatch.setattr(m, "github_request", Mock(return_value=Mock(status_code=200)))
    with pytest.raises(RuntimeError, match="blocker"):
        m.main()
    report = (env / "summary").read_text()
    assert "PNG, 32 x 24" in report
    assert "not main" in report
    assert "FACEBOOK_PAGE_ACCESS_TOKEN: missing/empty" in report
    assert "Lock tag: exists" in report
    fb[1].assert_not_called()


def test_422_fails_without_post(env, fb, monkeypatch):
    request = Mock(return_value=Mock(status_code=422))
    monkeypatch.setattr(m, "github_request", request)
    with pytest.raises(RuntimeError, match="HTTP 422"):
        m.main()
    fb[0].publish_text.assert_not_called()
    assert request.call_args.args[0] == "POST"


def test_success_and_duplicate(env, fb, monkeypatch):
    seen = set()

    def request(method, path, **kwargs):
        ref = kwargs["json"]["ref"]
        assert method == "POST"
        if ref in seen:
            return Mock(status_code=422)
        seen.add(ref)
        return Mock(status_code=201)

    monkeypatch.setattr(m, "github_request", request)
    m.main()
    with pytest.raises(RuntimeError, match="HTTP 422"):
        m.main()
    fb[0].publish_text.assert_called_once_with("خبر أول\n#تعز 😊")
    assert "https://example.com/post" in (env / "summary").read_text()


@pytest.mark.parametrize("raises", [False, True])
def test_unknown_keeps_tag(env, fb, monkeypatch, raises):
    request = Mock(return_value=Mock(status_code=201))
    monkeypatch.setattr(m, "github_request", request)
    if raises:
        fb[0].publish_text.side_effect = TimeoutError()
    else:
        fb[0].publish_text.return_value = None
    with pytest.raises((RuntimeError, TimeoutError)):
        m.main()
    assert request.call_count == 1
    assert request.call_args.args[0] == "POST"
    assert "retained" in (env / "summary").read_text()


def test_photo(env, fb, monkeypatch):
    monkeypatch.setenv("MANUAL_IMAGE", asset(env, "ok.jpg", encoded("JPEG")))
    monkeypatch.setattr(m, "reserve", Mock())
    fb[0].publish_photo.return_value = {"id": "2"}
    m.main()
    path, text = fb[0].publish_photo.call_args.args
    assert path.endswith(".jpg")
    assert text == "خبر أول\n#تعز 😊"
    fb[0].publish_text.assert_not_called()


def test_key_distinguishes_images():
    assert m.key_for("a", b"bc") != m.key_for("ab", b"c")
    assert m.key_for("a", b"x") != m.key_for("a", b"y")


from unittest.mock import MagicMock

import pytest

import app.manual_post as m


@pytest.fixture
def reel_path(tmp_path):
    base = tmp_path / "assets" / "manual"
    base.mkdir(parents=True, exist_ok=True)
    path = base / "test.mp4"
    path.write_bytes(b"fake mp4 content")
    return path


def reel_response(payload, status=200):
    response = MagicMock()
    response.status_code = status
    response.json.return_value = payload
    response.__enter__.return_value = response
    return response


@pytest.mark.parametrize("value,expected", [
    ("true", True),
    ("false", False),
    ("TRUE", True),
])
def test_reel_ai_flag(monkeypatch, value, expected):
    monkeypatch.setenv("MANUAL_AI_GENERATED", value)
    assert m.ai_generated() is expected


def test_reel_ai_flag_default_and_invalid(monkeypatch):
    monkeypatch.delenv("MANUAL_AI_GENERATED", raising=False)
    assert m.ai_generated() is True
    monkeypatch.setenv("MANUAL_AI_GENERATED", "yes")
    with pytest.raises(ValueError):
        m.ai_generated()


def test_reel_local_copy_and_lock(reel_path, tmp_path, monkeypatch):
    monkeypatch.setattr(m, "ROOT", tmp_path)
    target_dir = tmp_path / "temp"
    target_dir.mkdir()
    copy = m.video_file("assets/manual/test.mp4", target_dir)
    assert copy != reel_path
    assert copy.read_bytes() == reel_path.read_bytes()
    assert m.key_for("caption", None, copy) == m.key_for(
        "caption", None, reel_path
    )
    assert m.key_for("caption", None, copy) != m.key_for("caption", None)
    copy.write_bytes(b"different")
    assert m.key_for("caption", None, copy) != m.key_for(
        "caption", None, reel_path
    )


def test_reel_local_reject_outside(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "ROOT", tmp_path)
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"data")
    with pytest.raises(ValueError):
        m.video_file("outside.mp4", tmp_path)


def test_reel_local_size_cap(reel_path, tmp_path, monkeypatch):
    monkeypatch.setattr(m, "ROOT", tmp_path)
    monkeypatch.setattr(m, "MAX_VIDEO_BYTES", 2)
    with pytest.raises(ValueError, match="too large"):
        m.video_file("assets/manual/test.mp4", tmp_path)


def test_reel_remote_stream_cap(monkeypatch, tmp_path):
    monkeypatch.setattr(m, "MAX_VIDEO_BYTES", 3)
    monkeypatch.setattr(
        m.socket, "getaddrinfo",
        lambda *a, **kw: [(None, None, None, None, ("8.8.8.8", 443))]
    )
    response = reel_response({})
    response.headers = {}
    response.iter_content.return_value = iter([b"ab", b"cd"])
    get = MagicMock(return_value=response)
    monkeypatch.setattr(m.requests, "get", get)
    with pytest.raises(ValueError, match="too large"):
        m.video_file("https://example.com/video.mp4", tmp_path)
    assert get.call_args.kwargs["stream"] is True
    assert get.call_args.kwargs["allow_redirects"] is False


def test_reel_remote_private_rejected(monkeypatch, tmp_path):
    monkeypatch.setattr(
        m.socket, "getaddrinfo",
        lambda *a, **kw: [(None, None, None, None, ("127.0.0.1", 443))]
    )
    get = MagicMock()
    monkeypatch.setattr(m.requests, "get", get)
    with pytest.raises(ValueError, match="public"):
        m.video_file("https://example.com/video.mp4", tmp_path)
    get.assert_not_called()


@pytest.mark.parametrize("generated", [True, False])
def test_reel_finish_and_poll(reel_path, monkeypatch, generated):
    monkeypatch.setenv("FACEBOOK_PAGE_ID", "123")
    monkeypatch.setenv("FACEBOOK_PAGE_ACCESS_TOKEN", "secret")
    calls = []

    def request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        if method == "GET":
            return reel_response({
                "status": {"publishing_phase": {"status": "completed"}}
            })
        if kwargs["json"]["upload_phase"] == "start":
            return reel_response({
                "video_id": "456",
                "upload_url": "https://rupload.facebook.com/video-upload/v27.0/456",
            })
        return reel_response({"success": True})

    monkeypatch.setattr(m.requests, "request", request)
    upload = MagicMock(return_value=reel_response({"success": True}))
    monkeypatch.setattr(m.requests, "post", upload)

    assert m.publish_video(reel_path, "caption", generated) == ("published", "456")
    assert len(calls) == 3
    assert calls[0][1] == "https://graph.facebook.com/v27.0/123/video_reels"
    assert calls[0][2]["json"] == {"upload_phase": "start", "access_token": "secret"}
    assert calls[1][2]["json"] == {
        "upload_phase": "finish",
        "video_id": "456",
        "video_state": "PUBLISHED",
        "description": "caption",
        "is_ai_generated": generated,
        "access_token": "secret",
    }
    assert type(calls[1][2]["json"]["is_ai_generated"]) is bool
    assert calls[2][1] == "https://graph.facebook.com/v27.0/456"
    assert calls[2][2]["params"] == {"fields": "status"}
    assert calls[2][2]["headers"]["Authorization"] == "OAuth secret"
    for _, url, kwargs in calls:
        assert "secret" not in url
        assert kwargs["allow_redirects"] is False
    headers = upload.call_args.kwargs["headers"]
    assert headers["Authorization"] == "OAuth secret"
    assert headers["offset"] == "0"
    assert headers["file_size"] == str(reel_path.stat().st_size)
    assert upload.call_count == 1


def test_reel_upload_failure_no_finish(reel_path, monkeypatch):
    monkeypatch.setenv("FACEBOOK_PAGE_ID", "123")
    monkeypatch.setenv("FACEBOOK_PAGE_ACCESS_TOKEN", "secret")
    request = MagicMock(return_value=reel_response({
        "video_id": "456",
        "upload_url": "https://rupload.facebook.com/video-upload/v27.0/456",
    }))
    monkeypatch.setattr(m.requests, "request", request)
    upload = MagicMock(return_value=reel_response({"success": False}))
    monkeypatch.setattr(m.requests, "post", upload)
    with pytest.raises(RuntimeError, match="upload not confirmed"):
        m.publish_video(reel_path, "caption", True)
    assert request.call_count == 1
    assert upload.call_count == 1


def test_reel_finish_failure_no_fallback(reel_path, monkeypatch):
    monkeypatch.setenv("FACEBOOK_PAGE_ID", "123")
    monkeypatch.setenv("FACEBOOK_PAGE_ACCESS_TOKEN", "secret")
    request = MagicMock(side_effect=[
        reel_response({
            "video_id": "456",
            "upload_url": "https://rupload.facebook.com/video-upload/v27.0/456",
        }),
        reel_response({"success": False}),
    ])
    monkeypatch.setattr(m.requests, "request", request)
    upload = MagicMock(return_value=reel_response({"success": True}))
    monkeypatch.setattr(m.requests, "post", upload)
    with pytest.raises(RuntimeError, match="finish not confirmed"):
        m.publish_video(reel_path, "caption", False)
    assert request.call_count == 2
    assert upload.call_count == 1
    assert all("/videos" not in c.args[1] for c in request.call_args_list)


@pytest.mark.parametrize("status,expected", [
    ({"video_status": "processing"}, "still processing"),
    ({"publish_status": "published"}, "published"),
    ({"publishing_phase": {"status": "complete"}}, "published"),
    ({"publishing_phase": {"status": "completed"}}, "published"),
    ({"video_status": "error"}, "error"),
    ({"publishing_phase": {"status": "failed"}}, "error"),
])
def test_reel_poll_outcomes(reel_path, monkeypatch, status, expected):
    monkeypatch.setenv("FACEBOOK_PAGE_ID", "123")
    monkeypatch.setenv("FACEBOOK_PAGE_ACCESS_TOKEN", "secret")
    monkeypatch.setattr(m, "POLL_ATTEMPTS", 2)
    monkeypatch.setattr(m.time, "sleep", lambda _: None)
    calls = []

    def request(method, url, **kwargs):
        calls.append(method)
        if method == "GET":
            return reel_response({"status": status})
        if kwargs["json"]["upload_phase"] == "start":
            return reel_response({
                "video_id": "456",
                "upload_url": "https://rupload.facebook.com/video-upload/v27.0/456",
            })
        return reel_response({"success": True})

    monkeypatch.setattr(m.requests, "request", request)
    monkeypatch.setattr(
        m.requests, "post",
        MagicMock(return_value=reel_response({"success": True})),
    )
    if expected == "error":
        with pytest.raises(RuntimeError, match="processing/publishing error"):
            m.publish_video(reel_path, "caption", True)
        assert calls == ["POST", "POST", "GET"]
    else:
        assert m.publish_video(reel_path, "caption", True) == (expected, "456")
        assert calls == ["POST", "POST", "GET"] + (
            ["GET"] if expected == "still processing" else []
        )


def test_reel_upload_host_restricted():
    assert m.upload_url_valid(
        "https://rupload.facebook.com/video-upload/v27.0/456"
    )
    assert not m.upload_url_valid("https://rupload.facebook.com.evil.test/x")
    assert not m.upload_url_valid("http://rupload.facebook.com/x")
    assert not m.upload_url_valid("https://user@rupload.facebook.com/x")


def test_reel_preview_no_reservation(reel_path, env, monkeypatch):
    monkeypatch.setenv("MANUAL_IMAGE", "")
    monkeypatch.setenv("MANUAL_VIDEO", "assets/manual/test.mp4")
    monkeypatch.setenv("MANUAL_DRY_RUN", "true")
    monkeypatch.setenv("MANUAL_AI_GENERATED", "false")
    monkeypatch.setattr(m, "video_status", lambda p: "MP4, 540 x 960, 3 s")
    monkeypatch.setattr(m, "tag_exists", lambda key: False)
    reserve = MagicMock()
    publish = MagicMock()
    summaries = []
    monkeypatch.setattr(m, "reserve", reserve)
    monkeypatch.setattr(m, "publish_video", publish)
    monkeypatch.setattr(m, "summary", summaries.append)
    m.main()
    reserve.assert_not_called()
    publish.assert_not_called()
    assert any("540 x 960" in s for s in summaries)
    assert any("AI generated: false" in s for s in summaries)


def test_reel_validation_before_reservation(reel_path, env, monkeypatch):
    monkeypatch.setenv("MANUAL_IMAGE", "")
    monkeypatch.setenv("MANUAL_VIDEO", "assets/manual/test.mp4")
    monkeypatch.setenv("MANUAL_DRY_RUN", "false")
    def invalid(path):
        raise ValueError("Invalid video")
    monkeypatch.setattr(m, "video_status", invalid)
    reserve = MagicMock()
    monkeypatch.setattr(m, "reserve", reserve)
    with pytest.raises(ValueError, match="Invalid video"):
        m.main()
    reserve.assert_not_called()


def test_reel_image_conflict(env, monkeypatch):
    monkeypatch.setenv("MANUAL_IMAGE", "assets/manual/image.png")
    monkeypatch.setenv("MANUAL_VIDEO", "assets/manual/test.mp4")
    reserve = MagicMock()
    monkeypatch.setattr(m, "reserve", reserve)
    with pytest.raises(ValueError, match="not both"):
        m.main()
    reserve.assert_not_called()


def test_reel_live_retains_lock_on_timeout(reel_path, env, monkeypatch):
    monkeypatch.setenv("MANUAL_IMAGE", "")
    monkeypatch.setenv("MANUAL_VIDEO", "assets/manual/test.mp4")
    monkeypatch.setenv("MANUAL_DRY_RUN", "false")
    monkeypatch.setattr(m, "video_status", lambda p: "valid")
    reserve = MagicMock()
    publish = MagicMock(side_effect=RuntimeError("timeout"))
    monkeypatch.setattr(m, "reserve", reserve)
    monkeypatch.setattr(m, "publish_video", publish)
    with pytest.raises(RuntimeError, match="timeout"):
        m.main()
    reserve.assert_called_once()
    publish.assert_called_once()
    assert not publish.call_args.args[0].exists()

def test_reel_status_get_failure_after_finish(reel_path, monkeypatch):
    monkeypatch.setenv("FACEBOOK_PAGE_ID", "123")
    monkeypatch.setenv("FACEBOOK_PAGE_ACCESS_TOKEN", "secret")
    request = MagicMock(side_effect=[
        reel_response({
            "video_id": "456",
            "upload_url": "https://rupload.facebook.com/video-upload/v27.0/456",
        }),
        reel_response({"success": True}),
        m.requests.Timeout(),
    ])
    monkeypatch.setattr(m.requests, "request", request)
    monkeypatch.setattr(
        m.requests, "post",
        MagicMock(return_value=reel_response({"success": True})),
    )
    assert m.publish_video(reel_path, "caption", True) == (
        "accepted by Facebook, status not confirmed", "456"
    )
    assert request.call_count == 3

def test_reel_graph_error_redacts_token(monkeypatch):
    monkeypatch.setattr(m.requests, "request", MagicMock(return_value=reel_response(
        {"error": {"code": 100, "message": "Rejected token secret"}},
        status=400,
    )))
    with pytest.raises(RuntimeError) as exc:
        m.graph_call("POST", f"{m.GRAPH}/123/video_reels", "secret")
    assert "100" in str(exc.value)
    assert "Rejected token ***" in str(exc.value)
    assert "secret" not in str(exc.value)

@pytest.fixture
def make_mp4(tmp_path):
    import av
    from fractions import Fraction

    def make(width, height, seconds=3, fps=24):
        path = tmp_path / "sample.mp4"
        with av.open(str(path), "w", format="mp4") as container:
            stream = container.add_stream("mpeg4", rate=fps)
            stream.width = width
            stream.height = height
            stream.pix_fmt = "yuv420p"
            frame = av.VideoFrame(width, height, "yuv420p")
            for plane in frame.planes:
                plane.update(bytes(plane.buffer_size))
            for i in range(round(seconds * fps)):
                frame.pts = i
                frame.time_base = Fraction(1, fps)
                for packet in stream.encode(frame):
                    container.mux(packet)
            for packet in stream.encode():
                container.mux(packet)
        return path

    return make

def test_video_status_valid_mp4(make_mp4):
    result = m.video_status(make_mp4(540, 960))
    assert "540 x 960" in result
    assert "3.00 s" in result
    assert "24.000 fps" in result

@pytest.mark.parametrize("width,height,seconds,fps,reason", [
    (960, 540, 3, 24, "9:16"),
    (540, 960, 2, 24, "duration"),
    (540, 960, 3, 20, "frame rate"),
])
def test_video_status_rejects_mp4(make_mp4, width, height, seconds, fps, reason):
    path = make_mp4(width, height, seconds, fps)
    with pytest.raises(ValueError, match=reason):
        m.video_status(path)

def test_video_status_not_video(tmp_path):
    path = tmp_path / "invalid.mp4"
    path.write_bytes(b"not a video")
    with pytest.raises(ValueError, match="inspect video"):
        m.video_status(path)

def test_caption_literal_newline(monkeypatch):
    monkeypatch.setenv("MANUAL_CAPTION", r"first\nsecond")
    assert m.caption() == "first\nsecond"


@pytest.mark.parametrize("video,generated", [
    ("", "false"),
    ("", "true"),
    ("assets/manual/test.mp4", "true"),
    ("assets/manual/test.mp4", "invalid"),
])
def test_cover_requires_non_ai_video(
    env, fb, monkeypatch, video, generated
):
    monkeypatch.setenv("MANUAL_COVER", "assets/manual/cover.png")
    monkeypatch.setenv("MANUAL_VIDEO", video)
    monkeypatch.setenv("MANUAL_AI_GENERATED", generated)
    image = Mock()
    reserve = Mock()
    request = Mock()
    monkeypatch.setattr(m, "image_bytes", image)
    monkeypatch.setattr(m, "reserve", reserve)
    monkeypatch.setattr(m, "github_request", request)
    with pytest.raises(ValueError):
        m.main()
    image.assert_not_called()
    reserve.assert_not_called()
    request.assert_not_called()
    fb[1].assert_not_called()


@pytest.mark.parametrize("fmt,suffix,mime", [
    ("PNG", ".png", "image/png"),
    ("JPEG", ".jpg", "image/jpeg"),
])
def test_cover_upload_and_poll(
    env, reel_path, monkeypatch, fmt, suffix, mime
):
    cover = encoded(fmt)
    monkeypatch.setenv("FACEBOOK_PAGE_ID", "123")
    monkeypatch.setenv("FACEBOOK_PAGE_ACCESS_TOKEN", "secret")
    calls = []

    def request(method, url, **kwargs):
        calls.append((method, url))
        assert kwargs["allow_redirects"] is False
        assert kwargs["headers"]["Authorization"] == "OAuth secret"
        if method == "POST":
            assert url == f"{m.GRAPH}/123/videos"
            assert kwargs["data"] == {
                "access_token": "secret",
                "description": "caption",
                "published": "true",
            }
            files = kwargs["files"]
            assert set(files) == {"source", "thumb"}
            name, source, content_type = files["source"]
            assert (name, content_type) == ("upload.mp4", "video/mp4")
            assert source.read() == reel_path.read_bytes()
            assert files["thumb"] == ("cover" + suffix, cover, mime)
            return reel_response({"id": "456"})
        assert method == "GET"
        assert url == f"{m.GRAPH}/456"
        assert kwargs["params"] == {"fields": "status"}
        return reel_response({
            "status": {"publishing_phase": {"status": "completed"}}
        })

    monkeypatch.setattr(m.requests, "request", request)
    assert m.publish_video_with_cover(
        reel_path, "caption", cover, suffix
    ) == ("published", "456")
    assert calls == [
        ("POST", f"{m.GRAPH}/123/videos"),
        ("GET", f"{m.GRAPH}/456"),
    ]


@pytest.mark.parametrize("failure", ["timeout", "error", "missing_id"])
def test_cover_failure_no_retry_or_fallback(
    env, reel_path, monkeypatch, failure
):
    monkeypatch.setenv("MANUAL_VIDEO", "assets/manual/test.mp4")
    monkeypatch.setenv("MANUAL_COVER", asset(env, "cover.png", encoded("PNG")))
    monkeypatch.setenv("MANUAL_AI_GENERATED", "false")
    monkeypatch.setattr(m, "video_status", Mock(return_value="valid"))
    reserve = Mock()
    monkeypatch.setattr(m, "reserve", reserve)
    reel = Mock()
    monkeypatch.setattr(m, "publish_video", reel)

    def request(method, url, **kwargs):
        assert method == "POST"
        assert url == f"{m.GRAPH}/test/videos"
        if failure == "timeout":
            raise m.requests.Timeout("secret")
        if failure == "error":
            return reel_response({
                "error": {"code": 100, "message": "bad test token"}
            }, status=400)
        return reel_response({"success": True})

    call = Mock(side_effect=request)
    monkeypatch.setattr(m.requests, "request", call)
    with pytest.raises(RuntimeError) as exc:
        m.main()
    assert "test" not in str(exc.value)
    assert call.call_count == 1
    reserve.assert_called_once()
    reel.assert_not_called()
    assert "Tag retained" in (env / "summary").read_text()


@pytest.mark.parametrize("has_cover", [False, True])
def test_video_preview_route(
    env, reel_path, fb, monkeypatch, has_cover
):
    monkeypatch.setenv("MANUAL_VIDEO", "assets/manual/test.mp4")
    monkeypatch.setenv("MANUAL_AI_GENERATED", "false")
    monkeypatch.setenv("MANUAL_DRY_RUN", "true")
    monkeypatch.setenv(
        "MANUAL_COVER",
        asset(env, "cover.png", encoded("PNG")) if has_cover else "",
    )
    monkeypatch.setattr(m, "video_status", Mock(return_value="valid"))
    monkeypatch.setattr(m, "tag_exists", Mock(return_value=False))
    reserve = Mock()
    publish = Mock()
    monkeypatch.setattr(m, "reserve", reserve)
    monkeypatch.setattr(m, "publish_video", publish)
    monkeypatch.setattr(m, "publish_video_with_cover", publish)
    m.main()
    report = (env / "summary").read_text()
    if has_cover:
        assert "Cover: PNG, 32 x 24" in report
        assert "Route: /videos (multipart source + thumb)" in report
    else:
        assert "Cover: none" in report
        assert "Route: /video_reels" in report
    reserve.assert_not_called()
    publish.assert_not_called()
    fb[1].assert_not_called()


def test_cover_dispatch_and_same_lock(env, reel_path, monkeypatch):
    cover = encoded("JPEG")
    monkeypatch.setenv("MANUAL_VIDEO", "assets/manual/test.mp4")
    monkeypatch.setenv("MANUAL_COVER", asset(env, "cover.jpg", cover))
    monkeypatch.setenv("MANUAL_AI_GENERATED", "false")
    monkeypatch.setattr(m, "video_status", Mock(return_value="valid"))
    reserve = Mock()
    monkeypatch.setattr(m, "reserve", reserve)
    upload = Mock(return_value=("published", "456"))
    reel = Mock()
    monkeypatch.setattr(m, "publish_video_with_cover", upload)
    monkeypatch.setattr(m, "publish_video", reel)
    m.main()
    text = "خبر أول\n#تعز 😊"
    reserve.assert_called_once_with(m.key_for(text, None, reel_path))
    path, actual_text, actual_cover, suffix = upload.call_args.args
    assert actual_text == text
    assert actual_cover == cover
    assert suffix == ".jpg"
    assert path.name == "upload.mp4"
    reel.assert_not_called()
    assert "Reel video ID: `456`" in (env / "summary").read_text()


def test_invalid_cover_before_reservation(env, reel_path, monkeypatch):
    monkeypatch.setenv("MANUAL_VIDEO", "assets/manual/test.mp4")
    monkeypatch.setenv("MANUAL_AI_GENERATED", "false")
    monkeypatch.setenv("MANUAL_COVER", asset(env, "bad.gif", encoded("GIF")))
    reserve = Mock()
    request = Mock()
    monkeypatch.setattr(m, "reserve", reserve)
    monkeypatch.setattr(m, "github_request", request)
    with pytest.raises((ValueError, OSError)):
        m.main()
    reserve.assert_not_called()
    request.assert_not_called()
