#!/usr/bin/env python3
"""Zero-dependency static site generator for SmartWallet Digest.

Reads config.json, posts/*.json, pages/*.json, templates/*.html, and static/*,
and emits a Cloudflare Pages-ready static magazine into dist/, including
SEO metadata, JSON-LD structured data, sitemap.xml, and an MSN/Discover
compliant rss.xml feed.
"""

from __future__ import annotations

import html
import json
import re
import shutil
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape
from xml.sax.saxutils import quoteattr

ROOT_DIR = Path(__file__).resolve().parent
DIST_DIR = ROOT_DIR / "dist"
POSTS_DIR = ROOT_DIR / "posts"
PAGES_DIR = ROOT_DIR / "pages"
TEMPLATES_DIR = ROOT_DIR / "templates"
STATIC_DIR = ROOT_DIR / "static"
CONFIG_PATH = ROOT_DIR / "config.json"

TEMPLATE_TOKEN_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}")
H1_TAG_RE = re.compile(r"<\s*h1\b", re.IGNORECASE)


def esc(value: Any) -> str:
    """Escape plain text for safe HTML attribute and element insertion."""
    return html.escape(str(value or ""), quote=True)


def parse_iso_datetime(value: str) -> datetime:
    """Parse an ISO 8601 timestamp into a timezone-aware UTC datetime."""
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_human_date(dt: datetime) -> str:
    """Format a datetime for editorial bylines (e.g. 'Dec 9, 2026')."""
    return f"{dt.strftime('%b')} {dt.day}, {dt.year}"


def author_initials(name: str) -> str:
    """Return up to two uppercase initials for an author avatar badge."""
    parts = [p for p in name.strip().split() if p]
    if not parts:
        return "SW"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return f"{parts[0][0]}{parts[-1][0]}".upper()


def render_template(template_text: str, context: dict[str, str]) -> str:
    """Substitute {{key}} placeholders in a single pass."""
    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in context:
            raise KeyError(f"Missing template placeholder: {key}")
        return context[key]

    return TEMPLATE_TOKEN_RE.sub(replace, template_text)


def load_templates() -> dict[str, str]:
    """Load all required HTML templates from templates/."""
    required = ("base.html", "home.html", "category.html", "post.html", "page.html")
    templates: dict[str, str] = {}
    for filename in required:
        path = TEMPLATES_DIR / filename
        if not path.is_file():
            raise FileNotFoundError(f"Required template not found: {path}")
        templates[filename] = path.read_text(encoding="utf-8")
    return templates


def load_config() -> dict[str, Any]:
    """Load and normalize site configuration from config.json."""
    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    config["base_url"] = config["base_url"].rstrip("/")
    return config


