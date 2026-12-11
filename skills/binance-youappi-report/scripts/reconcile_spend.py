#!/usr/bin/env python3
"""Reconcile FeedMob Admin All Spends Net Spend with Client Reports Spend ($)."""

import argparse
import json
import re
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

from openpyxl import load_workbook

from country_utils import extract_country


def money(value):
    try:
        return Decimal(str(value or 0).replace(",", "").replace("$", ""))
    except InvalidOperation as exc:
        raise ValueError(f"invalid spend value: {value!r}") from exc


def fmt_money(value):
    return f"{Decimal(str(value or 0)):.2f}"


def extract_client_reports_spend(path):
    workbook = load_workbook(path, data_only=True)
    sheet = workbook.active
    header_row = None
    for row in range(1, min(sheet.max_row, 20) + 1):
        if sheet.cell(row, 1).value == "Media Source" and sheet.cell(row, 12).value == "Spend ($)":
            header_row = row
            break
    if header_row is None:
        raise ValueError(f"{path}: Client Reports template missing expected header row with Spend ($)")

    total_row = None
    for row in range(header_row + 1, sheet.max_row + 1):
        if sheet.cell(row, 1).value == "TOTAL":
            total_row = row
            break
    if total_row is None:
        raise ValueError(f"{path}: Client Reports template missing TOTAL row")

    by_country = {}
    rows = []
    summed_spend = Decimal("0")
    for row in range(header_row + 1, total_row):
        campaign = str(sheet.cell(row, 2).value or "").strip()
        spend_raw = sheet.cell(row, 12).value
        if spend_raw is None:
            raise ValueError(f"{path}:{row}: missing Spend ($) value")
        spend_val = money(spend_raw)
        country = extract_country(campaign)
        by_country[country] = by_country.get(country, Decimal("0")) + spend_val
        summed_spend += spend_val
        rows.append({
            "campaign": campaign,
            "country": country,
            "spend": str(spend_val),
        })

    total_cell_raw = sheet.cell(total_row, 12).value
    if total_cell_raw is not None:
        try:
            total_cell_val = money(total_cell_raw)
            if abs(total_cell_val - summed_spend) > Decimal("0.05"):
                raise ValueError(
                    f"{path}: TOTAL row Spend ({total_cell_val}) differs from row sum ({summed_spend})"
                )
        except InvalidOperation:
            pass

    return {
        "total_spend": summed_spend,
        "by_country": by_country,
        "rows": rows,
        "header_row": header_row,
        "total_row": total_row,
    }


def reconcile_client_reports(client_reports_data, all_spends_audit, tolerance=Decimal("0.01"), client_report_path=None):
    if all_spends_audit.get("status") != "passed" or all_spends_audit.get("source_kind") != "feedmob_admin_all_spends":
        raise ValueError("All Spends audit must be passing")

    feedmob_total = money(all_spends_audit.get("feedmob_net_spend_total"))
    client_reports_total = client_reports_data["total_spend"]
    difference = client_reports_total - feedmob_total

    all_spends_by_country = {}
    items = all_spends_audit.get("by_click_url", [])
    if isinstance(items, dict):
        items = [{"click_url_id": identifier, **item} for identifier, item in items.items()]
    for item in items:
        campaign = str(item.get("campaign", ""))
        country = extract_country(campaign)
        all_spends_by_country[country] = all_spends_by_country.get(country, Decimal("0")) + money(item.get("feedmob_net_spend"))

    cr_by_country = client_reports_data["by_country"]
    all_countries = sorted(set(cr_by_country) | set(all_spends_by_country))

    country_diffs = {}
    country_mismatches = []
    for country in all_countries:
        cr_s = cr_by_country.get(country, Decimal("0"))
        fm_s = all_spends_by_country.get(country, Decimal("0"))
        c_diff = cr_s - fm_s
        country_diffs[country] = {
            "client_reports_spend": str(cr_s),
            "all_spends_net_spend": str(fm_s),
            "difference": str(c_diff),
        }
        if abs(c_diff) > tolerance:
            country_mismatches.append(country)

    is_passed = abs(difference) <= tolerance and len(country_mismatches) == 0

    return {
        "status": "passed" if is_passed else "mismatch",
        "client_reports_source": str(client_report_path) if client_report_path else "client_reports_workbook",
        "feedmob_source": "feedmob_admin_all_spends",
        "client_reports_spend_total": fmt_money(client_reports_total),
        "feedmob_net_spend_total": fmt_money(feedmob_total),
        "total_difference": fmt_money(difference),
        "tolerance": str(tolerance),
        "client_reports_row_count": len(client_reports_data["rows"]),
        "all_spends_audit": all_spends_audit.get("source"),
        "by_country": {
            k: {
                "client_reports_spend": fmt_money(v["client_reports_spend"]),
                "all_spends_net_spend": fmt_money(v["all_spends_net_spend"]),
                "difference": fmt_money(v["difference"]),
            }
            for k, v in country_diffs.items()
        },
    }


