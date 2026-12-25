# -*- coding: utf-8 -*-
"""
tiktok_oauth.py — one-time OAuth helper for TikTok tokens.

How to use (once, after registering your app at developers.tiktok.com):

1. Put this file next to shorts_autopost.py, install requests:  pip install requests
2. Run:  python tiktok_oauth.py
3. Enter your client_key, client_secret and redirect URI (exactly as configured
   in the Login Kit section of your app on developers.tiktok.com).
4. The script opens the authorization page in your browser.
   Sign in to your TikTok account and press "Authorize".
5. TikTok redirects you back to the redirect URI, and the address bar shows:

       https://your-redirect-uri/?code=AWF7...&state=...

   Copy the FULL address from the browser address bar and paste it into the script.
6. The script exchanges the code for tokens and writes tokens.json next to itself —
   ready for shorts_autopost.py.

Important:
- The authorization code lives for about 10 minutes and can be exchanged only once.
- access_token lives 24 hours, refresh_token — 365 days.
- The exchange is performed by the script only: client_secret never leaves your machine.
- If your app does not have the Content Posting API or the video.upload /
  video.publish scopes, TikTok returns invalid_scope: add them in the app settings
  and run the script again.
"""

import json
import os
import secrets
import time
import urllib.parse
import webbrowser

import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TOKENS_PATH = os.path.join(BASE_DIR, "tokens.json")

AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"
SCOPES = "user.info.basic,video.upload,video.publish"
DEFAULT_REDIRECT = "https://shortsautopost.ru/auth/callback/"


def ask(prompt: str, default: str = "") -> str:
    value = input(f"{prompt}{f' [{default}]' if default else ''}: ").strip()
    return value or default


def main() -> None:
    print("=" * 60)
    print("TikTok tokens for shorts_autopost.py")
    print("=" * 60)

    client_key = ask("Client key")
    client_secret = ask("Client secret")
    redirect_uri = ask("Redirect URI (exactly as in Login Kit settings)", DEFAULT_REDIRECT)

    state = secrets.token_hex(16)
    auth = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_key": client_key,
        "scope": SCOPES,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "state": state,
    })

    print("\n1) Opening the authorization page in the browser:")
    print(f"   {auth}")
    webbrowser.open(auth)
    print("\n2) Sign in to your TikTok account and press \"Authorize\".")
    print("3) After the redirect, copy the FULL address from the browser")
    print("   address bar (it starts with the redirect URI and contains ?code=...).")

    callback_url = input("\nPaste the callback URL: ").strip()
    parsed = urllib.parse.urlparse(callback_url)
    params = urllib.parse.parse_qs(parsed.query)

    code = (params.get("code") or [None])[0]
    if not code:
        print(f"No code parameter in the URL. Parameters: {params}")
        print("If there is an error parameter — TikTok rejected the authorization. "
              "Check the scopes and redirect_uri in the app settings.")
        return
    if state != (params.get("state") or [None])[0]:
        print("The state parameter did not match — the URL is probably from a "
              "different session. Run the script again.")
        return

    print("\nExchanging the code for tokens...")
    resp = requests.post(
        TOKEN_URL,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data={
            "client_key": client_key,
            "client_secret": client_secret,
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
        },
        timeout=30,
    )
    resp.raise_for_status()
    data = resp.json()

    if data.get("error") not in (None, "", "ok"):
        print(f"TikTok returned an error: {data}")
        return

    tokens = {
        "access_token": data["access_token"],
        "refresh_token": data["refresh_token"],
        "expires_at": time.time() + int(data.get("expires_in", 86400)) - 120,
        "refresh_expires_at": time.time() + int(data.get("refresh_expires_in", 0)),
        "scope": data.get("scope", SCOPES),
        "client_key": client_key,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
    }
    with open(TOKENS_PATH, "w", encoding="utf-8") as f:
        json.dump(tokens, f, ensure_ascii=False, indent=2)

    print(f"\nDone! tokens.json written: {TOKENS_PATH}")
    print("access_token lives 24 hours — shorts_autopost.py refreshes it")
    print("automatically via refresh_token. You can run the bot:")
    print("  python shorts_autopost.py")


if __name__ == "__main__":
    main()
