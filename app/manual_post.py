"""Manual Facebook posting. Never writes to data/ or commits to main."""

import hashlib
import io
import ipaddress
import os
from pathlib import Path
import socket
import tempfile
import time
from fractions import Fraction
from urllib.parse import urlsplit
import warnings

import requests
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
MAX_BYTES = 4_000_000
MAX_PIXELS = 20_000_000
MAX_VIDEO_BYTES = 100_000_000
SECRETS = ("FACEBOOK_PAGE_ID", "FACEBOOK_PAGE_ACCESS_TOKEN")
GRAPH = "https://graph.facebook.com/v27.0"
POLL_ATTEMPTS = 12
POLL_INTERVAL = 5


def caption():
    value = os.environ.get("MANUAL_CAPTION", "").replace("\\n", "\n")
    if not value.strip():
        raise ValueError("Caption is required")
    return value


def dry_run():
    value = os.environ.get("MANUAL_DRY_RUN", "true").lower()
    if value not in ("true", "false"):
        raise ValueError("Invalid dry_run")
    return value == "true"


def ai_generated():
    value = os.environ.get("MANUAL_AI_GENERATED", "true").lower()
    if value not in ("true", "false"):
        raise ValueError("Invalid ai_generated")
    return value == "true"


def image_bytes(value):
    """Return (validated bytes, suffix), or (None, None)."""
    if not value:
        return None, None

    if value.startswith("https://"):
        url = urlsplit(value)
        if not url.hostname or url.username or url.password:
            raise ValueError("Invalid image URL")
        addresses = socket.getaddrinfo(
            url.hostname, url.port or 443, type=socket.SOCK_STREAM
        )
        if not addresses or any(
            not ipaddress.ip_address(a[4][0]).is_global for a in addresses
        ):
            raise ValueError("Image URL must resolve to public addresses")

        chunks = []
        size = 0
        with requests.get(
            value, stream=True, timeout=(10, 30), allow_redirects=False
        ) as response:
            if response.status_code != 200:
                raise ValueError("Image download failed or redirected")
            for chunk in response.iter_content(65536):
                size += len(chunk)
                if size > MAX_BYTES:
                    raise ValueError("Image too large")
                chunks.append(chunk)
        data = b"".join(chunks)
    else:
        base = (ROOT / "assets/manual").resolve()
        path = (ROOT / value).resolve()
        if not path.is_relative_to(base) or not path.is_file():
            raise ValueError("Image must be under assets/manual/")
        with path.open("rb") as f:
            data = f.read(MAX_BYTES + 1)

    if len(data) > MAX_BYTES:
        raise ValueError("Image too large")

    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(data), formats=("PNG", "JPEG")) as img:
            fmt = img.format
            if img.width * img.height > MAX_PIXELS:
                raise ValueError("Image exceeds pixel cap")
            img.verify()
        with Image.open(io.BytesIO(data), formats=("PNG", "JPEG")) as img:
            img.load()

    return data, ".png" if fmt == "PNG" else ".jpg"


def video_file(value, directory):
    """Copy a local or remote MP4 into the temporary directory."""
    if not value:
        return None

    target = Path(directory) / "upload.mp4"
    if value.startswith("https://"):
        url = urlsplit(value)
        if (
            not url.hostname
            or url.username
            or url.password
            or url.fragment
            or Path(url.path).suffix.lower() != ".mp4"
        ):
            raise ValueError("Video URL must be a direct HTTPS MP4 URL")

        try:
            addresses = socket.getaddrinfo(
                url.hostname, url.port or 443, type=socket.SOCK_STREAM
            )
            if not addresses or any(
                not ipaddress.ip_address(a[4][0]).is_global
                for a in addresses
            ):
                raise ValueError("Video URL must resolve to public addresses")

            with requests.get(
                value, stream=True, timeout=(10, 30), allow_redirects=False
            ) as response:
                if response.status_code != 200:
                    raise ValueError("Video download failed or redirected")
                length = response.headers.get("Content-Length")
                if length is not None and int(length) > MAX_VIDEO_BYTES:
                    raise ValueError("Video too large")
                size = 0
                with target.open("wb") as f:
                    for chunk in response.iter_content(65536):
                        size += len(chunk)
                        if size > MAX_VIDEO_BYTES:
                            raise ValueError("Video too large")
                        f.write(chunk)
        except requests.RequestException:
            raise RuntimeError("Video download failed") from None
    else:
        if "://" in value:
            raise ValueError("Video must be a local path or HTTPS URL")
        base = (ROOT / "assets/manual").resolve()
        path = (ROOT / value).resolve()
        if (
            not path.is_relative_to(base)
            or not path.is_file()
            or path.suffix.lower() != ".mp4"
        ):
            raise ValueError("Video must be an MP4 under assets/manual/")
        size = 0
        with path.open("rb") as src, target.open("wb") as dst:
            while chunk := src.read(65536):
                size += len(chunk)
                if size > MAX_VIDEO_BYTES:
                    raise ValueError("Video too large")
                dst.write(chunk)

    if not target.stat().st_size:
        raise ValueError("Empty video")
    return target


