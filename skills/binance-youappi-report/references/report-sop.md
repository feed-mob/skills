# Binance <> Youappi Shared SOP

Read this with the selected [weekly](weekly.md) or [monthly](monthly.md) branch.

## Setup

- Set `SKILL_DIR` to the installed skill directory that contains `SKILL.md`. Run the commands from a private working directory outside the skills checkout. Before saving the date command output, create the invocation’s `audits/` directory.
- Install Python with `openpyxl` for workbook operations, LibreOffice (`soffice` on `PATH`) for recalculation, `agent-browser` for exports, and `gog` for Gmail draft creation. AppsFlyer needs a headed display.
- Obtain the approved Client Reports and FeedMob Admin HTTPS origins and export `BINANCE_CLIENT_REPORTS_ORIGIN` and `BINANCE_FEEDMOB_ADMIN_ORIGIN`. Obtain the Binance client and YouAppi vendor IDs and set `BINANCE_CLIENT_ID` and `YOUAPPI_VENDOR_ID` in the shell for the commands below.
- Use the AppsFlyer account with access to the Binance Global and Thailand apps and the approved Completed and Partial cohort views. Obtain the existing branch-specific To and CC lists and approved Gmail account (`BINANCE_GMAIL_ACCOUNT`) from the report owner’s private configuration.

## Artifact Layout

Put every generated or downloaded file under one invocation directory:

```text
artifacts/binance-youappi/<type>-<as_of>/
├── sources/
│   ├── client-reports/
│   ├── appsflyer/
│   └── all-spends/
├── audits/
└── final/
```

Use the `type` and `as_of` returned by `report_dates.py`. Final email attachments belong in `final/`; raw downloads belong in `sources/`; validation JSON belongs in `audits/`.

Save the `report_dates.py` JSON to `audits/report-dates.json`; `validate_delivery.py` reads it to confirm the periods it audits are the ones this invocation computed.

## Fixed Sources

- AppsFlyer media source: `youappi_int`
- AppsFlyer iOS apps: `id1436799971` (Global), `id6450774618` (Thailand)
- AppsFlyer Android apps: `com.binance.dev` (Global), `com.cloud.thailand` (Thailand)

Source roles are distinct:

- **Client Reports:** required visual template, Country-cell repair, and spend reconciliation source.
- **AppsFlyer:** sole source for Media Source, Campaign, Country, Users, and D1–D7 Revenue.
- **FeedMob Admin All Spends:** primary source for `Spend ($)`, using `Net Spend` aggregated across every exported row.

Reconciliation compares FeedMob Admin All Spends Net Spend directly against Client Reports Spend ($). Vendor partner reports from external APIs or partner exports are not required. AppsFlyer `Cost` is allowed only after a refreshed mismatch and explicit user selection.

## Authentication

Use restored browser sessions on every command:

- Client Reports and FeedMob Admin: `binance-youappi-report`
- AppsFlyer: `binance-youappi-appsflyer`

The export script checks an authenticated page before requesting data. For missing or rejected sessions, follow the [login runbook](login.md).

## AppsFlyer Contract

Every period requires both platform exports from `/cohort/export-csv`:

- User acquisition; User lifetime performance
- Group by Media Source + Campaign
- cumulative revenue
- `period: [1,2,3,4,5,6,7]`; exclude Day 0

Use `scripts/export_browser_data.py appsflyer`; it supplies the fixed app IDs and rejects Day 0 or missing D1–D7 columns. An app with no installs in the period answers with a header-only CSV, and the export skips it; only an error saying the platform returned no valid CSV data means the whole period is empty.

