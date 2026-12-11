#!/usr/bin/env python3
"""Build a fail-closed delivery audit from existing per-period artifacts."""

import argparse
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

from country_utils import validate_country_decisions
from report_dates import monthly, weekly


def validate_decision_binding(audit, decision_sha256):
    if audit.get("country_decisions_sha256") != decision_sha256:
        raise RuntimeError("generation used a different country decision record")


def load_country_decisions(path):
    audit = load_json(path, "country decisions")
    try:
        return validate_country_decisions(audit)
    except ValueError as exc:
        # Malformed decision records are expected input failures at this CLI
        # boundary; preserve the cause while adding delivery-specific context.
        raise RuntimeError(f"country decisions did not pass validation: {exc}") from exc


def load_json(path, label):
    if not path.is_file():
        raise RuntimeError(f"missing {label}: {path}")
    try:
        return json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"invalid JSON in {label}: {path}") from exc


def load_passing(path, label, accepted=("passed", "success")):
    value = load_json(path, label)
    if value.get("status") not in accepted:
        raise RuntimeError(f"{label} did not pass: {value}")
    return value


def validate_all_spends(audit, generation):
    if audit.get("status") != "passed" or audit.get("source_kind") != "feedmob_admin_all_spends":
        raise RuntimeError("spend audit must be a passing FeedMob Admin All Spends audit")
    if generation.get("feedmob_source") != "feedmob_admin_all_spends":
        raise RuntimeError("generation must bind FeedMob Spend to Admin All Spends")
    if generation.get("spend_audit_status") != "passed":
        raise RuntimeError("generation did not record a passing All Spends audit")


def validate_reconciliation(audit, generation, audit_sha256):
    if audit.get("status") == "passed":
        if generation.get("spend_source") != "feedmob" or generation.get("spend_selection") is not None:
            raise RuntimeError("passing reconciliation must use FeedMob All Spends without an override")
        return None
    if audit.get("status") != "mismatch":
        raise RuntimeError(f"reconciliation has unsupported status: {audit.get('status')!r}")
    selection = generation.get("spend_selection") or {}
    if (
        selection.get("status") != "selected"
        or selection.get("confirmed_by") != "user"
        or selection.get("selected_source") not in ("feedmob", "appsflyer")
        or generation.get("spend_source") != selection.get("selected_source")
        or generation.get("reconciliation_status") != "mismatch"
        or selection.get("net_spend_audit_sha256") != audit_sha256
    ):
        raise RuntimeError("mismatched reconciliation requires a matching user-confirmed FeedMob or AppsFlyer source selection")
    return selection


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_period(value):
    parts = value.split("|", 8)
    if len(parts) != 9:
        raise argparse.ArgumentTypeError(
            "period must be START|END|FINAL|TEMPLATE|GENERATION|ALL_SPENDS|RECONCILIATION|RECALC|FINAL_VALIDATION"
        )
    return parts


def validate_accuracy_period(accuracy, start, end, final_sha256):
    """Require a passing accuracy verification verified against this exact workbook."""
    periods = {
        f"{item.get('period', {}).get('start')}|{item.get('period', {}).get('end')}": item
        for item in accuracy.get("periods", [])
    }
    entry = periods.get(f"{start}|{end}")
    if not entry:
        raise RuntimeError(f"accuracy verification has no entry for {start} to {end}")
    if entry.get("final_sha256") != final_sha256:
        raise RuntimeError(f"accuracy verification was verified against a different workbook for {start} to {end}")
    return entry


def parse_iso_date(value, label):
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"invalid {label} date: {value!r}") from exc


