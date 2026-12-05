"""Командная строка prime-monitor.

    prime-monitor report    --variant N   недельный отчёт: рубли, курс ЦБ, сверка баз
    prime-monitor benchmark --variant N   замер PostgreSQL и ClickHouse
"""

import argparse
import logging

from prime import benchmark, report


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(prog="prime-monitor", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name, module, text in (
        ("report", report, "недельный отчёт по платежам и курсам ЦБ"),
        ("benchmark", benchmark, "сравнить PostgreSQL и ClickHouse по времени и памяти"),
    ):
        p = sub.add_parser(name, help=text, description=text)
        module.add_args(p)
        p.set_defaults(func=module.run)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