def load_posts(config: dict[str, Any]) -> list[dict[str, Any]]:
    """Load, validate, and sort published posts from posts/*.json."""
    categories_by_slug = {c["slug"]: c for c in config["categories"]}
    posts: list[dict[str, Any]] = []

    required_fields = (
        "slug",
        "title",
        "meta_description",
        "category",
        "published_at",
        "updated_at",
        "author",
        "read_time_minutes",
        "featured_image",
        "hook_summary",
        "key_takeaways",
        "body_html",
        "tags",
        "status",
    )

    for path in sorted(POSTS_DIR.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        for field in required_fields:
            if field not in data:
                raise ValueError(f"Post {path.name} missing required field '{field}'")

        if data["status"] != "published":
            continue

        if data["category"] not in categories_by_slug:
            raise ValueError(
                f"Post {path.name} has unknown category '{data['category']}'"
            )

        if H1_TAG_RE.search(data["body_html"]):
            raise ValueError(
                f"Post {path.name} contains an <h1> inside body_html; use <h2>/<h3> only."
            )

        pub_dt = parse_iso_datetime(data["published_at"])
        upd_dt = parse_iso_datetime(data["updated_at"])
        img = data["featured_image"]
        if not img.get("url", "").startswith("https://"):
            raise ValueError(f"Post {path.name} featured_image.url must use HTTPS")

        data["_pub_dt"] = pub_dt
        data["_upd_dt"] = upd_dt
        data["_url_path"] = f"/articles/{data['slug']}/"
        data["_canonical_url"] = f"{config['base_url']}/articles/{data['slug']}/"
        data["_category_obj"] = categories_by_slug[data["category"]]
        posts.append(data)

    posts.sort(key=lambda item: item["_pub_dt"], reverse=True)
    return posts


def load_pages(config: dict[str, Any]) -> list[dict[str, Any]]:
    """Load trust/static page JSON definitions from pages/*.json."""
    pages: list[dict[str, Any]] = []
    for path in sorted(PAGES_DIR.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        data["_upd_dt"] = parse_iso_datetime(data["updated_at"])
        data["_url_path"] = f"/{data['slug']}/"
        data["_canonical_url"] = f"{config['base_url']}/{data['slug']}/"
        pages.append(data)
    return pages


def build_ad_markup(config: dict[str, Any], slot_key: str, label: str) -> str:
    """Return either live AdSense markup or a clean reserved placeholder."""
    ads = config.get("ads", {})
    if ads.get("enabled") and ads.get("publisher_id") and "0000000000000000" not in ads["publisher_id"]:
        slot_id = esc(ads.get("slots", {}).get(slot_key, ""))
        pub_id = esc(ads["publisher_id"])
        return (
            f'<ins class="adsbygoogle" style="display:block" '
            f'data-ad-client="{pub_id}" data-ad-slot="{slot_id}" '
            f'data-ad-format="auto" data-full-width-responsive="true"></ins>'
            f"<script>(adsbygoogle = window.adsbygoogle || []).push({{}});</script>"
        )
    return f'<span>Advertisement &middot; {esc(label)}</span>'


def build_adsense_head(config: dict[str, Any]) -> str:
    """Include AdSense loader script only when ads are enabled."""
    ads = config.get("ads", {})
    if ads.get("enabled") and ads.get("publisher_id") and "0000000000000000" not in ads["publisher_id"]:
        pub_id = esc(ads["publisher_id"])
        return (
            f'<script async src="https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client={pub_id}" '
            f'crossorigin="anonymous"></script>'
        )
    return ""


def json_ld_script(payload: dict[str, Any]) -> str:
    """Serialize a JSON-LD object safely for embedding inside <script>."""
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    raw = raw.replace("</", "<\\/")
    return f'<script type="application/ld+json">{raw}</script>'


def render_post_card(post: dict[str, Any], *, eager: bool = False) -> str:
    """Render a reusable editorial article card."""
    cat = post["_category_obj"]
    img = post["featured_image"]
    loading = "eager" if eager else "lazy"
    return (
        '<article class="post-card">'
        f'<a class="card-thumb" href="{esc(post["_url_path"])}">'
        f'<img src="{esc(img["url"])}" alt="{esc(img["alt"])}" '
        f'width="{int(img.get("width", 1200))}" height="{int(img.get("height", 675))}" '
        f'loading="{loading}" decoding="async">'
        "</a>"
        '<div class="card-content">'
        f'<a class="pill" href="/{esc(cat["slug"])}/">{esc(cat["short_name"])}</a>'
        f'<h3 class="card-title"><a href="{esc(post["_url_path"])}">{esc(post["title"])}</a></h3>'
        f'<p class="card-summary">{esc(post["hook_summary"])}</p>'
        '<div class="card-meta">'
        f'<span>{esc(post["author"])}</span>'
        '<span aria-hidden="true">&middot;</span>'
        f'<time datetime="{esc(post["published_at"])}">{esc(format_human_date(post["_pub_dt"]))}</time>'
        '<span aria-hidden="true">&middot;</span>'
        f'<span>{int(post["read_time_minutes"])} min read</span>'
        "</div>"
        "</div>"
        "</article>"
    )


def render_nav_links(config: dict[str, Any], active_slug: str = "") -> str:
    """Render top navigation links for Home and all 4 categories."""
    items = [
        f'<li><a class="nav-link{" is-active" if active_slug == "home" else ""}" href="/">Home</a></li>'
    ]
    for cat in config["categories"]:
        cls = "nav-link is-active" if active_slug == cat["slug"] else "nav-link"
        items.append(
            f'<li><a class="{cls}" href="/{esc(cat["slug"])}/">{esc(cat["short_name"])}</a></li>'
        )
    return "\n          ".join(items)


def render_footer_links(config: dict[str, Any]) -> tuple[str, str]:
    """Render category and trust-page footer links."""
    cat_links = "\n          ".join(
        f'<li><a href="/{esc(cat["slug"])}/">{esc(cat["name"])}</a></li>'
        for cat in config["categories"]
    )
    trust_links = "\n          ".join(
        f'<li><a href="/{esc(page["slug"])}/">{esc(page["title"])}</a></li>'
        for page in config["trust_pages"]
    )
    return cat_links, trust_links


def render_base_page(
    templates: dict[str, str],
    config: dict[str, Any],
    *,
    page_title: str,
    og_title: str,
    meta_description: str,
    canonical_url: str,
    og_type: str,
    og_image: str,
    content_html: str,
    json_ld_html: str,
    active_slug: str = "",
    robots_meta: str = "index, follow, max-image-preview:large, max-snippet:-1, max-video-preview:-1",
) -> str:
    """Wrap inner page content inside templates/base.html."""
    footer_cats, footer_trust = render_footer_links(config)
    now_year = str(datetime.now(timezone.utc).year)

    context = {
        "language": esc(config.get("language", "en-US")),
        "page_title": esc(page_title),
        "meta_description": esc(meta_description),
        "robots_meta": esc(robots_meta),
        "canonical_url": esc(canonical_url),
        "site_name": esc(config["site_name"]),
        "base_url": esc(config["base_url"]),
        "og_title": esc(og_title),
        "og_type": esc(og_type),
        "og_image": esc(og_image),
        "head_extra": build_adsense_head(config),
        "json_ld": json_ld_html,
        "nav_links": render_nav_links(config, active_slug=active_slug),
        "ad_top_banner": build_ad_markup(config, "top_banner", "Top Banner 728x90"),
        "content": content_html,
        "tagline": esc(config["tagline"]),
        "disclaimer": esc(config["disclaimer"]),
        "footer_category_links": footer_cats,
        "footer_trust_links": footer_trust,
        "current_year": now_year,
        "copyright_holder": esc(config["copyright_holder"]),
        "contact_email": esc(config["contact_email"]),
    }
    return render_template(templates["base.html"], context)


def write_output(rel_path: str, content: str) -> None:
    """Write UTF-8 output inside dist/ creating parent directories as needed."""
    target = DIST_DIR / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def build_home_page(
    templates: dict[str, str],
    config: dict[str, Any],
    posts: list[dict[str, Any]],
) -> None:
    """Build dist/index.html with featured hero, latest stories, and category sections."""
    if not posts:
        raise ValueError("At least one published post is required to build homepage.")

    hero = posts[0]
    hero_cat = hero["_category_obj"]
    hero_img = hero["featured_image"]
    featured_hero_html = (
        '<article class="hero-card glass-panel">'
        f'<a class="hero-media" href="{esc(hero["_url_path"])}">'
        f'<img src="{esc(hero_img["url"])}" alt="{esc(hero_img["alt"])}" '
        f'width="{int(hero_img.get("width", 1200))}" height="{int(hero_img.get("height", 675))}" '
        'loading="eager" fetchpriority="high" decoding="async">'
        "</a>"
        '<div class="hero-body">'
        f'<a class="pill pill-accent" href="/{esc(hero_cat["slug"])}/">{esc(hero_cat["name"])}</a>'
        f'<h1 id="hero-heading" class="hero-title"><a href="{esc(hero["_url_path"])}">{esc(hero["title"])}</a></h1>'
        f'<p class="hero-excerpt">{esc(hero["hook_summary"])}</p>'
        '<div class="card-meta">'
        f'<span>By {esc(hero["author"])}</span>'
        '<span aria-hidden="true">&middot;</span>'
        f'<time datetime="{esc(hero["published_at"])}">{esc(format_human_date(hero["_pub_dt"]))}</time>'
        '<span aria-hidden="true">&middot;</span>'
        f'<span>{int(hero["read_time_minutes"])} min read</span>'
        "</div>"
        f'<a class="btn-primary" href="{esc(hero["_url_path"])}">Read Full Guide</a>'
        "</div>"
        "</article>"
    )

    latest_pool = posts[1:7] if len(posts) > 1 else posts
    latest_grid_html = "\n      ".join(render_post_card(p) for p in latest_pool)

    category_blocks: list[str] = []
    for cat in config["categories"]:
        cat_posts = [p for p in posts if p["category"] == cat["slug"]][:2]
        if not cat_posts:
            continue
        cards_html = "\n        ".join(render_post_card(p) for p in cat_posts)
        category_blocks.append(
            '<section class="category-block">'
            '<div class="section-header">'
            f'<div><h2 class="section-title">{esc(cat["name"])}</h2>'
            f'<p class="section-subtitle">{esc(cat["description"])}</p></div>'
            f'<a class="text-link" href="/{esc(cat["slug"])}/">View All &rarr;</a>'
            "</div>"
            f'<div class="card-grid">{cards_html}</div>'
            "</section>"
        )

    home_content = render_template(
        templates["home.html"],
        {
            "featured_hero": featured_hero_html,
            "latest_grid": latest_grid_html,
            "category_sections": "\n      ".join(category_blocks),
            "ad_sidebar": build_ad_markup(config, "sidebar", "Sidebar 300x250"),
        },
    )

    base_url = config["base_url"]
    home_schema = {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "Organization",
                "@id": f"{base_url}/#organization",
                "name": config["site_name"],
                "url": f"{base_url}/",
                "email": config["contact_email"],
                "logo": {
                    "@type": "ImageObject",
                    "url": config["logo_url"],
                },
            },
            {
                "@type": "WebSite",
                "@id": f"{base_url}/#website",
                "url": f"{base_url}/",
                "name": config["site_name"],
                "description": config["description"],
                "publisher": {"@id": f"{base_url}/#organization"},
                "inLanguage": config.get("language", "en-US"),
            },
        ],
    }

    full_html = render_base_page(
        templates,
        config,
        page_title=f"{config['site_name']} — {config['tagline']}",
        og_title=f"{config['site_name']} — {config['tagline']}",
        meta_description=config["description"],
        canonical_url=f"{base_url}/",
        og_type="website",
        og_image=hero_img["url"],
        content_html=home_content,
        json_ld_html=json_ld_script(home_schema),
        active_slug="home",
    )
    write_output("index.html", full_html)