def validate_dates_and_periods(dates, report_type, as_of, parsed_periods):
    if dates.get("type") != report_type or dates.get("as_of") != as_of:
        raise RuntimeError("report-dates JSON does not match the requested type/as-of")
    as_of_date = parse_iso_date(as_of, "as_of")
    try:
        expected = weekly(as_of_date) if report_type == "weekly" else monthly(as_of_date)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc
    period_keys = ("completed", "partial") if report_type == "weekly" else ("completed",)
    if any(dates.get(key) != expected[key] for key in period_keys):
        raise RuntimeError("report-dates JSON periods do not match the computed report windows")
    expected_periods = [(expected[key]["start"], expected[key]["end"]) for key in period_keys]
    expected_filenames = expected["filenames"]
    if dates.get("filenames") != expected_filenames:
        raise RuntimeError("report-dates JSON filenames do not match the computed report filenames")

    actual_periods = [(item[0], item[1]) for item in parsed_periods]
    if actual_periods != expected_periods:
        raise RuntimeError(
            f"delivery periods {actual_periods} do not match report-dates.json periods {expected_periods}"
        )

    actual_filenames = [Path(item[2]).name for item in parsed_periods]
    if actual_filenames != expected_filenames:
        raise RuntimeError(
            f"delivery filenames {actual_filenames} do not match report-dates.json filenames {expected_filenames}"
        )

    return expected_periods[-1][1] if report_type == "weekly" else None


