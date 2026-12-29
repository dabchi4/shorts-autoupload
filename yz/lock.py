"""Один замок на заливку: run.py (руками и из Планировщика) и studio_api.py не должны одновременно водить один браузер
и писать одни метки. Замок держит Windows, поэтому у умершего процесса он снимается сам."""
from __future__ import annotations

import json
import msvcrt
import os
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from .config import ROOT

LOCK = ROOT / ".upload.lock"


class Busy(RuntimeError):
    pass


def holder(path: Path = LOCK) -> str:
    """Кто держит замок: для сообщения человеку."""
    try:
        d = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
        return f"{d['who']}, с {d['since']}"
    except (OSError, ValueError, KeyError):
        return "другая заливка"


@contextmanager
def upload_lock(who: str, wait: float = 0, log=None, path: Path = LOCK):
    """wait — сколько секунд ждать, пока освободится. Не дождались — Busy."""
    end, told = time.monotonic() + wait, False
    with path.open("a+b") as f:
        while True:
            try:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= end:
                    raise Busy(f"Заливка занята: {holder(path)}") from None
                if log and not told:
                    log(f"Жду, пока закончит {holder(path)}")
                    told = True
                time.sleep(1)
        try:
            path.with_suffix(".json").write_text(json.dumps(
                {"who": who, "pid": os.getpid(), "since": f"{datetime.now():%H:%M}"}, ensure_ascii=False), encoding="utf-8")
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
