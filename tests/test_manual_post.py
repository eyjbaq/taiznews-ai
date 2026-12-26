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
    (tmp_path / "assets/manual").mkdir(parents=True)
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