def build_category_pages(
    templates: dict[str, str],
    config: dict[str, Any],
    posts: list[dict[str, Any]],
) -> None:
    """Build archive pages for each category in config.json."""
    base_url = config["base_url"]
    fallback_image = posts[0]["featured_image"]["url"] if posts else config["logo_url"]

    for cat in config["categories"]:
        cat_posts = [p for p in posts if p["category"] == cat["slug"]]
        if cat_posts:
            cards_html = "\n        ".join(
                render_post_card(p, eager=(idx == 0)) for idx, p in enumerate(cat_posts)
            )
            og_image = cat_posts[0]["featured_image"]["url"]
        else:
            cards_html = '<p class="glass-panel sidebar-card">New guides in this category are coming soon.</p>'
            og_image = fallback_image

        count = len(cat_posts)
        count_label = f"{count} published {'guide' if count == 1 else 'guides'}"

        other_cats_html = "\n          ".join(
            f'<li><a href="/{esc(other["slug"])}/">{esc(other["name"])}</a></li>'
            for other in config["categories"]
            if other["slug"] != cat["slug"]
        )

        cat_content = render_template(
            templates["category.html"],
            {
                "category_name": esc(cat["name"]),
                "category_description": esc(cat["description"]),
                "post_count_label": esc(count_label),
                "category_cards": cards_html,
                "ad_sidebar": build_ad_markup(config, "sidebar", "Sidebar 300x250"),
                "other_categories": other_cats_html,
            },
        )

        cat_url = f"{base_url}/{cat['slug']}/"
        cat_schema = {
            "@context": "https://schema.org",
            "@graph": [
                {
                    "@type": "CollectionPage",
                    "name": f"{cat['name']} | {config['site_name']}",
                    "description": cat["description"],
                    "url": cat_url,
                    "isPartOf": {"@id": f"{base_url}/#website"},
                },
                {
                    "@type": "BreadcrumbList",
                    "itemListElement": [
                        {
                            "@type": "ListItem",
                            "position": 1,
                            "name": "Home",
                            "item": f"{base_url}/",
                        },
                        {
                            "@type": "ListItem",
                            "position": 2,
                            "name": cat["name"],
                            "item": cat_url,
                        },
                    ],
                },
            ],
        }

        full_html = render_base_page(
            templates,
            config,
            page_title=f"{cat['name']} | {config['site_name']}",
            og_title=f"{cat['name']} | {config['site_name']}",
            meta_description=cat["description"],
            canonical_url=cat_url,
            og_type="website",
            og_image=og_image,
            content_html=cat_content,
            json_ld_html=json_ld_script(cat_schema),
            active_slug=cat["slug"],
        )
        write_output(f"{cat['slug']}/index.html", full_html)


