# Weekly Branch

## Deadline and report dates

The report owner reviews the validated Gmail draft and manually sends it by **Sunday at 23:00 Pacific (`America/Los_Angeles`)** each week, starting Sunday, `2026-12-13`. The first deadline is Monday, `2026-12-14` at 15:00 in Singapore and Beijing. In those cities the deadline is Monday 15:00 during PST (07:00 UTC) and Monday 14:00 during PDT (06:00 UTC).

Use the `completed` and `partial` periods and exact `filenames` returned by:

```bash
python "$SKILL_DIR/scripts/report_dates.py" weekly --as-of YYYY-MM-DD
```

Pass the intended **Pacific Sunday** as `--as-of` for early preparation, retries, and backfills. For the first deadline, use `--as-of 2026-12-13` even when the local date in Asia is already Monday. The CLI rejects non-Sunday dates.

Both periods run Sunday through Saturday inclusive. `partial.end` is the day before `as_of`, and `completed` is the preceding week. Use the returned `start` and `end` for each period and save the final workbooks under `final/` using `filenames[0]` for Completed and `filenames[1]` for Partial.

## Client Reports

Download the weekly Client Reports ZIP:

```bash
python "$SKILL_DIR/scripts/export_browser_data.py" \
  --session binance-youappi-report client-reports \
  --report-type weekly \
  --start COMPLETED_START --end COMPLETED_END \
  --partial-start PARTIAL_START --partial-end PARTIAL_END \
  --output artifacts/binance-youappi/weekly-AS_OF/sources/client-reports/binance_youappi_roas_report.zip
```

Validate and extract using `scripts/validate_report_zip.py --report-type weekly --output-dir` with the invocation’s `sources/client-reports/` directory. Pass `--expect-period START:END` once for each computed period. If the filename check warns, confirm each period in the sheet before proceeding. Keep the source workbooks in `sources/client-reports/` and run `repair_country_cells.py` on both after recording country decisions.

## AppsFlyer

For the Completed window, use the approved Completed cohort view and export iOS and Android with `allow_partial_period_data: false` (omit `--partial`).

For the Partial window, use the approved Partial cohort view and export iOS and Android with `--partial` (`allow_partial_period_data: true`). The [AppsFlyer contract](report-sop.md#appsflyer-contract) gives the export command. Use the dates in `report-dates.json` for each platform.

Save all four AppsFlyer CSVs under the invocation’s `sources/appsflyer/`. For each Partial export pass `--audit-output` with a separate audit path, such as `audits/partial-ios-export.json` or `audits/partial-android-export.json`. This records the request dates, partial flag, per-app response counts, and CSV checksum.

### Saturday coverage

1. Inspect the AppsFlyer cohort source separately for iOS and Android. For each platform, find a dated observation showing activity on `partial.end`. If Saturday had zero activity, obtain explicit AppsFlyer source confirmation that the platform’s cohort data refreshed through that Saturday and showed zero activity. Request dates, weekly aggregate counts and optional export metadata alone cannot establish Saturday coverage.
2. If either platform lacks that evidence, hold delivery. Report the missing platform and date if the deadline arrives, then retry with the same Pacific Sunday `--as-of`.
3. Once both observations are available, write `audits/saturday-coverage.json` in the invocation directory with `version` set to `1`, `target_date` set to `partial.end`, and `status` set to `passed`. Under `platforms.ios` and `platforms.android`, set `covered` to `true`. Set `zero_activity` to `false` for observed Saturday activity or `true` for confirmed zero activity. In each `evidence` string, identify the AppsFlyer source inspected, the Saturday date and the activity observed or the explicit refresh-through date and zero result. Include enough detail for the report owner to locate the observation.

Pass the attestation path to `scripts/validate_delivery.py` as both `--saturday-coverage` and `--source`. The local validator checks the target date, required fields and nonempty evidence text, then records the platform entries and file hash in the delivery audit. Verifying AppsFlyer freshness requires the source inspection in step 1.

## Workbooks and delivery

Follow the [shared SOP](report-sop.md) for both periods. Export and validate one All Spends CSV per period, reconcile spend, generate each workbook from its corresponding repaired template, and pass one record per attachment to independent verification and delivery validation, in Completed then Partial order.

## Email Draft

Use the existing approved weekly To and CC lists from the report owner’s private configuration.

Subject: `Binance<>Youappi ROAS weekly report`

Write the headers and the body below into `artifacts/binance-youappi/weekly-AS_OF/final/email-draft.txt`, separated by one blank line. Replace only the bracketed values from `report_dates.py`:

```text
Hi, Hope everything goes well! Here is the Binance<>Youappi ROAS weekly report for the period [completed-start] to [partial-end] for your review.

Please find the attached two reports for your reference:

1.ROAS Report ([completed-start] to [completed-end])

2.ROAS Report (Partial Data) ([partial-start] to [partial-end])

Please review the attached reports and let me know if you have any questions or comments.

Thanks & Best regards,

QA Team.
```

## Gmail Draft

Create the [Gmail draft](report-sop.md#gmail-draft) with both final workbooks in Completed then Partial order.
