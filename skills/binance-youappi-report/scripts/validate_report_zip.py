#!/usr/bin/env python3
"""Validate a Binance<>Youappi Client Reports ZIP and extract expected workbooks."""

import argparse
import json
import re
import sys
import zipfile
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zip", type=Path)
    parser.add_argument("--report-type", choices=("weekly", "monthly"), required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--expect-period", action="append", default=[], metavar="YYYY-MM-DD:YYYY-MM-DD")
    args = parser.parse_args()

    if not args.zip.is_file() or args.zip.stat().st_size < 100:
        raise ValueError("ZIP is missing or unexpectedly small")
    if not zipfile.is_zipfile(args.zip):
        raise ValueError("download is not a readable ZIP archive")
    with zipfile.ZipFile(args.zip) as archive:
        bad = archive.testzip()
        if bad:
            raise ValueError(f"ZIP member failed CRC validation: {bad}")
        workbooks = [item for item in archive.infolist() if not item.is_dir() and item.filename.lower().endswith(".xlsx")]
        if args.report_type == "weekly" and len(workbooks) != 2:
            raise ValueError(f"expected 2 weekly XLSX files, found {len(workbooks)}: {[x.filename for x in workbooks]}")
        if args.report_type == "monthly" and not workbooks:
            raise ValueError("expected at least 1 monthly XLSX file, found none")
        for item in workbooks:
            if item.file_size < 1000:
                raise ValueError(f"workbook is unexpectedly small: {item.filename} ({item.file_size} bytes)")
        args.output_dir.mkdir(parents=True, exist_ok=True)
        extracted = []
        for item in workbooks:
            safe_name = Path(item.filename).name
            target = args.output_dir / safe_name
            target.write_bytes(archive.read(item))
            extracted.append(str(target))

    expected_dates = [date for period in args.expect_period for date in period.split(":")]
    if expected_dates:
        searchable = " ".join(Path(path).name for path in extracted)
        compact = re.sub(r"[^0-9]", "", searchable)
        missing = [date for date in expected_dates if date not in searchable and date.replace("-", "") not in compact]
        # Client Reports filenames may not include dates. Treat this as a warning, not proof of a bad workbook.
    else:
        missing = []
    print(json.dumps({"status": "passed", "zip": str(args.zip), "extracted": extracted, "filename_date_warnings": missing}, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
