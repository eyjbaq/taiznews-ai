from __future__ import annotations

import importlib.util
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
BUILD_FILE = ROOT / "site" / "build.py"

spec = importlib.util.spec_from_file_location("site_build", BUILD_FILE)
build_module = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(build_module)


def make_story(
    post_id="12345",
    headline="خبر من تعز",
    body="تفاصيل الخبر",
    published_at="2026-12-27T23:40:51+00:00",
    category="أمن",
    source="كريتر سكاي",
    article_url="https://example.com/article",
    post_url="https://www.facebook.com/reel/12345",
):
    return {
        "published_at": published_at,
        "headline": headline,
        "body": body,
        "category": category,
        "post_type": "standard_reel",
        "scope": "taiz",
        "article_url": article_url,
        "article_source": source,
        "post_id": post_id,
        "post_url": post_url,
    }


def write_input(path: Path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(records, ensure_ascii=False),
        encoding="utf-8",
    )


def run_build(tmp_path, records, **kwargs):
    input_path = tmp_path / "data" / "published_posts.json"
    output = tmp_path / "output"
    write_input(input_path, records)

    count = build_module.build(
        input_path=input_path,
        out=output,
        root=tmp_path,
        include_history=False,
        **kwargs,
    )
    return count, output


def test_empty_input_builds_valid_empty_site(tmp_path):
    count, out = run_build(tmp_path, [])

    assert count == 0

    for filename in (
        "index.html",
        "404.html",
        "robots.txt",
        "sitemap.xml",
        "_headers",
        "search-index.json",
        "assets/style.css",
        "assets/search.js",
    ):
        assert (out / filename).is_file()

    index = (out / "index.html").read_text(encoding="utf-8")
    assert "لا توجد أخبار منشورة حالياً" in index


def test_generates_story_page_and_required_content(tmp_path):
    count, out = run_build(tmp_path, [make_story()])

    assert count == 1
    assert (out / "n" / "12345.html").is_file()

    content = (out / "n" / "12345.html").read_text(encoding="utf-8")

    assert 'lang="ar"' in content
    assert 'dir="rtl"' in content
    assert "خبر من تعز" in content
    assert "تفاصيل الخبر" in content
    assert "كريتر سكاي" in content
    assert "شاهد على فيسبوك" in content
    assert "مشاركة عبر فيسبوك" in content
    assert "مشاركة عبر واتساب" in content
    assert "٠٢:٤٠" in content
    assert "https://example.com/article" in content
    assert "https://www.facebook.com/reel/12345" in content


def test_index_shows_latest_40_with_lead_first(tmp_path):
    records = [
        make_story(
            post_id=str(i),
            headline=f"عنوان الخبر {i}",
            published_at=f"2026-12-{(i % 27) + 1:02d}T12:00:00+00:00",
        )
        for i in range(1, 46)
    ]

    count, out = run_build(tmp_path, records)
    assert count == 45

    index = (out / "index.html").read_text(encoding="utf-8")

    cards = re.findall(
        r'<section class="card.*?</section>',
        index,
        re.S,
    )

    assert len(cards) == 40
    assert "الخبر الأبرز" in cards[0]


def test_archive_page_is_generated_after_40_stories(tmp_path):
    records = [
        make_story(
            post_id=str(i),
            headline=f"خبر {i}",
            published_at=f"2026-12-{(i % 27) + 1:02d}T12:00:00+00:00",
        )
        for i in range(45)
    ]

    count, out = run_build(tmp_path, records)

    assert count == 45

    archive = out / "archive" / "2.html"
    assert archive.is_file()

    content = archive.read_text(encoding="utf-8")

    assert "أرشيف الأخبار" in content
    assert 'href="../n/' in content
    assert 'href="n/' not in content


def test_archive_pagination_for_multiple_pages(tmp_path):
    records = [
        make_story(
            post_id=str(i),
            headline=f"خبر {i}",
            published_at=f"2026-12-{(i % 27) + 1:02d}T12:00:00+00:00",
        )
        for i in range(85)
    ]

    count, out = run_build(tmp_path, records)

    assert count == 85
    assert not (out / "archive" / "1.html").exists()
    assert (out / "archive" / "2.html").exists()
    assert (out / "archive" / "3.html").exists()

    third = (out / "archive" / "3.html").read_text(encoding="utf-8")

    assert "../archive/2.html" in third
    assert "../n/" in third


