"""Мост для Shorts Studio: одна команда — один ответ JSON в stdout. Журнал идёт в stderr.

python studio_api.py channels
python studio_api.py ready    [--channel КАНАЛ]
python studio_api.py calendar [--channel КАНАЛ] [--refresh youtube|tiktok|all]
python studio_api.py upload --section СЕКЦИЯ --folder ПАПКА --at "ГГГГ-ММ-ДД ЧЧ:ММ" | --now [--fields файл.json] [--force]
python studio_api.py move   --section СЕКЦИЯ (--folder ПАПКА | --id ID) --at … | --now      (только YouTube)
python studio_api.py cancel --section СЕКЦИЯ (--folder ПАПКА | --id ID)
python studio_api.py link   --section СЕКЦИЯ --folder ПАПКА --id ID     (ролик уже на канале: поставить метку)

КАНАЛ — секция YouTube из channels.ini. Ответ: {"ok": true, …} или {"ok": false, "kind": …, "error": …}.
kind: login, window, shard, limit, buffer_limit (с until), duplicate, busy, queue_full, too_far, too_soon, published, missing, other.
Перенос в TikTok — это cancel, затем upload: сначала снимаем старый пост, иначе при сбое ролик выйдет дважды.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from yz.config import ROOT, load_channels
from yz.info import SKIP, InfoError, load_job, mark_uploaded, parse_info, pick_video, uploaded_info, video_duration
from yz.lock import Busy, upload_lock

CACHE = ROOT / "studio_cache.json"      # списки с площадок: YouTube читается через браузер, это медленно
STUDIO = "studio.txt"                   # папкой управляет Shorts Studio, автозапуск её не трогает
NAMES = {"чувачёк": "Чувачок", "дашка": "Дашка", "рыжий": "Рыжий", "pawpaw": "Pawpaw", "vibecode": "VibeCode"}
UPLOADS_A_DAY = {"чувачёк": 15}         # остальным 5: новый канал после 10 загрузок за день получил блокировку
HOW = "Shorts Studio"
STATE = {"Опубликовано": "published", "Published": "published", "Отложенная публикация": "scheduled", "Scheduled": "scheduled",
         "Ограниченный доступ": "private", "Private": "private", "Черновик": "draft", "Draft": "draft"}


class Fail(Exception):
    def __init__(self, kind: str, text: str, **more):
        super().__init__(text)
        self.kind, self.more = kind, more


def log(msg: str):
    line = f"[{datetime.now():%H:%M:%S}] {msg}"
    print(line, file=sys.stderr, flush=True)
    with open(ROOT / "upload.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def hide(text: str) -> str:
    """Ключи и токены в ответ не попадают, даже если площадка вернула их в тексте ошибки."""
    secrets = []
    try:
        from yz.config import load_env
        secrets.append(load_env()[1])
        from yz.buffer import load_cfg
        secrets += [v for v in load_cfg().values() if isinstance(v, str)]
    except Exception:  # noqa: BLE001 — нет настроек, значит и прятать нечего
        pass
    for s in secrets:
        if len(s) >= 12 and not s.startswith("http"):
            text = text.replace(s, "***")
    return text


# ---------- каналы ----------

def channels() -> list[dict]:
    """Канал автора = секции с одной папкой source: одна YouTube и, если есть, одна TikTok (Buffer)."""
    groups: dict[str, dict] = {}
    for c in load_channels().values():
        if c.enabled and c.platform in ("youtube", "buffer"):
            groups.setdefault(str(c.source).lower(), {}).setdefault("youtube" if c.platform == "youtube" else "tiktok", c)
    out = []
    for g in groups.values():
        yt = g.get("youtube")
        if yt:
            out.append({"key": yt.name, "name": NAMES.get(yt.name, yt.name.capitalize()), "sections": dict(sorted(g.items(), reverse=True))})
    order = list(NAMES)
    return sorted(out, key=lambda c: order.index(c["key"]) if c["key"] in order else len(order))


def pick(key: str | None) -> list[dict]:
    got = [c for c in channels() if not key or c["key"] == key]
    if not got:
        raise Fail("missing", f"Канала «{key}» нет в channels.ini")
    return got


def section(name: str):
    c = load_channels().get(name)
    if not c or not c.enabled or c.platform not in ("youtube", "buffer"):
        raise Fail("missing", f"Секции «{name}» нет или она выключена")
    return c


def cmd_channels(a) -> dict:
    from yz.schedule import parse_slots
    out = []
    for c in channels():
        yt = c["sections"]["youtube"]
        # слот свободен, только если он есть на всех площадках канала
        slots = None
        for s in c["sections"].values():
            mine = [f"{h:02}:{m:02}" for h, m in parse_slots(s.defaults.get("slots", ""))]
            slots = mine if slots is None else [x for x in slots if x in mine]
        out.append({"key": c["key"], "name": c["name"], "source": str(yt.source), "exists": yt.source.exists(), "slots": slots,
                    "suffix": yt.defaults.get("title_suffix", ""), "footer": yt.defaults.get("description_footer", "").replace("\\n", "\n"),
                    "title_in_description": yt.defaults.get("title_in_description", "").strip().lower() in {"да", "yes", "1"},
                    "uploads_a_day": UPLOADS_A_DAY.get(c["key"], 5), "url": f"https://www.youtube.com/{yt.handle}",
                    "sections": {p: {"section": s.name, "profile": s.profile, "account": s.defaults.get("tiktok_account") or s.handle,
                                     **({"queue_limit": int(s.defaults.get("buffer_queue_limit", "10"))} if p == "tiktok" else {})}
                                 for p, s in c["sections"].items()}})
    return {"channels": out}


# ---------- папки ----------

def folders(source: Path):
    return sorted(p for p in source.iterdir() if p.is_dir() and not p.name.startswith(("_", "."))) if source.exists() else []


def excluded(ch, folder: Path) -> bool:
    return any(x.strip().lower() in folder.name.lower() for x in ch.defaults.get("exclude", "").split(",") if x.strip())


def ad_of(text: str) -> tuple[bool | None, str]:
    """Есть ли в ролике реклама. None: по info.txt не понять."""
    raw = parse_info(text).get("paid_promotion", "").strip().lower()
    if raw in {"да", "yes", "1"}:
        return True, "Платная реклама: да"
    if raw in {"нет", "no", "0"}:
        return False, "Платная реклама: нет"
    for ln in text.splitlines():
        if re.match(r"\s*реклама\b", ln, re.I) and "платная реклама" in ln.lower():
            return True, ln.strip()
    m = re.search(r"robux\s*\.?\s*farm|робукс\s*фарм", text, re.I)
    return (True, "В описании есть Robux Farm") if m else (None, "")


def studio_mark(folder: Path) -> dict | None:
    p = folder / STUDIO
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def cmd_ready(a) -> dict:
    """Папки, у которых хотя бы на одной площадке канала ещё нет метки."""
    out = []
    for c in pick(a.channel):
        yt = c["sections"]["youtube"]
        for f in folders(yt.source):
            left = {}
            for p, s in c["sections"].items():
                if excluded(s, f):
                    left[p] = {"state": "excluded"}
                elif s.already_posted(f):
                    u = uploaded_info(f, s.marker) or {}
                    # снятый с публикации ролик лежит на YouTube закрытым: загружать заново не нужно
                    left[p] = {"state": "private" if p == "youtube" and u.get("moved_at") and STATE.get(u.get("status")) == "private" else "done",
                               "id": u.get("video_id") or u.get("post_id")}
                else:
                    left[p] = {"state": "none"}
            if not any(x["state"] in ("none", "private") for x in left.values()):
                continue
            info = f / "info.txt"
            text = info.read_text(encoding="utf-8-sig", errors="replace") if info.exists() else ""
            ad, why = ad_of(text)
            raw = parse_info(text)
            item = {"channel": c["key"], "folder": str(f), "name": f.name, "skip": (f / SKIP).exists(), "platforms": left, "studio": studio_mark(f),
                    "ad": ad, "ad_note": why, "description": raw.get("description", ""), "planned": raw.get("publish_at", "")}
            if item["skip"]:
                item["skip_note"] = (f / SKIP).read_text(encoding="utf-8", errors="replace").strip()[:300]
            try:
                job = load_job(f, yt.name, yt.defaults)
                core = job.title.removesuffix(yt.defaults.get("title_suffix", "")) if yt.defaults.get("title_suffix") else job.title
                item.update(title=core.strip(), video=str(job.video), size=job.video.stat().st_size, duration=video_duration(job.video))
            except (InfoError, OSError) as e:
                from yz.info import title_from_folder
                item.update(title=raw.get("title") or title_from_folder(f), error=str(e))
            out.append(item)
    return {"items": out}


# ---------- календарь ----------

def cache() -> dict:
    try:
        return json.loads(CACHE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_cache(name: str, items: list[dict]):
    d = cache()
    d[name] = {"at": datetime.now().isoformat(timespec="seconds"), "items": items}
    tmp = CACHE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, CACHE)


def tiktok_box(s) -> dict | None:
    """Посты TikTok из общего снимка Buffer: без запроса, вместе с тем, что мы только что поставили или сняли."""
    from yz import buffer
    st = buffer.state()
    c = next((c for c in st.get("channels", []) if c["service"] == "tiktok" and c["name"] == s.defaults.get("tiktok_account")), None)
    if not c:
        return None
    items = [{**r, "state": STATE[r["status"]], "error": None} for r in buffer.rows_of(st, c["id"])]
    items += [{**r, "state": "error", "error": r["error"] or "TikTok не принял ролик"} for r in buffer.rows_of(st, c["id"], ("error",))]
    return {"at": datetime.fromtimestamp(st["at"]).isoformat(timespec="seconds"), "items": items}


def read_tiktok(s):
    """Один запрос на все аккаунты: следующий канал возьмёт тот же снимок."""
    from yz import buffer
    buffer.channel(buffer.load_cfg(), s.defaults["tiktok_account"], max_age=60)


def read_youtube(page, s):
    from yz.studio import list_channel_videos, switch_channel
    switch_channel(page, s.channel_id, s.handle, s.account)
    items = list_channel_videos(page, s.channel_id, s.account)
    if not items:
        raise Fail("other", f"Список роликов канала {s.name} не прочитался")
    save_cache(s.name, [{**r, "state": STATE.get(r["status"], "other")} for r in items])


def entries(platform: str, s, box: dict | None) -> list[dict]:
    """Что стоит и вышло: список площадки вместе с метками. Время без метки у YouTube неизвестно, его не выдумываем."""
    from yz.schedule import parse_studio_date
    now, fresh = datetime.now(), datetime.fromisoformat(box["at"]) if box else None
    marks = {}
    for f in folders(s.source):
        u = uploaded_info(f, s.marker)
        if u:
            marks[u.get("video_id") or u.get("post_id") or f"folder:{f}"] = (f, u)
    out = []
    for r in (box or {}).get("items", []):
        f, u = marks.pop(r["id"], (None, {}))
        at = _when(u.get("publish_at"))
        if platform == "tiktok":
            d, t = (r["date"].split(" ") + [None])[:2] if r["date"] else (None, None)
        else:
            day = parse_studio_date(r.get("date", ""))
            d = day.isoformat() if day else None
            t = f"{at:%H:%M}" if at and d == f"{at:%Y-%m-%d}" else None
            marked = _touched(u)
            if marked and marked > fresh and (at or u.get("moved_at")):  # метку обновили после чтения списка: она новее
                d, t = (f"{at:%Y-%m-%d}", f"{at:%H:%M}") if at else (None, None)
                r = {**r, "state": STATE.get(u.get("status"), r["state"])}
        state = r["state"]
        if state == "scheduled" and d and t and datetime.fromisoformat(f"{d}T{t}") <= now:
            state = "published"  # список прочитан раньше, чем ролик вышел
        out.append({"platform": platform, "section": s.name, "id": r["id"], "folder": str(f) if f else None, "title": r["title"], "date": d, "time": t,
                    "state": state, "error": r.get("error"), "url": _url(platform, r["id"], r.get("link")), "duration": r.get("duration"),
                    "marked_at": u.get("marked_at"), "how": u.get("how"), "studio": studio_mark(f) if f else None, "video": _clip(f)})
    for key, (f, u) in marks.items():
        at, marked = _when(u.get("publish_at")), _touched(u)
        state = STATE.get(u.get("status"), "other")
        if state == "scheduled" and at and at <= now:
            state = "published"
        # метка есть, а в свежем списке площадки ролика нет: сняли или удалили там руками
        lost = bool(fresh and marked and marked < fresh and at and state == "scheduled")
        vid = u.get("video_id") or u.get("post_id")
        out.append({"platform": platform, "section": s.name, "id": vid, "folder": str(f), "title": u.get("title") or f.name,
                    "date": f"{at:%Y-%m-%d}" if at else None, "time": f"{at:%H:%M}" if at else None, "state": state, "error": None,
                    "lost": lost, "url": _url(platform, vid), "duration": None,
                    "marked_at": u.get("marked_at"), "how": u.get("how"), "studio": studio_mark(f), "video": _clip(f)})
    return out


def _touched(u: dict) -> datetime | None:
    """Когда метку писали последний раз. marked_at остаётся временем загрузки: по нему считается суточный лимит."""
    return max(filter(None, (_when(u.get("marked_at")), _when(u.get("moved_at")))), default=None)


def _clip(f: Path | None) -> str | None:
    """Файл ролика: по нему Shorts Studio рисует превью."""
    try:
        return str(pick_video(f)) if f else None
    except (InfoError, OSError):
        return None


def _when(s) -> datetime | None:
    try:
        return datetime.fromisoformat(s) if s else None
    except (TypeError, ValueError):
        return None


def _url(platform: str, vid, link=None):
    return link or (f"https://youtube.com/shorts/{vid}" if platform == "youtube" and vid else None)


def cmd_calendar(a) -> dict:
    chosen, errors = pick(a.channel), []
    want = {"youtube", "tiktok"} if a.refresh == "all" else {a.refresh} - {None}
    if "tiktok" in want:
        for c in chosen:
            s = c["sections"].get("tiktok")
            if s:
                try:
                    read_tiktok(s)
                except Exception as e:  # noqa: BLE001 — не ответила одна площадка, остальное показываем
                    log(f"TikTok {s.name}: {e}")
                    errors.append({"channel": c["key"], "platform": "tiktok", **reason(e)})
    if "youtube" in want:
        by_profile: dict[str, list] = {}
        for c in chosen:
            by_profile.setdefault(c["sections"]["youtube"].profile, []).append(c)
        for profile, cs in by_profile.items():
            left = list(cs)
            try:
                with upload_lock("Shorts Studio читает список роликов", 60, log), browser(profile) as page:
                    for c in cs:
                        try:
                            read_youtube(page, c["sections"]["youtube"])
                        except Exception as e:  # noqa: BLE001
                            log(f"YouTube {c['key']}: {e}")
                            errors.append({"channel": c["key"], "platform": "youtube", **reason(e)})
                        left.remove(c)
            except Exception as e:  # noqa: BLE001 — браузер не открылся
                log(f"YouTube, профиль {profile}: {e}")
                errors += [{"channel": c["key"], "platform": "youtube", **reason(e)} for c in left]
    boxes, out = cache(), []
    for c in chosen:
        if t := c["sections"].get("tiktok"):
            boxes[t.name] = tiktok_box(t) or boxes.get(t.name)
        out.append({"key": c["key"], "at": {p: (boxes.get(s.name) or {}).get("at") for p, s in c["sections"].items()},
                    "entries": [e for p, s in c["sections"].items() for e in entries(p, s, boxes.get(s.name))]})
    return {"channels": out, "errors": errors}


# ---------- браузер ----------

def ensure_shard():
    """ShardBrowser часто закрыт. Запускаем его, как это делает tools/autorun_youtube.ps1."""
    for i in range(60):
        try:
            urllib.request.urlopen("http://127.0.0.1:40325/profiles", timeout=3).read()
            return
        except urllib.error.HTTPError:
            return  # 401 без токена: программа работает
        except OSError:
            pass
        if i == 0:
            exe = Path(os.environ.get("LOCALAPPDATA", "")) / "ShardBrowser Launcher" / "shardbrowser-launcher.exe"
            if not exe.exists():
                raise Fail("shard", "ShardBrowser не найден на этом компьютере")
            log("Запускаю ShardBrowser")
            subprocess.Popen([str(exe)], creationflags=subprocess.DETACHED_PROCESS, close_fds=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(3)
    raise Fail("shard", "ShardBrowser не отвечает. Откройте его и повторите")


@contextmanager
def browser(profile: str):
    from yz.browser import open_profile
    ensure_shard()
    with open_profile(profile) as (_b, page):
        yield page


# ---------- запись на площадки ----------

RULES = [("buffer_limit", r"Buffer: лимит запросов"), ("published", r"уже вышел"), ("login", r"не залогинен|auth-confirmation|подтвердить, что это вы"), ("window", r"уже открыт из окна ShardBrowser"),
         ("duplicate", r"похоже, уже на канале"), ("queue_full", r"очередь Buffer заполнена"), ("too_far", r"дальше 10 дней"),
         ("too_soon", r"время уже прошло или слишком близко"), ("busy", r"Заливка занята"), ("shard", r"ShardBrowser|40325"),
         ("limit", r"лимит|\blimit\b")]


def kind_of(text: str) -> str:
    return next((k for k, r in RULES if re.search(r, text, re.I)), "other")


def reason(e: Exception) -> dict:
    if isinstance(e, Fail):
        return {"kind": e.kind, "error": hide(str(e)), **e.more}
    text = str(e).strip().split("\n")[0] or type(e).__name__
    kind = "busy" if isinstance(e, Busy) else kind_of(text)
    return {"kind": kind, "error": hide(text), **until(kind)}


def until(kind: str) -> dict:
    """Когда откроется лимит Buffer: программа подождёт ровно до этого времени."""
    from yz import buffer
    return {"until": buffer.state().get("blocked")} if kind == "buffer_limit" else {}


def own_folder(s, path: str) -> Path:
    f = Path(path)
    if f.resolve().parent != s.source.resolve() or not f.is_dir():
        raise Fail("missing", f"Папки «{f.name}» нет в папке канала")
    return f


def at_of(a) -> datetime | None:
    if bool(a.at) == bool(a.now):
        raise Fail("other", "Нужно одно из двух: --at или --now")
    if a.now:
        return None
    at = datetime.strptime(a.at, "%Y-%m-%d %H:%M")
    if at < datetime.now() + timedelta(minutes=20):
        raise Fail("too_soon", f"{at:%d.%m %H:%M} уже прошло или слишком близко")
    return at


def cmd_upload(a) -> dict:
    """Заливает run.py. Его код выхода ничего не гарантирует, поэтому успех — это появившаяся метка."""
    s = section(a.section)
    f = own_folder(s, a.folder)
    at_of(a)
    if s.already_posted(f):
        raise Fail("published", "У этой папки уже есть метка: ролик залит раньше", mark=uploaded_info(f, s.marker))
    if s.platform == "youtube":
        ensure_shard()
    cmd = [sys.executable, "run.py", "--profile", s.profile, "--channel", s.name, "--only", str(f), "--wait", "1800"]
    cmd += ["--now"] if a.now else ["--at", a.at]
    cmd += ["--force"] if a.force else []
    cmd += ["--fields", a.fields] if a.fields else []
    p = subprocess.Popen(cmd, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                         env={**os.environ, "PYTHONIOENCODING": "utf-8"}, creationflags=subprocess.CREATE_NO_WINDOW)
    lines = []
    for ln in p.stdout:
        lines.append(ln.rstrip())
        print(ln.rstrip(), file=sys.stderr, flush=True)
    p.wait()
    mark = uploaded_info(f, s.marker)
    if mark:
        return {"mark": mark, "notes": [ln.split("] ", 1)[-1].strip() for ln in lines if re.search(r"реклама|НЕ ВЫСТАВЛЕН|не будут кликабельны", ln)]}
    bad = [ln for ln in lines if re.search(r"✖|ПРОПУСК|ОТЛОЖЕНО|заполнена|пропущен|--at |Нечего заливать", ln)] or [ln for ln in lines if ln.strip()][-1:]
    text = re.sub(r"^\[[\d:]+\]\s*", "", bad[0]).strip() if bad else "Заливщик ничего не ответил"
    more = {}
    if m := re.search(r"id ([\w-]+)\. Проверь", text):
        more["same"] = m[1]
        text = text.split(". Проверь")[0]
    if text == "Нечего заливать":
        text = "Заливщик не взял эту папку: проверьте skip.txt и исключения канала"
    kind = kind_of(text)
    if kind == "buffer_limit":
        text = text[text.index("Buffer: лимит"):].split("  (")[0]
    raise Fail(kind, hide(text), **more, **until(kind))


def remark(f: Path | None, s, u: dict | None, **new):
    if f and u:
        mark_uploaded(f, s.marker, **{**u, "moved_at": datetime.now().isoformat(timespec="seconds"), **new})


def target(s, a) -> tuple[Path | None, dict | None, str]:
    f = own_folder(s, a.folder) if a.folder else None
    u = uploaded_info(f, s.marker) if f else None
    vid = a.id or (u or {}).get("video_id") or (u or {}).get("post_id")
    if not vid:
        raise Fail("missing", "В метке нет id ролика, поэтому управлять им отсюда нельзя")
    return f, u, vid


def cmd_move(a) -> dict:
    s = section(a.section)
    if s.platform != "youtube":
        raise Fail("other", "В TikTok перенос делается так: cancel, затем upload")
    at = at_of(a)
    f, u, vid = target(s, a)
    from yz.studio import reschedule_on_edit, switch_channel
    with upload_lock("Shorts Studio переносит ролик", 1800, log), browser(s.profile) as page:
        switch_channel(page, s.channel_id, s.handle, s.account)
        log(f"{s.name}: {vid} → {at:%d.%m %H:%M}" if at else f"{s.name}: {vid} → сразу")
        reschedule_on_edit(page, vid, at, s.account, keep_public=True)
        remark(f, s, u, publish_at=(at or datetime.now()).isoformat(timespec="minutes"), status="Отложенная публикация" if at else "Опубликовано")
    return {"id": vid}


def cmd_cancel(a) -> dict:
    s = section(a.section)
    f, u, vid = target(s, a)
    if s.platform == "youtube":
        from yz.studio import switch_channel, unschedule_on_edit
        with upload_lock("Shorts Studio снимает ролик", 1800, log), browser(s.profile) as page:
            switch_channel(page, s.channel_id, s.handle, s.account)
            log(f"{s.name}: {vid} → ограниченный доступ")
            unschedule_on_edit(page, vid, s.account)
            remark(f, s, u, publish_at=None, status="Ограниченный доступ")
        return {"id": vid}
    from yz import buffer
    with upload_lock("Shorts Studio снимает ролик из TikTok", 1800, log):
        cfg = buffer.load_cfg()
        post = buffer.look_post(cfg, vid)
        if post and post["status"] in ("sent", "sending"):
            raise Fail("published", "Ролик уже вышел в TikTok, снять его отсюда нельзя")
        if post:
            buffer.delete_post(cfg, vid)  # отказ Buffer здесь станет ошибкой, перечитывать пост не нужно
        if f and u:
            log(f"{s.name}: пост {vid} снят, метка убрана: {json.dumps(u, ensure_ascii=False)}")
            (f / s.marker).unlink(missing_ok=True)  # с меткой ролик больше никогда не поставится
    return {"id": vid}


def cmd_link(a) -> dict:
    """Ролик уже на канале, а метки нет: человек подтвердил, что это он."""
    s = section(a.section)
    f = own_folder(s, a.folder)
    if s.already_posted(f):
        raise Fail("published", "Метка уже есть")
    box = tiktok_box(s) if s.platform == "buffer" else None
    r = next((r for r in (box or cache().get(s.name) or {}).get("items", []) if r["id"] == a.id), {})
    data = {"title": r.get("title") or f.name, "channel": s.name, "status": r.get("status") or "", "how": HOW}
    if s.platform == "youtube":
        data.update(video_id=a.id, url=_url("youtube", a.id), publish_at=None)
    else:
        data.update(post_id=a.id, platform="tiktok", account=s.defaults.get("tiktok_account"), publish_at=r["date"].replace(" ", "T") if r.get("date") else None)
    with upload_lock("Shorts Studio ставит метку", 60, log):
        mark_uploaded(f, s.marker, **data)
    return {"mark": data}


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["channels", "ready", "calendar", "upload", "move", "cancel", "link"])
    ap.add_argument("--channel")
    ap.add_argument("--refresh", choices=["youtube", "tiktok", "all"])
    ap.add_argument("--section")
    ap.add_argument("--folder")
    ap.add_argument("--id")
    ap.add_argument("--at")
    ap.add_argument("--now", action="store_true")
    ap.add_argument("--fields", help="JSON-файл: title, description, paid, caption")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    out, sys.stdout = sys.stdout, sys.stderr  # в stdout только ответ, что бы ни печатали модули
    try:
        if a.command in ("upload", "move", "cancel", "link") and os.environ.get("STUDIO_READONLY"):
            raise Fail("other", "Режим просмотра: запись на каналы выключена")
        res = {"ok": True, **globals()[f"cmd_{a.command}"](a)}
    except Exception as e:  # noqa: BLE001 — любой сбой уходит ответом
        if not isinstance(e, (Fail, Busy)):
            traceback.print_exc()
        res = {"ok": False, **reason(e)}
    print(json.dumps(res, ensure_ascii=False), file=out, flush=True)
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
