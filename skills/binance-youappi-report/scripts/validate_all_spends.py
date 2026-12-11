#!/usr/bin/env python3
"""Validate and summarize a FeedMob Admin All Spends CSV export."""

import argparse
import csv
import json
import re
import sys
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path

from country_utils import extract_country, ordered_countries

EXPECTED_HEADERS = [
    "Spend Date", "Client", "Vendor", "Campaign", "Click URL", "Gross Spend",
    "Net Spend", "Margin", "Data Source", "Event Source",
]


def money(value, path, row_number, field):
    try:
        return Decimal(str(value).replace(",", "").replace("$", ""))
    except InvalidOperation as exc:
        raise ValueError(f"{path}:{row_number}: invalid {field} {value!r}") from exc


def validate(path, start, end, client_id, vendor_id, client_name, vendor_name):
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames != EXPECTED_HEADERS:
            raise ValueError(f"unexpected All Spends headers: {reader.fieldnames}")
        rows = list(reader)
    if not rows:
        raise ValueError("All Spends export has no rows")

    by_click_url = defaultdict(lambda: {
        "campaign": None,
        "feedmob_net_spend": Decimal("0"),
        "feedmob_gross_spend": Decimal("0"),
        "data_sources": set(),
        "event_sources": set(),
    })
    dates = set()
    countries = set()
    for row_number, row in enumerate(rows, start=2):
        if row["Client"] != client_name or row["Vendor"] != vendor_name:
            raise ValueError(
                f"{path}:{row_number}: expected {client_name}/{vendor_name}, "
                f"got {row['Client']}/{row['Vendor']}"
            )
        date = row["Spend Date"]
        if not start <= date <= end:
            raise ValueError(f"{path}:{row_number}: spend date {date} is outside {start} to {end}")
        campaign = row["Campaign"].strip()
        click_url_id = row["Click URL"].strip()
        if not campaign or not re.fullmatch(r"\d+", click_url_id):
            raise ValueError(f"{path}:{row_number}: blank campaign or invalid Click URL ID")
        country = extract_country(campaign)
        dates.add(date)
        countries.add(country)
        item = by_click_url[click_url_id]
        if item["campaign"] not in (None, campaign):
            raise ValueError(f"Click URL {click_url_id} has multiple campaigns in All Spends")
        item["campaign"] = campaign
        item["feedmob_net_spend"] += money(row["Net Spend"], path, row_number, "Net Spend")
        item["feedmob_gross_spend"] += money(row["Gross Spend"], path, row_number, "Gross Spend")
        item["data_sources"].add(row["Data Source"])
        item["event_sources"].add(row["Event Source"])

    items = []
    for click_url_id, item in sorted(by_click_url.items(), key=lambda pair: int(pair[0])):
        items.append({
            "click_url_id": click_url_id,
            "campaign": item["campaign"],
            "feedmob_net_spend": str(item["feedmob_net_spend"]),
            "feedmob_gross_spend": str(item["feedmob_gross_spend"]),
            "data_sources": sorted(item["data_sources"]),
            "event_sources": sorted(item["event_sources"]),
        })

    return {
        "status": "passed",
        "source_kind": "feedmob_admin_all_spends",
        "source": str(path),
        "filters": {
            "client_id": client_id,
            "vendor_id": vendor_id,
            "client_name": client_name,
            "vendor_name": vendor_name,
            "start": start,
            "end": end,
        },
        "period": {"start": start, "end": end},
        "client_id": client_id,
        "vendor_id": vendor_id,
        "row_count": len(rows),
        "spend_dates": sorted(dates),
        "countries": ordered_countries(countries),
        "feedmob_net_spend_total": str(sum((Decimal(item["feedmob_net_spend"]) for item in items), Decimal("0"))),
        "feedmob_gross_spend_total": str(sum((Decimal(item["feedmob_gross_spend"]) for item in items), Decimal("0"))),
        "by_click_url": items,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--client-id", type=int, required=True)
    parser.add_argument("--vendor-id", type=int, required=True)
    parser.add_argument("--client-name", default="Binance")
    parser.add_argument("--vendor-name", default="YouAppi")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    audit = validate(
        args.csv, args.start, args.end, args.client_id, args.vendor_id,
        args.client_name, args.vendor_name,
    )
    rendered = json.dumps(audit, indent=2)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(rendered + "\n")
    print(rendered)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, csv.Error) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
