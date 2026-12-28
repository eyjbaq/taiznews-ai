#!/usr/bin/env python3
"""Build a static Arabic RTL Taiz news website. Python 3.11+, stdlib only."""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_INPUT = ROOT / "data" / "published_posts.json"
DEFAULT_OUT = ROOT / "site_out"
DEFAULT_BASE_URL = "https://taiz-news.pages.dev"

PAGE_SIZE = 40
ADEN = ZoneInfo("Asia/Aden")
SAFE_ID = re.compile(r"^[A-Za-z0-9_]+$")

MONTHS = (
    "يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو",
    "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر",
)
WEEKDAYS = (
    "الاثنين", "الثلاثاء", "الأربعاء", "الخميس",
    "الجمعة", "السبت", "الأحد",
)
DIGITS = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")

CSS = r""":root{color-scheme:light;--ink:#17202a;--muted:#596879;--brand:#124f45;--brand-deep:#0b382f;--accent:#c58b25;--paper:#f5f3ed;--card:#fff;--line:#e3dfd5;--soft:#eaf1ed;--focus:#f2b84b;--shadow:0 8px 28px rgba(23,32,42,.07)}
*{box-sizing:border-box}html{scroll-behavior:smooth;scroll-padding-top:1rem}
body{margin:0;background:var(--paper);color:var(--ink);font-family:system-ui,-apple-system,"Segoe UI",Tahoma,Arial,sans-serif;line-height:1.8;text-rendering:optimizeLegibility}
a{color:var(--brand);text-decoration-thickness:.08em;text-underline-offset:.18em}a:hover{text-decoration-thickness:.13em}
a:focus-visible,button:focus-visible,input:focus-visible{outline:3px solid var(--focus);outline-offset:3px}
.skip-link{position:absolute;inset-inline-start:1rem;top:-5rem;z-index:20;padding:.65rem 1rem;background:#fff;color:var(--brand);border-radius:.6rem}.skip-link:focus{top:.75rem}
.wrap{width:min(100% - 2rem,1100px);margin-inline:auto}.top{background:var(--brand-deep);color:#fff;border-bottom:4px solid var(--accent)}
.masthead{display:flex;align-items:center;justify-content:space-between;gap:1rem;padding:.7rem 0}
.brand{display:inline-flex;align-items:center;gap:.65rem;color:#fff;text-decoration:none}.brand-mark{display:grid;place-items:center;width:2.8rem;height:2.8rem;border:2px solid #e4bd70;border-radius:50%;font-size:1.4rem;font-weight:900;line-height:1}
.brand-copy{display:grid;line-height:1.2}.brand-name{font-size:1.8rem;font-weight:900;letter-spacing:-.04em}.brand-sub{font-size:.73rem;color:#dce9e4;margin-top:.2rem}.edition{font-size:.75rem;color:#e5d5b3;text-align:left}
.sections{display:flex;align-items:center;gap:.25rem;flex-wrap:nowrap;overflow-x:auto;white-space:nowrap;padding:.45rem 0 .65rem;border-top:1px solid #ffffff24;scrollbar-width:thin}.sections a{flex:0 0 auto;color:#fff;text-decoration:none;padding:.35rem .65rem;border-radius:999px;font-size:.87rem}.sections a:hover,.sections a:focus-visible{background:#ffffff19}.sections a[aria-current=page]{background:#ffffff20;color:#f2d79f;font-weight:850}
.category-nav{display:flex;align-items:center;gap:.3rem;overflow-x:auto;white-space:nowrap;padding:.45rem 0 .65rem;scrollbar-width:thin}.category-nav a{flex:0 0 auto;background:#ffffff14;color:#fff;text-decoration:none;padding:.25rem .65rem;border-radius:999px;font-size:.8rem}.category-nav a:hover,.category-nav a[aria-current=true]{background:#ffffff30;color:#f2d79f}
main{min-height:55vh;padding:1rem 0 3rem}.page-heading{display:flex;align-items:end;justify-content:space-between;gap:1rem;margin-bottom:.75rem}h1,h2,h3{line-height:1.45}h1{font-size:clamp(1.55rem,3vw,2.1rem);margin:.1rem 0 .35rem}h2{font-size:1.3rem;margin:1.5rem 0 .75rem;padding-inline-start:.7rem;border-inline-start:4px solid var(--accent)}h3{font-size:1.1rem;margin:.55rem 0 .35rem}
.intro{color:var(--muted);margin:0}.search-wrap{margin:.8rem 0 .7rem}.search-label{display:block;font-weight:750;margin-bottom:.35rem}.search{display:block;width:100%;max-width:100%;padding:.7rem .9rem;border:1px solid #cfcabd;border-radius:.8rem;background:#fff;color:var(--ink);font:inherit;font-size:1rem}.search-help,.result-status{font-size:.86rem;color:var(--muted);margin:.35rem 0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,265px),1fr));gap:1rem;margin-top:.8rem}.card{min-width:0;background:var(--card);border:1px solid var(--line);border-radius:1rem;padding:1rem;box-shadow:var(--shadow)}.card h3 a{text-decoration:none;color:var(--ink)}.card h3 a:hover{color:var(--brand);text-decoration:underline}.card p{margin:.35rem 0 .7rem;color:#354252}.card-lead{border-top:4px solid var(--accent);padding:clamp(1rem,3vw,1.5rem)}.card-lead h3{font-size:clamp(1.25rem,2.8vw,1.7rem)}.lead-label{display:inline-block;color:var(--brand);font-weight:800;font-size:.8rem;margin-bottom:.25rem}
.meta{display:flex;flex-wrap:wrap;gap:.25rem .65rem;color:var(--muted);font-size:.82rem}.badge{display:inline-block;background:var(--soft);color:var(--brand);border-radius:999px;padding:.12rem .65rem;font-size:.76rem;font-weight:800}
.empty{background:#fff;border:1px dashed #b99a5c;border-radius:1rem;padding:clamp(1.4rem,5vw,2.6rem);text-align:center;margin:1rem 0}.empty .big{font-size:1.2rem;font-weight:850}.empty p{color:var(--muted);margin:.35rem 0 0}.no-results{background:#fff;border:1px solid var(--line);border-radius:.8rem;padding:1rem;margin:1rem 0;color:var(--muted)}[hidden]{display:none!important}
.grid .card{display:flex;flex-direction:column;min-height:100%;margin:0;max-width:none;text-align:start}.grid .card .meta{margin-top:auto;padding-top:.55rem}.grid .card .lead-label,.grid .card .badge{align-self:flex-start;width:fit-content}
@media(min-width:768px){.latest-grid:not(.searching) .card-lead{grid-column:1/-1}}
article{max-width:780px;margin-inline:auto;background:#fff;border:1px solid var(--line);border-radius:1rem;padding:clamp(1rem,4vw,2.2rem);box-shadow:var(--shadow)}
.article-body{font-size:1.08rem;line-height:2.05;overflow-wrap:anywhere}.article-body p{margin:1.1rem 0}
.share{display:flex;gap:.65rem;flex-wrap:wrap;margin:1.5rem 0}.share a{display:inline-flex;align-items:center;justify-content:center;min-height:2.8rem;border-radius:.7rem;padding:.55rem 1rem;color:#fff;font-weight:800;text-decoration:none}.share .fb{background:#1769c2}.share .wa{background:#16834b}.source{background:#f7f8f6;border:1px solid var(--line);border-radius:.8rem;padding:1rem;font-size:.92rem}.back-link{display:inline-block;margin-top:1.1rem;font-weight:800}
.pagination{display:flex;flex-wrap:wrap;gap:.5rem;margin:1.5rem 0}.pagination a,.pagination span{padding:.4rem .8rem;border:1px solid var(--line);background:#fff;border-radius:.6rem;text-decoration:none}.pagination [aria-current=page]{background:var(--brand);color:#fff}
.preview{background:#fff0cb;color:#68470a;text-align:center;padding:.2rem .5rem;font-size:.78rem;font-weight:800}
footer{border-top:1px solid var(--line);background:#eeece5;color:var(--muted);font-size:.83rem;padding:1.2rem 0 2rem}
@media(max-width:600px){.wrap{width:min(100% - 1.25rem,1100px)}.masthead{align-items:center;padding:.65rem 0}.brand-mark{width:2.5rem;height:2.5rem}.brand-name{font-size:1.65rem}.edition{font-size:.68rem;max-width:6rem}.sections{display:flex;gap:.2rem;padding:.4rem 0 .55rem}.sections a{text-align:center;padding:.35rem .58rem;font-size:.82rem}main{padding-top:.8rem}.grid{grid-template-columns:1fr}article{padding:1rem}}
@media(prefers-reduced-motion:reduce){html{scroll-behavior:auto}*,*::before,*::after{animation-duration:.01ms!important;transition-duration:.01ms!important}}
"""