def build_post_pages(
    templates: dict[str, str],
    config: dict[str, Any],
    posts: list[dict[str, Any]],
) -> None:
    """Build single article pages for every published post."""
    base_url = config["base_url"]
    authors_map = config.get("authors", {})
    default_author = config["default_author"]

    for post in posts:
        cat = post["_category_obj"]
        img = post["featured_image"]
        author_name = post["author"]
        author_meta = authors_map.get(author_name, default_author)

        takeaways_html = "\n          ".join(
            f"<li>{esc(point)}</li>" for point in post["key_takeaways"]
        )
        tags_html = "\n        ".join(
            f'<span class="tag-chip">#{esc(tag)}</span>' for tag in post["tags"]
        )

        same_cat = [
            p for p in posts if p["slug"] != post["slug"] and p["category"] == post["category"]
        ]
        other_cat = [
            p for p in posts if p["slug"] != post["slug"] and p["category"] != post["category"]
        ]
        related_list = (same_cat + other_cat)[:3]
        related_html = "\n      ".join(render_post_card(p) for p in related_list)

        post_content = render_template(
            templates["post.html"],
            {
                "category_slug": esc(cat["slug"]),
                "category_name": esc(cat["name"]),
                "category_short_name": esc(cat["short_name"]),
                "post_title": esc(post["title"]),
                "hook_summary": esc(post["hook_summary"]),
                "author_initials": esc(author_initials(author_name)),
                "author_name": esc(author_name),
                "author_role": esc(author_meta.get("role", default_author["role"])),
                "author_bio": esc(author_meta.get("bio", default_author["bio"])),
                "published_iso": esc(post["published_at"]),
                "published_human": esc(format_human_date(post["_pub_dt"])),
                "updated_iso": esc(post["updated_at"]),
                "updated_human": esc(format_human_date(post["_upd_dt"])),
                "read_time": str(int(post["read_time_minutes"])),
                "image_url": esc(img["url"]),
                "image_alt": esc(img["alt"]),
                "image_credit": esc(img.get("credit", "")),
                "key_takeaways_html": takeaways_html,
                "ad_in_article": build_ad_markup(config, "in_article", "In-Article 336x280"),
                "body_html": post["body_html"],
                "tags_html": tags_html,
                "disclaimer": esc(config["disclaimer"]),
                "ad_sidebar": build_ad_markup(config, "sidebar", "Sidebar 300x250"),
                "related_posts_html": related_html,
            },
        )

        post_schema = {
            "@context": "https://schema.org",
            "@graph": [
                {
                    "@type": "Article",
                    "headline": post["title"],
                    "description": post["meta_description"],
                    "image": {
                        "@type": "ImageObject",
                        "url": img["url"],
                        "width": int(img.get("width", 1200)),
                        "height": int(img.get("height", 675)),
                    },
                    "datePublished": post["published_at"],
                    "dateModified": post["updated_at"],
                    "author": {
                        "@type": "Person",
                        "name": author_name,
                        "url": f"{base_url}/about/",
                    },
                    "publisher": {
                        "@type": "Organization",
                        "name": config["site_name"],
                        "url": f"{base_url}/",
                        "logo": {
                            "@type": "ImageObject",
                            "url": config["logo_url"],
                        },
                    },
                    "mainEntityOfPage": {
                        "@type": "WebPage",
                        "@id": post["_canonical_url"],
                    },
                    "articleSection": cat["name"],
                    "keywords": ", ".join(post["tags"]),
                    "inLanguage": config.get("language", "en-US"),
                },
                {
                    "@type": "BreadcrumbList",
                    "itemListElement": [
                        {
                            "@type": "ListItem",
                            "position": 1,
                            "name": "Home",
                            "item": f"{base_url}/",
                        },
                        {
                            "@type": "ListItem",
                            "position": 2,
                            "name": cat["name"],
                            "item": f"{base_url}/{cat['slug']}/",
                        },
                        {
                            "@type": "ListItem",
                            "position": 3,
                            "name": post["title"],
                            "item": post["_canonical_url"],
                        },
                    ],
                },
            ],
        }

        full_html = render_base_page(
            templates,
            config,
            page_title=f"{post['title']} | {config['site_name']}",
            og_title=post["title"],
            meta_description=post["meta_description"],
            canonical_url=post["_canonical_url"],
            og_type="article",
            og_image=img["url"],
            content_html=post_content,
            json_ld_html=json_ld_script(post_schema),
            active_slug=cat["slug"],
        )
        write_output(f"articles/{post['slug']}/index.html", full_html)


