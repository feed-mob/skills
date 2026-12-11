#!/usr/bin/env python3
"""Validate a Binance<>Youappi monthly XLSX workbook response."""

import argparse
import json
import sys
import zipfile
from pathlib import Path

REQUIRED_MEMBERS = ("[Content_Types].xml", "xl/workbook.xml")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workbook", type=Path)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    args = parser.parse_args()

    if not args.workbook.is_file() or args.workbook.stat().st_size < 1000:
        raise ValueError("monthly XLSX is missing or unexpectedly small")
    if not zipfile.is_zipfile(args.workbook):
        raise ValueError("monthly response is not a readable XLSX/ZIP container")
    with zipfile.ZipFile(args.workbook) as archive:
        bad = archive.testzip()
        if bad:
            raise ValueError(f"XLSX member failed CRC validation: {bad}")
        names = set(archive.namelist())
        missing = [name for name in REQUIRED_MEMBERS if name not in names]
        if missing:
            raise ValueError(f"monthly response lacks required XLSX members: {missing}")
    print(json.dumps({
        "status": "passed",
        "workbook": str(args.workbook),
        "bytes": args.workbook.stat().st_size,
        "period": {"start": args.start, "end": args.end},
    }, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
