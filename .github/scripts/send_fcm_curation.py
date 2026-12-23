#!/usr/bin/env python3
"""Keyless Firebase FCM HTTP v1 sender for Siheung Media curated news."""

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

PROJECT_ID = os.environ.get("FIREBASE_PROJECT_ID", "ultimate-weft-34cnq")
TOPIC = os.environ.get("FCM_TOPIC", "siheung_curation")
CHANNEL_ID = os.environ.get("FCM_CHANNEL_ID", "siheung_curation_realtime")
TEST_MODE = os.environ.get("TEST_MODE", "false").lower() == "true"

ARTICLES_PATH = Path("articles.json")
SENT_PATH = Path("sent_push_ids.json")
FCM_URL = f"https://fcm.googleapis.com/v1/projects/{PROJECT_ID}/messages:send"


def normalize_url(url: str) -> str:
    u = (url or "").strip().lower()
    for prefix in ("https://", "http://"):
        if u.startswith(prefix):
            u = u[len(prefix):]
    if u.startswith("www."):
        u = u[4:]
    u = u.replace("/m/", "/")
    if u.endswith("/"):
        u = u[:-1]
    return u


def get_access_token() -> str:
    env_token = os.environ.get("FCM_ACCESS_TOKEN", "").strip()
    if env_token:
        return env_token
    out = subprocess.check_output(
        ["gcloud", "auth", "print-access-token"],
        text=True,
        timeout=15,
    ).strip()
    if not out:
        raise RuntimeError("Failed to acquire OAuth access token for FCM.")
    return out


def is_valid_image_url(url: str) -> bool:
    if not url or not url.startswith(("https://", "http://")):
        return False
    try:
        req = urllib.request.Request(
            url,
            method="HEAD",
            headers={"User-Agent": "Mozilla/5.0 SiheungMediaBot"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            return 200 <= resp.status < 300 and ("image" in ctype or ctype == "")
    except Exception as exc:
        print(f"[warn] Thumbnail skipped ({exc}): {url}")
        return False


def send_fcm_message(access_token: str, article: dict, is_test: bool = False) -> str:
    raw_title = (article.get("title") or "시흥미디어 새 기사").strip()
    prefix = "[테스트] " if is_test else ("[주요뉴스] " if article.get("isMajor") else "[추천뉴스] ")
    title = raw_title if raw_title.startswith("[") else f"{prefix}{raw_title}"
    summary = (article.get("summary") or f"{article.get('press', '시흥미디어')} 새 큐레이션 기사입니다.").strip()
    if len(summary) > 140:
        summary = summary[:137] + "…"
    url = (article.get("url") or "https://sh-media.github.io/my-website/").strip()
    press = (article.get("press") or "시흥미디어").strip()
    thumb = (article.get("thumbnail") or "").strip()
    dedupe_key = normalize_url(url)

    valid_thumb = thumb if is_valid_image_url(thumb) else ""

    notification_block = {"title": title, "body": summary}
    android_notif_block = {
        "channel_id": CHANNEL_ID,
        "default_sound": True,
        "default_vibrate_timings": True,
        "notification_priority": "PRIORITY_MAX",
        "click_action": "FLUTTER_NOTIFICATION_CLICK",
    }
    if valid_thumb:
        notification_block["image"] = valid_thumb
        android_notif_block["image"] = valid_thumb

    payload = {
        "message": {
            "topic": TOPIC,
            "notification": notification_block,
            "android": {
                "priority": "HIGH",
                "notification": android_notif_block,
            },
            "data": {
                "url": url,
                "title": title,
                "body": summary,
                "thumbnail": valid_thumb,
                "press": press,
                "dedupe_key": dedupe_key,
                "is_test": "true" if is_test else "false",
            },
        }
    }

    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    backoffs = [2, 5, 10]

    for attempt in range(len(backoffs) + 1):
        req = urllib.request.Request(
            FCM_URL,
            data=encoded,
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json; charset=utf-8",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                result = json.loads(resp.read().decode("utf-8"))
                msg_name = result.get("name", "")
                print(f"[ok] Sent FCM to topic '{TOPIC}': {title} -> {msg_name}")
                return msg_name
        except urllib.error.HTTPError as err:
            err_body = err.read().decode("utf-8", errors="ignore")
            if err.code in (429, 500, 502, 503, 504) and attempt < len(backoffs):
                wait = backoffs[attempt]
                print(f"[retry] HTTP {err.code} (attempt {attempt + 1}); waiting {wait}s...")
                time.sleep(wait)
                continue
            print(f"[error] Permanent/exhausted HTTP {err.code}: {err_body}", file=sys.stderr)
            raise
        except Exception as err:
            if attempt < len(backoffs):
                wait = backoffs[attempt]
                print(f"[retry] Network error ({err}) (attempt {attempt + 1}); waiting {wait}s...")
                time.sleep(wait)
                continue
            print(f"[error] Network failure exhausted: {err}", file=sys.stderr)
            raise


def main() -> int:
    articles = json.loads(ARTICLES_PATH.read_text(encoding="utf-8"))
    if not isinstance(articles, list) or not articles:
        print("[info] No articles found.")
        return 0

    access_token = get_access_token()

    if TEST_MODE:
        candidate = next((a for a in articles if is_valid_image_url(a.get("thumbnail", ""))), articles[0])
        send_fcm_message(access_token, candidate, is_test=True)
        return 0

    sent_list = []
    if SENT_PATH.exists():
        loaded = json.loads(SENT_PATH.read_text(encoding="utf-8"))
        if isinstance(loaded, list):
            sent_list = [str(x) for x in loaded]
    sent_set = set(sent_list)

    fresh = []
    for art in articles:
        url = (art.get("url") or "").strip()
        key = normalize_url(url)
        if not key or key in sent_set:
            continue
        fresh.append((key, art))

    if not fresh:
        print("[info] No new curated articles to notify.")
        return 0

    # Newest first, cap batch at 3 to avoid notification storms
    updated_keys = list(sent_list)
    any_failed = False
    for key, art in fresh[:3]:
        try:
            send_fcm_message(access_token, art, is_test=False)
            updated_keys.insert(0, key)
            sent_set.add(key)
        except Exception:
            any_failed = True

    # Persist only successfully sent keys (max 200)
    updated_keys = list(dict.fromkeys(updated_keys))[:200]
    SENT_PATH.write_text(
        json.dumps(updated_keys, ensure_ascii=False, indent=2) + "
",
        encoding="utf-8",
    )

    return 1 if any_failed else 0


if __name__ == "__main__":
    sys.exit(main())