def build_trust_pages(
    templates: dict[str, str],
    config: dict[str, Any],
    pages: list[dict[str, Any]],
    fallback_image: str,
) -> None:
    """Build static trust pages (about, contact, privacy-policy, editorial-policy)."""
    base_url = config["base_url"]

    for page in pages:
        page_content = render_template(
            templates["page.html"],
            {
                "page_heading": esc(page["title"]),
                "page_subtitle": esc(page.get("subtitle", "")),
                "updated_iso": esc(page["updated_at"]),
                "updated_human": esc(format_human_date(page["_upd_dt"])),
                "body_html": page["body_html"],
            },
        )

        page_schema = {
            "@context": "https://schema.org",
            "@graph": [
                {
                    "@type": "WebPage",
                    "name": f"{page['title']} | {config['site_name']}",
                    "description": page["meta_description"],
                    "url": page["_canonical_url"],
                    "dateModified": page["updated_at"],
                    "isPartOf": {"@id": f"{base_url}/#website"},
                },
                {
                    "@type": "BreadcrumbList",
                    "itemListElement": [
                        {
                            "@type": "ListItem",
                            "position": 1,
                            "name": "Home",
                            "item": f"{base_url}/",
                        },
                        {
                            "@type": "ListItem",
                            "position": 2,
                            "name": page["title"],
                            "item": page["_canonical_url"],
                        },
                    ],
                },
            ],
        }

        full_html = render_base_page(
            templates,
            config,
            page_title=f"{page['title']} | {config['site_name']}",
            og_title=f"{page['title']} | {config['site_name']}",
            meta_description=page["meta_description"],
            canonical_url=page["_canonical_url"],
            og_type="website",
            og_image=fallback_image,
            content_html=page_content,
            json_ld_html=json_ld_script(page_schema),
        )
        write_output(f"{page['slug']}/index.html", full_html)