SEARCH_JS = r"""(() => {
  "use strict";

  const input = document.querySelector("[data-search]");
  const container = document.querySelector("[data-results]");
  const status = document.querySelector("[data-result-status]");

  if (!input || !container) return;

  const config = document.querySelector("[data-search-config]");
  const indexUrl = config.dataset.indexUrl;
  const storyPrefix = config.dataset.storyPrefix || "";
  const category = new URLSearchParams(location.search).get("category") || "";
  document.querySelectorAll(".category-nav a").forEach(function (link) {
    const linkCategory = new URL(link.href, location.href).searchParams.get("category") || "";
    if (linkCategory === category) link.setAttribute("aria-current", "true");
    else link.setAttribute("aria-current", "false");
  });
  const normalize = value => String(value || "")
    .toLocaleLowerCase("ar")
    .normalize("NFKC")
    .replace(/[\u064B-\u065F\u0670]/g, "")
    .trim();

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function createCard(story, lead) {
    const card = element("section", lead ? "card card-lead" : "card");
    card.dataset.story = "";
    card.dataset.category = story.category;

    if (lead) {
      card.append(element("span", "lead-label", "الخبر الأبرز"));
    }

    card.append(element("span", "badge", story.category));

    const heading = element("h3");
    const link = element("a");
    link.href = storyPrefix + story.path;
    link.textContent = story.headline;
    heading.append(link);
    card.append(heading);

    if (story.summary) {
      card.append(element("p", "", story.summary));
    }

    const meta = element("div", "meta");
    meta.append(element("span", "", story.date));
    if (story.time) meta.append(element("span", "", story.time));
    if (story.source) meta.append(element("span", "", story.source));
    card.append(meta);

    return card;
  }

  function showResults(stories, query) {
    const matches = stories.filter(story => {
      const categoryMatch = !category ||
        category === "الكل" || story.category === category;
      const textMatch = !query ||
        normalize(story.search).includes(query);
      return categoryMatch && textMatch;
    });

    const fragment = document.createDocumentFragment();

    if (!matches.length) {
      const empty = element("div", "no-results",
        "لا توجد أخبار مطابقة لبحثك.");
      fragment.append(empty);
    } else {
      matches.forEach((story, index) => {
        fragment.append(createCard(story, index === 0));
      });
    }

    container.replaceChildren(fragment);
    container.classList.toggle("searching", Boolean(query || category));

    if (status) {
      status.textContent = matches.length
        ? "عدد النتائج: " + matches.length.toLocaleString("ar")
        : "لا توجد نتائج مطابقة.";
    }
  }

  let allStories = [];

  fetch(indexUrl, { credentials: "same-origin" })
    .then(response => {
      if (!response.ok) throw new Error("Search index unavailable");
      return response.json();
    })
    .then(data => {
      if (!Array.isArray(data)) throw new Error("Invalid search index");
      allStories = data;
      showResults(allStories, normalize(input.value));
    })
    .catch(() => {
      if (status) {
        status.textContent = "تعذر تحميل فهرس البحث.";
      }
    });

  input.addEventListener("input", () => {
    showResults(allStories, normalize(input.value));
  });
})();
"""


