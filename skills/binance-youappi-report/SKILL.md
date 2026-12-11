---
name: binance-youappi-report
description: Run one Binance<>Youappi weekly or monthly ROAS report.
disable-model-invocation: true
---

# Binance <> Youappi Report

Run the requested `weekly` or `monthly` branch. Use a private working directory for report files and set `SKILL_DIR` to the absolute path of this installed skill. See [setup](references/report-sop.md#setup) for the operator-supplied settings and tools.

## User Schedule Advice

- **Weekly:** Use the [weekly deadline and report dates](references/weekly.md#deadline-and-report-dates) for scheduling advice.
- **Monthly:** The 8th at 16:00–17:00. Deliver Completed Data for the entire previous calendar month.

## Steps

1. **Lock one branch.** Select `weekly` or `monthly` per invocation. Follow the date command in the [weekly](references/weekly.md) or [monthly](references/monthly.md) reference and save its JSON under the [shared artifact layout](references/report-sop.md#artifact-layout). Use that JSON for every period and final filename in this invocation.

2. **Acquire every source.** Use the selected branch to download Client Reports and both AppsFlyer platforms. Export [All Spends](references/report-sop.md#feedmob-all-spends-contract) for each period. Follow the [login runbook](references/login.md) if a session fails. Complete when every source file exists, the Client Reports export passes its branch validator, and the raw CSVs pass their shape checks. Run country-dependent checks after recording country decisions.

3. **Resolve countries, reconcile spend, and generate.** Follow [country decisions](references/report-sop.md#country-decisions-for-new-campaign-formats) before repairing Client Reports and validating All Spends. Follow [reconciliation](references/report-sop.md#reconciliation-and-user-choice) for each period, including a refresh and an explicit user choice if spend still differs. Apply the [country coverage gate](references/report-sop.md#country-coverage-gate) and [final workbook contract](references/report-sop.md#final-workbook-contract). Complete when generation, formula recalculation, and workbook validation pass for each period. Resolve failures from source evidence and keep the scripts and country rules fixed during the run.

4. **Verify independently.** Run the [raw-source verification](references/report-sop.md#independent-verification) for every attachment and save the passing audit. Fix any mismatch at the source, rerun generation, and verify again.

5. **Prepare delivery.** Use the selected branch’s email template and the approved recipients. For weekly reports, complete the [Saturday coverage check](references/weekly.md#saturday-coverage). Follow the [delivery gate](references/report-sop.md#delivery-gate) and [Gmail draft procedure](references/report-sop.md#gmail-draft). Complete when the delivery audit passes and the verified draft with every attachment is ready for human review and send.