def build_404_page(
    templates: dict[str, str],
    config: dict[str, Any],
    fallback_image: str,
) -> None:
    """Build a clean custom 404.html for Cloudflare Pages."""
    body_html = (
        '<div class="container">'
        '<section class="trust-page glass-panel">'
        '<span class="pill">404 Error</span>'
        '<h1 class="trust-title">Page Not Found</h1>'
        '<p class="trust-subtitle">The guide you requested may have moved or the URL contains a typo.</p>'
        '<p style="margin-top:1.25rem"><a class="btn-primary" href="/">Return to Homepage</a></p>'
        "</section>"
        "</div>"
    )
    full_html = render_base_page(
        templates,
        config,
        page_title=f"Page Not Found | {config['site_name']}",
        og_title=f"Page Not Found | {config['site_name']}",
        meta_description=config["description"],
        canonical_url=f"{config['base_url']}/404.html",
        og_type="website",
        og_image=fallback_image,
        content_html=body_html,
        json_ld_html="",
        robots_meta="noindex, follow",
    )
    write_output("404.html", full_html)


def cdata_wrap(html_fragment: str) -> str:
    """Wrap HTML inside a CDATA block while safely escaping any ']]>' sequence."""
    safe_fragment = html_fragment.replace("]]>", "]]]]><![CDATA[>")
    return f"<![CDATA[{safe_fragment}]]>"


