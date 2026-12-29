"""Открыть окно профиля, чтобы войти руками (QR-код или пароль).

python tools/login.py --profile chrome:vk --url https://vk.com
Локальный Chrome запускается как обычная программа — скрипт к нему не подключается, сайт видит
обычный браузер. Вход сохраняется в profiles/<имя>; окно можно закрыть после входа.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from yz.browser import LOCAL_PREFIX, start_local_chrome  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--profile", required=True, help="chrome:<имя>")
ap.add_argument("--url", required=True)
a = ap.parse_args()
if not a.profile.startswith(LOCAL_PREFIX):
    raise SystemExit("Профили ShardBrowser открывай в самом ShardBrowser; здесь — только chrome:<имя>")
port = start_local_chrome(a.profile[len(LOCAL_PREFIX):], a.url)
print(f"Chrome открыт (порт {port}) — войди в окне.")
