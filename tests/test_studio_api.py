"""python -m unittest tests.test_studio_api — без сети, браузера и настоящих папок."""
import json
import sys
import tempfile
import unittest
from argparse import Namespace
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import run  # noqa: E402
import studio_api as api  # noqa: E402
from yz import config, info  # noqa: E402


class Bridge(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / "src"
        self.src.mkdir()
        common = dict(channel_id="", handle="", account=0, source=self.src, enabled=True)
        self.yt = config.Channel("кан", "Main", platform="youtube", defaults={"slots": "12:00, 18:00", "title_suffix": "| X"}, **common)
        self.tt = config.Channel("тт", "Buffer", platform="buffer", defaults={"slots": "12:00", "tiktok_account": "acc"}, **common)
        both = lambda: {"кан": self.yt, "тт": self.tt}  # noqa: E731
        for t, n, v in ((api, "load_channels", both), (run, "load_channels", both), (api, "CACHE", self.root / "c.json"), (api, "video_duration", lambda p: 10.0),
                        (api, "log", lambda m: None)):
            p = mock.patch.object(t, n, v)
            p.start()
            self.addCleanup(p.stop)

    def folder(self, name="2026-12-01 Ролик", text=None):
        f = self.src / name
        f.mkdir()
        (f / "a.mp4").write_bytes(b"x")
        if text:
            (f / "info.txt").write_text(text, encoding="utf-8")
        return f

    def test_common_slots(self):
        self.assertEqual(api.cmd_channels(None)["channels"][0]["slots"], ["12:00"])

    def test_ready_and_ad(self):
        f = self.folder(text='Название: Раз\nРеклама Robux Farm: 1–2 с; отметить "Платная реклама"')
        self.folder("2026-12-02 Без пометок")
        a, b = api.cmd_ready(Namespace(channel=None))["items"]
        self.assertEqual((a["title"], a["ad"], b["ad"]), ("Раз", True, None))
        info.mark_uploaded(f, "uploaded.txt", video_id="v", status="Опубликовано")
        self.assertEqual({k: v["state"] for k, v in api.cmd_ready(Namespace(channel=None))["items"][0]["platforms"].items()}, {"youtube": "done", "tiktok": "none"})
        info.mark_uploaded(f, "uploaded.txt", video_id="v", status="Ограниченный доступ", moved_at="2026-12-01T00:00:00")
        self.assertEqual(api.cmd_ready(Namespace(channel=None))["items"][0]["platforms"]["youtube"]["state"], "private")

    def test_autorun_leaves_studio_folders(self):
        f = self.folder()
        self.assertEqual(len(run.pending_jobs(self.yt, None)), 1)
        (f / "studio.txt").write_text("{}")
        self.assertEqual(run.pending_jobs(self.yt, None), [])
        job = run.pending_jobs(self.yt, f, {"title": "Другое", "paid": True})[0]
        self.assertEqual((job.title, job.paid_promotion), ("Другое| X", True))

    def test_time_is_not_invented(self):
        f, day = self.folder(), datetime.now() + timedelta(days=3)
        info.mark_uploaded(f, "uploaded.txt", video_id="v", status="Отложенная публикация", publish_at=f"{day:%Y-%m-%d}T18:00", marked_at="2026-01-01T00:00:00")
        box = lambda d: {"at": datetime.now().isoformat(), "items": [{"id": "v", "title": "т", "date": f"{d:%Y-%m-%d}", "state": "scheduled"}, {"id": "w", "title": "чужой", "date": f"{d:%Y-%m-%d}", "state": "scheduled"}]}  # noqa: E731
        e = {x["id"]: x for x in api.entries("youtube", self.yt, box(day))}
        self.assertEqual((e["v"]["time"], e["w"]["time"], e["w"]["folder"]), ("18:00", None, None))
        moved = {x["id"]: x for x in api.entries("youtube", self.yt, box(day + timedelta(days=1)))}
        self.assertIsNone(moved["v"]["time"])  # перенесли руками в Studio: день знаем, время нет
        self.assertTrue(api.entries("youtube", self.yt, {"at": datetime.now().isoformat(), "items": []})[0]["lost"])

    def test_exit_code_is_not_success(self):
        f = self.folder()
        for text, kind in (("[10:00:00]   ПРОПУСК Ролик: похоже, уже на канале (точно) — «Ролик» Черновик  id abc_12-x. Проверь и запусти", "duplicate"), ("[10:00:00] Нечего заливать", "other"),
                           ("[10:00:00] ✖ Ролик: Похоже, достигнут дневной лимит загрузок YouTube  (скриншот: e)", "limit"), ("RuntimeError: Профиль не залогинен в Google — войди", "login")):
            p = mock.Mock(stdout=[text + "\n"], wait=lambda: 0)
            with mock.patch.object(api.subprocess, "Popen", return_value=p), mock.patch.object(api, "ensure_shard"), self.assertRaises(api.Fail) as e:
                api.cmd_upload(Namespace(section="кан", folder=str(f), at=None, now=True, fields=None, force=False))
            self.assertEqual(e.exception.kind, kind)
            if kind == "duplicate":
                self.assertEqual(e.exception.more["same"], "abc_12-x")

    def test_tiktok_cancel(self):
        from yz import buffer
        f, posts = self.folder(), {"p": {"status": "scheduled"}}
        info.mark_uploaded(f, self.tt.marker, post_id="p")
        ask = Namespace(section="тт", folder=str(f), id="p")
        with mock.patch.multiple(buffer, load_cfg=dict, look_post=lambda c, i: posts.get(i), delete_post=lambda c, i: posts.pop(i)), \
                mock.patch.object(api, "upload_lock", lambda *a: mock.MagicMock()):
            api.cmd_cancel(ask)
            self.assertFalse((f / self.tt.marker).exists())
            api.cmd_cancel(ask)  # повтор после сбоя ничего не ломает
            posts["p"] = {"status": "sent"}
            with self.assertRaises(api.Fail):
                api.cmd_cancel(ask)


if __name__ == "__main__":
    unittest.main()
