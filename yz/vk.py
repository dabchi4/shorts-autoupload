"""Клипы ВКонтакте от имени сообщества — через браузер (vk.ru), как вручную.

Путь: страница сообщества → «Создать» → «Клип» → окно «Новый клип» (автор — сообщество) → файл →
страница «Публикация клипа»: описание, «Когда опубликовать» (календарь + час/минута) →
«Опубликовать» / «Запланировать публикацию».
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from patchright.sync_api import Page

from .info import VideoJob

VK = "https://vk.ru"
MONTHS_NOM = ["январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь", "октябрь",
              "ноябрь", "декабрь"]
MONTHS_GEN = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября",
              "ноября", "декабря"]


class VkError(RuntimeError):
    pass


def vk_caption(job: VideoJob) -> str:
    """Описание клипа = описание ролика (название + description_footer из channels.ini)."""
    text = (job.description or job.title).strip()
    if len(text) > 2000:
        raise VkError(f"{job.folder.name}: описание клипа длиннее 2000 символов")
    return text


def _when_text(page: Page) -> str:
    row = page.locator("[role=button]").filter(has_text="Когда опубликовать").first
    return " ".join(row.inner_text().split())


def _expected_when(when: datetime, today: date | None = None) -> list[str]:
    today = today or date.today()
    hm = f"в {when.hour}:{when:%M}"  # VK пишет час без нуля: «Завтра в 9:00»
    if when.date() == today:
        return ["Сегодня", hm]
    if when.date() == today + timedelta(days=1):
        return ["Завтра", hm]
    return [f"{when.day} {MONTHS_GEN[when.month - 1][:3]}", hm]  # VK пишет «27 ноя в 12:00»


def _pick_option(page: Page, label: str, value: str):
    inp = page.locator(f"input[aria-label='{label}']")
    inp.click()
    page.wait_for_timeout(400)
    opt = page.get_by_role("option").filter(has_text=re.compile(rf"^\s*{value}\s*$")).first
    opt.scroll_into_view_if_needed()
    opt.click()
    page.wait_for_timeout(400)


def set_when(page: Page, when: datetime, log=print):
    """«Когда опубликовать»: месяц (стрелкой), день (клик), час и минута (списки)."""
    if not page.locator("input[aria-label='Изменить час']").is_visible():
        page.get_by_text("Когда опубликовать").first.click()
        page.locator("input[aria-label='Изменить час']").wait_for(state="visible", timeout=10_000)
    cal = page.locator("input[aria-label='Изменить месяц']").locator(
        "xpath=ancestor::*[.//input[@aria-label='Изменить час']][1]")
    target_month = MONTHS_NOM[when.month - 1]
    for _ in range(14):
        cur_m = (page.locator("input[aria-label='Изменить месяц']").input_value() or "").strip().lower()
        cur_y = (page.locator("input[aria-label='Изменить год']").input_value() or "").strip()
        if cur_m.startswith(target_month[:3]) and cur_y == str(when.year):
            break
        cal.locator("[aria-label^='Следующий месяц']").first.click()
        page.wait_for_timeout(400)
    else:
        raise VkError(f"Календарь VK не дошёл до {target_month} {when.year}")
    day = cal.get_by_text(str(when.day), exact=True)
    cells = [day.nth(i) for i in range(day.count()) if day.nth(i).is_visible()]
    if not cells:
        raise VkError(f"В календаре VK нет дня {when.day}")
    cells[0].click()
    page.wait_for_timeout(400)
    _pick_option(page, "Изменить час", f"{when.hour:02d}")
    _pick_option(page, "Изменить минуту", f"{when.minute:02d}")
    page.keyboard.press("Escape")
    page.get_by_text("Публикация клипа").first.click()  # закрыть календарь
    page.wait_for_timeout(500)
    got = _when_text(page)
    if not all(p in got for p in _expected_when(when)):
        raise VkError(f"VK показал другое время публикации: «{got}», нужно {when:%d.%m %H:%M}")
    log(f"  время: {got.replace('Когда опубликовать', '').replace('Очистить', '').strip()}")


def open_clip_dialog(page: Page, group: str, group_name: str = ""):
    page.goto(f"{VK}/{group}", wait_until="domcontentloaded")
    page.get_by_role("button", name="Создать").first.click()
    page.get_by_text("Клип", exact=True).first.click()
    dlg = page.locator("[role=dialog]").filter(has_text="Новый клип")
    dlg.wait_for(state="visible", timeout=20_000)
    if group_name and group_name.lower() not in " ".join(dlg.inner_text().split()).lower():
        raise VkError(f"В окне «Новый клип» автор не «{group_name}» — проверь права в сообществе")
    return dlg


def upload(page: Page, job: VideoJob, caption: str, group: str, group_name: str = "",
           dry_run: bool = False, log=print) -> dict:
    """Залить клип; job.publish_at → отложка, иначе сразу. Вернуть {'url', 'posted', 'scheduled'}.
    Каждый клип — в своей вкладке: недоделанная страница «Публикация клипа» не мешает следующему."""
    tab = page.context.new_page()
    tab.on("dialog", lambda d: d.accept())  # «уйти со страницы?»
    try:
        return _upload(tab, job, caption, group, group_name, dry_run, log)
    finally:
        tab.close(run_before_unload=False)


def _upload(page: Page, job: VideoJob, caption: str, group: str, group_name: str,
            dry_run: bool, log) -> dict:
    dlg = open_clip_dialog(page, group, group_name)
    log("  файл…")
    dlg.locator("input[type=file]").first.set_input_files(str(job.video))
    page.get_by_text("Публикация клипа").first.wait_for(state="visible", timeout=120_000)
    m = None
    for _ in range(60):
        m = re.search(r"https://vk\.(?:ru|com)/clip-?\d+_\d+", page.locator("body").inner_text())
        if m:
            break
        page.wait_for_timeout(1000)
    url = m.group(0) if m else ""
    log(f"  черновик {url or '(ссылка ещё не появилась)'}")

    desc = page.locator("textarea[placeholder='О чём ваш клип?']")
    desc.fill(caption)
    if desc.input_value().split() != caption.split():
        raise VkError("Описание клипа не совпало после ввода")

    if job.publish_at:
        if job.publish_at < datetime.now() + timedelta(minutes=10):
            raise VkError(f"Время {job.publish_at:%d.%m %H:%M} уже прошло или слишком близко")
        set_when(page, job.publish_at, log)

    log("  жду обработки…")
    page.get_by_text("Клип загружен и обработан").first.wait_for(state="visible", timeout=600_000)

    if dry_run:
        log("  ТЕСТ: не публикую, удаляю черновик")
        page.get_by_role("button", name="Удалить клип").click()
        confirm = page.locator("[role=dialog] button, [role=alertdialog] button").filter(has_text="Удалить")
        try:
            confirm.last.click(timeout=5000)
        except Exception:  # noqa: BLE001 — подтверждения может не быть
            pass
        return {"url": url, "posted": False, "scheduled": False}

    name = "Запланировать публикацию" if job.publish_at else "Опубликовать"
    btn = page.get_by_role("button", name=name)
    btn.click()
    btn.wait_for(state="detached", timeout=60_000)  # после публикации VK уходит со страницы «Публикация клипа»
    page.wait_for_timeout(1500)
    return {"url": url, "posted": True, "scheduled": bool(job.publish_at)}
