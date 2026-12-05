"""Четыре проверки курса ЦБ из ДЗ-4 на варианте 15 (21–27 апреля 2025, JPY)."""

from collections import Counter
from datetime import date, timedelta
from decimal import Decimal

import pytest
import requests_mock

from prime.cbr import URL, RateStore
from prime.report import build_report
from prime.revenue import DayRevenue

FIRST = date(2025, 4, 21)
DAYS = [FIRST + timedelta(days=i) for i in range(7)]
BAD = date(2025, 4, 24)
ROWS = [DayRevenue(d, 10, 9, 100_000 + i) for i, d in enumerate(DAYS)]


def xml_for(day: date) -> str:
    # воскресенье: ЦБ отдаёт курс субботы
    d = day - timedelta(days=1) if day.weekday() == 6 else day
    return (
        f'<?xml version="1.0" encoding="windows-1251"?>'
        f'<ValCurs Date="{d:%d.%m.%Y}" name="x"><Valute ID="R01820"><CharCode>JPY</CharCode>'
        f"<Nominal>100</Nominal><Value>57,8006</Value><VunitRate>0,578006</VunitRate>"
        f"</Valute></ValCurs>"
    )


class FakeCBR:
    """Ответы ЦБ; считает запросы по дням. bad_status — код для дня BAD."""

    def __init__(self, bad_status=None):
        self.bad_status = bad_status
        self.calls = Counter()

    def __call__(self, request, context):
        d = date(*map(int, reversed(request.qs["date_req"][0].split("/"))))
        self.calls[d] += 1
        if d == BAD and self.bad_status:
            context.status_code = self.bad_status
            return ""
        return xml_for(d)


def run(store, fake):
    with requests_mock.Mocker() as api:
        api.get(URL, text=fake)
        return build_report(ROWS, "JPY", store, sleep=lambda s: None)


@pytest.fixture
def store(tmp_path):
    return RateStore(tmp_path / "rates.sqlite3")


def test_503_then_fix_then_rerun(store):
    # 1. пустая база, 503: три попытки, один пропуск, рубли за все 7 дней
    fake = FakeCBR(bad_status=503)
    report = run(store, fake)
    assert fake.calls[BAD] == 3
    assert [r.revenue_kopecks for r in report] == [r.revenue_kopecks for r in ROWS]
    missing = [r for r in report if r.revenue_currency is None]
    assert [r.day for r in missing] == [BAD] and "503" in missing[0].note
    assert store.count() == 6

    # 2. ЦБ ответил: запрошен только пропущенный день, появилась валютная сумма
    fake = FakeCBR()
    report = run(store, fake)
    assert fake.calls == Counter({BAD: 1})
    assert all(r.revenue_currency is not None for r in report)
    assert store.count() == 7

    # 3. повторный запуск: ноль запросов, отчёт и число записей прежние
    fake = FakeCBR()
    assert run(store, fake) == report
    assert sum(fake.calls.values()) == 0 and store.count() == 7


def test_403_single_request(store):
    fake = FakeCBR(bad_status=403)
    report = run(store, fake)
    assert fake.calls[BAD] == 1
    assert [r.revenue_kopecks for r in report] == [r.revenue_kopecks for r in ROWS]
    assert "403" in next(r for r in report if r.day == BAD).note


def test_sunday_uses_saturday_rate_and_unit_price(store):
    report = run(store, FakeCBR())
    sunday = report[-1]
    assert sunday.day == date(2025, 4, 27) and sunday.rate_date == date(2025, 4, 26)
    assert sunday.rub_per_unit == Decimal("0.578006")
    assert sunday.revenue_currency == (Decimal(sunday.revenue_kopecks) / 100 / Decimal("0.578006")).quantize(Decimal("0.01"))
