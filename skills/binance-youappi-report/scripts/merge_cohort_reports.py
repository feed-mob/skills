#!/usr/bin/env python3
"""Merge Binance<>Youappi iOS and Android AppsFlyer cohort CSV exports."""

import argparse
import csv
import json
import re
import sys
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path

from country_utils import country_sort_key, extract_country

OUTPUT_REVENUE = {day: f"D{day} Rev ($)*" for day in range(1, 8)}


def normalized(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


def find_column(headers, *names):
    lookup = {normalized(header): header for header in headers}
    for name in names:
        if normalized(name) in lookup:
            return lookup[normalized(name)]
    return None


def revenue_column(headers, day):
    aliases = (
        f"revenue - sum - day {day}",
        f"revenue - sum - day {day} - partial",
        f"revenue sum day {day}",
        f"revenue sum day {day} partial",
        f"d{day} rev ($)*",
        f"d{day} rev",
    )
    return find_column(headers, *aliases)


def decimal_value(raw, source, row_number, column):
    value = (raw or "").strip().replace(",", "").replace("$", "")
    if not value:
        return Decimal("0")
    try:
        return Decimal(value)
    except InvalidOperation as exc:
        raise ValueError(f"{source}:{row_number}: invalid number {raw!r} in {column}") from exc


def read_source(path):
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        headers = reader.fieldnames or []
        media_col = find_column(headers, "Media Source")
        campaign_col = find_column(headers, "Campaign")
        users_col = find_column(headers, "Users")
        revenue_cols = {day: revenue_column(headers, day) for day in range(1, 8)}
        missing = []
        if not media_col:
            missing.append("Media Source")
        if not campaign_col:
            missing.append("Campaign")
        if not users_col:
            missing.append("Users")
        missing.extend(f"revenue day {day}" for day, column in revenue_cols.items() if not column)
        if missing:
            raise ValueError(f"{path}: missing required columns: {', '.join(missing)}; found {headers}")

        rows = []
        for row_number, row in enumerate(reader, start=2):
            media = (row.get(media_col) or "").strip()
            campaign = (row.get(campaign_col) or "").strip()
            if not media or not campaign:
                raise ValueError(f"{path}:{row_number}: blank Media Source or Campaign")
            rows.append({
                "key": (media, campaign),
                "country": extract_country(campaign),
                "users": decimal_value(row.get(users_col), path, row_number, users_col),
                "revenue": {
                    day: decimal_value(row.get(column), path, row_number, column)
                    for day, column in revenue_cols.items()
                },
            })
        if not rows:
            raise ValueError(f"{path}: export contains no data rows")
        return rows


def display_number(value):
    if value == value.to_integral():
        return str(value.quantize(Decimal("1")))
    return format(value.normalize(), "f")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ios", required=True, type=Path, help="iOS AppsFlyer CSV")
    parser.add_argument("--android", required=True, type=Path, help="Android AppsFlyer CSV")
    parser.add_argument("--output", required=True, type=Path, help="Merged output CSV")
    args = parser.parse_args()

    source_rows = read_source(args.ios) + read_source(args.android)
    merged = defaultdict(lambda: {"users": Decimal("0"), "revenue": {day: Decimal("0") for day in range(1, 8)}, "country": None})
    source_users = Decimal("0")
    source_revenue = {day: Decimal("0") for day in range(1, 8)}

    for row in source_rows:
        item = merged[row["key"]]
        if item["country"] not in (None, row["country"]):
            raise ValueError(f"country conflict for {row['key']}: {item['country']} vs {row['country']}")
        item["country"] = row["country"]
        item["users"] += row["users"]
        source_users += row["users"]
        for day in range(1, 8):
            item["revenue"][day] += row["revenue"][day]
            source_revenue[day] += row["revenue"][day]

    merged_users = sum((item["users"] for item in merged.values()), Decimal("0"))
    merged_revenue = {
        day: sum((item["revenue"][day] for item in merged.values()), Decimal("0"))
        for day in range(1, 8)
    }
    if source_users != merged_users or source_revenue != merged_revenue:
        raise RuntimeError("conservation check failed; output was not written")

    ordered = sorted(merged.items(), key=lambda pair: (country_sort_key(pair[1]["country"]), pair[0][0], pair[0][1]))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    headers = ["Media Source", "Campaign", "Country", "Users"] + list(OUTPUT_REVENUE.values())
    with args.output.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=headers)
        writer.writeheader()
        for (media, campaign), item in ordered:
            output = {
                "Media Source": media,
                "Campaign": campaign,
                "Country": item["country"],
                "Users": display_number(item["users"]),
            }
            output.update({OUTPUT_REVENUE[day]: display_number(item["revenue"][day]) for day in range(1, 8)})
            writer.writerow(output)

    audit = {
        "status": "passed",
        "source_rows": len(source_rows),
        "merged_rows": len(merged),
        "users_total": display_number(merged_users),
        "revenue_totals": {f"D{day}": display_number(merged_revenue[day]) for day in range(1, 8)},
        "output": str(args.output),
    }
    print(json.dumps(audit, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
