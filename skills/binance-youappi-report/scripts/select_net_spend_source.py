#!/usr/bin/env python3
"""Record a user's Net Spend source choice after reconciliation remains mismatched."""

import argparse
import hashlib
import json
import sys
from pathlib import Path

SOURCES = ("feedmob", "appsflyer")


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_selection(audit_path, source, confirmed_by):
    if source not in SOURCES:
        raise ValueError("Net Spend source must be feedmob or appsflyer")
    audit = json.loads(audit_path.read_text())
    if audit.get("status") != "mismatch":
        raise ValueError("Net Spend source selection is allowed only after a refreshed reconciliation audit reports mismatch")
    required = ("partner_net_spend_total", "feedmob_net_spend_total", "total_difference")
    missing = [key for key in required if audit.get(key) is None]
    if missing:
        raise ValueError(f"Net Spend reconciliation audit is missing required totals: {missing}")
    if confirmed_by != "user":
        raise ValueError("Net Spend source selection requires explicit user confirmation")
    return {
        "status": "selected",
        "selected_source": source,
        "confirmed_by": confirmed_by,
        "net_spend_audit": str(audit_path),
        "net_spend_audit_sha256": sha256(audit_path),
        "reconciliation_status": audit["status"],
        "partner_net_spend_total": audit.get("partner_net_spend_total"),
        "feedmob_net_spend_total": audit.get("feedmob_net_spend_total"),
        "total_difference": audit.get("total_difference"),
        "warning": "The selected source resolves only the Net Spend reconciliation blocker; every other delivery gate must still pass.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--net-spend-audit", required=True, type=Path)
    parser.add_argument("--source", required=True, choices=SOURCES)
    parser.add_argument("--confirmed-by", required=True, choices=("user",))
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()

    selection = build_selection(args.net_spend_audit, args.source, args.confirmed_by)
    rendered = json.dumps(selection, indent=2)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(rendered + "\n")
    print(rendered)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