def test_pagination_uses_arabic_digits_without_integer_error():
    result = build_module.pagination(2, 3)

    assert "٢" in result
    assert "٣" in result
    assert 'aria-current="page">٢<' in result


def test_duplicate_post_id_newest_version_wins(tmp_path, monkeypatch):
    old = make_story(
        post_id="123",
        headline="العنوان القديم",
        body="النص القديم",
    )
    current = make_story(
        post_id="123",
        headline="العنوان الجديد",
        body="النص الجديد",
    )

    monkeypatch.setattr(
        build_module,
        "git_history_versions",
        lambda root: [[old]],
    )

    input_path = tmp_path / "data" / "published_posts.json"
    output = tmp_path / "output"
    write_input(input_path, [current])

    count = build_module.build(
        input_path=input_path,
        out=output,
        root=tmp_path,
        include_history=True,
    )

    assert count == 1

    page = (output / "n" / "123.html").read_text(encoding="utf-8")

    assert "العنوان الجديد" in page
    assert "النص الجديد" in page
    assert "العنوان القديم" not in page


def test_history_restores_old_stories(tmp_path, monkeypatch):
    current = make_story(post_id="200", headline="الخبر الحالي")
    old = make_story(post_id="100", headline="الخبر القديم")

    monkeypatch.setattr(
        build_module,
        "git_history_versions",
        lambda root: [[old]],
    )

    input_path = tmp_path / "data" / "published_posts.json"
    output = tmp_path / "output"
    write_input(input_path, [current])

    count = build_module.build(
        input_path=input_path,
        out=output,
        root=tmp_path,
        include_history=True,
    )

    assert count == 2
    assert (output / "n" / "100.html").exists()
    assert (output / "n" / "200.html").exists()


def test_broken_history_snapshot_is_skipped():
    assert build_module.load_json_version(b"{broken json") is None
    assert build_module.load_json_version("null") is None
    assert build_module.load_json_version("{}") is None
    assert build_module.load_json_version("[]") == []


def test_git_history_skips_broken_versions(tmp_path, monkeypatch):
    calls = []

    class Result:
        def __init__(self, stdout=b"", returncode=0):
            self.stdout = stdout
            self.returncode = returncode
            self.stderr = b""

    commits = ["a" * 40, "b" * 40, "c" * 40]

    def fake_run(command, **kwargs):
        calls.append(command)

        if command[1] == "log":
            return Result("\n".join(commits))

        commit = command[2].split(":")[0]

        if commit == commits[0]:
            return Result(b"{broken", 0)

        if commit == commits[1]:
            return Result(
                json.dumps(
                    [make_story(post_id="2")]
                ).encode(),
                0,
            )

        return Result(b"", 128)

    monkeypatch.setattr(build_module.subprocess, "run", fake_run)

    versions = build_module.git_history_versions(tmp_path)

    # Broken JSON and missing commits are both skipped.
    assert len(versions) == 1
    assert len(versions[0]) == 1
    assert versions[0][0]["post_id"] == "2"
    assert len(calls) == 4


def test_no_history_does_not_call_git(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Git history must not be accessed")

    monkeypatch.setattr(build_module, "git_history_versions", forbidden)

    input_path = tmp_path / "posts.json"
    write_input(input_path, [make_story()])

    stories = build_module.load_stories(
        input_path,
        tmp_path,
        include_history=False,
    )

    assert len(stories) == 1


def test_duplicate_article_url_without_post_id(tmp_path):
    first = make_story(
        post_id="",
        article_url="https://example.com/shared",
        headline="النسخة الأحدث",
    )
    second = make_story(
        post_id="",
        article_url="https://example.com/shared",
        headline="النسخة الأقدم",
    )

    input_path = tmp_path / "posts.json"
    write_input(input_path, [first, second])

    stories = build_module.load_stories(
        input_path,
        tmp_path,
        include_history=False,
    )

    assert len(stories) == 1
    assert stories[0]["_headline"] == "النسخة الأحدث"


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "data:text/html,test",
        "file:///etc/passwd",
        "//example.com/path",
        "https://user:password@example.com",
        "",
        None,
        "https://example.com/\nmalicious",
    ],
)
def test_rejects_unsafe_urls(url):
    assert build_module.safe_url(url) == ""


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/article",
        "http://example.com/article",
    ],
)
def test_accepts_http_urls(url):
    assert build_module.safe_url(url) == url