def esc(value: object) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def clean_text(value: object) -> str:
    if value is None or not isinstance(value, (str, int, float)):
        return ""
    return str(value).strip()


def safe_url(value: object) -> str:
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if not value or any(ord(c) < 32 for c in value):
        return ""
    try:
        parsed = urlsplit(value)
        if parsed.scheme.lower() not in ("http", "https"):
            return ""
        if not parsed.hostname:
            return ""
        if parsed.username is not None or parsed.password is not None:
            return ""
        if any(c.isspace() for c in parsed.netloc):
            return ""
        return value
    except (ValueError, UnicodeError):
        return ""


def story_identity(record: dict) -> str:
    post_id = clean_text(record.get("post_id"))
    if post_id:
        return "post:" + post_id

    article_url = safe_url(record.get("article_url"))
    if article_url:
        return "url:" + article_url

    raw = json.dumps(record, ensure_ascii=False, sort_keys=True, default=str)
    return "record:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def story_id(record: dict) -> str:
    post_id = clean_text(record.get("post_id"))
    if post_id and SAFE_ID.fullmatch(post_id):
        return post_id

    return hashlib.sha256(
        story_identity(record).encode("utf-8")
    ).hexdigest()[:24]


def parse_date(value: object) -> datetime:
    if not isinstance(value, str) or not value.strip():
        return datetime.min.replace(tzinfo=timezone.utc)

    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return datetime.min.replace(tzinfo=timezone.utc)


