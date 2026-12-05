"""Недельный отчёт: рублёвая выручка из базы плюс валютная сумма по курсу ЦБ."""

import logging
import sys
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from prime import revenue
from prime.cbr import Rate, RateStore, load_rates

log = logging.getLogger("prime.report")


@dataclass(frozen=True)
class ReportRow:
    day: date
    attempts: int
    successful: int
    revenue_kopecks: int
    currency: str
    rate_date: date | None
    rub_per_unit: Decimal | None
    revenue_currency: Decimal | None
    note: str  # пусто, если курс есть, иначе причина пропуска


def build_report(rows, currency: str, store: RateStore, session=None, sleep=None):
    """К строкам выручки добавить курс ЦБ. Рубли показываются всегда."""
    kwargs = {"session": session}
    if sleep is not None:
        kwargs["sleep"] = sleep
    rates = load_rates([r.day for r in rows], currency, store, **kwargs)
    out = []
    for r in rows:
        rate = rates[r.day]
        if isinstance(rate, Rate):
            amount = (Decimal(r.revenue_kopecks) / 100 / rate.rub_per_unit).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            out.append(ReportRow(r.day, r.attempts, r.successful, r.revenue_kopecks,
                                 currency, rate.rate_date, rate.rub_per_unit, amount, ""))
        else:
            out.append(ReportRow(r.day, r.attempts, r.successful, r.revenue_kopecks,
                                 currency, None, None, None, f"курс недоступен: {rate}"))
    return out


def format_report(report: list[ReportRow]) -> str:
    head = (f"{'day':<11}{'attempts':>9}{'success':>8}{'kopecks':>12}  "
            f"{'cur':<4}{'rate_date':<11}{'rub/unit':>10}{'revenue_cur':>14}  note")
    lines = [head]
    for r in report:
        lines.append(
            f"{r.day!s:<11}{r.attempts:>9}{r.successful:>8}{r.revenue_kopecks:>12}  "
            f"{r.currency:<4}{(str(r.rate_date) if r.rate_date else '-'):<11}"
            f"{(str(r.rub_per_unit) if r.rub_per_unit else '-'):>10}"
            f"{(str(r.revenue_currency) if r.revenue_currency is not None else '-'):>14}  {r.note}"
        )
    return "\n".join(lines)


def add_args(p) -> None:
    p.add_argument("--variant", type=int, required=True, help="номер варианта")
    p.add_argument("--db", default="rates.sqlite3", help="файл локальной базы курсов")


def _log_failure(name: str, e: Exception) -> None:
    # пароль в текст ошибки не попадает: строки подключения мы не печатаем
    log.error("%s недоступна: %s: %s", name, type(e).__name__, e)


def run(args) -> int:
    first, last, currency = revenue.variant_week(args.variant)
    print(f"Вариант {args.variant}: {first} – {last}, {currency}")

    pg = ch = None
    try:
        with revenue.pg_connect() as conn:
            pg = revenue.revenue_pg(conn, first)
    except Exception as e:
        _log_failure("PostgreSQL", e)
    try:
        ch = revenue.revenue_ch(revenue.ch_connect(), first)
    except Exception as e:
        _log_failure("ClickHouse", e)
    if pg is None and ch is None:
        print("Обе базы недоступны, отчёт построить нельзя.", file=sys.stderr)
        return 1
    if pg is not None and ch is not None:
        try:
            revenue.compare(pg, ch)
        except ValueError as e:
            print(f"Сверка остановлена: {e}", file=sys.stderr)
            return 1
        print("Сверка PostgreSQL и ClickHouse: все семь дней совпали.")
    else:
        print("Сверка пропущена: одна из баз недоступна (см. журнал).")

    store = RateStore(args.db)
    print(format_report(build_report(pg or ch, currency, store)))
    print(f"Записей в базе курсов: {store.count()}")
    return 0
