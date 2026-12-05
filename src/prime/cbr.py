"""Курсы Банка России: загрузка с повторами и локальное хранилище SQLite.

Ключ записи — день запроса и валюта. Рядом хранится дата курса из атрибута
`Date` (в воскресенье ЦБ отдаёт субботний курс).
"""

import logging
import sqlite3
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import requests

URL = "https://www.cbr.ru/scripts/XML_daily.asp"
TIMEOUT = 10  # секунд на один запрос
ATTEMPTS = 3  # на дату, включая первую
PAUSE = 1.0  # секунд перед второй попыткой, перед третьей — вдвое больше

log = logging.getLogger("prime.cbr")


@dataclass(frozen=True)
class Rate:
    request_day: date
    currency: str
    rate_date: date
    rub_per_unit: Decimal


class RateUnavailable(Exception):
    """Курс получить не удалось; текст — причина для отчёта."""


def parse_rate(xml: bytes, request_day: date, currency: str) -> Rate:
    """Достать курс одной единицы валюты из XML ЦБ."""
    try:
        root = ET.fromstring(xml)
        rate_date = datetime.strptime(root.attrib["Date"], "%d.%m.%Y").date()
        for v in root.iter("Valute"):
            if v.findtext("CharCode") == currency:
                unit = v.findtext("VunitRate")
                if unit:
                    value = Decimal(unit.replace(",", "."))
                else:
                    value = Decimal(v.findtext("Value").replace(",", ".")) / Decimal(
                        v.findtext("Nominal")
                    )
                return Rate(request_day, currency, rate_date, value)
    except (ET.ParseError, KeyError, ValueError, AttributeError, ArithmeticError) as e:
        raise RateUnavailable(f"некорректный ответ ЦБ: {e!r}") from e
    raise RateUnavailable(f"в ответе ЦБ нет валюты {currency}")


def fetch_rate(
    request_day: date,
    currency: str,
    session: requests.Session | None = None,
    sleep=time.sleep,
) -> Rate:
    """Запросить курс на день. Повторы — только там, где они могут помочь.

    Тайм-аут, обрыв связи, 429 и 5xx: до ATTEMPTS попыток с паузой.
    403 и прочие ответы с ошибкой: один запрос, повтор ничего не изменит.
    """
    http = session or requests
    params = {"date_req": request_day.strftime("%d/%m/%Y")}
    reason = ""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            resp = http.get(URL, params=params, timeout=TIMEOUT)
        except (requests.Timeout, requests.ConnectionError) as e:
            reason = f"сеть: {type(e).__name__}"
        else:
            code = resp.status_code
            if code == 200:
                return parse_rate(resp.content, request_day, currency)
            reason = f"HTTP {code}"
            if code != 429 and code < 500:
                log.warning("курс %s за %s: %s, повтор бесполезен", currency, request_day, reason)
                raise RateUnavailable(reason)
        log.warning(
            "курс %s за %s: %s (попытка %d из %d)", currency, request_day, reason, attempt, ATTEMPTS
        )
        if attempt < ATTEMPTS:
            sleep(PAUSE * 2 ** (attempt - 1))
    raise RateUnavailable(f"{reason}, {ATTEMPTS} попытки исчерпаны")


class RateStore:
    """Локальная база курсов (SQLite)."""

    def __init__(self, path: str | Path):
        self.db = sqlite3.connect(path)
        self.db.execute(
            """CREATE TABLE IF NOT EXISTS rates (
                   request_day TEXT NOT NULL,
                   currency TEXT NOT NULL,
                   rate_date TEXT NOT NULL,
                   rub_per_unit TEXT NOT NULL,
                   PRIMARY KEY (request_day, currency))"""
        )

    def get(self, request_day: date, currency: str) -> Rate | None:
        row = self.db.execute(
            "SELECT rate_date, rub_per_unit FROM rates WHERE request_day=? AND currency=?",
            (request_day.isoformat(), currency),
        ).fetchone()
        if row is None:
            return None
        return Rate(request_day, currency, date.fromisoformat(row[0]), Decimal(row[1]))

    def save(self, r: Rate) -> None:
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO rates VALUES (?, ?, ?, ?)",
                (r.request_day.isoformat(), r.currency, r.rate_date.isoformat(), str(r.rub_per_unit)),
            )

    def count(self) -> int:
        return self.db.execute("SELECT count(*) FROM rates").fetchone()[0]


def load_rates(
    days: list[date],
    currency: str,
    store: RateStore,
    session: requests.Session | None = None,
    sleep=time.sleep,
) -> dict[date, Rate | str]:
    """Курс на каждый день: из базы, а недостающие — с сайта ЦБ.

    Значение — Rate или строка с причиной, если курс получить не удалось.
    """
    result: dict[date, Rate | str] = {}
    for day in days:
        rate = store.get(day, currency)
        if rate is None:
            try:
                rate = fetch_rate(day, currency, session, sleep)
            except RateUnavailable as e:
                result[day] = str(e)
                continue
            store.save(rate)
        result[day] = rate
    return result
