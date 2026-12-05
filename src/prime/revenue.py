"""Выручка за неделю из PostgreSQL и ClickHouse и сверка двух баз.

Все границы считаются по UTC и передаются параметрами SQL:
от полуночи первого дня включительно до полуночи следующего за последним
днём исключительно.
"""

import os
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

import clickhouse_connect
import psycopg
from dotenv import find_dotenv, load_dotenv

BASE_DAY = date(2025, 4, 7)
CURRENCIES = ("USD", "CNY", "JPY")
DAYS = 7
FIELDS = ("attempts", "successful", "revenue_kopecks")


@dataclass(frozen=True)
class DayRevenue:
    day: date
    attempts: int = 0
    successful: int = 0
    revenue_kopecks: int = 0


def variant_week(variant: int) -> tuple[date, date, str]:
    """Первый день, последний день и валюта варианта."""
    first = BASE_DAY + timedelta(days=variant - 1)
    return first, first + timedelta(days=DAYS - 1), CURRENCIES[(variant - 1) % 3]


def _bounds(first_day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(first_day, time.min, tzinfo=timezone.utc)
    return start, start + timedelta(days=DAYS)


def _fill(first_day: date, rows) -> list[DayRevenue]:
    """Ровно семь строк по порядку; день без платежей — нули."""
    found = {r[0]: DayRevenue(r[0], int(r[1]), int(r[2]), int(r[3])) for r in rows}
    days = (first_day + timedelta(days=i) for i in range(DAYS))
    return [found.get(d, DayRevenue(d)) for d in days]


def _env(name: str) -> str:
    load_dotenv(find_dotenv(usecwd=True))
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Не задана переменная {name}. См. .env.example")
    return value


def pg_connect() -> psycopg.Connection:
    dsn = _env("PRIME_DSN").replace("postgresql+psycopg://", "postgresql://")
    return psycopg.connect(dsn, connect_timeout=10)


def ch_connect():
    return clickhouse_connect.get_client(
        host=_env("CH_HOST"),
        port=int(_env("CH_PORT")),
        username=_env("CH_USER"),
        password=_env("CH_PASSWORD"),
        database=_env("CH_DATABASE"),
        secure=_env("CH_SECURE").lower() in ("1", "true", "yes"),
        connect_timeout=10,
    )


PG_SQL = """
SELECT (paid_at AT TIME ZONE 'UTC')::date AS day,
       count(*),
       count(*) FILTER (WHERE status = 'success'),
       round(coalesce(sum(amount) FILTER (WHERE status = 'success'), 0) * 100)::bigint
FROM prime.payments
WHERE paid_at >= %(start)s AND paid_at < %(end)s
GROUP BY 1
ORDER BY 1
"""

CH_SQL = """
SELECT toDate(paid_at, 'UTC') AS day,
       count(),
       countIf(status = 'success'),
       toInt64(round(sumIf(amount, status = 'success') * 100))
FROM prime.payments
WHERE paid_at >= toDateTime({start:String}, 'UTC')
  AND paid_at <  toDateTime({end:String}, 'UTC')
GROUP BY day
ORDER BY day
"""


def revenue_pg(conn: psycopg.Connection, first_day: date) -> list[DayRevenue]:
    start, end = _bounds(first_day)
    rows = conn.execute(PG_SQL, {"start": start, "end": end}).fetchall()
    return _fill(first_day, rows)


def revenue_ch(client, first_day: date) -> list[DayRevenue]:
    start, end = _bounds(first_day)
    fmt = "%Y-%m-%d %H:%M:%S"
    rows = client.query(
        CH_SQL, parameters={"start": start.strftime(fmt), "end": end.strftime(fmt)}
    ).result_rows
    return _fill(first_day, rows)


def compare(pg: list[DayRevenue], ch: list[DayRevenue]) -> None:
    """Сверить показатели по каждой дате; при расхождении — ошибка с датой."""
    for a, b in zip(pg, ch, strict=True):
        if a.day != b.day:
            raise ValueError(f"Разные даты: PostgreSQL {a.day}, ClickHouse {b.day}")
        for f in FIELDS:
            if getattr(a, f) != getattr(b, f):
                raise ValueError(
                    f"Расхождение за {a.day}, {f}: "
                    f"PostgreSQL={getattr(a, f)}, ClickHouse={getattr(b, f)}"
                )


def main(variant: int) -> None:
    first, last, currency = variant_week(variant)
    print(f"Вариант {variant}: {first} – {last}, {currency}")
    with pg_connect() as conn:
        pg = revenue_pg(conn, first)
    ch = revenue_ch(ch_connect(), first)
    print(f"{'day':<12}{'attempts':>9}{'successful':>11}{'revenue_kopecks':>17}")
    for r in pg:
        print(f"{r.day!s:<12}{r.attempts:>9}{r.successful:>11}{r.revenue_kopecks:>17}")
    compare(pg, ch)
    print("PostgreSQL и ClickHouse совпали по всем семи дням.")


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--variant", type=int, required=True)
    main(p.parse_args().variant)
