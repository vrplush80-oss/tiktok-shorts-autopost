# -*- coding: utf-8 -*-
"""
Shorts Autopost for TikTok — automatic posting of short videos from a
public cloud folder (Yandex Disk) to a TikTok account.

How the pipeline works:
  1. A cloud folder is shared via a public link — the script reads its
     contents without any storage tokens (public Yandex Disk API).
  2. The same folder holds meta.json: title, description and hashtags for
     each video. Prepare them yourself (or with any assistant of choice),
     add the entry to meta.json and upload the video file to the folder.
  3. The script compares the folder contents with a local SQLite database:
     if a video has not been published yet, it downloads the file and
     publishes it to TikTok via the Content Posting API
     (title + description + hashtags are combined into the caption).
  4. The result is written to the database, and the file is never touched
     again.

Run modes:
    python shorts_autopost.py            # single run (for cron / GitHub Actions)
    python shorts_autopost.py --loop     # background mode, checks every 30 min
    python shorts_autopost.py --dry-run  # show what would be posted, publish nothing
    python shorts_autopost.py --retry NAME  # retry a failed file by name

Requirements:  pip install requests

meta.json format:
{
  "videos": [
    {
      "file": "boss_fight_short.mp4",
      "title": "Beat this boss on the first try",
      "description": "Three ideas to survive the first phase...",
      "hashtags": ["gaming", "silksong", "shorts"]
    }
  ]
}

TikTok API limits that are handled here:
  - Direct Post without app review publishes as SELF_ONLY only;
    after review set privacy to PUBLIC_TO_EVERYONE in config.json.
  - 6 requests per minute per token, ~15 posts per day per account.
"""

import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone

import requests

# ---------------------------------------------------------------------------
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
TOKENS_PATH = os.path.join(BASE_DIR, "tokens.json")
DB_PATH = os.path.join(BASE_DIR, "published.db")

API_BASE = "https://open.tiktokapis.com"
YANDEX_API = "https://cloud-api.yandex.net/v1/disk/public/resources"

POLL_INTERVAL_SEC = 5
POLL_TIMEOUT_SEC = 15 * 60
CHUNK_SIZE = 8 * 1024 * 1024
CAPTION_LIMIT = 2200  # TikTok limit, UTF-16 runes


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def load_json(path: str, default):
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path: str, data) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# TikTok tokens
# ---------------------------------------------------------------------------

def refresh_access_token(cfg: dict, tokens: dict) -> dict:
    resp = requests.post(
        f"{API_BASE}/v2/oauth/token/",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data={
            "client_key": cfg["client_key"],
            "client_secret": cfg["client_secret"],
            "grant_type": "refresh_token",
            "refresh_token": tokens["refresh_token"],
        },
        timeout=30,
    )
    if resp.status_code >= 400:
        raise RuntimeError(
            f"Token refresh failed: HTTP {resp.status_code}: {resp.text[:500]}"
        )
    data = resp.json()
    if data.get("error") not in (None, "", "ok"):
        raise RuntimeError(f"Token refresh failed: {data}")
    tokens["access_token"] = data["access_token"]
    tokens["refresh_token"] = data["refresh_token"]
    tokens["expires_at"] = time.time() + int(data.get("expires_in", 86400)) - 120
    save_json(TOKENS_PATH, tokens)
    log("TikTok token refreshed.")
    return tokens


def ensure_token(cfg: dict, tokens: dict) -> str:
    if not tokens.get("access_token"):
        raise RuntimeError("No access_token in tokens.json")
    if time.time() >= tokens.get("expires_at", 0) - 300:
        refresh_access_token(cfg, tokens)
    return tokens["access_token"]


# ---------------------------------------------------------------------------
# Yandex Disk public folder (no Disk token needed)
# ---------------------------------------------------------------------------

def yandex_list_folder(public_url: str) -> list:
    """List files of a public Yandex Disk folder."""
    resp = requests.get(
        YANDEX_API,
        params={"public_key": public_url, "limit": 500},
        timeout=30,
    )
    resp.raise_for_status()
    data = resp.json()
    if data.get("type") == "file":
        return [data]
    items = data.get("_embedded", {}).get("items", [])
    return items


