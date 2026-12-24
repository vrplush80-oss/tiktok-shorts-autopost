Shorts Autopost for TikTok
A desktop tool that automatically publishes your own short videos to your own TikTok account through the official TikTok Content Posting API (Direct Post). Built for creators who produce short-form content in batches and want a simple, unattended way to publish from a PC.

⚠️ This tool works only with your own account and your own TikTok developer credentials. It does not use shared keys or act on behalf of third parties.

What it does
Picks up new short videos from a local folder or cloud storage (Yandex Disk supported) together with a small metadata file (title, description, hashtags)
Uploads each video to your TikTok account via Direct Post API
Keeps a local dedup database, so every video is posted exactly once
Respects rate limits (configurable, default ~6 requests/min, daily cap)
Posts as SELF_ONLY ("only me") by default — you decide what becomes public, from the TikTok app or via the API
Who it's for
Any creator who wants to batch-publish their own original shorts without transferring files to a phone by hand. Bring your own developer app: you register your own app at developers.tiktok.com, put your own client_key / client_secret in the config, and authorize your own account via OAuth.

Setup
Python 3.10+, then:
pip install requests
Create your own TikTok developer app: https://developers.tiktok.com → Products → Content Posting API (sandbox is fine to start).
Copy config.example.json to config.json and fill in your credentials and OAuth redirect URL.
Run OAuth once:
python tt_oauth_file.py
Run the bot:
python shorts_autopost.py
Every run downloads pending videos, uploads them one by one, marks them in published.db and skips already-posted files on the next run.

Configuration
See config.example.json for all options: source folder or cloud mount, privacy level, daily post limit, rate-limit pause, metadata file format (see docs/meta.example.json).

Safety & Terms
Uses only the official TikTok Content Posting API with user-provided credentials.
Upload only content you own; follow TikTok's Community Guidelines and Developer Policy.
Keys and tokens are stored locally. Never share or commit config.json, tokens.json or cookies.txt.
License
MIT
