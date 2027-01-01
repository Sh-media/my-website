#!/usr/bin/env python3
"""Refresh expiring signed Tistory thumbnail URLs (/dna/, expires=, signature=) in articles.json."""

from __future__ import annotations

import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

SIGNED_PATTERN = re.compile(r"(?:/dna/|[?&]expires=|[?&]signature=)", re.IGNORECASE)
EXPIRES_PATTERN = re.compile(r"[?&]expires=(\d+)", re.IGNORECASE)
OG_IMAGE_PATTERNS = [
    re.compile(
        r'<meta\s+[^>]*property=["\']og:image["\'][^>]*content=["\']([^"\']+)["\']',
        re.IGNORECASE,
    ),
    re.compile(
        r'<meta\s+[^>]*content=["\']([^"\']+)["\'][^>]*property=["\']og:image["\']',
        re.IGNORECASE,
    ),
    re.compile(
        r'<meta\s+[^>]*name=["\']twitter:image["\'][^>]*content=["\']([^"\']+)["\']',
        re.IGNORECASE,
    ),
]


def parse_expires(url: str) -> int | None:
    """Extract unix expires timestamp from a possibly URL-encoded thumbnail URL."""
    decoded = urllib.parse.unquote(url)
    match = EXPIRES_PATTERN.search(decoded)
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def is_signed_url(url: str) -> bool:
    if not url:
        return False
    decoded = urllib.parse.unquote(url)
    return bool(SIGNED_PATTERN.search(decoded))


def fetch_og_image(article_url: str, timeout: int = 15) -> str | None:
    req = urllib.request.Request(
        article_url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        charset = resp.headers.get_content_charset() or "utf-8"
        page_html = raw.decode(charset, errors="replace")

    for pattern in OG_IMAGE_PATTERNS:
        match = pattern.search(page_html)
        if match:
            candidate = html.unescape(match.group(1).strip())
            if candidate.startswith(("http://", "https://")):
                return candidate
    return None


def main() -> int:
    articles_path = Path(sys.argv[1] if len(sys.argv) > 1 else "articles.json")
    force = "--force" in sys.argv or os.getenv("FORCE_REFRESH", "").lower() == "true"
    margin_days = int(os.getenv("REFRESH_MARGIN_DAYS", "5"))
    now = int(time.time())
    margin_sec = margin_days * 86400

    original_text = articles_path.read_text(encoding="utf-8")
    had_trailing_newline = original_text.endswith("\n")
    articles = json.loads(original_text)

    if not isinstance(articles, list):
        print(f"Expected a JSON array in {articles_path}", file=sys.stderr)
        return 1

    updated = 0
    checked = 0

    for item in articles:
        if not isinstance(item, dict):
            continue
        thumb = str(item.get("thumbnail") or "")
        article_url = str(item.get("url") or "")
        article_id = item.get("id", "<unknown>")
        title = item.get("title", "")

        if not is_signed_url(thumb) or not article_url.startswith(("http://", "https://")):
            continue

        old_expires = parse_expires(thumb)
        if not force and old_expires is not None and (old_expires - now) > margin_sec:
            remaining_days = (old_expires - now) / 86400
            print(f"[skip] {article_id} ({title[:25]}): expires in {remaining_days:.1f} days")
            continue

        checked += 1
        print(f"[check] {article_id} ({title[:25]}) <- {article_url}")
        try:
            new_thumb = fetch_og_image(article_url)
        except Exception as exc:
            print(f"[warn] {article_id}: fetch failed: {exc}", file=sys.stderr)
            continue

        if not new_thumb:
            print(f"[warn] {article_id}: og:image not found", file=sys.stderr)
            continue

        new_expires = parse_expires(new_thumb)
        if new_thumb == thumb:
            print(f"[same] {article_id}: thumbnail URL unchanged")
            continue

        # Accept permanent URLs (no expires) or non-expired URLs with a newer expiry timestamp.
        if new_expires is not None and new_expires <= now:
            print(f"[warn] {article_id}: fetched URL is already expired (new={new_expires})", file=sys.stderr)
            continue
        if old_expires is not None and new_expires is not None and new_expires <= old_expires:
            print(f"[skip] {article_id}: fetched URL is not newer (old={old_expires}, new={new_expires})")
            continue

        item["thumbnail"] = new_thumb
        updated += 1
        print(f"[updated] {article_id}: expires {old_expires} -> {new_expires}")

    if updated > 0:
        out_text = json.dumps(articles, ensure_ascii=False, indent=2)
        if had_trailing_newline:
            out_text += "\n"
        articles_path.write_text(out_text, encoding="utf-8")
        print(f"Done: checked={checked}, updated={updated}, wrote {articles_path}")
    else:
        print(f"Done: checked={checked}, updated=0 (no changes)")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