def test_unsafe_post_id_uses_hash(tmp_path):
    record = make_story(post_id="../../../../evil.html")
    input_path = tmp_path / "posts.json"
    write_input(input_path, [record])

    stories = build_module.load_stories(
        input_path,
        tmp_path,
        include_history=False,
    )

    identifier = stories[0]["_id"]

    assert identifier != record["post_id"]
    assert re.fullmatch(r"[a-f0-9]{24}", identifier)

    out = tmp_path / "output"

    build_module.build(
        input_path=input_path,
        out=out,
        root=tmp_path,
        include_history=False,
    )

    assert (out / "n" / f"{identifier}.html").exists()
    assert not (tmp_path / "evil.html").exists()


def test_untrusted_html_is_escaped_everywhere(tmp_path):
    record = make_story(
        headline='<script>alert("headline")</script>',
        body='<img src=x onerror="alert(1)">',
        source='<svg onload="alert(1)">',
    )

    _, out = run_build(tmp_path, [record])

    page = (out / "n" / "12345.html").read_text(encoding="utf-8")
    index = (out / "index.html").read_text(encoding="utf-8")

    assert "<script>alert(" not in page
    assert "<img src=x" not in page
    assert "<svg onload" not in page

    assert "&lt;script&gt;" in page
    assert "&lt;img" in page
    assert "&lt;svg" in page
    assert "&lt;script&gt;" in index


def test_invalid_article_and_post_urls_are_not_linked(tmp_path):
    record = make_story(
        article_url="javascript:alert(1)",
        post_url="javascript:alert(2)",
    )

    _, out = run_build(tmp_path, [record])

    page = (out / "n" / "12345.html").read_text(encoding="utf-8")

    assert "javascript:" not in page
    assert "https://www.facebook.com/12345" in page


def test_article_source_is_linked_next_to_date(tmp_path):
    _, out = run_build(tmp_path, [make_story()])

    page = (out / "n" / "12345.html").read_text(encoding="utf-8")

    date_position = page.index("٢٨ ديسمبر ٢٠٢٦")
    source_position = page.index("كريتر سكاي")

    assert date_position < source_position
    assert '<a href="https://example.com/article"' in page


def test_arabic_aden_timezone_conversion():
    date, time = build_module.format_date(
        "2026-12-27T23:40:51.581435+00:00"
    )

    assert "٢٨ ديسمبر ٢٠٢٦" in date
    assert time == "٠٢:٤٠"


def test_naive_datetime_is_treated_as_utc():
    _, time = build_module.format_date("2026-12-27T23:40:00")

    assert time == "٠٢:٤٠"


def test_preview_mode_adds_noindex_and_banner(tmp_path):
    _, out = run_build(
        tmp_path,
        [make_story()],
        preview=True,
    )

    index = (out / "index.html").read_text(encoding="utf-8")
    story = (out / "n" / "12345.html").read_text(encoding="utf-8")
    not_found = (out / "404.html").read_text(encoding="utf-8")

    expected = '<meta name="robots" content="noindex,nofollow">'

    assert expected in index
    assert expected in story
    assert expected in not_found

    assert "نسخة معاينة" in index
    assert "نسخة معاينة" in story

    robots = (out / "robots.txt").read_text(encoding="utf-8")
    assert "Disallow: /" in robots


