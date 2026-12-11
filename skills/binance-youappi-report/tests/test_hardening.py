#!/usr/bin/env python3
import argparse
import base64
import csv
import importlib.util
import io
from contextlib import redirect_stdout
import json
import os
import sys
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

from openpyxl import Workbook, load_workbook

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))


def load_script(name):
    path = SKILL / "scripts" / name
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


COUNTRY_UTILS = load_script("country_utils.py")
CREATE_DRAFT = load_script("create_email_draft.py")
DELIVERY = load_script("validate_delivery.py")
EXPORT = load_script("export_browser_data.py")
GENERATOR = load_script("generate_final_report.py")
RECALC = load_script("recalc_preserving_format.py")
ALL_SPENDS = load_script("validate_all_spends.py")
RECONCILE = load_script("reconcile_spend.py")
SELECTION = load_script("select_net_spend_source.py")
ACCURACY = load_script("verify_final_accuracy.py")


class BrowserAuthenticationTest(unittest.TestCase):
    def test_cloudfront_403_is_rejected_even_on_expected_origin(self):
        state = {
            "authenticated": False,
            "href": "https://hq1.appsflyer.com/apps/myapps",
            "title": "ERROR: The request could not be satisfied",
            "errorPage": True,
            "loginPage": False,
        }
        with patch.object(EXPORT, "run_browser", side_effect=[None, state]):
            with self.assertRaisesRegex(RuntimeError, "saved browser session rejected"):
                EXPORT.ensure_origin(
                    "session", EXPORT.APPSFLYER_ORIGIN, "/apps/myapps", "true",
                    attempts=1, delay_seconds=0,
                )

    def test_authenticated_marker_is_required(self):
        state = {
            "authenticated": False,
            "href": "https://hq1.appsflyer.com/apps/myapps",
            "title": "AppsFlyer",
            "errorPage": False,
            "loginPage": False,
        }
        with patch.object(EXPORT, "run_browser", side_effect=[None, state]):
            with self.assertRaisesRegex(RuntimeError, "did not become ready"):
                EXPORT.ensure_origin(
                    "session", EXPORT.APPSFLYER_ORIGIN, "/apps/myapps", "false",
                    attempts=1, delay_seconds=0,
                )

    def test_authenticated_state_passes(self):
        state = {
            "authenticated": True,
            "href": "https://hq1.appsflyer.com/apps/myapps",
            "title": "AppsFlyer",
            "errorPage": False,
            "loginPage": False,
        }
        with patch.object(EXPORT, "run_browser", side_effect=[None, state]):
            EXPORT.ensure_origin(
                "session", EXPORT.APPSFLYER_ORIGIN, "/apps/myapps", "true",
                attempts=1, delay_seconds=0,
            )

    def test_retries_until_spa_marker_is_ready_without_reopening(self):
        loading = {
            "authenticated": False,
            "href": "https://hq1.appsflyer.com/apps/myapps",
            "title": "AppsFlyer",
            "errorPage": False,
            "loginPage": False,
            "readyState": "complete",
        }
        ready = {**loading, "authenticated": True}
        with patch.object(EXPORT, "run_browser", side_effect=[None, loading, loading, ready]) as browser:
            state = EXPORT.ensure_origin(
                "session", EXPORT.APPSFLYER_ORIGIN, "/apps/myapps", "true",
                attempts=3, delay_seconds=0,
            )
        self.assertTrue(state["authenticated"])
        self.assertEqual(browser.call_count, 4)
        self.assertEqual(browser.call_args_list[0].args[1], "open")
        self.assertTrue(all(call.args[1] == "eval" for call in browser.call_args_list[1:]))

    def test_login_page_fails_immediately_without_retrying(self):
        login = {
            "authenticated": False,
            "href": "https://hq1.appsflyer.com/auth/login",
            "title": "AppsFlyer",
            "errorPage": False,
            "loginPage": True,
            "readyState": "complete",
        }
        with patch.object(EXPORT, "run_browser", side_effect=[None, login]) as browser:
            with self.assertRaisesRegex(RuntimeError, "saved browser session rejected"):
                EXPORT.ensure_origin(
                    "session", EXPORT.APPSFLYER_ORIGIN, "/apps/myapps", "true",
                    attempts=10, delay_seconds=0,
                )
        self.assertEqual(browser.call_count, 2)