def format_date(value: object) -> tuple[str, str]:
    parsed = parse_date(value)
    if parsed == datetime.min.replace(tzinfo=timezone.utc):
        return "التاريخ غير متاح", ""

    local = parsed.astimezone(ADEN)
    date = (
        f"{WEEKDAYS[local.weekday()]}، {local.day} "
        f"{MONTHS[local.month - 1]} {local.year}"
    ).translate(DIGITS)

    return date, local.strftime("%H:%M").translate(DIGITS)


def load_json_version(raw: str | bytes) -> list[dict] | None:
    """Return None for a broken snapshot, [] for a valid empty snapshot."""
    try:
        data = json.loads(raw)
    except (ValueError, TypeError, UnicodeDecodeError):
        return None

    if not isinstance(data, list):
        return None

    return [item for item in data if isinstance(item, dict)]


def git_history_versions(root: Path) -> list[list[dict]]:
    """Return valid historical snapshots; broken git versions are skipped."""
    relative = "data/published_posts.json"

    try:
        result = subprocess.run(
            ["git", "log", "--format=%H", "--", relative],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return []

    if result.returncode:
        return []

    versions = []

    for commit in result.stdout.splitlines():
        commit = commit.strip()
        if not re.fullmatch(r"[0-9a-fA-F]{40,64}", commit):
            continue

        try:
            show = subprocess.run(
                ["git", "show", f"{commit}:{relative}"],
                cwd=root,
                capture_output=True,
                check=False,
                timeout=30,
            )
        except (OSError, subprocess.SubprocessError):
            continue

        if show.returncode != 0:
            continue

        version = load_json_version(show.stdout)
        if version is not None:
            versions.append(version)

    return versions


def load_stories(
    input_path: Path,
    root: Path,
    include_history: bool = True,
) -> list[dict]:
    try:
        current = load_json_version(input_path.read_bytes())
    except OSError:
        current = None

    versions = [current if current is not None else []]

    if include_history:
        versions.extend(git_history_versions(root))

    merged: dict[str, dict] = {}

    # Current version is processed first, so its records win.
    for version in versions:
        for original in version:
            record = dict(original)
            identity = story_identity(record)

            if identity in merged:
                continue

            record["_identity"] = identity
            record["_id"] = story_id(record)
            record["_date"] = parse_date(record.get("published_at"))
            record["_category"] = (
                clean_text(record.get("category")) or "أخبار"
            )
            record["_headline"] = (
                clean_text(record.get("headline")) or "خبر"
            )
            record["_body"] = clean_text(record.get("body"))
            record["_source"] = clean_text(record.get("article_source"))
            record["_article_url"] = safe_url(record.get("article_url"))
            record["_post_url"] = safe_url(record.get("post_url"))

            if not record["_post_url"]:
                post_id = clean_text(record.get("post_id"))
                if post_id and SAFE_ID.fullmatch(post_id):
                    record["_post_url"] = (
                        "https://www.facebook.com/" + quote(post_id, safe="")
                    )

            merged[identity] = record

    stories = list(merged.values())
    stories.sort(
        key=lambda story: (story["_date"], story["_id"]),
        reverse=True,
    )

    # Distinct records can have the same safe-looking post ID.
    used: set[str] = set()

    for story in stories:
        candidate = story["_id"]

        if candidate in used:
            candidate = hashlib.sha256(
                story["_identity"].encode("utf-8")
            ).hexdigest()

        while candidate in used:
            candidate += "_"

        story["_id"] = candidate
        used.add(candidate)

    return stories


def url_for_story(story: dict) -> str:
    return "n/" + quote(story["_id"], safe="") + ".html"


def canonical_url(base_url: str, path: str) -> str:
    return base_url.rstrip("/") + "/" + path.lstrip("/")


def robots_meta(preview: bool) -> str:
    if preview:
        return '<meta name="robots" content="noindex,nofollow">'
    return ""


def preview_banner(preview: bool) -> str:
    if preview:
        return '<div class="preview">نسخة معاينة</div>'
    return ""


def category_navigation(
    categories: list[str],
    relative_prefix: str,
    selected: str = "",
) -> str:
    links = [
        '<a href="' + esc(relative_prefix + "index.html") +
        '" aria-current="' + str(not selected).lower() + '">الكل</a>'
    ]

    for category in categories:
        href = relative_prefix + "index.html?" + urlencode(
            {"category": category}
        )
        current = category == selected
        links.append(
            '<a href="' + esc(href) + '" aria-current="' +
            str(current).lower() + '">' + esc(category) + "</a>"
        )

    return (
        '<nav class="category-nav" aria-label="تصنيفات الأخبار">'
        + "".join(links)
        + "</nav>"
    )


def page_template(
    title: str,
    description: str,
    content: str,
    base_url: str,
    preview: bool,
    current: str = "home",
    relative_prefix: str = "",
    canonical_path: str = "",
    categories: list[str] | None = None,
) -> str:
    nav_items = (
        ("home", "الرئيسية", "index.html"),
        ("archive", "الأرشيف", "archive/2.html"),
        ("about", "عن الموقع", "index.html#about"),
    )

    nav_links = []

    for key, label, path in nav_items:
        active = ' aria-current="page"' if key == current else ""
        nav_links.append(
            '<a href="' + esc(relative_prefix + path) + '"' +
            active + ">" + esc(label) + "</a>"
        )

    canonical = ""
    if canonical_path:
        canonical = (
            '<link rel="canonical" href="' +
            esc(canonical_url(base_url, canonical_path)) + '">'
        )

    category_html = category_navigation(
        categories or [], relative_prefix
    )

    return f"""<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="description" content="{esc(description)}">
{robots_meta(preview)}
{canonical}
<title>{esc(title)} | تعز</title>
<link rel="stylesheet" href="{esc(relative_prefix)}assets/style.css">
<script src="{esc(relative_prefix)}assets/search.js" defer></script>
</head>
<body>
{preview_banner(preview)}
<a class="skip-link" href="#main">انتقل إلى المحتوى</a>
<header class="top">
<div class="wrap">
<div class="masthead">
<a class="brand" href="{esc(relative_prefix)}index.html" aria-label="تعز - الصفحة الرئيسية">
<span class="brand-mark" aria-hidden="true">ت</span>
<span class="brand-copy">
<span class="brand-name">تعز</span>
<span class="brand-sub">أخبار تعز واليمن</span>
</span>
</a>
<span class="edition">من قلب تعز</span>
</div>
<nav class="sections" aria-label="التنقل الرئيسي">
{"".join(nav_links)}
</nav>
{category_html}
</div>
</header>
<main id="main" class="wrap">
{content}
</main>
<footer id="about">
<div class="wrap">
الأخبار منشورة لأغراض المتابعة، وتُجمع من المصادر المرتبطة بكل خبر.
</div>
</footer>
</body>
</html>
"""


def story_search_text(story: dict) -> str:
    return " ".join((
        story["_headline"],
        story["_body"],
        story["_source"],
    ))


def story_card(
    story: dict,
    lead: bool = False,
    prefix: str = "",
) -> str:
    date, time = format_date(story.get("published_at"))

    summary = story["_body"][:260]
    if len(story["_body"]) > 260:
        summary += "…"

    label = (
        '<span class="lead-label">الخبر الأبرز</span>'
        if lead else ""
    )

    source = (
        "<span>" + esc(story["_source"]) + "</span>"
        if story["_source"] else ""
    )

    story_path = prefix + url_for_story(story)

    return f"""<section class="card{' card-lead' if lead else ''}">
{label}
<span class="badge">{esc(story['_category'])}</span>
<h3><a href="{esc(story_path)}">{esc(story['_headline'])}</a></h3>
<p>{esc(summary)}</p>
<div class="meta">
<span>{esc(date)}</span>
<span>{esc(time)}</span>
{source}
</div>
</section>"""


def search_interface(relative_prefix: str) -> str:
    return f"""
<div class="search-wrap">
<label class="search-label" for="story-search">ابحث في الأخبار</label>
<input class="search" id="story-search" data-search type="search"
placeholder="ابحث بالعنوان أو النص أو المصدر..." autocomplete="off">
<p class="search-help">البحث يشمل أرشيف الأخبار بالكامل.</p>
<p class="result-status" data-result-status aria-live="polite"></p>
</div>
<div data-search-config
data-index-url="{esc(relative_prefix)}search-index.json"
data-story-prefix="{esc(relative_prefix)}"></div>
"""


def pagination(current: int, total: int) -> str:
    if total <= 1:
        return ""

    links = []

    links.append(
        '<span aria-current="page">١</span>'
        if current == 1 else
        '<a href="../index.html">١</a>'
    )

    for number in range(2, total + 1):
        href = "../archive/" + str(number) + ".html"
        label = str(number).translate(DIGITS)

        if number == current:
            links.append(
                '<span aria-current="page">' + label + "</span>"
            )
        else:
            links.append(
                '<a href="' + esc(href) + '">' + label + "</a>"
            )

    return (
        '<nav class="pagination" aria-label="صفحات الأرشيف">'
        + "".join(links)
        + "</nav>"
    )


def render_index(
    stories: list[dict],
    base_url: str,
    preview: bool,
    categories: list[str],
) -> str:
    latest = stories[:PAGE_SIZE]
    total_pages = max(1, (len(stories) + PAGE_SIZE - 1) // PAGE_SIZE)

    if not latest:
        content = """
<section class="page-heading">
<div>
<h1>آخر الأخبار</h1>
<p class="intro">أخبار تعز واليمن من مصادرها المرتبطة.</p>
</div>
</section>
<div class="empty">
<div class="big">لا توجد أخبار منشورة حالياً</div>
<p>سيظهر المحتوى هنا عند توفر أخبار منشورة.</p>
</div>
"""
    else:
        cards = "".join(
            story_card(story, lead=(index == 0))
            for index, story in enumerate(latest)
        )

        content = f"""
<section class="page-heading">
<div>
<h1>آخر الأخبار</h1>
<p class="intro">أحدث الأخبار المنشورة من تعز واليمن.</p>
</div>
</section>
{search_interface("")}
<div class="grid latest-grid" data-results>
{cards}
</div>
{pagination(1, total_pages)}
"""

    return page_template(
        "آخر الأخبار",
        "آخر أخبار تعز واليمن",
        content,
        base_url,
        preview,
        canonical_path="",
        categories=categories,
    )


def render_archive(
    stories: list[dict],
    number: int,
    total_pages: int,
    base_url: str,
    preview: bool,
    categories: list[str],
) -> str:
    subset = stories[
        (number - 1) * PAGE_SIZE:number * PAGE_SIZE
    ]

    cards = "".join(
        story_card(story, prefix="../")
        for story in subset
    )

    content = f"""
<section class="page-heading">
<div>
<h1>أرشيف الأخبار</h1>
<p class="intro">الأخبار من الأحدث إلى الأقدم.</p>
</div>
</section>
{search_interface("../")}
<div class="grid" data-results>
{cards}
</div>
{pagination(number, total_pages)}
"""

    return page_template(
        "أرشيف الأخبار",
        "أرشيف أخبار تعز واليمن",
        content,
        base_url,
        preview,
        current="archive",
        relative_prefix="../",
        canonical_path=f"archive/{number}.html",
        categories=categories,
    )


def render_story(
    story: dict,
    base_url: str,
    preview: bool,
    categories: list[str],
) -> str:
    date, time = format_date(story.get("published_at"))

    article_url = story["_article_url"]
    post_url = story["_post_url"]

    source = (
        '<a href="' + esc(article_url) +
        '" rel="noopener noreferrer">' +
        esc(story["_source"] or "المصدر") + "</a>"
        if article_url else esc(story["_source"] or "غير محدد")
    )

    paragraphs = [
        "<p>" + esc(part) + "</p>"
        for part in re.split(r"\n\s*\n|\r\n?", story["_body"])
        if part.strip()
    ]

    if not paragraphs:
        paragraphs = ["<p>لا يتوفر نص إضافي لهذا الخبر.</p>"]

    post_link = (
        '<p><a href="' + esc(post_url) +
        '" rel="noopener noreferrer">شاهد على فيسبوك</a></p>'
        if post_url else ""
    )

    page_url = canonical_url(base_url, url_for_story(story))

    fb_url = (
        "https://www.facebook.com/sharer/sharer.php?" +
        urlencode({"u": page_url})
    )

    wa_url = (
        "https://api.whatsapp.com/send?" +
        urlencode({
            "text": story["_headline"] + " " + page_url
        })
    )

    content = f"""
<article>
<span class="badge">{esc(story['_category'])}</span>
<h1>{esc(story['_headline'])}</h1>
<div class="meta">
<span>{esc(date)}، {esc(time)}</span>
<span>المصدر: {source}</span>
</div>
<div class="article-body">
{"".join(paragraphs)}
</div>
<div class="source">المصدر: {source}</div>
{post_link}
<div class="share" aria-label="مشاركة الخبر">
<a class="fb" href="{esc(fb_url)}" target="_blank"
rel="noopener noreferrer">مشاركة عبر فيسبوك</a>
<a class="wa" href="{esc(wa_url)}" target="_blank"
rel="noopener noreferrer">مشاركة عبر واتساب</a>
</div>
<a class="back-link" href="../index.html">العودة إلى الأخبار</a>
</article>
"""

    return page_template(
        story["_headline"],
        story["_headline"],
        content,
        base_url,
        preview,
        relative_prefix="../",
        canonical_path=url_for_story(story),
        categories=categories,
    )


def make_search_index(stories: list[dict]) -> list[dict]:
    """Compact JSON index covering every story, not just the visible page."""
    result = []

    for story in stories:
        date, time = format_date(story.get("published_at"))

        summary = story["_body"][:260]
        if len(story["_body"]) > 260:
            summary += "…"

        result.append({
            "path": url_for_story(story),
            "headline": story["_headline"],
            "category": story["_category"],
            "source": story["_source"],
            "date": date,
            "time": time,
            "summary": summary,
            "search": story_search_text(story),
        })

    return result


def write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")


def validate_base_url(base_url: str) -> None:
    parsed = urlsplit(base_url)

    if (
        parsed.scheme.lower() not in ("http", "https")
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "--base-url must be an absolute HTTP(S) URL without credentials, query or fragment"
        )


def build(
    input_path: Path = DEFAULT_INPUT,
    out: Path = DEFAULT_OUT,
    base_url: str = DEFAULT_BASE_URL,
    preview: bool = False,
    include_history: bool = True,
    root: Path = ROOT,
) -> int:
    base_url = base_url.rstrip("/")
    validate_base_url(base_url)

    stories = load_stories(input_path, root, include_history)

    categories = sorted(
        {story["_category"] for story in stories},
        key=str.casefold,
    )

    total_pages = max(
        1,
        (len(stories) + PAGE_SIZE - 1) // PAGE_SIZE,
    )

    out.mkdir(parents=True, exist_ok=True)

    write_text(out / "assets" / "style.css", CSS)
    write_text(out / "assets" / "search.js", SEARCH_JS)

    write_text(
        out / "search-index.json",
        json.dumps(
            make_search_index(stories),
            ensure_ascii=False,
            separators=(",", ":"),
        ) + "\n",
    )

    write_text(
        out / "index.html",
        render_index(stories, base_url, preview, categories),
    )

    for story in stories:
        write_text(
            out / url_for_story(story),
            render_story(story, base_url, preview, categories),
        )

    for number in range(2, total_pages + 1):
        write_text(
            out / "archive" / f"{number}.html",
            render_archive(
                stories,
                number,
                total_pages,
                base_url,
                preview,
                categories,
            ),
        )

    urls = [
        canonical_url(base_url, "index.html"),
    ]

    urls.extend(
        canonical_url(base_url, f"archive/{number}.html")
        for number in range(2, total_pages + 1)
    )

    urls.extend(
        canonical_url(base_url, url_for_story(story))
        for story in stories
    )

    sitemap = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "".join(
            "<url><loc>" + esc(url) + "</loc></url>\n"
            for url in urls
        )
        + "</urlset>\n"
    )

    write_text(out / "sitemap.xml", sitemap)

    robots = (
        "User-agent: *\n"
        + ("Disallow: /\n" if preview else "Allow: /\n")
        + f"Sitemap: {base_url}/sitemap.xml\n"
    )

    write_text(out / "robots.txt", robots)

    not_found = page_template(
        "الصفحة غير موجودة",
        "الصفحة المطلوبة غير موجودة",
        """
<section class="empty">
<div class="big">٤٠٤ - الصفحة غير موجودة</div>
<p>قد يكون الخبر قد نُقل أو أن الرابط غير صحيح.</p>
<a class="back-link" href="index.html">العودة إلى الرئيسية</a>
</section>
""",
        base_url,
        preview,
        categories=categories,
    )

    write_text(out / "404.html", not_found)

    headers = """/*
  X-Content-Type-Options: nosniff
  Referrer-Policy: strict-origin-when-cross-origin
  X-Frame-Options: DENY
  Permissions-Policy: camera=(), microphone=(), geolocation=()
  Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'
  Strict-Transport-Security: max-age=31536000; includeSubDomains
"""
    write_text(out / "_headers", headers)

    return len(stories)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build the static Arabic Taiz news website."
    )

    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--no-history", action="store_true")

    args = parser.parse_args(argv)

    input_path = (
        args.input if args.input.is_absolute()
        else ROOT / args.input
    )

    out = (
        args.out if args.out.is_absolute()
        else ROOT / args.out
    )

    try:
        count = build(
            input_path=input_path,
            out=out,
            base_url=args.base_url,
            preview=args.preview,
            include_history=not args.no_history,
            root=ROOT,
        )
    except (OSError, ValueError) as exc:
        print(f"Build failed: {exc}", file=sys.stderr)
        return 1

    print(f"Built {count} stories in {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())