def test_production_mode_does_not_add_noindex(tmp_path):
    _, out = run_build(tmp_path, [make_story()])

    index = (out / "index.html").read_text(encoding="utf-8")
    robots = (out / "robots.txt").read_text(encoding="utf-8")

    assert 'name="robots"' not in index
    assert "نسخة معاينة" not in index
    assert "Allow: /" in robots
    assert "Disallow: /" not in robots


def test_base_url_override_used_in_sitemap_and_shares(tmp_path):
    custom = "https://news.example.org"

    _, out = run_build(
        tmp_path,
        [make_story()],
        base_url=custom,
    )

    sitemap = (out / "sitemap.xml").read_text(encoding="utf-8")
    story = (out / "n" / "12345.html").read_text(encoding="utf-8")

    assert custom + "/n/12345.html" in sitemap
    assert custom + "/n/12345.html" in story


@pytest.mark.parametrize(
    "base_url",
    [
        "javascript:alert(1)",
        "file:///tmp/site",
        "//example.com",
        "https://user:pass@example.com",
        "https://example.com?bad=1",
        "https://example.com#fragment",
    ],
)
def test_rejects_invalid_base_urls(tmp_path, base_url):
    input_path = tmp_path / "posts.json"
    write_input(input_path, [])

    with pytest.raises(ValueError):
        build_module.build(
            input_path=input_path,
            out=tmp_path / "out",
            base_url=base_url,
            root=tmp_path,
            include_history=False,
        )


def test_sitemap_is_valid_xml_and_contains_all_stories(tmp_path):
    records = [
        make_story(post_id=str(i), headline=f"خبر {i}")
        for i in range(45)
    ]

    _, out = run_build(tmp_path, records)

    xml_content = (out / "sitemap.xml").read_text(encoding="utf-8")
    root = ET.fromstring(xml_content)

    namespace = {
        "s": "http://www.sitemaps.org/schemas/sitemap/0.9"
    }

    urls = [
        element.text
        for element in root.findall("s:url/s:loc", namespace)
    ]

    assert len(urls) == 47
    assert "https://taiz-news.pages.dev/index.html" in urls
    assert "https://taiz-news.pages.dev/archive/2.html" in urls
    assert "https://taiz-news.pages.dev/n/44.html" in urls


def test_search_script_is_external_and_searches_full_index(tmp_path):
    records = [
        make_story(
            post_id=str(i),
            headline=f"عنوان {i}",
            body=f"محتوى خاص {i}",
        )
        for i in range(45)
    ]

    _, out = run_build(tmp_path, records)

    index = (out / "index.html").read_text(encoding="utf-8")
    archive = (out / "archive" / "2.html").read_text(encoding="utf-8")
    script = (out / "assets" / "search.js").read_text(encoding="utf-8")

    assert '<script src="assets/search.js" defer></script>' in index
    assert '<script src="../assets/search.js" defer></script>' in archive

    assert 'data-index-url="search-index.json"' in index
    assert 'data-index-url="../search-index.json"' in archive

    search_index = json.loads(
        (out / "search-index.json").read_text(encoding="utf-8")
    )

    assert len(search_index) == 45
    assert any(
        story["headline"] == "عنوان 0"
        for story in search_index
    )
    assert any(
        story["search"].find("محتوى خاص 0") >= 0
        for story in search_index
    )

    assert "fetch(indexUrl" in script
    assert "replaceChildren" in script
    assert "textContent" in script
    assert "innerHTML" not in script


def test_search_index_contains_safe_story_paths(tmp_path):
    records = [
        make_story(post_id="123"),
        make_story(post_id="../unsafe"),
    ]

    _, out = run_build(tmp_path, records)

    search_index = json.loads(
        (out / "search-index.json").read_text(encoding="utf-8")
    )

    assert len(search_index) == 2

    for story in search_index:
        assert re.fullmatch(
            r"n/[A-Za-z0-9_]+\.html",
            story["path"],
        )


def test_category_links_work_from_index_archive_and_story(tmp_path):
    records = [
        make_story(post_id="1", category="أمن"),
        make_story(post_id="2", category="اقتصاد"),
    ]

    _, out = run_build(tmp_path, records)

    index = (out / "index.html").read_text(encoding="utf-8")
    story = (out / "n" / "1.html").read_text(encoding="utf-8")

    assert "category=" in index
    assert "category=" in story
    assert "أمن" in story
    assert "../index.html?category=" in story