class CountryParsingTest(unittest.TestCase):
    def test_extracts_country_from_legacy_ctv_field(self):
        self.assertEqual(
            COUNTRY_UTILS.extract_country("Binance_Example_CTV_UAE_CPM_Demo_Youappi"),
            "UAE",
        )

    def test_extracts_country_from_prefixed_country_format(self):
        campaigns = {
            "AR_LATAM_Youappi_All_Prospecting_FT_CTVEvergreen_20000101": "AR",
            "BD_SOUTHASIA_Youappi_All_Prospecting_FT_CTVEvergreen_20000101": "BD",
            "IN_SOUTHASIA_Youappi_All_Prospecting_FT_CTVEvergreen_20000101": "IN",
            "PK_MENA_Youappi_All_Prospecting_FT_CTVEvergreen_20000101": "PK",
            "TR_TURKEY_Youappi_All_Prospecting_FT_CTVEvergreen_20000101": "TR",
            "VN_APAC_Youappi_All_Prospecting_FT_CTVEvergreen_20000101": "VN",
        }
        for campaign, expected in campaigns.items():
            with self.subTest(campaign=campaign):
                self.assertEqual(COUNTRY_UTILS.extract_country(campaign), expected)

    def test_rejects_unreviewed_country_prefix_format(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "cannot derive exactly one country"):
                COUNTRY_UTILS.extract_country("IN_Unknown_Youappi_All_Prospecting_FT_CTVEvergreen_20000101")

    def test_agent_country_decision_resolves_new_region_across_processes(self):
        campaign = "KZ_EMEA_Youappi_Demo_20260101"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "country-decisions.json"
            path.write_text(json.dumps({
                "status": "passed", "version": 1,
                "decisions": {campaign: {"country": "KZ", "evidence": "KZ token corroborated in sources"}},
            }))
            with patch.dict(os.environ, {"BINANCE_COUNTRY_DECISIONS": str(path)}):
                self.assertEqual(COUNTRY_UTILS.extract_country(campaign), "KZ")
                self.assertEqual(COUNTRY_UTILS.extract_country("Binance_CTV_KZ_CPM_Demo_Youappi"), "KZ")

    def test_country_decisions_accept_iso_and_business_codes_only(self):
        for country in ("KZ", "UAE"):
            with self.subTest(country=country):
                audit = {"status": "passed", "version": 1, "decisions": {
                    f"Binance_NEW_{country}_Youappi": {"country": country, "evidence": "source corroboration"}
                }}
                self.assertEqual(COUNTRY_UTILS.validate_country_decisions(audit)[f"Binance_NEW_{country}_Youappi"]["country"], country)
        for country in ("ALL", "ZZ"):
            with self.subTest(country=country):
                audit = {"status": "passed", "version": 1, "decisions": {
                    f"Binance_NEW_{country}_Youappi": {"country": country, "evidence": "not a country"}
                }}
                with self.assertRaisesRegex(ValueError, "invalid or unsupported"):
                    COUNTRY_UTILS.validate_country_decisions(audit)

    def test_agent_country_decision_rejects_unsubstantiated_or_invalid_entries(self):
        campaign = "KZ_EMEA_Youappi_Demo_20260101"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "country-decisions.json"
            with patch.dict(os.environ, {"BINANCE_COUNTRY_DECISIONS": str(path)}):
                for country, evidence in (("AR", "wrong token"), ("KZ", ""), ("FT", "not a country"), ("EMEA", "region")):
                    path.write_text(json.dumps({"status": "passed", "version": 1,
                                                "decisions": {campaign: {"country": country, "evidence": evidence}}}))
                    with self.subTest(country=country, evidence=evidence):
                        with self.assertRaisesRegex(ValueError, "invalid or unsupported"):
                            COUNTRY_UTILS.extract_country(campaign)
                path.write_text(json.dumps({"status": "failed", "version": 1,
                                            "decisions": {campaign: {"country": "KZ", "evidence": "source"}}}))
                with self.assertRaisesRegex(ValueError, "not passing"):
                    COUNTRY_UTILS.extract_country(campaign)


