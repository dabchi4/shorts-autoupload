"""python -m unittest tests.test_access — проверка доступа на странице ролика, без браузера и сети."""
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from yz import studio  # noqa: E402


class Access(unittest.TestCase):
    def run_it(self, labels, call):
        """labels — что по очереди написано в поле доступа (последнее повторяется). Вернуть, сколько раз меняли доступ."""
        page, left = mock.MagicMock(), list(labels)
        field = mock.MagicMock()
        field.first.inner_text.side_effect = lambda: "Параметры доступа\n" + (left.pop(0) if len(left) > 1 else left[0])
        panel = mock.MagicMock()
        panel.inner_text.return_value = "Название файла\nИгра Для всех Public.mp4\nПараметры доступа\n" + labels[0]
        other = mock.MagicMock()
        other.count.return_value = 0
        page.locator.side_effect = lambda sel: field if sel.endswith("ytcp-video-metadata-visibility") else \
            panel if sel == "ytcp-video-metadata-editor-sidepanel" else other
        with mock.patch.object(studio, "set_visibility") as change:
            call(page)
        return change.call_count

    def test_unschedule(self):
        off = lambda p: studio.unschedule_on_edit(p, "v")  # noqa: E731
        self.assertEqual(self.run_it(["Отложенная публикация", "Ограниченный"], off), 1)
        self.assertEqual(self.run_it(["Scheduled", "Private"], off), 1)
        self.assertEqual(self.run_it(["Отложенная публикация", "Отложенная публикация", "Ограниченный"], off), 1)  # надпись опоздала
        self.assertEqual(self.run_it(["Ограниченный"], off), 0)  # уже снят
        with self.assertRaisesRegex(studio.UploadError, "После сохранения"):
            self.run_it(["Отложенная публикация"], off)  # правда не снялся
        with self.assertRaisesRegex(studio.UploadError, "уже вышел"):
            self.run_it(["Для всех"], off)

    def test_move(self):
        move = lambda p: studio.reschedule_on_edit(p, "v", datetime(2027, 1, 5, 12), keep_public=True)  # noqa: E731
        self.assertEqual(self.run_it(["Ограниченный", "Отложенная публикация"], move), 1)
        with self.assertRaisesRegex(studio.UploadError, "уже вышел"):
            self.run_it(["Для всех"], move)


if __name__ == "__main__":
    unittest.main()