def test_search_category_query_is_read_from_url(tmp_path):
    _, out = run_build(
        tmp_path,
        [make_story(category="أمن")],
    )

    script = (out / "assets" / "search.js").read_text(
        encoding="utf-8"
    )

    assert 'new URLSearchParams(location.search)' in script
    assert 'get("category")' in script
    assert "story.category === category" in script


def test_search_uses_text_content_not_inner_html(tmp_path):
    _, out = run_build(tmp_path, [make_story()])

    script = (out / "assets" / "search.js").read_text(
        encoding="utf-8"
    )

    assert "textContent" in script
    assert "createElement" in script
    assert "replaceChildren" in script
    assert "innerHTML" not in script


def test_security_headers_allow_local_assets_only(tmp_path):
    _, out = run_build(tmp_path, [make_story()])

    headers = (out / "_headers").read_text(encoding="utf-8")

    assert "Content-Security-Policy:" in headers
    assert "default-src 'self'" in headers
    assert "script-src 'self'" in headers
    assert "style-src 'self'" in headers
    assert "object-src 'none'" in headers
    assert "base-uri 'self'" in headers
    assert "frame-ancestors 'none'" in headers
    assert "X-Content-Type-Options: nosniff" in headers
    assert "Referrer-Policy:" in headers
    assert "X-Frame-Options: DENY" in headers


def test_no_images_or_placeholder_art(tmp_path):
    _, out = run_build(tmp_path, [make_story()])

    index = (out / "index.html").read_text(encoding="utf-8")
    story = (out / "n" / "12345.html").read_text(encoding="utf-8")

    assert "<img " not in index
    assert "<img " not in story
    assert "<svg" not in index
    assert "<svg" not in story

    # The search input intentionally has a placeholder attribute.
    assert "placeholder=" in index

    # No placeholder artwork or image elements are generated.
    assert "placeholder image" not in index.lower()
    assert "placeholder image" not in story.lower()


def test_all_story_filenames_are_safe(tmp_path):
    records = [
        make_story(post_id="../evil"),
        make_story(post_id="normal_123"),
        make_story(post_id="123-456"),
        make_story(
            post_id="",
            article_url="https://example.com/x",
        ),
    ]

    input_path = tmp_path / "posts.json"
    write_input(input_path, records)

    stories = build_module.load_stories(
        input_path,
        tmp_path,
        include_history=False,
    )

    for story in stories:
        assert re.fullmatch(r"[A-Za-z0-9_]+", story["_id"])


def test_footer_explains_linked_sources(tmp_path):
    _, out = run_build(tmp_path, [make_story()])

    index = (out / "index.html").read_text(encoding="utf-8")

    assert "تُجمع من المصادر المرتبطة بكل خبر" in index


def test_build_returns_story_count(tmp_path):
    records = [
        make_story(post_id=str(i))
        for i in range(7)
    ]

    count, _ = run_build(tmp_path, records)

    assert count == 7


def test_archive_search_results_use_correct_story_prefix(tmp_path):
    records = [
        make_story(post_id=str(i), headline=f"خبر {i}")
        for i in range(45)
    ]

    _, out = run_build(tmp_path, records)

    archive = (out / "archive" / "2.html").read_text(
        encoding="utf-8"
    )

    assert 'data-story-prefix="../"' in archive
    assert 'data-index-url="../search-index.json"' in archive

    script = (out / "assets" / "search.js").read_text(
        encoding="utf-8"
    )

    assert "storyPrefix + story.path" in script


def test_story_page_has_category_navigation(tmp_path):
    records = [
        make_story(post_id="1", category="أمن"),
        make_story(post_id="2", category="رياضة"),
    ]

    _, out = run_build(tmp_path, records)

    story = (out / "n" / "1.html").read_text(
        encoding="utf-8"
    )

    assert 'class="category-nav"' in story
    assert "../index.html?category=" in story
    assert "رياضة" in story