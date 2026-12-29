"""Подключение patchright к окну профиля ShardBrowser по CDP."""
from __future__ import annotations

import os
import subprocess
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path

from patchright.sync_api import Page, sync_playwright

from .config import load_env
from .shard import Shard


BLOCK_LIGHT = {"media"}                      # видео/аудио в ленте — главный пожиратель трафика
BLOCK_HEAVY = {"media", "image", "font"}     # для разведки и списков


def save_traffic(ctx, level: str = "light"):
    """Не грузить тяжёлые ресурсы (прокси с лимитом трафика). Загрузку нашего файла это не трогает."""
    kinds = BLOCK_HEAVY if level == "heavy" else BLOCK_LIGHT

    def handler(route):
        if route.request.resource_type in kinds:
            return route.abort()
        return route.continue_()

    ctx.route("**/*", handler)


LOCAL_PREFIX = "chrome:"  # profile = chrome:vk — обычный Chrome со своей папкой профиля, без ShardBrowser


CHROME_PATHS = [Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
                Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
                Path(os.environ.get("LOCALAPPDATA", "")) / r"Google\Chrome\Application\chrome.exe"]
LOCAL_PORTS = {"vk": 9333}  # свой порт отладки на каждый локальный профиль


def _cdp_up(port: int) -> bool:
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1).read()
        return True
    except OSError:
        return False


def start_local_chrome(name: str, url: str = "") -> int:
    """Запустить обычный Google Chrome (как программу, без автоматизации) с профилем profiles/<name>
    и портом отладки. Сайты видят обычный браузер — так VK пускает войти. Вернуть порт."""
    from .config import ROOT
    port = LOCAL_PORTS.get(name, 9300 + sum(map(ord, name)) % 600)
    if _cdp_up(port):
        return port
    exe = next((p for p in CHROME_PATHS if p.exists()), None)
    if not exe:
        raise RuntimeError("Не найден Google Chrome — установи его или поправь CHROME_PATHS в yz/browser.py")
    user_dir = ROOT / "profiles" / name
    user_dir.mkdir(parents=True, exist_ok=True)
    subprocess.Popen([str(exe), f"--user-data-dir={user_dir}", f"--remote-debugging-port={port}",
                      "--no-first-run", "--no-default-browser-check"] + ([url] if url else []),
                     creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
    for _ in range(60):
        if _cdp_up(port):
            return port
        time.sleep(0.5)
    raise RuntimeError(f"Chrome профиля {name} не открыл порт {port}")


@contextmanager
def open_local_chrome(name: str):
    """Подключиться к локальному Chrome профиля (запустив его при необходимости). Окно остаётся открытым."""
    port = start_local_chrome(name)
    with sync_playwright() as pw:
        browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", is_local=True)
        ctx = browser.contexts[0]
        page = ctx.new_page()
        page.bring_to_front()
        yield browser, page


@contextmanager
def open_profile(profile: str):
    """Запускает профиль (или берёт уже запущенный скриптом) и отдаёт (browser, page)."""
    if profile.startswith(LOCAL_PREFIX):
        with open_local_chrome(profile[len(LOCAL_PREFIX):]) as r:
            yield r
        return
    api, token = load_env()
    shard = Shard(api, token)
    p = shard.find_profile(profile)
    ws = shard.start(p["id"])
    with sync_playwright() as pw:
        # is_local=True: файл видео передаётся путём, без лимита 50 МБ
        browser = pw.chromium.connect_over_cdp(ws, is_local=True)
        ctx = browser.contexts[0]  # контекст профиля с его cookies
        page = next((pg for pg in ctx.pages if "studio.youtube.com" in pg.url or "tiktok.com" in pg.url), None)
        if page is None:
            page = ctx.pages[0] if ctx.pages and ctx.pages[0].url in ("about:blank", "chrome://newtab/") else ctx.new_page()
        page.bring_to_front()
        # при выходе patchright просто отключается, окно профиля остаётся открытым
        yield browser, page


def studio_url(channel_id: str = "", account: int | None = None, path: str = "") -> str:
    """При нескольких Google-аккаунтах в профиле Studio открывает канал только с ?authuser=N."""
    base = f"https://studio.youtube.com/channel/{channel_id}{path}" if channel_id else "https://studio.youtube.com/"
    return base + (f"?authuser={account}" if account is not None else "")


def ensure_logged_in(page: Page) -> None:
    if "accounts.google.com" in page.url or "ServiceLogin" in page.url:
        raise RuntimeError("Профиль не залогинен в Google — войди руками в открытом окне и запусти снова.")