# Legacy helper functions preserved for backward compatibility
def records_from_payload(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("records", "data", "results", "youappi_reports"):
            if isinstance(payload.get(key), list):
                return payload[key]
        content = payload.get("content")
        if isinstance(content, list):
            for item in content:
                text = item.get("text", "") if isinstance(item, dict) else ""
                match = re.search(r"```json\s*(.*?)\s*```", text, re.DOTALL)
                if match:
                    return records_from_payload(json.loads(match.group(1)))
    raise ValueError("YouAppi response does not contain a record list")


def first(record, *keys):
    for key in keys:
        if record.get(key) not in (None, ""):
            return record[key]
    return None


def campaign_name(record):
    click_url = record.get("click_url") if isinstance(record.get("click_url"), dict) else {}
    return str(
        first(record, "youappi_campaign_name", "campaign", "campaign_name", "click_url_name")
        or first(click_url, "campaign", "name", "id")
        or "UNKNOWN"
    )


def is_binance_youappi(record, client_id, vendor_id):
    campaign = campaign_name(record)
    record_client = first(record, "client_id")
    record_vendor = first(record, "vendor_id", "partner_id")
    vendor_name = first(record, "vendor_name", "partner_name", "partner")
    client_matches = str(record_client) == str(client_id) if record_client is not None else campaign.lower().startswith("binance_")
    vendor_matches = str(record_vendor) == str(vendor_id) if record_vendor is not None else "youappi" in str(vendor_name or "").lower()
    return client_matches and vendor_matches


def reconcile(partner_records, all_spends_audit, client_id, vendor_id, tolerance):
    partner = [row for row in partner_records if is_binance_youappi(row, client_id, vendor_id)]
    if not partner:
        raise ValueError("no Binance/YouAppi rows found in the partner report")
    partner_total = sum((money(first(row, "partner_net_spend", "net_spend", "netSpend")) for row in partner), Decimal("0"))
    if all_spends_audit.get("status") != "passed" or all_spends_audit.get("source_kind") != "feedmob_admin_all_spends":
        raise ValueError("All Spends audit must be passing")
    feedmob_total = money(all_spends_audit.get("feedmob_net_spend_total"))
    difference = partner_total - feedmob_total
    return {
        "status": "passed" if abs(difference) <= tolerance else "mismatch",
        "partner_source": "youappi_partner_report",
        "feedmob_source": "feedmob_admin_all_spends",
        "partner_net_spend_total": str(partner_total),
        "feedmob_net_spend_total": str(feedmob_total),
        "total_difference": str(difference),
        "tolerance": str(tolerance),
        "partner_row_count": len(partner),
        "client_id": client_id,
        "vendor_id": vendor_id,
        "all_spends_audit": all_spends_audit.get("source"),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all-spends-audit", required=True, type=Path)
    parser.add_argument("--client-report", "--template", dest="client_report", type=Path,
                        help="Validated and country-repaired Client Reports workbook")
    parser.add_argument("--start", help="Report period start (YYYY-MM-DD)")
    parser.add_argument("--end", help="Report period end (YYYY-MM-DD)")
    parser.add_argument("--tolerance", type=Decimal, default=Decimal("0.01"))
    parser.add_argument("--output", required=True, type=Path)
    # Optional legacy partner report arguments
    parser.add_argument("--partner-input", type=Path, help="Previously exported YouAppi report JSON")
    parser.add_argument("--partner-output", type=Path, help="Save the fetched raw YouAppi records")
    parser.add_argument("--client-id", type=int)
    parser.add_argument("--vendor-id", type=int)
    args = parser.parse_args()

    all_spends = json.loads(args.all_spends_audit.read_text())
    period_start = args.start or all_spends.get("period", {}).get("start", "")
    period_end = args.end or all_spends.get("period", {}).get("end", "")

    if args.client_report:
        cr_data = extract_client_reports_spend(args.client_report)
        audit = reconcile_client_reports(cr_data, all_spends, args.tolerance, args.client_report)
    elif args.partner_input:
        if args.client_id is None or args.vendor_id is None:
            parser.error("--partner-input requires --client-id and --vendor-id")
        partner = records_from_payload(json.loads(args.partner_input.read_text()))
        if args.partner_output:
            args.partner_output.parent.mkdir(parents=True, exist_ok=True)
            args.partner_output.write_text(json.dumps(partner, indent=2) + "\n")
        audit = reconcile(partner, all_spends, args.client_id, args.vendor_id, args.tolerance)
    else:
        raise ValueError("reconcile_spend requires either --client-report (recommended) or --partner-input")

    audit["period"] = {"start": period_start, "end": period_end}
    rendered = json.dumps(audit, indent=2)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(rendered + "\n")
    print(rendered)
    if audit["status"] != "passed":
        raise SystemExit(2)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