class CountryDecisionDeliveryTest(unittest.TestCase):
    def test_delivery_rejects_country_record_changed_after_generation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            campaign = "KZ_EMEA_Youappi_Demo_20260101"
            decisions = root / "country-decisions.json"
            original = {"status": "passed", "version": 1, "decisions": {
                campaign: {"country": "KZ", "evidence": "corroborated by both source campaigns"}
            }}
            decisions.write_text(json.dumps(original))
            dates = root / "report-dates.json"
            dates.write_text(json.dumps({
                "type": "weekly",
                "as_of": "2026-12-13",
                "completed": {"start": "2026-11-29", "end": "2026-12-05"},
                "partial": {"start": "2026-12-06", "end": "2026-12-12"},
                "filenames": [
                    "ROAS_Report_2026-11-29_2026-12-05.xlsx",
                    "ROAS_Report_2026-12-06_2026-12-12.partial.data.xlsx",
                ],
            }))
            saturday_coverage = root / "saturday-coverage.json"
            saturday_coverage.write_text(json.dumps({
                "status": "passed",
                "version": 1,
                "target_date": "2026-12-12",
                "platforms": {
                    "ios": {"covered": True, "zero_activity": False, "evidence": "iOS cohort includes 2026-12-12"},
                    "android": {"covered": True, "zero_activity": False, "evidence": "Android cohort includes 2026-12-12"},
                },
            }))
            email = root / "email-draft.txt"
            email.write_text("To: reports@example.com\n\nReport body")
            completed_final = root / "ROAS_Report_2026-11-29_2026-12-05.xlsx"
            partial_final = root / "ROAS_Report_2026-12-06_2026-12-12.partial.data.xlsx"
            template = root / "template.xlsx"
            completed_final.write_bytes(b"completed")
            partial_final.write_bytes(b"partial")
            template.write_bytes(b"template")
            audits = {
                "generation": {"status": "passed", "feedmob_source": "feedmob_admin_all_spends",
                               "spend_audit_status": "passed", "spend_source": "feedmob",
                               "spend_selection": None, "country_decisions_sha256": DELIVERY.sha256(decisions)},
                "all-spends": {"status": "passed", "source_kind": "feedmob_admin_all_spends"},
                "reconciliation": {"status": "passed"},
                "recalc": {"status": "passed", "formula_recalc": {"status": "success", "total_errors": 0}},
                "validation": {"status": "passed", "presentation": "passed"},
            }
            for name, data in audits.items():
                (root / f"{name}.json").write_text(json.dumps(data))
            completed_period = "|".join(str(part) for part in (
                "2026-11-29", "2026-12-05", completed_final, template,
                *(root / f"{name}.json" for name in audits),
            ))
            partial_period = "|".join(str(part) for part in (
                "2026-12-06", "2026-12-12", partial_final, template,
                *(root / f"{name}.json" for name in audits),
            ))
            argv = ["validate_delivery.py", "--type", "weekly", "--as-of", "2026-12-13",
                    "--dates", str(dates), "--email-draft", str(email),
                    "--country-decisions", str(decisions), "--source", str(decisions),
                    "--saturday-coverage", str(saturday_coverage), "--source", str(saturday_coverage),
                    "--accuracy-audit", str(root / "accuracy.json"),
                    "--period", completed_period, "--period", partial_period,
                    "--output", str(root / "delivery.json")]
            (root / "accuracy.json").write_text(json.dumps({
                "status": "passed", "version": 1, "checks_failed": 0,
                "periods": [
                    {
                        "period": {"start": "2026-11-29", "end": "2026-12-05"},
                        "status": "passed", "checks_total": 3, "checks_failed": 0,
                        "final_sha256": DELIVERY.sha256(completed_final),
                    },
                    {
                        "period": {"start": "2026-12-06", "end": "2026-12-12"},
                        "status": "passed", "checks_total": 3, "checks_failed": 0,
                        "final_sha256": DELIVERY.sha256(partial_final),
                    },
                ],
            }))
            with patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()):
                DELIVERY.main()
            delivery_audit = json.loads((root / "delivery.json").read_text())
            self.assertEqual(delivery_audit["status"], "passed")
            self.assertEqual(delivery_audit["audit_scope"], "local_invocation_only")
            self.assertFalse(delivery_audit["portable_source_bundle"])
            self.assertEqual(delivery_audit["source_checksums"][0]["sha256"], DELIVERY.sha256(decisions))
            original["decisions"][campaign]["evidence"] = "modified after generation"
            decisions.write_text(json.dumps(original))
            with patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()):
                with self.assertRaisesRegex(RuntimeError, "different country decision record"):
                    DELIVERY.main()