def validate_saturday_coverage(path, expected_saturday, sources):
    if path is None:
        raise RuntimeError("weekly delivery requires --saturday-coverage evidence")
    if path.resolve() not in {source.resolve() for source in sources}:
        raise RuntimeError("Saturday coverage record must be listed as a delivery source")
    coverage = load_json(path, "Saturday coverage audit")
    if coverage.get("status") != "passed" or coverage.get("version") != 1:
        raise RuntimeError(f"Saturday coverage audit did not pass: {coverage.get('status')!r}")
    if coverage.get("target_date") != expected_saturday:
        raise RuntimeError(
            f"Saturday coverage target_date {coverage.get('target_date')!r} does not match expected Saturday {expected_saturday!r}"
        )
    platforms = coverage.get("platforms")
    if not isinstance(platforms, dict):
        raise RuntimeError("Saturday coverage audit must include platforms for ios and android")
    for platform in ("ios", "android"):
        entry = platforms.get(platform)
        if not isinstance(entry, dict):
            raise RuntimeError(f"Saturday coverage audit missing platform {platform!r}")
        if entry.get("covered") is not True:
            raise RuntimeError(f"Saturday coverage not confirmed for {platform}")
        if not isinstance(entry.get("zero_activity"), bool):
            raise RuntimeError(f"Saturday coverage for {platform} must record boolean zero_activity")
        evidence = entry.get("evidence")
        if not isinstance(evidence, str) or not evidence.strip():
            raise RuntimeError(f"Saturday coverage for {platform} must include non-empty evidence")
    return coverage


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--type", choices=("weekly", "monthly"), required=True)
    parser.add_argument("--as-of", required=True)
    parser.add_argument("--dates", required=True, type=Path)
    parser.add_argument("--period", action="append", required=True, type=parse_period)
    parser.add_argument("--email-draft", required=True, type=Path)
    parser.add_argument("--country-decisions", required=True, type=Path)
    parser.add_argument("--accuracy-audit", required=True, type=Path)
    parser.add_argument("--saturday-coverage", type=Path)
    parser.add_argument("--source", action="append", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()

    if not args.dates.is_file():
        raise RuntimeError(f"missing report dates: {args.dates}")
    dates = json.loads(args.dates.read_text())
    expected_saturday = validate_dates_and_periods(dates, args.type, args.as_of, args.period)
    saturday_coverage = None
    if args.type == "weekly":
        saturday_coverage = validate_saturday_coverage(args.saturday_coverage, expected_saturday, args.source)
    if not args.email_draft.is_file() or not args.email_draft.read_text().strip():
        raise RuntimeError("email draft is missing or empty")
    load_country_decisions(args.country_decisions)
    accuracy = load_json(args.accuracy_audit, "accuracy verification audit")
    if accuracy.get("status") != "passed" or accuracy.get("checks_failed"):
        raise RuntimeError(f"accuracy verification did not pass: {accuracy.get('status')}")
    decisions_sha256 = sha256(args.country_decisions)
    if args.country_decisions.resolve() not in {path.resolve() for path in args.source}:
        raise RuntimeError("country decision record must be listed as a delivery source")
    missing_sources = [str(path) for path in args.source if not path.is_file()]
    if missing_sources:
        raise RuntimeError(f"missing required sources: {missing_sources}")

    periods = []
    selected_sources = []
    for start, end, final, template, generation, all_spends, reconciliation, recalc, validation in args.period:
        paths = {key: Path(value) for key, value in {
            "final": final, "template": template, "generation": generation,
            "all_spends": all_spends, "reconciliation": reconciliation,
            "recalc": recalc, "validation": validation,
        }.items()}
        if not paths["final"].is_file() or not paths["template"].is_file():
            raise RuntimeError(f"missing final/template for {start} to {end}")
        generation_audit = load_passing(paths["generation"], "generation audit")
        validate_decision_binding(generation_audit, decisions_sha256)
        all_spends_audit = load_json(paths["all_spends"], "All Spends audit")
        validate_all_spends(all_spends_audit, generation_audit)
        reconciliation_audit = load_json(paths["reconciliation"], "Spend reconciliation audit")
        source_selection = validate_reconciliation(
            reconciliation_audit, generation_audit, sha256(paths["reconciliation"])
        )
        if source_selection:
            selected_sources.append(source_selection)
        recalc_audit = load_passing(paths["recalc"], "presentation-preserving recalc audit")
        validation_audit = load_passing(paths["validation"], "final workbook validation")
        accuracy_period = validate_accuracy_period(
            accuracy, start, end, sha256(paths["final"])
        )
        formula_recalc = recalc_audit.get("formula_recalc", {})
        if formula_recalc.get("status") != "success" or formula_recalc.get("total_errors") != 0:
            raise RuntimeError(f"formula recalculation did not pass for {start} to {end}")
        if validation_audit.get("presentation") != "passed":
            raise RuntimeError(f"template presentation validation did not pass for {start} to {end}")
        periods.append({
            "period": {"start": start, "end": end},
            "final": str(paths["final"]),
            "template": str(paths["template"]),
            "sha256": sha256(paths["final"]),
            "appsflyer_conservation": generation_audit,
            "accuracy_verification": {
                "status": accuracy_period.get("status"),
                "checks_total": accuracy_period.get("checks_total"),
                "checks_failed": accuracy_period.get("checks_failed"),
                "final_sha256": accuracy_period.get("final_sha256"),
            },
            "all_spends": all_spends_audit,
            "reconciliation": reconciliation_audit,
            "spend_source_selection": source_selection,
            "formula_recalc": formula_recalc,
            "final_validation": validation_audit,
        })

    audit = {
        "status": "passed_with_user_selected_net_spend_source" if selected_sources else "passed",
        "type": args.type,
        "as_of": args.as_of,
        "periods": periods,
        "sources": [str(path) for path in args.source],
        "source_checksums": [{"path": str(path), "sha256": sha256(path)} for path in args.source],
        "audit_scope": "local_invocation_only",
        "portable_source_bundle": False,
        "country_decisions": {"path": str(args.country_decisions), "sha256": decisions_sha256},
        "saturday_coverage": (
            {
                "path": str(args.saturday_coverage),
                "sha256": sha256(args.saturday_coverage),
                "target_date": expected_saturday,
                "platforms": saturday_coverage["platforms"],
            }
            if saturday_coverage is not None
            else None
        ),
        "attachments": [item["final"] for item in periods],
        "email_draft": str(args.email_draft),
        "human_send_required": True,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(audit, indent=2) + "\n")
    print(json.dumps(audit, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
