# -*- coding: utf-8 -*-
"""
tiktok_oauth.py — помощник для получения токенов TikTok (OAuth 2.0).

Как пользоваться (один раз, после создания приложения в developers.tiktok.com):

1. Положи рядом с disk_tiktok_bot.py, поставь:  pip install requests
2. Запусти:  python tiktok_oauth.py
3. Ответь на вопросы (client_key, client_secret, redirect_uri — из настроек
   приложения в TikTok for Developers).
4. Скрипт построит ссылку авторизации и откроет её в браузере.
   На странице: войти в свой аккаунт TikTok и нажать «Authorize».
5. TikTok перебросит на redirect_uri, в адресной строке будет примерно:
       https://твой-redirect/?code=AWF7...&state=...
   Скопируй ПОЛНЫЙ адрес из адресной строки и вставь в скрипт.
6. Скрипт обменяет код на токены и запишет tokens.json рядом с собой —
   готово для disk_tiktok_bot.py.

Важно:
- Код авторизации живёт ~10 минут и обменивается один раз.
- access_token живёт 24 часа, refresh_token — 365 дней.
- Обмен выполняет только скрипт: client_secret в браузер не показывается.
- Если в приложении нет Content Posting API или скоупов video.upload /
  video.publish — TikTok вернёт ошибку invalid_scope: добавь их в настройках
  приложения и запусти скрипт заново.
"""

import json
import os
import secrets
import urllib.parse
import webbrowser

import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TOKENS_PATH = os.path.join(BASE_DIR, "tokens.json")

AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"
SCOPES = "user.info.basic,video.upload,video.publish"


def ask(prompt: str, default: str = "") -> str:
    value = input(f"{prompt}{f' [{default}]' if default else ''}: ").strip()
    return value or default


def main() -> None:
    print("=" * 60)
    print("Получение токенов TikTok для disk_tiktok_bot.py")
    print("=" * 60)

    client_key = ask("Client key")
    client_secret = ask("Client secret")
    redirect_uri = ask(
        "Redirect URI (ровно как в настройках Login Kit)",
    )

    state = secrets.token_hex(16)
    auth = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_key": client_key,
        "scope": SCOPES,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "state": state,
    })

    print("\n1) Открываю страницу авторизации в браузере:")
    print(f"   {auth}")
    webbrowser.open(auth)
    print("\n2) Войди в свой аккаунт TikTok и нажми «Authorize».")
    print("3) После редиректа скопируй ПОЛНУЮ ссылку из адресной строки")
    print("   браузера (она начинается с redirect_uri и содержит ?code=...).")

    callback_url = input("\nВставь ссылку обратного вызова: ").strip()
    parsed = urllib.parse.urlparse(callback_url)
    params = urllib.parse.parse_qs(parsed.query)

    code = (params.get("code") or [None])[0]
    if not code:
        print(f"В ссылке нет параметра code. Параметры: {params}")
        print("Если там есть error — TikTok отклонил авторизацию, "
              "проверь скоупы и redirect_uri в настройках приложения.")
        return
    if state != (params.get("state") or [None])[0]:
        print("Параметр state не совпал — похоже, вставлена ссылка не от "
              "этой сессии. Запусти скрипт заново.")
        return

    print("\nОбмениваю код на токены...")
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
        print(f"TikTok вернул ошибку: {data}")
        return

    tokens = {
        "access_token": data["access_token"],
        "refresh_token": data["refresh_token"],
        "expires_at": __import__("time").time()
                      + int(data.get("expires_in", 86400)) - 120,
        "refresh_expires_at": __import__("time").time()
                              + int(data.get("refresh_expires_in", 0)),
        "scope": data.get("scope", SCOPES),
        "client_key": client_key,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
    }
    with open(TOKENS_PATH, "w", encoding="utf-8") as f:
        json.dump(tokens, f, ensure_ascii=False, indent=2)

    print(f"\nГотово! tokens.json записан: {TOKENS_PATH}")
    print("access_token живёт 24 часа — disk_tiktok_bot.py сам обновит его")
    print("через refresh_token. Можно запускать бота:")
    print("  python disk_tiktok_bot.py")


if __name__ == "__main__":
    main()