class AllSpendsTest(unittest.TestCase):
    def write_csv(self, directory, rows):
        path = Path(directory) / "all-spends.csv"
        with path.open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=ALL_SPENDS.EXPECTED_HEADERS)
            writer.writeheader()
            writer.writerows(rows)
        return path

    def test_includes_manual_click_url_not_present_in_partner_report(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_csv(directory, [{
                "Spend Date": "2026-07-31", "Client": "Binance", "Vendor": "YouAppi",
                "Campaign": "Binance_CTV_VN_CPM_Demo_Youappi", "Click URL": "10101",
                "Gross Spend": "150.00", "Net Spend": "90.00", "Margin": "40",
                "Data Source": "manually entry", "Event Source": "manual",
            }])
            audit = ALL_SPENDS.validate(path, "2026-07-01", "2026-07-31", 101, 202, "Binance", "YouAppi")
            self.assertEqual(audit["countries"], ["VN"])
            self.assertEqual(audit["feedmob_net_spend_total"], "90.00")
            self.assertEqual(audit["by_click_url"][0]["data_sources"], ["manually entry"])

    def test_generator_and_delivery_require_passing_all_spends_audit(self):
        audit = {"status": "passed", "source_kind": "feedmob_admin_all_spends", "by_click_url": []}
        self.assertEqual(GENERATOR.load_all_spends_audit_value(audit), audit)
        DELIVERY.validate_all_spends(audit, {
            "feedmob_source": "feedmob_admin_all_spends",
            "spend_audit_status": "passed",
        })


class SpendReconciliationTest(unittest.TestCase):
    def make_client_reports_workbook(self, path, rows, total_spend):
        wb = Workbook()
        sheet = wb.active
        sheet.cell(1, 1).value = "ROAS Report"
        headers = ["Media Source", "Campaign", "Country", "Users"] + [f"D{d} Rev ($)" for d in range(1, 8)] + ["Spend ($)", "D7 ROAS"]
        for col, h in enumerate(headers, start=1):
            sheet.cell(3, col).value = h
        for r_idx, (camp, spend) in enumerate(rows, start=4):
            sheet.cell(r_idx, 1).value = "youappi_int"
            sheet.cell(r_idx, 2).value = camp
            sheet.cell(r_idx, 3).value = "FT"
            sheet.cell(r_idx, 12).value = float(spend)
        tot_row = 4 + len(rows)
        sheet.cell(tot_row, 1).value = "TOTAL"
        sheet.cell(tot_row, 12).value = float(total_spend)
        wb.save(path)

    def test_reconciliation_with_client_reports_matches_and_passes(self):
        with tempfile.TemporaryDirectory() as directory:
            cr_path = Path(directory) / "client_report.xlsx"
            self.make_client_reports_workbook(
                cr_path,
                [("AR_LATAM_Youappi_All_Prospecting_FT_CTVEvergreen_20000101", "100.00"),
                 ("BD_SOUTHASIA_Youappi_All_Prospecting_FT_CTVEvergreen_20000101", "200.00")],
                "300.00",
            )
            all_spends = {
                "status": "passed",
                "source_kind": "feedmob_admin_all_spends",
                "source": "all-spends.csv",
                "feedmob_net_spend_total": "300.00",
                "by_click_url": [
                    {"click_url_id": "1", "campaign": "AR_LATAM_Youappi_All_Prospecting_FT_CTVEvergreen_20000101", "feedmob_net_spend": "100.00"},
                    {"click_url_id": "2", "campaign": "BD_SOUTHASIA_Youappi_All_Prospecting_FT_CTVEvergreen_20000101", "feedmob_net_spend": "200.00"},
                ],
            }
            cr_data = RECONCILE.extract_client_reports_spend(cr_path)
            audit = RECONCILE.reconcile_client_reports(cr_data, all_spends, RECONCILE.Decimal("0.01"), cr_path)
            self.assertEqual(audit["status"], "passed")
            self.assertEqual(audit["client_reports_spend_total"], "300.00")
            self.assertEqual(audit["feedmob_net_spend_total"], "300.00")
            self.assertEqual(audit["total_difference"], "0.00")
            self.assertEqual(audit["by_country"]["AR"]["difference"], "0.00")
            self.assertEqual(audit["by_country"]["BD"]["difference"], "0.00")

    def test_reconciliation_with_client_reports_mismatches(self):
        with tempfile.TemporaryDirectory() as directory:
            cr_path = Path(directory) / "client_report.xlsx"
            self.make_client_reports_workbook(
                cr_path,
                [("AR_LATAM_Youappi_All_Prospecting_FT_CTVEvergreen_20000101", "150.00")],
                "150.00",
            )
            all_spends = {
                "status": "passed",
                "source_kind": "feedmob_admin_all_spends",
                "source": "all-spends.csv",
                "feedmob_net_spend_total": "100.00",
                "by_click_url": [
                    {"click_url_id": "1", "campaign": "AR_LATAM_Youappi_All_Prospecting_FT_CTVEvergreen_20000101", "feedmob_net_spend": "100.00"},
                ],
            }
            cr_data = RECONCILE.extract_client_reports_spend(cr_path)
            audit = RECONCILE.reconcile_client_reports(cr_data, all_spends, RECONCILE.Decimal("0.01"), cr_path)
            self.assertEqual(audit["status"], "mismatch")
            self.assertEqual(audit["total_difference"], "50.00")

    def test_reconciliation_uses_all_spends_total_without_click_url_filtering(self):
        partner = [{
            "client_id": 101, "vendor_id": 202,
            "campaign": "Binance_CTV_BD_CPM_Demo_Youappi",
            "partner_net_spend": "10.00",
        }]
        all_spends = {
            "status": "passed", "source_kind": "feedmob_admin_all_spends",
            "source": "all-spends.csv",
            "filters": {"client_id": 101, "vendor_id": 202},
            "feedmob_net_spend_total": "12.00",
        }
        audit = RECONCILE.reconcile(partner, all_spends, 101, 202, RECONCILE.Decimal("0.01"))
        self.assertEqual(audit["status"], "mismatch")
        self.assertEqual(audit["feedmob_net_spend_total"], "12.00")

    def test_mismatch_requires_matching_user_choice(self):
        with tempfile.TemporaryDirectory() as directory:
            audit_path = Path(directory) / "reconciliation.json"
            audit_path.write_text(json.dumps({
                "status": "mismatch", "feedmob_source": "feedmob_admin_all_spends",
                "partner_net_spend_total": "10.00", "feedmob_net_spend_total": "12.00",
                "total_difference": "-2.00",
            }))
            selection = SELECTION.build_selection(audit_path, "feedmob", "user")
            generation = {
                "spend_source": "feedmob", "reconciliation_status": "mismatch",
                "spend_selection": selection,
            }
            self.assertEqual(
                DELIVERY.validate_reconciliation(
                    json.loads(audit_path.read_text()), generation, DELIVERY.sha256(audit_path)
                ),
                selection,
            )


class PresentationPreservingRecalcTest(unittest.TestCase):
    def test_restore_package_copies_only_formula_cache_into_original_presentation(self):
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            original = directory / "original.xlsx"
            calculated = directory / "calculated.xlsx"
            restored = directory / "restored.xlsx"

            workbook = Workbook()
            sheet = workbook.active
            sheet.column_dimensions["A"].width = 14
            sheet["A1"] = 1
            sheet["A2"] = 2
            sheet["A3"] = "=SUM(A1:A2)"
            workbook.save(original)

            with zipfile.ZipFile(original) as source, zipfile.ZipFile(calculated, "w") as target:
                for info in source.infolist():
                    payload = source.read(info.filename)
                    if info.filename == "xl/worksheets/sheet1.xml":
                        root = ET.fromstring(payload)
                        namespace = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
                        columns = root.find(f"{{{namespace}}}cols")
                        columns[0].set("width", "99")
                        for cell in root.iter(f"{{{namespace}}}c"):
                            if cell.get("r") == "A3":
                                value = cell.find(f"{{{namespace}}}v")
                                if value is None:
                                    value = ET.SubElement(cell, f"{{{namespace}}}v")
                                value.text = "3"
                        ET.register_namespace("", namespace)
                        payload = ET.tostring(root, encoding="utf-8", xml_declaration=True)
                    target.writestr(info, payload)

            RECALC.restore_package(original, calculated, restored)
            formula_workbook = load_workbook(restored, data_only=False)
            cached_workbook = load_workbook(restored, data_only=True)
            self.assertEqual(formula_workbook.active.column_dimensions["A"].width, 14)
            self.assertEqual(formula_workbook.active["A3"].value, "=SUM(A1:A2)")
            self.assertEqual(cached_workbook.active["A3"].value, 3)


class WebMCPTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"BINANCE_FEEDMOB_ADMIN_ORIGIN": "https://admin.example.com"}))
        self.csv_content = (
            "Spend Date,Client,Vendor,Campaign,Click URL,Gross Spend,Net Spend,Margin,Data Source,Event Source\n"
            "2026-07-31,Binance,YouAppi,Binance_CTV_VN_CPM_Demo_Youappi,10101,150.00,90.00,40,manually entry,manual\n"
        )
        self.encoded_csv = base64.b64encode(self.csv_content.encode("utf-8")).decode("ascii")

    def test_all_spends_with_webmcp_supported(self):
        state = {"authenticated": True, "href": "https://admin.example.com/spends"}
        browser_response = {
            "ok": True,
            "status": 200,
            "contentType": "text/csv; charset=utf-8",
            "body": self.encoded_csv,
            "webmcp": {
                "supported": True,
                "tool": "export_direct_spends_csv",
                "result": {"status": "started", "message": "CSV download started."},
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            output_path = Path(directory) / "test-all-spends.csv"
            args = argparse.Namespace(
                session="test-session",
                start=datetime(2026, 7, 1).date(),
                end=datetime(2026, 7, 31).date(),
                client_id=101,
                vendor_id=202,
                output=output_path,
            )
            with patch.object(EXPORT, "run_browser", side_effect=[None, state, browser_response]):
                EXPORT.all_spends(args)
            self.assertTrue(output_path.exists())
            self.assertIn("Spend Date,Client,Vendor", output_path.read_text())

    def test_all_spends_with_client_and_vendor_names(self):
        state = {"authenticated": True, "href": "https://admin.example.com/spends"}
        browser_response = {
            "ok": True,
            "status": 200,
            "contentType": "text/csv; charset=utf-8",
            "body": self.encoded_csv,
            "webmcp": {
                "supported": True,
                "tool": "export_direct_spends_csv",
                "result": {"status": "started", "message": "CSV download started."},
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            output_path = Path(directory) / "test-all-spends.csv"
            args = argparse.Namespace(
                session="test-session",
                start=datetime(2026, 7, 1).date(),
                end=datetime(2026, 7, 31).date(),
                client="Binance",
                vendor="YouAppi",
                output=output_path,
            )
            with patch.object(EXPORT, "run_browser", side_effect=[None, state, browser_response]):
                EXPORT.all_spends(args)
            self.assertTrue(output_path.exists())
            self.assertIn("Spend Date,Client,Vendor", output_path.read_text())

    def test_all_spends_falls_back_when_webmcp_unsupported(self):
        state = {"authenticated": True, "href": "https://admin.example.com/spends"}
        browser_response = {
            "ok": True,
            "status": 200,
            "contentType": "text/csv; charset=utf-8",
            "body": self.encoded_csv,
            "webmcp": {
                "supported": False,
                "tool": None,
                "reason": "document.modelContext unavailable in browser",
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            output_path = Path(directory) / "test-all-spends.csv"
            args = argparse.Namespace(
                session="test-session",
                start=datetime(2026, 7, 1).date(),
                end=datetime(2026, 7, 31).date(),
                client_id=101,
                vendor_id=202,
                output=output_path,
            )
            with patch.object(EXPORT, "run_browser", side_effect=[None, state, browser_response]):
                EXPORT.all_spends(args)
            self.assertTrue(output_path.exists())
            self.assertIn("Spend Date,Client,Vendor", output_path.read_text())

    def test_all_spends_falls_back_when_webmcp_fails(self):
        state = {"authenticated": True, "href": "https://admin.example.com/spends"}
        browser_response = {
            "ok": True,
            "status": 200,
            "contentType": "text/csv; charset=utf-8",
            "body": self.encoded_csv,
            "webmcp": {
                "supported": True,
                "tool": "export_direct_spends_csv",
                "error": "Timeout waiting for tool response",
                "fallback": True,
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            output_path = Path(directory) / "test-all-spends.csv"
            args = argparse.Namespace(
                session="test-session",
                start=datetime(2026, 7, 1).date(),
                end=datetime(2026, 7, 31).date(),
                client_id=101,
                vendor_id=202,
                output=output_path,
            )
            with patch.object(EXPORT, "run_browser", side_effect=[None, state, browser_response]):
                EXPORT.all_spends(args)
            self.assertTrue(output_path.exists())
            self.assertIn("Spend Date,Client,Vendor", output_path.read_text())

    def test_search_spends_webmcp_and_fallback(self):
        state = {"authenticated": True, "href": "https://admin.example.com/spends"}
        webmcp_response = {
            "ok": True,
            "webmcp": {
                "supported": True,
                "tool": "search_direct_spends",
                "result": None,
            },
        }
        args = argparse.Namespace(
            session="test-session",
            start=datetime(2026, 7, 1).date(),
            end=datetime(2026, 7, 31).date(),
            client_id=101,
            vendor_id=202,
            campaign_id="",
        )
        with patch.object(EXPORT, "run_browser", side_effect=[None, state, webmcp_response]):
            EXPORT.search_spends(args)

    def test_check_webmcp_tools(self):
        state = {"authenticated": True, "href": "https://admin.example.com/spends"}
        tools_response = {
            "supported": True,
            "tools": [
                {"name": "export_direct_spends_csv", "description": "Export CSV"},
                {"name": "search_direct_spends", "description": "Search"},
            ],
        }
        args = argparse.Namespace(session="test-session")
        with patch.object(EXPORT, "run_browser", side_effect=[None, state, tools_response]):
            EXPORT.check_webmcp_tools(args)


class GmailDraftCreationTest(unittest.TestCase):
    DRAFT_TEXT = (
        "To: recipient@example.com, partner@example.com\n"
        "CC: reviewer@example.com\n"
        "Subject: Binance<>Youappi ROAS weekly report\n"
        "\n"
        "Hi, Hope everything goes well!\n"
    )

    def test_parses_headers_and_body(self):
        parsed = CREATE_DRAFT.parse_email_draft(self.DRAFT_TEXT)
        self.assertEqual(parsed["to"], "recipient@example.com, partner@example.com")
        self.assertEqual(parsed["cc"], "reviewer@example.com")
        self.assertEqual(parsed["subject"], "Binance<>Youappi ROAS weekly report")
        self.assertEqual(parsed["body"], "Hi, Hope everything goes well!")

    def test_missing_subject_fails_closed(self):
        with self.assertRaises(RuntimeError):
            CREATE_DRAFT.parse_email_draft("To: first@example.com\n\nbody")

    def test_empty_body_fails_closed(self):
        with self.assertRaises(RuntimeError):
            CREATE_DRAFT.parse_email_draft("To: first@example.com\nSubject: s\n\n   ")

    def _create_result(self, attachments, size):
        return {
            "draftId": "r123",
            "message": {"id": "m1", "labelIds": ["DRAFT"]},
            "attachments": [{"filename": name, "size": size} for name in attachments],
        }

    def _get_result(self, to, cc, subject):
        headers = [{"name": "To", "value": to}, {"name": "Subject", "value": subject}]
        if cc:
            headers.append({"name": "Cc", "value": cc})
        return {"draft": {"message": {"payload": {"headers": headers}}}}

    def test_create_draft_always_blocks_sending(self):
        captured = {}

        def fake_run(gog, args, label):
            captured["args"] = args
            self.assertIn("--gmail-no-send", args)
            return self._create_result([], 0)

        with patch.object(CREATE_DRAFT, "run_gog", side_effect=fake_run):
            CREATE_DRAFT.create_draft("gog", "reports@example.com", {"to": "first@example.com", "cc": "", "subject": "s", "body": "hello"}, [])
        self.assertIn("--body-file", captured["args"])

    def test_update_draft_always_passes_cc_and_to_for_deterministic_rebuild(self):
        captured = {}

        def fake_run(gog, args, label):
            captured["args"] = args
            self.assertIn("--gmail-no-send", args)
            return self._create_result([], 0)

        with patch.object(CREATE_DRAFT, "run_gog", side_effect=fake_run), \
                 patch.object(CREATE_DRAFT, "get_draft", return_value=self._get_result("first@example.com", "", "s")):
                CREATE_DRAFT.update_draft("gog", "reports@example.com", "r999", {"to": "first@example.com", "cc": "", "subject": "s", "body": "hello"}, [])
        self.assertIn("update", captured["args"])
        self.assertIn("r999", captured["args"])
        # gog rebuilds the message on update: an omitted --cc would keep the old
        # value, so the script must always pass it (even empty) explicitly.
        self.assertIn("--cc", captured["args"])
        cc_index = captured["args"].index("--cc")
        self.assertTrue(cc_index + 1 < len(captured["args"]))

    def test_validate_rejects_recipient_mismatch(self):
        create_result = self._create_result([], 0)
        get_result = self._get_result("different@example.com", "", "s")
        draft = {"to": "first@example.com", "cc": "", "subject": "s", "body": "hello"}
        with self.assertRaises(RuntimeError):
            CREATE_DRAFT.validate_created_draft(create_result, get_result, draft, [])

    def test_validate_rejects_missing_attachment(self):
        with tempfile.TemporaryDirectory() as tmp:
            attachment = Path(tmp) / "report.xlsx"
            attachment.write_bytes(b"x" * 10)
            create_result = self._create_result([], 0)
            get_result = self._get_result("first@example.com", "", "s")
            draft = {"to": "first@example.com", "cc": "", "subject": "s", "body": "hello"}
            with self.assertRaises(RuntimeError):
                CREATE_DRAFT.validate_created_draft(create_result, get_result, draft, [attachment])

    def test_validate_rejects_non_draft_label(self):
        create_result = self._create_result([], 0)
        create_result["message"]["labelIds"] = ["INBOX"]
        get_result = self._get_result("first@example.com", "", "s")
        draft = {"to": "first@example.com", "cc": "", "subject": "s", "body": "hello"}
        with self.assertRaises(RuntimeError):
            CREATE_DRAFT.validate_created_draft(create_result, get_result, draft, [])

    def test_validate_passes_on_exact_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            attachment = Path(tmp) / "report.xlsx"
            attachment.write_bytes(b"x" * 10)
            create_result = self._create_result([attachment.name], 10)
            get_result = self._get_result("first@example.com, second@example.com", "reviewer@example.com", "s")
            draft = {"to": "second@example.com, first@example.com", "cc": "reviewer@example.com", "subject": "s", "body": "hello"}
            draft_id = CREATE_DRAFT.validate_created_draft(create_result, get_result, draft, [attachment])
            self.assertEqual(draft_id, "r123")


class AppsFlyerHeadedSessionTest(unittest.TestCase):
    def test_cloudfront_403_relaunches_the_session_headed(self):
        blocked = {
            "authenticated": False,
            "href": "https://hq1.appsflyer.com/apps/myapps",
            "title": "ERROR: The request could not be satisfied",
            "errorPage": True,
            "loginPage": False,
            "readyState": "complete",
        }
        ready = {**blocked, "authenticated": True, "title": "AppsFlyer", "errorPage": False}
        calls = []

        def fake_run(session, *args, json_output=False, headed=False):
            calls.append((args, headed))
            if args[0] == "eval":
                return blocked if len(calls) < 3 else ready
            return ""

        with patch.object(EXPORT, "run_browser", side_effect=fake_run):
            state = EXPORT.ensure_origin(
                "session", EXPORT.APPSFLYER_ORIGIN, "/apps/myapps", "true",
                attempts=1, delay_seconds=0, headed=True,
            )
        self.assertTrue(state["authenticated"])
        self.assertIn(("close",), [args for args, _ in calls])
        self.assertTrue(any(headed for args, headed in calls if args[0] == "open"))

    def test_appsflyer_export_skips_an_app_that_returns_no_rows(self):
        header = "Media Source,Campaign,Users,Cost,Average eCPI," + ",".join(
            f"revenue - sum - day {day}" for day in range(1, 8)
        )
        populated = f"{header}\nyouappi_int,BD_SOUTHASIA_Youappi_All_Prospecting_FT_CTVEvergreen_20000101,10,5.00,0.50,1,2,3,4,5,6,7"
        empty = "Media Source,Campaign,Users,Cost,Average eCPI"
        responses = [
            {"ok": True, "status": 200, "text": json.dumps({"data": populated})},
            {"ok": True, "status": 200, "text": json.dumps({"data": empty})},
        ]

        def fake_run(session, *args, json_output=False, headed=False):
            if args[0] == "eval":
                if "export-csv" in args[1]:
                    return responses.pop(0)
                return {"authenticated": True, "href": "https://hq1.appsflyer.com/apps/myapps",
                        "title": "AppsFlyer", "errorPage": False, "loginPage": False}
            return ""

        with tempfile.TemporaryDirectory() as directory:
            output_path = Path(directory) / "ios.csv"
            args = argparse.Namespace(
                session="test-session", platform="ios",
                start=datetime(2026, 10, 14).date(), end=datetime(2026, 10, 20).date(),
                partial=False, output=output_path,
            )
            with patch.object(EXPORT, "run_browser", side_effect=fake_run):
                EXPORT.appsflyer(args)
            lines = [line for line in output_path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
            self.assertEqual(len(lines), 2)
            self.assertIn("revenue - sum - day 7", lines[0])
            self.assertIn("BD_SOUTHASIA", lines[1])


class AccuracyVerificationTest(unittest.TestCase):
    CAMPAIGN = "BD_SOUTHASIA_Youappi_All_Prospecting_FT_CTVEvergreen_20000101"

    def write_appsflyer(self, path, rows):
        header = "Media Source,Campaign,Users,Cost,Average eCPI," + ",".join(
            f"revenue - sum - day {day}" for day in range(1, 8)
        )
        with path.open("w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(header.split(","))
            for row in rows:
                writer.writerow(row)
        return path

    def write_all_spends(self, path, net_spend):
        with path.open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=ALL_SPENDS.EXPECTED_HEADERS)
            writer.writeheader()
            writer.writerow({
                "Spend Date": "2026-10-20", "Client": "Binance", "Vendor": "YouAppi",
                "Campaign": "Binance_CTV_BD_CPM_Demo_Youappi", "Click URL": "10102",
                "Gross Spend": str(net_spend), "Net Spend": str(net_spend), "Margin": "40",
                "Data Source": "automation_job", "Event Source": "manual",
            })
        return path

    def write_workbook(self, path, spend):
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "ROAS_1014_1020"
        sheet.cell(1, 1).value = "ROAS Report"
        headers = ["Media Source", "Campaign", "Country", "Users"] + [
            f"D{day} Rev ($)" for day in range(1, 8)
        ] + ["Spend ($)", "D7 ROAS"]
        for column, header in enumerate(headers, start=1):
            sheet.cell(3, column).value = header
        sheet.cell(4, 1).value = "youappi_int"
        sheet.cell(4, 2).value = self.CAMPAIGN
        sheet.cell(4, 3).value = "BD"
        sheet.cell(4, 4).value = 10
        for day in range(1, 8):
            sheet.cell(4, 4 + day).value = float(day)
        sheet.cell(4, 12).value = float(spend)
        sheet.cell(4, 13).value = 7.0 / float(spend)
        sheet.cell(5, 1).value = "TOTAL"
        sheet.cell(5, 4).value = 10
        for day in range(1, 8):
            sheet.cell(5, 4 + day).value = float(day)
        sheet.cell(5, 12).value = float(spend)
        sheet.cell(5, 13).value = 7.0 / float(spend)
        workbook.save(path)
        return path

    def build(self, directory, all_spends_spend, workbook_spend):
        directory = Path(directory)
        ios = self.write_appsflyer(directory / "ios.csv", [[
            "youappi_int", self.CAMPAIGN, 10, 5.00, 0.50, 1, 2, 3, 4, 5, 6, 7,
        ]])
        android = self.write_appsflyer(directory / "android.csv", [])
        all_spends = self.write_all_spends(directory / "all-spends.csv", all_spends_spend)
        final = self.write_workbook(directory / "final.xlsx", workbook_spend)
        return ios, android, all_spends, final

    def run_checker(self, directory, all_spends_spend, workbook_spend):
        directory = Path(directory)
        ios, android, all_spends, final = self.build(directory, all_spends_spend, workbook_spend)
        output = directory / "accuracy.json"
        argv = [
            "verify_final_accuracy.py",
            "--period", f"2026-10-14|2026-10-20|{final}|{ios}|{android}|{all_spends}",
            "--output", str(output),
        ]
        with patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()):
            ACCURACY.main()
        return json.loads(output.read_text())

    def test_correct_workbook_passes_every_check(self):
        with tempfile.TemporaryDirectory() as directory:
            audit = self.run_checker(directory, 100.00, 100.00)
            self.assertEqual(audit["status"], "passed")
            self.assertEqual(audit["checks_failed"], 0)
            self.assertGreater(audit["checks_total"], 10)

    def test_wrong_spend_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            ios, android, all_spends, final = self.build(directory, 100.00, 150.00)
            output = directory / "accuracy.json"
            argv = [
                "verify_final_accuracy.py",
                "--period", f"2026-10-14|2026-10-20|{final}|{ios}|{android}|{all_spends}",
                "--output", str(output),
            ]
            with patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit):
                    ACCURACY.main()
            audit = json.loads(output.read_text())
            self.assertEqual(audit["status"], "failed")
            self.assertGreater(audit["checks_failed"], 0)

    def test_delivery_rejects_an_accuracy_audit_for_a_different_workbook(self):
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            final = directory / "final.xlsx"
            final.write_bytes(b"final")
            audit = {
                "status": "passed", "version": 1, "checks_failed": 0,
                "periods": [{
                    "period": {"start": "2026-10-14", "end": "2026-10-20"},
                    "status": "passed", "checks_total": 3, "checks_failed": 0,
                    "final_sha256": "0" * 64,
                }],
            }
            with self.assertRaisesRegex(RuntimeError, "different workbook"):
                DELIVERY.validate_accuracy_period(audit, "2026-10-14", "2026-10-20", DELIVERY.sha256(final))


if __name__ == "__main__":
    unittest.main()