def build_rss_feed(config: dict[str, Any], posts: list[dict[str, Any]]) -> None:
    """Generate an MSN Partner Hub and Google Discover compliant RSS 2.0 feed."""
    base_url = config["base_url"]
    feed_url = f"{base_url}/rss.xml"
    last_build = format_datetime(
        posts[0]["_pub_dt"] if posts else datetime.now(timezone.utc)
    )

    items_xml: list[str] = []
    for post in posts:
        cat = post["_category_obj"]
        img = post["featured_image"]
        img_url = img["url"]
        img_width = int(img.get("width", 1200))
        img_height = int(img.get("height", 675))
        pub_rfc822 = format_datetime(post["_pub_dt"])

        takeaways_li = "".join(f"<li>{esc(t)}</li>" for t in post["key_takeaways"])
        full_article_html = (
            f"<p>{esc(post['hook_summary'])}</p>"
            f"<h2>Key Takeaways</h2><ul>{takeaways_li}</ul>"
            f"{post['body_html']}"
            f"<p><em>{esc(config['disclaimer'])}</em></p>"
        )

        items_xml.append(
            "    <item>\n"
            f"      <title>{xml_escape(post['title'])}</title>\n"
            f"      <link>{xml_escape(post['_canonical_url'])}</link>\n"
            f"      <guid isPermaLink=\"true\">{xml_escape(post['_canonical_url'])}</guid>\n"
            f"      <pubDate>{xml_escape(pub_rfc822)}</pubDate>\n"
            f"      <category>{xml_escape(cat['name'])}</category>\n"
            f"      <dc:creator>{xml_escape(post['author'])}</dc:creator>\n"
            f"      <description>{xml_escape(post['hook_summary'])}</description>\n"
            f"      <content:encoded>{cdata_wrap(full_article_html)}</content:encoded>\n"
            f"      <media:thumbnail url={quoteattr(img_url)} width=\"{img_width}\" height=\"{img_height}\" />\n"
            f"      <media:content url={quoteattr(img_url)} medium=\"image\" width=\"{img_width}\" height=\"{img_height}\" />\n"
            "    </item>"
        )

    rss_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0"\n'
        '  xmlns:media="http://search.yahoo.com/mrss/"\n'
        '  xmlns:content="http://purl.org/rss/1.0/modules/content/"\n'
        '  xmlns:atom="http://www.w3.org/2005/Atom"\n'
        '  xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        "  <channel>\n"
        f"    <title>{xml_escape(config['site_name'])}</title>\n"
        f"    <link>{xml_escape(base_url + '/')}</link>\n"
        f"    <description>{xml_escape(config['description'])}</description>\n"
        f"    <language>{xml_escape(config.get('rss_language', 'en-us'))}</language>\n"
        f"    <lastBuildDate>{xml_escape(last_build)}</lastBuildDate>\n"
        f"    <atom:link href={quoteattr(feed_url)} rel=\"self\" type=\"application/rss+xml\" />\n"
        + ("\n".join(items_xml) + "\n" if items_xml else "")
        + "  </channel>\n"
        "</rss>\n"
    )

    ET.fromstring(rss_xml)
    write_output("rss.xml", rss_xml)