def video_status(path):
    import av

    try:
        with av.open(str(path)) as container:
            if "mp4" not in container.format.name.split(","):
                raise ValueError("Video must be MP4")
            if not container.streams.video:
                raise ValueError("No video stream")
            stream = container.streams.video[0]
            width = stream.codec_context.width
            height = stream.codec_context.height
            frame = next(container.decode(stream), None)
            if frame is None:
                raise ValueError("No decodable video frame")
            rotation = int(getattr(frame, "rotation", 0) or 0) % 360
            if rotation in (90, 270):
                width, height = height, width
            elif rotation not in (0, 180):
                raise ValueError("Unsupported video rotation")

            if stream.duration is not None and stream.time_base is not None:
                duration = float(stream.duration * stream.time_base)
            elif container.duration is not None:
                duration = float(container.duration / av.time_base)
            else:
                raise ValueError("Unknown video duration")
            if not stream.average_rate:
                raise ValueError("Unknown video frame rate")
            fps = Fraction(stream.average_rate)
            if (
                width < 540 or height < 960
                or abs((width / height) / (9 / 16) - 1) > 0.01
            ):
                raise ValueError("Video must be 9:16 within 1% and at least 540x960")
            if not 3 <= duration <= 90:
                raise ValueError("Video duration must be 3-90 seconds")
            if not Fraction(239, 10) <= fps <= 60:
                raise ValueError("Video frame rate must be 23.9-60 fps")
            return (
                f"MP4, {width} x {height}, {duration:.2f} s, "
                f"{float(fps):.3f} fps, rotation {rotation}°, "
                f"{path.stat().st_size} bytes"
            )
    except av.error.FFmpegError:
        raise ValueError("Unable to inspect video") from None
    except ValueError:
        raise
    except Exception:
        raise ValueError("Unable to inspect video") from None


def key_for(text, image, video=None):
    encoded = text.encode("utf-8")
    h = hashlib.sha256()
    h.update(len(encoded).to_bytes(8, "big"))
    h.update(encoded)
    h.update(image or b"")
    if video is not None:
        h.update(b"\x00manual-video\x00")
        with Path(video).open("rb") as f:
            while chunk := f.read(65536):
                h.update(chunk)
    return h.hexdigest()