def yandex_download(item_url: str, local_path: str) -> None:
    """Download a file by direct link from the public folder."""
    with requests.get(item_url, stream=True, timeout=600) as r:
        r.raise_for_status()
        with open(local_path, "wb") as f:
            for chunk in r.iter_content(chunk_size=CHUNK_SIZE):
                if chunk:
                    f.write(chunk)


# ---------------------------------------------------------------------------
# Uploads database
# ---------------------------------------------------------------------------

def db_init(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.execute(
        """CREATE TABLE IF NOT EXISTS uploads (
               file_name  TEXT PRIMARY KEY,
               title      TEXT,
               caption    TEXT,
               publish_id TEXT,
               status     TEXT,
               posted_at  TEXT,
               error      TEXT
           )"""
    )
    conn.commit()
    return conn


def db_known_files(conn: sqlite3.Connection) -> dict:
    """File name -> record (published or failed)."""
    rows = conn.execute("SELECT file_name, status FROM uploads").fetchall()
    return {r[0]: r[1] for r in rows}


# ---------------------------------------------------------------------------
# Publish to TikTok
# ---------------------------------------------------------------------------

def build_caption(meta_entry: dict) -> str:
    title = (meta_entry.get("title") or "").strip()
    description = (meta_entry.get("description") or "").strip()
    hashtags = [
        t.strip().lstrip("#")
        for t in (meta_entry.get("hashtags") or [])
        if t.strip()
    ]
    parts = [p for p in (title, description) if p]
    if hashtags:
        parts.append(" ".join("#" + t for t in hashtags))
    caption = "\n".join(parts)
    return caption[:CAPTION_LIMIT]


def compute_chunk(file_size: int) -> int:
    """TikTok requires: chunk_size is a multiple of 10 MB OR equals the file size.

    For shorts (usually under 100 MB) the simplest approach is a single chunk:
    chunk_size = file size, total_chunk_count = 1.
    """
    ten_mb = 10 * 1024 * 1024
    if file_size <= 100 * ten_mb:
        return file_size
    return max(ten_mb, (file_size // ten_mb) * ten_mb)


def init_post(cfg, token: str, caption: str, file_size: int,
              chunk_size: int) -> dict:
    total_chunks = max(1, -(-file_size // chunk_size))
    resp = requests.post(
        f"{API_BASE}/v2/post/publish/video/init/",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=UTF-8",
        },
        json={
            "post_info": {
                "title": caption,
                "privacy_level": cfg.get("privacy", "SELF_ONLY"),
                "disable_comment": False,
                "disable_duet": False,
                "disable_stitch": False,
            },
            "source_info": {
                "source": "FILE_UPLOAD",
                "video_size": file_size,
                "chunk_size": chunk_size,
                "total_chunk_count": total_chunks,
            },
        },
        timeout=60,
    )
    if resp.status_code >= 400:
        # The TikTok response body contains the exact error code — show it.
        raise RuntimeError(
            f"init: HTTP {resp.status_code}: {resp.text[:800]}"
        )
    data = resp.json()
    error = data.get("error", {})
    if error.get("code") != "ok":
        raise RuntimeError(f"init: {error.get('message')} ({error.get('code')})")
    return data["data"]


def upload_video(upload_url: str, video_path: str, file_size: int,
                 chunk_size: int) -> None:
    with open(video_path, "rb") as f:
        sent = 0
        while sent < file_size:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            end = sent + len(chunk) - 1
            resp = requests.put(
                upload_url,
                headers={
                    "Content-Range": f"bytes {sent}-{end}/{file_size}",
                    "Content-Length": str(len(chunk)),
                    "Content-Type": "video/mp4",
                },
                data=chunk,
                timeout=600,
            )
            if resp.status_code not in (200, 201, 206):
                raise RuntimeError(
                    f"Chunk upload failed: HTTP {resp.status_code}: {resp.text[:300]}"
                )
            sent += len(chunk)


def poll_status(token: str, publish_id: str) -> str:
    deadline = time.time() + POLL_TIMEOUT_SEC
    while time.time() < deadline:
        resp = requests.post(
            f"{API_BASE}/v2/post/publish/status/fetch/",
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json; charset=UTF-8",
            },
            json={"publish_id": publish_id},
            timeout=30,
        )
        if resp.status_code >= 400:
            raise RuntimeError(
                f"status fetch: HTTP {resp.status_code}: {resp.text[:500]}"
            )
        data = resp.json().get("data", {})
        status = data.get("status", "")
        if status == "PUBLISH_COMPLETE":
            return status
        if status == "FAILED":
            raise RuntimeError(
                f"TikTok rejected the publish: {data.get('fail_reason', 'unknown')}"
            )
        time.sleep(POLL_INTERVAL_SEC)
    raise RuntimeError("Timed out waiting for publish status")


def publish_video(cfg: dict, tokens: dict, video_path: str, caption: str) -> dict:
    file_size = os.path.getsize(video_path)
    chunk_size = compute_chunk(file_size)
    token = ensure_token(cfg, tokens)
    log(f"Initializing publish ({file_size} bytes, chunk={chunk_size})...")
    init_data = init_post(cfg, token, caption, file_size, chunk_size)
    upload_video(init_data["upload_url"], video_path, file_size, chunk_size)
    log(f"Waiting for TikTok processing (publish_id={init_data['publish_id']})...")
    status = poll_status(token, init_data["publish_id"])
    return {"publish_id": init_data["publish_id"], "status": status}


# ---------------------------------------------------------------------------
# Main logic
# ---------------------------------------------------------------------------

def check_creator(cfg: dict, tokens: dict) -> None:
    """Diagnostics: what TikTok reports about account privacy.

    PRIVACY_LEVEL_OPTIONS is the key to the 403 error:
    FOLLOWER_OF_CREATOR/MUTUAL_FOLLOW_FRIENDS present — private account,
    only PUBLIC_TO_EVERYONE — public account.
    """
    token = ensure_token(cfg, tokens)
    resp = requests.post(
        f"{API_BASE}/v2/post/publish/creator_info/query/",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=UTF-8",
        },
        json={},
        timeout=30,
    )
    if resp.status_code >= 400:
        log(f"creator_info: HTTP {resp.status_code}: {resp.text[:800]}")
        return
    data = resp.json()
    log("Publishing account info:")
    log(json.dumps(data, ensure_ascii=False, indent=2))


def find_meta(meta_index: dict, file_name: str):
    """Find a metadata entry: exact match or without the extension."""
    name = file_name.lower()
    if name in meta_index:
        return meta_index[name]
    stem = os.path.splitext(name)[0]
    if stem in meta_index:
        return meta_index[stem]
    return None


def download_meta(cfg: dict, items: list) -> dict:
    meta_name = cfg.get("meta_file", "meta.json").lower()
    meta_item = next(
        (i for i in items if i.get("name", "").lower() == meta_name), None
    )
    if meta_item is None:
        raise RuntimeError(
            f"File {cfg.get('meta_file', 'meta.json')} is missing from the Disk folder. "
            "Upload it to the same public folder as the videos."
        )
    tmp_meta = os.path.join(BASE_DIR, "_meta.json.tmp")
    yandex_download(meta_item["file"], tmp_meta)
    with open(tmp_meta, "r", encoding="utf-8") as f:
        meta = json.load(f)
    os.remove(tmp_meta)
    # index: file name (and without the extension) -> entry
    index = {}
    for entry in meta.get("videos", []):
        name = (entry.get("file") or "").strip().lower()
        if name:
            index[name] = entry
            index[os.path.splitext(name)[0]] = entry
    return index


def run_once(cfg: dict, tokens: dict, conn: sqlite3.Connection,
             dry_run: bool = False) -> int:
    log("Reading the public Yandex Disk folder...")
    items = yandex_list_folder(cfg["yandex_public_url"])

    video_exts = tuple(cfg.get("video_extensions", [".mp4", ".mov", ".webm"]))
    videos = [i for i in items if i.get("name", "").lower().endswith(video_exts)]
    log(f"{len(videos)} video files in the folder.")

    meta_index = download_meta(cfg, items)
    known = db_known_files(conn)
    max_posts = int(cfg.get("max_posts_per_run", 1))
    published = 0

    for item in sorted(videos, key=lambda x: x.get("modified", ""), reverse=True):
        if published >= max_posts:
            break
        name = item["name"]
        if name in known:
            state = known[name]
            if state == "published":
                continue
            log(f"{name}: already in DB with status '{state}' — skipping "
                f"(to retry: python shorts_autopost.py --retry {name})")
            continue

        meta_entry = find_meta(meta_index, name)
        if meta_entry is None:
            log(f"{name}: no entry in meta.json — skipping. "
                f"Add a record with title/description/hashtags first.")
            continue

        caption = build_caption(meta_entry)
        if dry_run:
            log(f"[dry-run] Would publish: {name}")
            log(f"  caption: {caption[:120]}{'...' if len(caption) > 120 else ''}")
            continue

        tmp_video = os.path.join(BASE_DIR, "_tmp_video.mp4")
        log(f"Downloading {name} from the Disk folder...")
        yandex_download(item["file"], tmp_video)

        try:
            result = publish_video(cfg, tokens, tmp_video, caption)
            conn.execute(
                "INSERT INTO uploads (file_name, title, caption, publish_id, "
                "status, posted_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    name,
                    meta_entry.get("title", ""),
                    caption,
                    result["publish_id"],
                    "published",
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            log(f"{name}: published successfully ({result['publish_id']}).")
            published += 1
        except Exception as e:
            conn.execute(
                "INSERT INTO uploads (file_name, title, caption, status, error) "
                "VALUES (?, ?, ?, ?, ?)",
                (name, meta_entry.get("title", ""), caption, "failed", str(e)),
            )
            log(f"{name}: publish failed — {e}")
        finally:
            conn.commit()
            if os.path.exists(tmp_video):
                os.remove(tmp_video)

    return published


def main() -> None:
    parser = argparse.ArgumentParser(description="Yandex Disk -> TikTok auto-publish")
    parser.add_argument("--loop", action="store_true",
                        help="background mode: checks every 30 minutes")
    parser.add_argument("--dry-run", action="store_true",
                        help="do not publish anything, just show the plan")
    parser.add_argument("--retry", metavar="NAME",
                        help="retry a file with this name (reset its status)")
    parser.add_argument("--check", action="store_true",
                        help="show how TikTok sees this account (403 diagnostics)")
    args = parser.parse_args()

    cfg = load_json(CONFIG_PATH, None)
    if cfg is None or cfg.get("client_key", "").startswith("YOUR"):
        save_json(CONFIG_PATH, {
            "yandex_public_url": "https://disk.yandex.com/d/PASTE_PUBLIC_LINK_HERE",
            "meta_file": "meta.json",
            "video_extensions": [".mp4", ".mov", ".webm"],
            "max_posts_per_run": 1,
            "privacy": "SELF_ONLY",
            "client_key": "YOUR_CLIENT_KEY",
            "client_secret": "YOUR_CLIENT_SECRET",
        })
        log("Created config.json — fill it in and run the script again.")
        sys.exit(1)

    if not os.path.exists(TOKENS_PATH):
        log("No tokens.json — add access_token, refresh_token, expires_at.")
        sys.exit(1)

    tokens = load_json(TOKENS_PATH, {})
    conn = db_init(DB_PATH)

    if args.check:
        check_creator(cfg, tokens)
        return

    if args.retry:
        conn.execute(
            "DELETE FROM uploads WHERE file_name = ? AND status = 'failed'",
            (args.retry,),
        )
        conn.commit()
        log(f"Status of {args.retry} reset — it will be re-uploaded.")

    if args.loop:
        log("Background mode started. Press Ctrl+C to stop.")
        while True:
            try:
                run_once(cfg, tokens, conn)
            except KeyboardInterrupt:
                log("Stopped by user.")
                break
            except Exception as e:
                log(f"Loop error: {e}")
            time.sleep(30 * 60)
    else:
        n = run_once(cfg, tokens, conn, dry_run=args.dry_run)
        log(f"Done. Published: {n}. DB: {DB_PATH}")


if __name__ == "__main__":
    main()
