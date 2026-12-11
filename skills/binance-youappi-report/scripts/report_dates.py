#!/usr/bin/env python3
"""Calculate deterministic Binance<>Youappi weekly or monthly report periods."""

import argparse
import json
from datetime import date, datetime, timedelta


def iso_date(value: str) -> date:
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as exc:
        raise argparse.ArgumentTypeError("date must use YYYY-MM-DD") from exc


def weekly(as_of: date) -> dict:
    if as_of.weekday() != 6:
        raise ValueError(
            f"weekly --as-of must be a Pacific Sunday (YYYY-MM-DD), got {as_of.isoformat()} ({as_of.strftime('%A')})"
        )
    partial_end = as_of - timedelta(days=1)
    partial_start = partial_end - timedelta(days=6)
    completed_end = partial_start - timedelta(days=1)
    completed_start = completed_end - timedelta(days=6)
    return {
        "type": "weekly",
        "as_of": as_of.isoformat(),
        "completed": {"start": completed_start.isoformat(), "end": completed_end.isoformat()},
        "partial": {"start": partial_start.isoformat(), "end": partial_end.isoformat()},
        "filenames": [
            f"ROAS_Report_{completed_start.isoformat()}_{completed_end.isoformat()}.xlsx",
            f"ROAS_Report_{partial_start.isoformat()}_{partial_end.isoformat()}.partial.data.xlsx",
        ],
    }


def monthly(as_of: date) -> dict:
    month_end = as_of.replace(day=1) - timedelta(days=1)
    month_start = month_end.replace(day=1)
    return {
        "type": "monthly",
        "as_of": as_of.isoformat(),
        "completed": {"start": month_start.isoformat(), "end": month_end.isoformat()},
        "filenames": [f"ROAS_Report_{month_start.isoformat()}_{month_end.isoformat()}.xlsx"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report_type", choices=("weekly", "monthly"))
    parser.add_argument(
        "--as-of",
        type=iso_date,
        default=None,
        help="Run date (YYYY-MM-DD); required Pacific Sunday for weekly, defaults to today for monthly",
    )
    args = parser.parse_args()
    if args.report_type == "weekly":
        if args.as_of is None:
            parser.error("weekly requires an explicit --as-of YYYY-MM-DD (intended Pacific Sunday)")
        try:
            result = weekly(args.as_of)
        except ValueError as exc:
            parser.error(str(exc))
    else:
        result = monthly(args.as_of or date.today())
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