Run once per platform and period. For the weekly Partial period add `--partial` and `--audit-output` as described in the [weekly branch](weekly.md#appsflyer).

```bash
python "$SKILL_DIR/scripts/export_browser_data.py" \
  --session binance-youappi-appsflyer appsflyer \
  --platform PLATFORM --start PERIOD_START --end PERIOD_END \
  --output artifacts/binance-youappi/TYPE-AS_OF/sources/appsflyer/PERIOD-PLATFORM.csv
```

## FeedMob All Spends Contract

Export one CSV per output period through authenticated Admin All Spends. Filter by the Binance client, YouAppi vendor, and exact period. Include every Click URL in that scope. The script tries the WebMCP export and falls back to the standard All Spends CSV export when the tool is unavailable or fails.

```bash
python "$SKILL_DIR/scripts/export_browser_data.py" \
  --session binance-youappi-report all-spends \
  --start PERIOD_START --end PERIOD_END \
  --client-id "$BINANCE_CLIENT_ID" --vendor-id "$YOUAPPI_VENDOR_ID" \
  --output artifacts/binance-youappi/TYPE-AS_OF/sources/all-spends/PERIOD-all-spends.csv
```

Validate and aggregate it before generation:

```bash
python "$SKILL_DIR/scripts/validate_all_spends.py" \
  artifacts/binance-youappi/TYPE-AS_OF/sources/all-spends/PERIOD-all-spends.csv \
  --start PERIOD_START --end PERIOD_END \
  --client-id "$BINANCE_CLIENT_ID" --vendor-id "$YOUAPPI_VENDOR_ID" \
  --output artifacts/binance-youappi/TYPE-AS_OF/audits/PERIOD-all-spends.json
```

The validator fails on unexpected headers, wrong client/vendor, out-of-period rows, invalid Click URL IDs, ambiguous country formats, or one Click URL mapped to multiple campaigns. It records every data source, including manual rows that a partner-derived query could omit.

## Country Decisions for New Campaign Formats

After downloading all sources and before running country repair or validation, inspect the unique campaign names in the Client Reports workbooks, both AppsFlyer exports, and All Spends CSV. The agent (LLM) decides the country for an unrecognized format, not a network call hidden inside a report script. Use only a country explicitly present as a whole campaign token; check it against independent source evidence (for example, matching AppsFlyer iOS/Android campaigns and the All Spends country inferred from its separate legacy campaign name). Client Reports Country cells may contain the placeholder `FT`; never use that as corroboration. Do not treat a region such as EMEA, a channel such as CTV, or an arbitrary two-letter token as a country. Conflicting *country* evidence or uncertainty blocks the report and requires the user's input.

Always write an invocation-scoped `audits/country-decisions.json`; use an empty `decisions` object when every campaign follows a known format. For each unrecognized campaign, include the exact campaign, selected uppercase country, and an evidence note. This is a decision record, **not** the final delivery audit. Do not mark it passed until every entry has been reviewed. Example shape:

```json
{"status":"passed","version":1,"decisions":{"KZ_EMEA_Youappi_Example":{"country":"KZ","evidence":"KZ appears in both AppsFlyer platform campaigns and the corresponding All Spends campaign."}}}
```

Set `export BINANCE_COUNTRY_DECISIONS=/absolute/path/to/artifacts/binance-youappi/TYPE-AS_OF/audits/country-decisions.json` in the shell running **every** later script (including repair, All Spends validation, reconciliation, merge/generation, final validation, and the accuracy verification). Country decisions must use ISO 3166-1 alpha-2 or the established `UAE` business code. Known formats still use deterministic parsing; unknown formats are resolved only by exact campaign lookup in this decision record. If a new unknown campaign appears later or the record is missing/invalid, stop; never guess from a regex or change the parser to force a pass. Keep the record in the invocation directory and include it as both `validate_delivery.py --country-decisions` and a delivery `--source` file. Generation records its SHA-256; delivery checks the current record against **each** generation audit.

## Reconciliation and User Choice

For every period, run `scripts/reconcile_spend.py` with the validated All Spends audit and the country-repaired Client Reports workbook. It compares Client Reports `Spend ($)` (overall total and per-country) with FeedMob Admin All Spends `Net Spend`.

```bash
python "$SKILL_DIR/scripts/reconcile_spend.py" \
  --all-spends-audit artifacts/binance-youappi/TYPE-AS_OF/audits/PERIOD-all-spends.json \
  --client-report artifacts/binance-youappi/TYPE-AS_OF/sources/client-reports/CLIENT_REPORT.xlsx \
  --output artifacts/binance-youappi/TYPE-AS_OF/audits/PERIOD-reconciliation.json
```

If the audit mismatches, complete one refresh cycle before requesting a spend source choice:

1. Open All Spends in the restored FeedMob Admin browser session and filter by the mismatched period’s inclusive dates, Binance client, and YouAppi vendor. Clear any campaign filter.
2. Verify the date range, Binance client, YouAppi vendor, and empty campaign filter. Click **REFRESH DATA** and confirm that the page acknowledges the refresh request. A page reload or CSV download alone does not trigger this data refresh.
3. Wait about five minutes after the refresh request is accepted, then check Direct Spends again. Use a background wait so the agent can continue other work and resume the recheck.
4. Download fresh All Spends and Client Reports exports for the same period. Repair the Client Reports country cells, validate the All Spends CSV, and rerun `scripts/reconcile_spend.py` with the invocation's country decisions. Check the mismatched countries and dates for missing rows, including the final day of the period.

If the refresh cannot be triggered or its acceptance cannot be confirmed, report the blocker and request help completing this refresh cycle. If the refreshed audit still mismatches after the wait and fresh exports, stop before generation and ask the user to choose:

- `feedmob`: use validated All Spends Net Spend by country.
- `appsflyer`: use AppsFlyer Cost aggregated across iOS+Android by country.

Record the explicit choice:

```bash
python "$SKILL_DIR/scripts/select_net_spend_source.py" \
  --net-spend-audit artifacts/binance-youappi/TYPE-AS_OF/audits/PERIOD-reconciliation.json \
  --source feedmob \
  --confirmed-by user \
  --output artifacts/binance-youappi/TYPE-AS_OF/audits/PERIOD-spend-selection.json
```

The choice resolves only the reconciliation blocker. All Spends country coverage, AppsFlyer conservation, formulas, and presentation remain fail-closed.

## Final Workbook Contract

Preserve the validated, country-repaired Client Reports workbook as the visual template. Do not replace its title row, spacer row, sheet name, fonts, fills, borders, row heights, column widths, number formats, total-row styling, or disclosures.

Use AppsFlyer iOS+Android exclusively for `Media Source`, `Campaign`, `Country`, `Users`, and D1–D7 Revenue. When reconciliation passes, use validated All Spends Net Spend for `Spend ($)`. After a refreshed mismatch, use the explicit user-selected source: All Spends Net Spend or AppsFlyer Cost. Recalculate `D7 ROAS` as `D7 Revenue / Spend` with the template formula pattern.

```bash
python "$SKILL_DIR/scripts/generate_final_report.py" \
  --ios artifacts/binance-youappi/TYPE-AS_OF/sources/appsflyer/PERIOD-ios.csv \
  --android artifacts/binance-youappi/TYPE-AS_OF/sources/appsflyer/PERIOD-android.csv \
  --template artifacts/binance-youappi/TYPE-AS_OF/sources/client-reports/CLIENT_REPORT.xlsx \
  --all-spends-audit artifacts/binance-youappi/TYPE-AS_OF/audits/PERIOD-all-spends.json \
  --reconciliation-audit artifacts/binance-youappi/TYPE-AS_OF/audits/PERIOD-reconciliation.json \
  --output artifacts/binance-youappi/TYPE-AS_OF/final/FINAL_FILENAME.xlsx \
  > artifacts/binance-youappi/TYPE-AS_OF/audits/PERIOD-generation.json
```

For a reconciliation mismatch, include `--spend-selection` with the recorded user selection. If reconciliation passes, omit that flag.

Recalculate only through the presentation-preserving wrapper, then run the independent final validator:

```bash
python "$SKILL_DIR/scripts/recalc_preserving_format.py" \
  artifacts/binance-youappi/TYPE-AS_OF/final/FINAL_FILENAME.xlsx \
  > artifacts/binance-youappi/TYPE-AS_OF/audits/PERIOD-recalc.json

python "$SKILL_DIR/scripts/validate_final_report.py" \
  --final artifacts/binance-youappi/TYPE-AS_OF/final/FINAL_FILENAME.xlsx \
  --template artifacts/binance-youappi/TYPE-AS_OF/sources/client-reports/CLIENT_REPORT.xlsx \
  --output artifacts/binance-youappi/TYPE-AS_OF/audits/PERIOD-final-validation.json
```

The delivered table retains exactly:

`Media Source, Campaign, Country, Users, D1 Rev ($), D2 Rev ($), D3 Rev ($), D4 Rev ($), D5 Rev ($), D6 Rev ($), D7 Rev ($), Spend ($), D7 ROAS`

## Independent verification

Recompute the finished numbers from the raw sources before delivery. `scripts/verify_final_accuracy.py` reads the raw AppsFlyer CSVs, the raw All Spends CSV, and the final workbook, then recomputes Users, D1–D7 revenue, Spend, and D7 ROAS per country and compares them cell by cell. It imports only the country-name resolver, never the generator, so an aggregation bug in the generator cannot hide from it.

```bash
python "$SKILL_DIR/scripts/verify_final_accuracy.py" \
  --period "START|END|FINAL|IOS|ANDROID|ALL_SPENDS" \
  --output artifacts/binance-youappi/TYPE-AS_OF/audits/accuracy-verification.json
```

Pass one period record per attachment. The script fails closed: any mismatch, missing country, duplicate row, or wrong total row exits non-zero and records the failing check. Fix the cause at the source and re-run generation, recalculation, and the verification.

## Country Coverage Gate

For every output period:

1. Extract countries dynamically from reviewed AppsFlyer and All Spends campaign formats.
2. Require exactly one final AppsFlyer row per country before assigning country-level Spend.
3. Require the normalized AppsFlyer country set to equal the normalized All Spends country set.
4. Treat Client Reports-only countries as informational; they do not create final rows.
5. Unknown formats require an evidence-backed LLM country decision recorded before validation; ambiguous or conflicting evidence blocks delivery.

Historical countries retain this preferred display order:

`BD, PK, AR, BR, CO, IN, MX, PE, TR, UAE`

Additional countries sort alphabetically after that list.

## Client Reports QA

Validate with the selected branch validator, then run `scripts/repair_country_cells.py`. Client Reports are a separate template source; do not compare their Users or Revenue with the AppsFlyer-generated final workbook.

## Delivery Gate

Build `audits/delivery-audit.json` with `scripts/validate_delivery.py`. Pass `--type`, `--as-of`, `--dates` pointing to `audits/report-dates.json`, and `--email-draft` pointing to `final/email-draft.txt`. Pass every raw source as a separate `--source` argument, and one pipe-delimited `--period` record per attachment:

`START|END|FINAL|TEMPLATE|GENERATION_JSON|ALL_SPENDS_JSON|RECONCILIATION_JSON|RECALC_JSON|FINAL_VALIDATION_JSON`

Pass `--country-decisions artifacts/binance-youappi/TYPE-AS_OF/audits/country-decisions.json` and `--accuracy-audit artifacts/binance-youappi/TYPE-AS_OF/audits/accuracy-verification.json` as well, and list both as `--source` entries. For weekly delivery, supply the attestation and flags in [Saturday coverage](weekly.md#saturday-coverage).

The command fails closed if any artifact is missing, periods or final filenames mismatch `audits/report-dates.json`, the country decisions changed since generation, the accuracy verification is missing or was verified against a different workbook, a mismatch lacks a matching user-confirmed selection, or any All Spends, AppsFlyer conservation, formula-recalculation, or presentation gate fails. The delivery audit is scoped to the **local invocation directory**: its source paths and SHA-256 checksums document local files, not a portable archive. Raw CSV/ZIP exports may be excluded from Git; share them only through an approved private artifact channel before claiming that a fresh checkout can reproduce the report.

`final/email-draft.txt` carries the message the Gmail draft uses. Write `To:`, `CC:`, and `Subject:` header lines, then one blank line and the body. Use the approved recipient list and the selected branch’s subject and body.

## Gmail Draft

After the delivery audit passes, run the draft command with the approved account and one `--attach` per filename in `report-dates.json`. The command below shows one attachment. Add the Partial workbook for weekly delivery.

```bash
python "$SKILL_DIR/scripts/create_email_draft.py" \
  --account "$BINANCE_GMAIL_ACCOUNT" \
  --email-draft artifacts/binance-youappi/TYPE-AS_OF/final/email-draft.txt \
  --attach artifacts/binance-youappi/TYPE-AS_OF/final/FINAL_FILENAME \
  --output artifacts/binance-youappi/TYPE-AS_OF/audits/gmail-draft.json
```

Use an authorized `gog` session for the approved account with Gmail read and compose access. The script invokes `gog` with `--gmail-no-send` and verifies the DRAFT label, recipients, subject, and attachments. To update an existing draft for the same invocation, pass `--update-draft-id` with the `draft_id` from `audits/gmail-draft.json` and include every attachment again. Handoff the verified draft to the report owner for review and manual send.
