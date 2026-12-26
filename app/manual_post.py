"""Manual Facebook posting. Never writes to data/ or commits to main."""

import hashlib
import io
import ipaddress
import os
from pathlib import Path
import socket
import tempfile
from urllib.parse import urlsplit
import warnings

import requests
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
MAX_BYTES = 4_000_000
MAX_PIXELS = 20_000_000
SECRETS = ("FACEBOOK_PAGE_ID", "FACEBOOK_PAGE_ACCESS_TOKEN")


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


def key_for(text, image):
    encoded = text.encode("utf-8")
    h = hashlib.sha256()
    h.update(len(encoded).to_bytes(8, "big"))
    h.update(encoded)
    h.update(image or b"")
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


def main():
    text = caption()
    image, suffix = image_bytes(os.environ.get("MANUAL_IMAGE", ""))
    key = key_for(text, image)
    main_branch = os.environ.get("GITHUB_REF") == "refs/heads/main"
    present = {name: bool(os.environ.get(name)) for name in SECRETS}

    from app.publisher.facebook import FacebookPublisher

    if dry_run():
        exists = tag_exists(key)
        summary("### Preview only")
        summary(f"Image: {image_status(image)}")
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

    with tempfile.TemporaryDirectory() as tmp:
        path = None
        if image is not None:
            path = str(Path(tmp) / ("upload" + suffix))
            Path(path).write_bytes(image)

        fb = FacebookPublisher(dry_run=False)
        summary(f"### Reservation attempt\n\nTag: `manual-post/{key}`")
        reserve(key)

        # Keep the tag on every unconfirmed outcome.
        try:
            result = fb.publish_photo(path, text) if path else fb.publish_text(text)
        except Exception:
            summary("### Unknown outcome\n\nTag retained. Check Facebook.")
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
