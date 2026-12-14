#!/usr/bin/env python3
"""Берёт PDF с расписанием с permaviat.ru и пишет pairs.txt для одной группы."""
import datetime as dt
import io
import re
import sys
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import pdfplumber
import requests
from bs4 import BeautifulSoup

GROUP = "ТМ-25-2"
PAGE = "https://permaviat.ru/raspisanie-zamen/"
# Звонки 2026-2027. В будни время зависит от корпуса (сектора), в субботу общее.
def times(*values):
    return dict(enumerate(values, 1))


LATE = ("14:00-15:30", "15:45-17:15", "17:25-18:55", "19:05-20:35")
BELLS = {
    "А": times("8:30-10:00", "10:10-10:55, 11:15-12:00", "12:10-13:40", *LATE),
    "Б": times("8:30-10:00", "10:10-11:40", "12:10-13:40", *LATE),
    "В": times("8:30-10:00", "10:25-11:55", "12:05-12:50, 13:05-13:50", *LATE),
}
SATURDAY = times("8:30-9:50", "10:00-11:20", "11:30-12:50", "13:00-14:20",
                 "14:30-15:50", "16:00-17:20", "17:30-18:40")


def bell(date, num, body):
    if date.weekday() == 5:
        return SATURDAY.get(num, "")
    room = re.search(r"(?<![А-ЯЁа-яё])([АБВ])-\d{3}", body)
    if room:
        return BELLS[room.group(1)].get(num, "")
    # кабинет не указан (дистант, спортзал): пишем время, только если оно общее
    options = {sector.get(num, "") for sector in BELLS.values()}
    return options.pop() if len(options) == 1 else ""


DAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]


def find_links(html, today=None):
    today = today or dt.date.today()
    links = {}
    for a in BeautifulSoup(html, "html.parser").find_all("a", href=True):
        # год на сайте бывает с опечаткой («15.12.202»), поэтому берём только день и месяц
        m = re.search(r"Замены занятий на\s*(\d{1,2})\.(\d{1,2})(?!\d)", a.get_text(" "))
        if not m:
            continue
        day, month = map(int, m.groups())
        dates = []
        for year in (today.year - 1, today.year, today.year + 1):
            try:
                dates.append(dt.date(year, month, day))
            except ValueError:
                pass
        if dates:
            # ближайший к сегодняшнему год; свежие ссылки на странице идут первыми
            date = min(dates, key=lambda d: abs((d - today).days))
            links.setdefault(date, urljoin(PAGE, a["href"]))
    return links


def parse_pdf(data, group=GROUP):
    """Возвращает {номер пары: текст ячейки}. Объединённые ячейки учитываются по геометрии."""
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages:
            cells = [c for t in page.find_tables() for c in t.cells]
            text = lambda c: (page.crop(c).extract_text() or "").strip()
            head = next((c for c in cells if text(c) == group), None)
            if not head:
                continue
            x0, top, x1, bottom = head
            cx = (x0 + x1) / 2
            # следующий заголовок ниже (другой курс) ограничивает блок
            end = min([c[1] for c in cells if c[1] >= bottom - 1 and c[0] <= cx <= c[2]
                       and re.fullmatch(r"[А-ЯЁ]{2,3}-\d\d-\d", text(c))], default=page.height)
            numbers = sorted((c for c in cells if c[2] <= x0 + 1 and bottom - 1 <= c[1] < end - 1
                              and re.fullmatch(r"[1-7]", text(c))), key=lambda c: c[1])
            result = {}
            for n in numbers:
                num = int(text(n))
                if num in result:
                    break
                y0, y1 = n[1] + 1, n[3] - 1
                found = [c for c in cells if c[0] < cx < c[2] and c[1] < y1 and c[3] > y0]
                body = "\n".join(filter(None, (text(c) for c in sorted(found, key=lambda c: c[1]))))
                if body:
                    result[num] = body
            if not numbers:
                raise ValueError("группа найдена, но номера пар не распознаны")
            return result
    raise ValueError(f"группа {group} не найдена в PDF")


def format_day(date, lessons):
    out = [f"{GROUP} · {DAYS[date.weekday()]} {date:%d.%m}"]
    if not lessons:
        out.append("Пар нет")
    for num, body in lessons.items():
        time = bell(date, num, body)
        name, *rest = body.split("\n")
        out.append(f"{num}. {name}  {time}".rstrip())
        if rest:
            out.append("    " + ", ".join(rest))
    return "\n".join(out)


def is_over(date, lessons, now):
    if not lessons:
        return False
    time = bell(date, max(lessons), lessons[max(lessons)])
    # если время последней пары неизвестно, переключаемся в 18:00
    end = time.split("-")[-1] if time else "18:00"
    return f"{now:%H:%M}" >= end.zfill(5)


def main():
    s = requests.Session()
    s.headers["User-Agent"] = "Mozilla/5.0 (schedule widget)"
    page = s.get(PAGE, timeout=30)
    page.raise_for_status()
    page.encoding = page.apparent_encoding
    links = find_links(page.text)
    now = dt.datetime.now(ZoneInfo("Asia/Yekaterinburg"))
    if not links:
        sys.exit("на странице не найдено ни одной ссылки")
    # один день: сегодняшний, пока не кончились пары, потом следующий
    text = "Новое расписание ещё не выложено"
    for d in sorted(d for d in links if d >= now.date()):
        pdf = s.get(links[d], timeout=60)
        pdf.raise_for_status()
        lessons = parse_pdf(pdf.content)
        if d == now.date() and is_over(d, lessons, now):
            continue
        text = format_day(d, lessons)
        break
    with open("pairs.txt", "w", encoding="utf-8") as f:
        f.write(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