def github_request(method, path, **kwargs):
    repo = os.environ["GITHUB_REPOSITORY"]
    return requests.request(
        method,
        f"https://api.github.com/repos/{repo}/git/{path}",
        headers={
            "Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        timeout=30,
        allow_redirects=False,
        **kwargs,
    )


def tag_exists(key):
    response = github_request("GET", f"ref/tags/manual-post/{key}")
    if response.status_code == 200:
        return True
    if response.status_code == 404:
        return False
    raise RuntimeError(f"Tag check failed: HTTP {response.status_code}")


def reserve(key):
    ref = f"refs/tags/manual-post/{key}"
    response = github_request(
        "POST", "refs", json={"ref": ref, "sha": os.environ["GITHUB_SHA"]}
    )
    if response.status_code == 422:
        raise RuntimeError(
            f"GitHub rejected ref creation (HTTP 422): {ref}. "
            "The tag may exist or the request may be invalid. "
            "No Facebook call was made."
        )
    if response.status_code != 201:
        raise RuntimeError(f"Ref creation failed: HTTP {response.status_code}")


def summary(message):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(message + "\n")


def image_status(image):
    if image is None:
        return "none"
    with Image.open(io.BytesIO(image)) as img:
        return f"{img.format}, {img.width} x {img.height}, {len(image)/1000:.1f} KB"


def graph_call(method, url, token, **kwargs):
    try:
        response = requests.request(
            method,
            url,
            headers={"Authorization": f"OAuth {token}"},
            allow_redirects=False,
            **{"timeout": (10, 30), **kwargs},
        )
        try:
            payload = response.json()
        except ValueError:
            payload = {}

        if not isinstance(payload, dict):
            payload = {}

        error = payload.get("error")
        if not 200 <= response.status_code < 300 or error:
            if not isinstance(error, dict):
                error = {}
            code = str(error.get("code", "unknown"))
            message = str(error.get("message", "No Facebook error message"))
            detail = f"HTTP {response.status_code}, code {code}: {message}"
            detail = detail.replace(token, "***") if token else detail
            detail = detail.replace("\r", " ").replace("\n", " ")
            raise RuntimeError(f"Facebook request failed: {detail}")

        if not payload:
            raise RuntimeError("Facebook returned invalid or empty JSON")
        return payload
    except requests.RequestException:
        raise RuntimeError("Facebook request failed") from None


def upload_url_valid(value):
    try:
        url = urlsplit(value)
        return (
            url.scheme == "https"
            and url.hostname == "rupload.facebook.com"
            and url.port in (None, 443)
            and not url.username
            and not url.password
            and not url.fragment
        )
    except (ValueError, TypeError):
        return False


def poll_video_status(video_id, token):
    for attempt in range(POLL_ATTEMPTS):
        try:
            payload = graph_call(
                "GET", f"{GRAPH}/{video_id}", token,
                params={"fields": "status"},
            )
            status = payload.get("status")
            if not isinstance(status, dict):
                raise RuntimeError("Invalid Reel status response")
        except RuntimeError:
            return "accepted by Facebook, status not confirmed", video_id

        phases = [
            status.get(name)
            for name in ("uploading_phase", "processing_phase", "publishing_phase")
        ]
        states = [
            str(phase.get("status", "")).lower()
            for phase in phases if isinstance(phase, dict)
        ]
        if str(status.get("video_status", "")).lower() in ("error", "failed") or any(
            state in ("error", "failed") for state in states
        ):
            raise RuntimeError("Facebook reported a Reel processing/publishing error")

        publishing = status.get("publishing_phase")
        if not isinstance(publishing, dict):
            publishing = {}
        if (
            str(status.get("publish_status", "")).lower() == "published"
            or str(publishing.get("publish_status", "")).lower() == "published"
            or str(publishing.get("status", "")).lower() in ("completed", "complete")
        ):
            return "published", video_id
        if attempt + 1 < POLL_ATTEMPTS:
            time.sleep(POLL_INTERVAL)
    return "still processing", video_id


def publish_video_with_cover(path, text, cover, suffix):
    page = os.environ["FACEBOOK_PAGE_ID"]
    token = os.environ["FACEBOOK_PAGE_ACCESS_TOKEN"]
    mime = "image/png" if suffix == ".png" else "image/jpeg"
    with Path(path).open("rb") as source:
        payload = graph_call(
            "POST", f"{GRAPH}/{page}/videos", token,
            data={
                "access_token": token,
                "description": text,
                "published": "true",
            },
            files={
                "source": ("upload.mp4", source, "video/mp4"),
                "thumb": ("cover" + suffix, cover, mime),
            },
            timeout=(30, 180),
        )
    video_id = str(payload.get("id", ""))
    if not video_id.isdecimal():
        raise RuntimeError("Video upload not confirmed")
    return poll_video_status(video_id, token)


def publish_video(path, text, generated):
    page = os.environ["FACEBOOK_PAGE_ID"]
    token = os.environ["FACEBOOK_PAGE_ACCESS_TOKEN"]
    endpoint = f"{GRAPH}/{page}/video_reels"
    start = graph_call(
        "POST", endpoint, token,
        json={"upload_phase": "start", "access_token": token},
    )
    video_id = str(start.get("video_id", ""))
    upload_url = start.get("upload_url")
    if not video_id.isdecimal() or not upload_url_valid(upload_url):
        raise RuntimeError("Invalid Reel start response")

    with Path(path).open("rb") as f:
        try:
            response = requests.post(
                upload_url,
                headers={
                    "Authorization": f"OAuth {token}",
                    "offset": "0",
                    "file_size": str(Path(path).stat().st_size),
                    "Content-Type": "application/octet-stream",
                },
                data=f,
                timeout=(10, 120),
                allow_redirects=False,
            )
            try:
                payload = response.json()
            except ValueError:
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            if not 200 <= response.status_code < 300 or payload.get("error"):
                error = payload.get("error")
                if not isinstance(error, dict):
                    error = {}
                detail = (
                    f"HTTP {response.status_code}, "
                    f"code {error.get('code', 'unknown')}: "
                    f"{error.get('message', 'No Facebook error message')}"
                ).replace(token, "***").replace("\r", " ").replace("\n", " ")
                raise RuntimeError(f"Reel upload failed: {detail}")
            if payload.get("success") is not True:
                raise RuntimeError("Reel upload not confirmed")
        except requests.RequestException:
            raise RuntimeError("Reel upload failed") from None

    finish = graph_call(
        "POST", endpoint, token,
        json={
            "upload_phase": "finish",
            "video_id": video_id,
            "video_state": "PUBLISHED",
            "description": text,
            "is_ai_generated": generated,
            "access_token": token,
        },
    )
    if finish.get("success") is not True:
        raise RuntimeError("Reel finish not confirmed")
    return poll_video_status(video_id, token)


def main():
    text = caption()
    image_value = os.environ.get("MANUAL_IMAGE", "")
    video_value = os.environ.get("MANUAL_VIDEO", "")
    cover_value = os.environ.get("MANUAL_COVER", "")
    if image_value and video_value:
        raise ValueError("Choose image or video, not both")
    generated = ai_generated() if video_value else None
    if cover_value and (not video_value or generated is not False):
        raise ValueError("Cover requires video and ai_generated=false")

    image, suffix = image_bytes(image_value)
    cover, cover_suffix = image_bytes(cover_value) if cover_value else (None, None)
    main_branch = os.environ.get("GITHUB_REF") == "refs/heads/main"
    present = {name: bool(os.environ.get(name)) for name in SECRETS}

    with tempfile.TemporaryDirectory() as tmp:
        video = video_file(video_value, tmp) if video_value else None
        measured = video_status(video) if video else None
        key = key_for(text, image, video)

        if dry_run():
            exists = tag_exists(key)
            summary("### Preview only")
            summary(f"Image: {image_status(image)}")
            if video:
                summary(f"Video: {measured}")
                summary(f"AI generated: {str(generated).lower()}")
                summary(f"Cover: {image_status(cover)}")
                summary(
                    "Route: /videos (multipart source + thumb)"
                    if cover is not None else "Route: /video_reels"
                )
            else:
                summary("AI label: not set for photo/text posts.")
            summary(f"Branch: {'main' if main_branch else 'not main'}")
            for name, available in present.items():
                summary(f"{name}: {'non-empty' if available else 'missing/empty'}")
            summary(f"Lock tag: {'exists' if exists else 'not found'}")
            summary("\n".join("    " + line for line in text.split("\n")))
            if not main_branch or not all(present.values()) or exists:
                raise RuntimeError("Preview found a publishing blocker; see summary")
            summary("Preflight passed. No Facebook call or reservation.")
            return

        if not main_branch:
            raise RuntimeError("Publishing requires main")
        if not all(present.values()):
            raise RuntimeError("Missing Facebook credentials")

        path = None
        fb = None
        if not video:
            from app.publisher.facebook import FacebookPublisher

            if image is not None:
                path = str(Path(tmp) / ("upload" + suffix))
                Path(path).write_bytes(image)
            fb = FacebookPublisher(dry_run=False)

        summary(f"### Reservation attempt\n\nTag: `manual-post/{key}`")
        reserve(key)

        # Keep the tag on every unconfirmed outcome.
        try:
            if video:
                if cover is not None:
                    outcome, video_id = publish_video_with_cover(
                        video, text, cover, cover_suffix
                    )
                else:
                    outcome, video_id = publish_video(video, text, generated)
                summary(f"### {outcome.capitalize()}")
                summary(f"Reel video ID: `{video_id}`")
                if outcome != "published":
                    summary("Tag retained. Check Facebook before any further action.")
                return
            result = fb.publish_photo(path, text) if path else fb.publish_text(text)
        except Exception:
            summary("### Unknown or failed outcome\n\nTag retained. Check Facebook.")
            raise

        if not result:
            summary("### Unconfirmed outcome\n\nTag retained. Check Facebook.")
            raise RuntimeError("Publication not confirmed; tag retained")

        summary("### Published")
        url = result.get("url")
        if url:
            summary("Post URL: " + str(url).replace("\r", " ").replace("\n", " "))
        else:
            summary("Facebook returned no post URL.")


if __name__ == "__main__":
    main()
