"""python -m unittest tests.test_buffer — запросы к Buffer считаны, поэтому тесты считают их. Без сети."""
import email.message
import io
import json
import sys
import tempfile
import time
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import studio_api as api  # noqa: E402
from yz import buffer, config, studio  # noqa: E402

CFG = {"buffer_api_key": "k"}
utc = lambda h: (datetime.now(timezone.utc) + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%S.000Z")  # noqa: E731


def post(i, status="scheduled", h=5.0, ch="A"):
    return {"id": i, "status": status, "dueAt": utc(h), "sentAt": None, "text": f"т{i}", "externalLink": None, "channelId": ch, "error": None}


class Server:
    """Поддельный Buffer: два аккаунта, вышедшие посты страницами по 100."""
    def __init__(self):
        self.calls, self.live, self.sent, self.full = 0, [post("p1"), post("q1", ch="B")], [post(f"s{n}", "sent", -n - 1) for n in range(150)], None

    def open(self, req, timeout=0):
        self.calls += 1
        h = email.message.Message()
        if self.full:
            h["retry-after"] = str(self.full)
            raise urllib.error.HTTPError(req.full_url, 429, "", h, io.BytesIO(b"{}"))
        h["ratelimit"] = '"30d"; r=1654; t=1000'
        b = json.loads(req.data)
        q, v = b["query"], b["variables"]
        page = lambda ps, more=False: {"edges": [{"node": p} for p in ps], "pageInfo": {"hasNextPage": more, "endCursor": "100"}}  # noqa: E731
        if "createPost" in q:
            d = {"createPost": {"post": {"id": f"n{self.calls}", "status": "scheduled", "dueAt": v["i"]["dueAt"]}}}
        elif "deletePost" in q:
            self.live = [p for p in self.live if p["id"] != v["id"]]
            d = {"deletePost": {"__typename": "DeletePostSuccess"}}
        elif "live:" in q:
            d = {"channels": [{"id": c, "name": n, "service": "tiktok", "isDisconnected": False, "isLocked": False} for c, n in (("A", "acc"), ("B", "two"))],
                 "live": page(self.live), "sent": page(self.sent[:100], True)}
        elif "$a" in q:
            d = {"sent": page(self.sent[100:])}
        elif "account" in q:
            d = {"account": {"organizations": [{"id": "o"}]}}
        else:
            d = {"post": next((p for p in self.live + self.sent if p["id"] == v["id"]), None)}
        r = mock.MagicMock(headers=h)
        r.__enter__.return_value = r
        r.read.return_value = json.dumps({"data": d}).encode()
        return r


class Buffer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.net = Path(tmp.name), Server()
        for t, n, v in ((buffer, "STATE", self.root / "s.json"), (buffer, "LEDGER", self.root / "l.json"), (buffer.urllib.request, "urlopen", self.net.open),
                        (buffer, "load_cfg", lambda: CFG), (api, "CACHE", self.root / "c.json"), (api, "log", lambda m: None)):
            p = mock.patch.object(t, n, v)
            p.start()
            self.addCleanup(p.stop)
        self.src = self.root / "src"
        self.src.mkdir()
        self.tt = [config.Channel(f"тт{n}", "Buffer", platform="buffer", defaults={"tiktok_account": n}, channel_id="", handle="", account=0, source=self.src, enabled=True) for n in ("acc", "two")]

    def cost(self, f):
        n = self.net.calls
        f()
        return self.net.calls - n

    def test_two_channels_one_request(self):
        for s in self.tt:
            api.read_tiktok(s)
        self.assertEqual(self.net.calls, 3)  # самый первый раз: организация и вся история двумя страницами
        self.assertEqual(len(api.tiktok_box(self.tt[0])["items"]), 151)
        buffer._save_state(at=time.time() - 3600)
        self.assertEqual(self.cost(lambda: [api.read_tiktok(s) for s in self.tt]), 1)
        self.assertEqual(len(api.tiktok_box(self.tt[0])["items"]), 151)  # старая история не потерялась
        self.assertEqual(buffer.state()["quota"]["left"], 1654)

    def test_move_is_two_requests(self):
        buffer.snapshot(CFG)
        def move():
            self.assertEqual(buffer.look_post(CFG, "p1")["status"], "scheduled")
            buffer.delete_post(CFG, "p1")
            buffer.create_post(CFG, "A", "новый", "u", datetime.now() + timedelta(hours=9), False, None)
        self.assertEqual(self.cost(move), 2)
        self.assertEqual([r["title"] for r in buffer.list_posts(CFG, "A", ("scheduled",))], ["новый"])
        self.assertEqual([e["title"] for e in api.entries("tiktok", self.tt[0], api.tiktok_box(self.tt[0])) if e["state"] == "scheduled"], ["новый"])

    def test_cleanup_asks_only_for_unknown(self):
        buffer.snapshot(CFG)
        row = lambda i: {"post_id": i, "status": "scheduled", "r2_deleted": False, "r2_key": i, "text": i}  # noqa: E731
        buffer._save_ledger([row("p1"), row("s3"), row("нет")])
        gone = []
        with mock.patch.object(buffer, "r2_delete", lambda c, k: gone.append(k)):
            self.assertEqual(self.cost(lambda: buffer.sync_cleanup(CFG)), 1)
        self.assertEqual(gone, ["s3", "нет"])

    def test_stale_when_post_had_to_go_out(self):
        self.net.live = [post("p1", h=0.5)]
        buffer.snapshot(CFG)
        self.assertEqual(self.cost(lambda: buffer.snapshot(CFG)), 0)
        with mock.patch.object(buffer, "FRESH", 1e9), mock.patch.object(buffer.time, "time", lambda t=time.time: t() + 3600):
            self.assertEqual(self.cost(lambda: buffer.snapshot(CFG, 1e9)), 1)

    def test_limit_stops_requests(self):
        self.net.full = 600
        with self.assertRaises(buffer.BufferLimit):
            buffer.snapshot(CFG)
        for _ in range(5):
            self.assertEqual(self.cost(lambda: self.assertRaises(buffer.BufferLimit, buffer.snapshot, CFG)), 0)
        r = api.reason(buffer.BufferLimit(buffer.state()["blocked"]))
        self.assertEqual(r["kind"], "buffer_limit")
        self.assertAlmostEqual(r["until"], time.time() + 605, delta=5)
        self.net.full = None
        buffer._save_state(blocked=time.time() - 1)
        buffer.snapshot(CFG)
        self.assertIsNone(buffer.state()["blocked"])


class Page:
    """Окно загрузки YouTube: кнопки видны по очереди из сценария."""
    def __init__(self, after_ok):
        self.after_ok, self.now, self.clicks = after_ok, "warn", []

    def wait_for_function(self, *a, **k): pass
    def wait_for_timeout(self, ms): pass

    def locator(self, sel):
        name = next(n for k, n in (("prechecks", "warn"), ("still-processing", "processing"), ("share", "share"), ("#done-button", "done"), ("paper-dialog", "window")) if k in sel)
        seen = {"warn": self.now == "warn", "processing": self.now == "processing", "done": self.now == "form", "window": self.now in ("warn", "form")}.get(name, False)
        m = mock.Mock()
        m.count.return_value = 1
        m.is_visible.return_value = m.first.is_visible.return_value = seen
        m.first.get_attribute.return_value = "false" if seen else "true"

        def click():
            self.clicks.append(name)
            if name == "warn":
                self.now = self.after_ok.pop(0)
            elif name == "processing":
                self.now = "closed"
            elif name == "done" and len(self.clicks) > 1:
                self.now = "closed" if not self.after_ok else "warn"
        m.click = m.first.click = click
        return m


class Finish(unittest.TestCase):
    def run_page(self, *after_ok):
        p = Page(list(after_ok))
        with mock.patch.object(studio, "_pause", lambda *a: None):
            studio.finish(p, log=lambda m: None)
        return p.clicks

    def test_saved_right_after_warning(self):  # 31.12.2026: ролик встал в отложку, а заливщик сообщил об ошибке
        self.assertEqual(self.run_page("processing"), ["done", "warn", "processing"])

    def test_returned_to_form_and_pressed_again(self):
        self.assertEqual(self.run_page("form"), ["done", "warn", "done"])


if __name__ == "__main__":
    unittest.main()
