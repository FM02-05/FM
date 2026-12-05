"""Замер времени и пика памяти недельного запроса в PostgreSQL и ClickHouse.

Каждая база замеряется в отдельном процессе Python: так драйвер первой базы
не влияет на пик памяти второй. Без --db запускаются оба процесса по очереди.
"""

import json
import statistics
import subprocess
import sys
import time

from prime import revenue

REPEATS = 5


def peak_mib() -> float:
    """Пик резидентной памяти текущего процесса за всё время его работы, МиБ."""
    if sys.platform == "win32":
        import psutil

        return psutil.Process().memory_info().peak_wset / 2**20

    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / (2**20 if sys.platform == "darwin" else 2**10)


def measure(db: str, variant: int, repeats: int) -> dict:
    """Один процесс: соединение, прогрев, повторы, пик памяти."""
    first, _, _ = revenue.variant_week(variant)
    start, end = revenue._bounds(first)
    fmt = "%Y-%m-%d %H:%M:%S"

    if db == "postgresql":
        conn = revenue.pg_connect()
        params = {"start": start, "end": end}

        def run():
            return conn.execute(revenue.PG_SQL, params).fetchall()

        def warmup():
            conn.execute("SELECT 1").fetchall()
    else:
        client = revenue.ch_connect()
        params = {"start": start.strftime(fmt), "end": end.strftime(fmt)}

        def run():
            return client.query(revenue.CH_SQL, parameters=params).result_rows

        def warmup():
            client.query("SELECT 1").result_rows

    warmup()
    times = []
    for _ in range(repeats):
        t0 = time.perf_counter()  # от отправки SQL до получения всех строк
        rows = run()
        times.append((time.perf_counter() - t0) * 1000)
    return {
        "db": db,
        "rows": len(rows),
        "times_ms": [round(t, 1) for t in times],
        "median_ms": round(statistics.median(times), 1),
        "peak_mib": round(peak_mib(), 1),
    }


def add_args(p) -> None:
    p.add_argument("--variant", type=int, required=True, help="номер варианта")
    p.add_argument("--repeats", type=int, default=REPEATS, help="число повторов")
    p.add_argument("--db", choices=["postgresql", "clickhouse"],
                   help="замерить одну базу; без флага — обе, каждая в своём процессе")
    p.add_argument("--json", action="store_true", help="вывод одной строкой JSON")


def run(a) -> int:
    if a.db:
        res = measure(a.db, a.variant, a.repeats)
        print(json.dumps(res) if a.json else res)
        return 0

    print(f"Вариант {a.variant}, повторов: {a.repeats}")
    print(f"{'Хранилище':<12}{'Повторы, мс':<42}{'Медиана, мс':>12}{'Пик памяти, МиБ':>17}")
    for db in ("postgresql", "clickhouse"):
        out = subprocess.run(
            [sys.executable, "-m", "prime", "benchmark", "--variant", str(a.variant),
             "--repeats", str(a.repeats), "--db", db, "--json"],
            capture_output=True, text=True,
        )
        if out.returncode:
            print(f"Замер {db} не удался:\n{out.stderr[-1500:]}", file=sys.stderr)
            return 1
        r = json.loads(out.stdout)
        print(f"{db:<12}{', '.join(map(str, r['times_ms'])):<42}"
              f"{r['median_ms']:>12}{r['peak_mib']:>17}")
    return 0