def build_sitemap(
    config: dict[str, Any],
    posts: list[dict[str, Any]],
    pages: list[dict[str, Any]],
) -> None:
    """Generate dist/sitemap.xml covering homepage, categories, trust pages, and posts."""
    base_url = config["base_url"]
    latest_iso = (
        posts[0]["updated_at"]
        if posts
        else datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    )

    urls: list[tuple[str, str, str, str]] = [
        (f"{base_url}/", latest_iso, "daily", "1.0")
    ]

    for cat in config["categories"]:
        cat_posts = [p for p in posts if p["category"] == cat["slug"]]
        cat_lastmod = cat_posts[0]["updated_at"] if cat_posts else latest_iso
        urls.append((f"{base_url}/{cat['slug']}/", cat_lastmod, "daily", "0.8"))

    for page in pages:
        urls.append((page["_canonical_url"], page["updated_at"], "monthly", "0.5"))

    for post in posts:
        urls.append((post["_canonical_url"], post["updated_at"], "weekly", "0.9"))

    entries = "\n".join(
        "  <url>\n"
        f"    <loc>{xml_escape(loc)}</loc>\n"
        f"    <lastmod>{xml_escape(lastmod)}</lastmod>\n"
        f"    <changefreq>{xml_escape(changefreq)}</changefreq>\n"
        f"    <priority>{xml_escape(priority)}</priority>\n"
        "  </url>"
        for loc, lastmod, changefreq, priority in urls
    )

    sitemap_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{entries}\n"
        "</urlset>\n"
    )

    ET.fromstring(sitemap_xml)
    write_output("sitemap.xml", sitemap_xml)


def copy_static_assets(config: dict[str, Any]) -> None:
    """Copy static/ into dist/ and align robots.txt/ads.txt with config.json."""
    if not STATIC_DIR.is_dir():
        raise FileNotFoundError(f"Static directory not found: {STATIC_DIR}")

    for item in STATIC_DIR.iterdir():
        dest = DIST_DIR / item.name
        if item.is_dir():
            shutil.copytree(item, dest, dirs_exist_ok=True)
        else:
            shutil.copy2(item, dest)

    robots_path = DIST_DIR / "robots.txt"
    if robots_path.is_file():
        robots_text = robots_path.read_text(encoding="utf-8")
        robots_text = re.sub(
            r"(?m)^Sitemap:\s*.*$",
            f"Sitemap: {config['base_url']}/sitemap.xml",
            robots_text,
        )
        robots_path.write_text(robots_text, encoding="utf-8")

    ads_pub_id = config.get("ads", {}).get("publisher_id", "")
    ads_path = DIST_DIR / "ads.txt"
    if ads_path.is_file() and ads_pub_id.startswith("ca-pub-") and "0000000000000000" not in ads_pub_id:
        pub_num = ads_pub_id.replace("ca-", "", 1)
        ads_text = ads_path.read_text(encoding="utf-8").replace("pub-0000000000000000", pub_num)
        ads_path.write_text(ads_text, encoding="utf-8")


def main() -> None:
    """Run full static site build into dist/."""
    config = load_config()
    templates = load_templates()
    posts = load_posts(config)
    pages = load_pages(config)

    if DIST_DIR.exists():
        shutil.rmtree(DIST_DIR)
    DIST_DIR.mkdir(parents=True, exist_ok=True)

    copy_static_assets(config)
    fallback_image = posts[0]["featured_image"]["url"] if posts else config["logo_url"]

    build_home_page(templates, config, posts)
    build_category_pages(templates, config, posts)
    build_post_pages(templates, config, posts)
    build_trust_pages(templates, config, pages, fallback_image)
    build_404_page(templates, config, fallback_image)
    build_rss_feed(config, posts)
    build_sitemap(config, posts, pages)

    css_bytes = (DIST_DIR / "style.css").stat().st_size
    print(
        f"Built {config['site_name']} into {DIST_DIR}: "
        f"{len(posts)} posts, {len(config['categories'])} categories, "
        f"{len(pages)} trust pages, style.css={css_bytes} bytes."
    )


if __name__ == "__main__":
    main()
