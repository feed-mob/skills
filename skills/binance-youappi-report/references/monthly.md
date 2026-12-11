# Monthly Branch

Use the previous-calendar-month `completed` period and exact final workbook name in `filenames[0]` returned by:

```bash
python "$SKILL_DIR/scripts/report_dates.py" monthly --as-of YYYY-MM-DD
```

## Client Reports

Download one Client Reports workbook:

```bash
python "$SKILL_DIR/scripts/export_browser_data.py" \
  --session binance-youappi-report client-reports \
  --report-type monthly \
  --start MONTH_START --end MONTH_END \
  --weekly-range 'CURRENT_WEEKLY_FORM_RANGE' \
  --output artifacts/binance-youappi/monthly-AS_OF/sources/client-reports/ROAS_Report_MONTH_START_MONTH_END.xlsx
```

`--weekly-range` preserves the weekly form value required by the endpoint. Validate the source workbook with `scripts/validate_monthly_xlsx.py --start MONTH_START --end MONTH_END` and confirm its month in the sheet. Run `repair_country_cells.py` after recording country decisions.

## AppsFlyer

Export iOS and Android for the monthly completed period with `allow_partial_period_data: false` (omit `--partial`). Follow the [AppsFlyer contract](report-sop.md#appsflyer-contract) and save both CSVs under `artifacts/binance-youappi/monthly-AS_OF/sources/appsflyer/`.

## FeedMob All Spends

Export and validate the completed period using the [All Spends contract](report-sop.md#feedmob-all-spends-contract). Save the CSV as `sources/all-spends/MONTH_START_MONTH_END-all-spends.csv` within the invocation directory.

## Final Workbook

Use the validated and country-repaired monthly Client Reports workbook as `generate_final_report.py --template`. Preserve its complete 13-column presentation, including the report title, spacer row, sheet name, styling, `Spend ($)`, total row, and `D7 ROAS`. Replace only report values with AppsFlyer metrics, validated FeedMob Admin All Spends Net Spend, and recalculated formulas.

Run the [independent verification](report-sop.md#independent-verification) with one period record for the attachment before delivery.

## Email Draft

Use the existing approved monthly To and CC lists from the report owner’s private configuration.

Subject: `Binance <> YouAppi Monthly ROAS report`

Write the headers and the body below into `artifacts/binance-youappi/monthly-AS_OF/final/email-draft.txt`, separated by one blank line. Replace `[YYYY-MM]` with the computed report month:

```text
Hi, Hope everything goes well! Here is the Binance<>Youappi ROAS Monthly report for [YYYY-MM] for your review.

Please let me know if you have any questions or comments.

Thanks & Best regards,

QA Team.
```

## Gmail Draft

Create the [Gmail draft](report-sop.md#gmail-draft) with the one verified monthly workbook.
