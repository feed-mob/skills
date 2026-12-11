#!/usr/bin/env python3
"""Fill missing Country cells in Binance<>Youappi XLSX reports from campaign tokens."""

import argparse
import json
import re
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from country_utils import extract_country

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
ET.register_namespace("", NS)
ET.register_namespace("r", REL_NS)


def column_number(cell_ref):
    letters = re.match(r"[A-Z]+", cell_ref).group(0)
    value = 0
    for letter in letters:
        value = value * 26 + ord(letter) - 64
    return value


def cell_text(cell, shared_strings):
    cell_type = cell.get("t")
    value = cell.find(f"{{{NS}}}v")
    if value is None:
        inline = cell.find(f"{{{NS}}}is/{{{NS}}}t")
        return inline.text if inline is not None and inline.text else ""
    if cell_type == "s":
        return shared_strings[int(value.text)]
    return value.text or ""


def set_inline_text(cell, text):
    for child in list(cell):
        if child.tag in (f"{{{NS}}}v", f"{{{NS}}}is"):
            cell.remove(child)
    cell.set("t", "inlineStr")
    inline = ET.SubElement(cell, f"{{{NS}}}is")
    node = ET.SubElement(inline, f"{{{NS}}}t")
    node.text = text


def shared_strings(archive):
    if "xl/sharedStrings.xml" not in archive.namelist():
        return []
    root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
    values = []
    for item in root.findall(f"{{{NS}}}si"):
        values.append("".join(node.text or "" for node in item.iter(f"{{{NS}}}t")))
    return values


def worksheet_paths(archive):
    workbook = ET.fromstring(archive.read("xl/workbook.xml"))
    relationships = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
    targets = {rel.get("Id"): rel.get("Target") for rel in relationships.findall(f"{{{PKG_REL_NS}}}Relationship")}
    paths = []
    for sheet in workbook.find(f"{{{NS}}}sheets"):
        target = targets[sheet.get(f"{{{REL_NS}}}id")]
        paths.append("xl/" + target.lstrip("/").removeprefix("xl/"))
    return paths


def repair_sheet(xml_bytes, strings):
    root = ET.fromstring(xml_bytes)
    repairs = []
    sheet_data = root.find(f"{{{NS}}}sheetData")
    for row in [] if sheet_data is None else sheet_data:
        cells = {column_number(cell.get("r")): cell for cell in row.findall(f"{{{NS}}}c")}
        campaign = cell_text(cells[2], strings).strip() if 2 in cells else ""
        country = cell_text(cells[3], strings).strip() if 3 in cells else ""
        if not campaign or country:
            continue
        try:
            inferred_country = extract_country(campaign)
        except ValueError:
            continue
        country_cell = cells.get(3)
        if country_cell is None:
            country_cell = ET.Element(f"{{{NS}}}c", {"r": f"C{row.get('r')}"})
            inserted = False
            for index, existing in enumerate(row):
                if column_number(existing.get("r")) > 3:
                    row.insert(index, country_cell)
                    inserted = True
                    break
            if not inserted:
                row.append(country_cell)
        set_inline_text(country_cell, inferred_country)
        repairs.append({"row": int(row.get("r")), "campaign": campaign, "country": inferred_country})
    return ET.tostring(root, encoding="utf-8", xml_declaration=True), repairs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workbook", type=Path)
    parser.add_argument("--output", type=Path, help="Output workbook; defaults to in-place repair")
    args = parser.parse_args()
    source = args.workbook
    target = args.output or source
    if not source.is_file() or not zipfile.is_zipfile(source):
        raise ValueError(f"not a readable XLSX workbook: {source}")

    with zipfile.ZipFile(source) as archive:
        strings = shared_strings(archive)
        sheet_paths = worksheet_paths(archive)
        replacements = {}
        repairs = []
        for sheet_path in sheet_paths:
            updated, sheet_repairs = repair_sheet(archive.read(sheet_path), strings)
            if sheet_repairs:
                replacements[sheet_path] = updated
                repairs.extend({"sheet": sheet_path, **item} for item in sheet_repairs)
        if not repairs:
            print(json.dumps({"status": "unchanged", "workbook": str(source), "repairs": []}, indent=2))
            if target != source:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".xlsx", delete=False) as handle:
            temp = Path(handle.name)
        try:
            with zipfile.ZipFile(temp, "w") as output:
                for item in archive.infolist():
                    output.writestr(item, replacements.get(item.filename, archive.read(item.filename)))
            if not zipfile.is_zipfile(temp):
                raise RuntimeError("repaired workbook is not a valid XLSX container")
            temp.replace(target)
        finally:
            temp.unlink(missing_ok=True)
    print(json.dumps({"status": "repaired", "workbook": str(target), "repairs": repairs}, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
