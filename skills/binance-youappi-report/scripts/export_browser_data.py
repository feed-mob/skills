#!/usr/bin/env python3
"""Export Binance<>Youappi reports through an authenticated agent-browser session.

This wrapper avoids copying browser cookies into curl. It runs fetch() in the page
context and writes the returned payload to disk after validating its shape.
"""

import argparse
import base64
import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode, urlsplit

APPSFLYER_ORIGIN = "https://hq1.appsflyer.com"
IOS_APP_IDS = ["id1436799971", "id6450774618"]
ANDROID_APP_IDS = ["com.binance.dev", "com.cloud.thailand"]

RESOLVE_SELECT_ID_JS = """  const resolveSelectId = (targetName, val) => {
    if (!val) return "";
    const select = document.querySelector(`select[name="${targetName}"], [data-target$=".${targetName}"]`);
    if (!select) return val;
    const options = Array.from(select.options || []);
    const byVal = options.find(o => o.value === String(val));
    if (byVal) return byVal.value;
    const byText = options.find(o => o.text.trim().toLowerCase() === String(val).trim().toLowerCase());
    if (byText) return byText.value;
    return val;
  };"""


def iso_date(value):
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as exc:
        raise argparse.ArgumentTypeError("date must use YYYY-MM-DD") from exc


def required_origin(setting):
    origin = os.environ.get(setting, "").strip().rstrip("/")
    parts = urlsplit(origin)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or origin != f"https://{parts.netloc}"
        or parts.username is not None
    ):
        raise RuntimeError(f"set {setting} to the approved HTTPS origin (scheme and host only)")
    return origin


def run_browser(session, *args, json_output=False, headed=False):
    command = ["agent-browser", "--session", session, "--restore"]
    if headed:
        command.append("--headed")
    if json_output:
        command.append("--json")
    command.extend(args)
    result = subprocess.run(command, text=True, capture_output=True)
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"agent-browser failed: {detail}")
    if not json_output:
        return result.stdout
    try:
        envelope = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"agent-browser returned invalid JSON: {result.stdout[:500]}") from exc
    if not envelope.get("success"):
        raise RuntimeError(f"agent-browser request failed: {envelope.get('error')}")
    return envelope["data"].get("result")


def ensure_origin(session, origin, authenticated_path, authenticated_marker, attempts=10, delay_seconds=1, headed=False):
    target = origin + authenticated_path
    check = f"""
(() => {{
  const text = document.body?.innerText || '';
  const errorPage = /403 ERROR|request could not be satisfied|access denied|service unavailable/i.test(text);
  const loginPage = new RegExp('/auth/(login|google-verification)|/login(?:[/?#]|$)', 'i').test(location.pathname) ||
    /log in with google|forgot password|back to log in page/i.test(text);
  const marker = {authenticated_marker};
  return {{
    authenticated: location.origin === {json.dumps(origin)} && !errorPage && !loginPage && !!marker,
    href: location.href,
    title: document.title,
    errorPage,
    loginPage,
    readyState: document.readyState,
  }};
}})()
"""

    def wait_for_marker():
        state = None
        for attempt in range(attempts):
            state = run_browser(session, "eval", check, json_output=True)
            if state and state.get("authenticated"):
                return state
            # Login and access-error pages are terminal. A valid origin without the
            # SPA marker is normally still rendering, so retry without reopening it.
            if state and (state.get("errorPage") or state.get("loginPage")):
                break
            if attempt + 1 < attempts:
                time.sleep(delay_seconds)
        return state

    run_browser(session, "open", target, headed=headed)
    state = wait_for_marker()
    if state and state.get("authenticated"):
        return state
    # AppsFlyer's edge (CloudFront) rejects headless Chrome even when the restored
    # cookies are valid, so an access-error page on AppsFlyer means the browser
    # needs to run headed. Relaunch the session headed once before giving up.
    if headed and state and state.get("errorPage") and not state.get("loginPage"):
        try:
            try:
                run_browser(session, "close")
            except RuntimeError:
                pass
            run_browser(session, "open", target, headed=True)
        except RuntimeError as exc:
            raise RuntimeError(
                f"Could not relaunch the browser headed for {origin}: {exc}. "
                "A headed browser needs a desktop display; in an unattended run stop and report "
                "that a human login in a headed window is required."
            ) from exc
        state = wait_for_marker()
        if state and state.get("authenticated"):
            return state
    detail = state or {}
    failure = "rejected" if detail.get("errorPage") or detail.get("loginPage") else "did not become ready"
    raise RuntimeError(
        f"The saved browser session {failure} at {origin} "
        f"(url={detail.get('href')!r}, title={detail.get('title')!r}, "
        f"error_page={detail.get('errorPage')}, login_page={detail.get('loginPage')}, "
        f"ready_state={detail.get('readyState')!r}, attempts={attempts}). "
        f"Open it headed with: agent-browser --session {session} --restore --headed open {target} "
        "then complete login/SSO/2FA and rerun this command."
    )


def write_payload(output, encoded, minimum_bytes=1):
    try:
        payload = base64.b64decode(encoded, validate=True)
    except Exception as exc:
        raise RuntimeError("browser response was not valid base64") from exc
    if len(payload) < minimum_bytes:
        raise RuntimeError(f"download was unexpectedly small ({len(payload)} bytes)")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(payload)
    return len(payload)


def client_reports(args):
    ensure_origin(
        args.session,
        required_origin("BINANCE_CLIENT_REPORTS_ORIGIN"),
        "/",
        "document.body && !/sign in|log in|login/i.test(document.body.innerText)",
    )
    if args.report_type == "weekly":
        if not args.partial_start or not args.partial_end:
            raise RuntimeError("weekly export requires --partial-start and --partial-end")
        combined_start = args.start.strftime("%m/%d/%Y")
        combined_end = args.partial_end.strftime("%m/%d/%Y")
        date_range = f"{combined_start} - {combined_end}"
        commit = "Export Weekly Binance YouAppi ROAS Report"
        monthly_range = args.monthly_range or ""
        endpoint = "/binance_youappi_roas_reports/export.zip"
        expected_type = "ZIP"
    else:
        monthly_range = args.start.strftime("%m/%d/%Y") + " - " + args.end.strftime("%m/%d/%Y")
        date_range = args.weekly_range or monthly_range
        commit = "Export Monthly Binance YouAppi ROAS Report"
        endpoint = "/binance_youappi_roas_reports/export_monthly.xlsx"
        expected_type = "XLSX"

    script = f"""
(async () => {{
  const params = new URLSearchParams({{
    daterange: {json.dumps(date_range)},
    monthly_daterange: {json.dumps(monthly_range)},
    commit: {json.dumps(commit)}
  }});
  const response = await fetch({json.dumps(endpoint)} + '?' + params.toString(), {{
    credentials: 'include', headers: {{accept: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,application/zip,application/octet-stream,*/*'}}
  }});
  const buffer = await response.arrayBuffer();
  const bytes = new Uint8Array(buffer);
  let binary = '';
  for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return {{ok: response.ok, status: response.status, contentType: response.headers.get('content-type') || '', body: btoa(binary)}};
}})()
"""
    result = run_browser(args.session, "eval", script, json_output=True)
    if not result.get("ok"):
        raise RuntimeError(f"Client Reports export returned HTTP {result.get('status')}")
    if "html" in result.get("contentType", "").lower():
        raise RuntimeError(f"Client Reports returned HTML instead of {expected_type}; the session may have expired")
    size = write_payload(args.output, result["body"], minimum_bytes=100)
    if args.output.read_bytes()[:4] != b"PK\x03\x04":
        args.output.unlink(missing_ok=True)
        raise RuntimeError(f"Client Reports response is not a valid {expected_type} signature")
    print(json.dumps({
        "status": "downloaded", "bytes": size, "output": str(args.output),
        "endpoint": endpoint, "daterange": date_range, "monthly_daterange": monthly_range,
    }, indent=2))


def all_spends(args):
    date_range = f"{args.start.isoformat()} - {args.end.isoformat()}"
    client_val = str(getattr(args, "client", None) or getattr(args, "client_id", "") or "")
    vendor_val = str(getattr(args, "vendor", None) or getattr(args, "vendor_id", "") or "")
    campaign_val = str(getattr(args, "campaign", None) or getattr(args, "campaign_id", "") or "")

    if not client_val or not vendor_val:
        raise RuntimeError("all-spends requires client and vendor (pass --client/--client-id and --vendor/--vendor-id)")

    query = {
        "date_range": date_range,
        "client_id": client_val,
        "campaign_id": campaign_val,
        "vendor_id": vendor_val,
    }
    # If client/vendor are numeric, include them in the initial URL; otherwise load spends with date_range
    initial_params = {"date_range": date_range}
    if client_val.isdigit():
        initial_params["client_id"] = client_val
    if vendor_val.isdigit():
        initial_params["vendor_id"] = vendor_val
    authenticated_path = f"/spends?{urlencode(initial_params)}"
    ensure_origin(
        args.session,
        required_origin("BINANCE_FEEDMOB_ADMIN_ORIGIN"),
        authenticated_path,
        "/All Spends/i.test(document.body?.innerText || '') && "
        "(document.querySelector('button[formaction*=\"direct_spends\"]') || "
        "document.querySelector('[data-controller~=\"direct-spends-webmcp\"]'))",
    )
    script = f"""
(async () => {{
  const query = {json.dumps(query)};
  let webmcp = {{
    supported: false,
    tool: null,
    result: null,
  }};

{RESOLVE_SELECT_ID_JS}

  const resolvedClientId = resolveSelectId("client_id", query.client_id);
  const resolvedVendorId = resolveSelectId("vendor_id", query.vendor_id);
  const resolvedCampaignId = resolveSelectId("campaign_id", query.campaign_id);

  // 1. Check if browser and page support WebMCP tools
  if (typeof document !== 'undefined' && document.modelContext && typeof document.modelContext.getTools === 'function') {{
    try {{
      // Allow up to 2 seconds for Stimulus controller to register WebMCP tools
      let exportTool = null;
      for (let i = 0; i < 20; i++) {{
        const tools = await document.modelContext.getTools();
        exportTool = Array.isArray(tools) ? tools.find(t => t.name === "export_direct_spends_csv") : null;
        if (exportTool) break;
        await new Promise(resolve => setTimeout(resolve, 100));
      }}

      if (exportTool && typeof document.modelContext.executeTool === 'function') {{
        const toolInput = {{
          date_range: query.date_range,
          client: String(query.client_id),
          vendor: String(query.vendor_id),
        }};
        if (query.campaign_id) {{
          toolInput.campaign = String(query.campaign_id);
        }}
        const toolResult = await document.modelContext.executeTool(
          exportTool,
          JSON.stringify(toolInput)
        );
        webmcp = {{
          supported: true,
          tool: "export_direct_spends_csv",
          result: toolResult,
        }};
      }} else {{
        webmcp.reason = "export_direct_spends_csv tool not registered";
      }}
    }} catch (err) {{
      webmcp = {{
        supported: true,
        tool: "export_direct_spends_csv",
        error: String(err && err.message ? err.message : err),
        fallback: true,
      }};
    }}
  }} else {{
    webmcp.reason = "document.modelContext unavailable in browser";
  }}

  // 2. Fetch CSV payload to write to destination (standard / fallback path)
  const fetchParams = new URLSearchParams({{
    date_range: query.date_range,
    client_id: resolvedClientId,
    vendor_id: resolvedVendorId,
    campaign_id: resolvedCampaignId || "",
  }});
  const response = await fetch('/direct_spends.csv?' + fetchParams.toString(), {{
    credentials: 'include', headers: {{accept: 'text/csv,*/*'}}
  }});
  const buffer = await response.arrayBuffer();
  const bytes = new Uint8Array(buffer);
  let binary = '';
  for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return {{
    ok: response.ok,
    status: response.status,
    contentType: response.headers.get('content-type') || '',
    body: btoa(binary),
    resolved_client_id: resolvedClientId,
    resolved_vendor_id: resolvedVendorId,
    webmcp,
  }};
}})()
"""
    result = run_browser(args.session, "eval", script, json_output=True)
    if not result.get("ok"):
        raise RuntimeError(f"FeedMob All Spends export returned HTTP {result.get('status')}")
    if "csv" not in result.get("contentType", "").lower():
        raise RuntimeError("FeedMob All Spends returned a non-CSV response; the session may have expired")
    size = write_payload(args.output, result["body"], minimum_bytes=100)
    header = args.output.read_text(encoding="utf-8-sig").splitlines()[0]
    if not header.startswith("Spend Date,Client,Vendor,Campaign,Click URL,Gross Spend,Net Spend"):
        args.output.unlink(missing_ok=True)
        raise RuntimeError(f"FeedMob All Spends returned unexpected CSV headers: {header!r}")
    print(json.dumps({
        "status": "downloaded", "bytes": size, "output": str(args.output),
        "client": client_val, "vendor": vendor_val,
        "start": args.start.isoformat(), "end": args.end.isoformat(),
        "webmcp": result.get("webmcp", {"supported": False, "tool": None}),
    }, indent=2))


def search_spends(args):
    date_range = (
        f"{args.start.isoformat()} - {args.end.isoformat()}"
        if getattr(args, "start", None) and getattr(args, "end", None)
        else ""
    )
    client_val = str(getattr(args, "client", None) or getattr(args, "client_id", "") or "")
    vendor_val = str(getattr(args, "vendor", None) or getattr(args, "vendor_id", "") or "")
    campaign_val = str(getattr(args, "campaign", None) or getattr(args, "campaign_id", "") or "")

    query = {}
    if date_range:
        query["date_range"] = date_range
    if client_val:
        query["client_id"] = client_val
    if vendor_val:
        query["vendor_id"] = vendor_val
    if campaign_val:
        query["campaign_id"] = campaign_val
    ensure_origin(
        args.session,
        required_origin("BINANCE_FEEDMOB_ADMIN_ORIGIN"),
        "/spends",
        "/All Spends/i.test(document.body?.innerText || '') && "
        "(document.querySelector('button[formaction*=\"direct_spends\"]') || "
        "document.querySelector('[data-controller~=\"direct-spends-webmcp\"]'))",
    )
    script = f"""
(async () => {{
  const query = {json.dumps(query)};
  let webmcp = {{
    supported: false,
    tool: null,
    result: null,
  }};

  if (typeof document !== 'undefined' && document.modelContext && typeof document.modelContext.getTools === 'function') {{
    try {{
      let searchTool = null;
      for (let i = 0; i < 20; i++) {{
        const tools = await document.modelContext.getTools();
        searchTool = Array.isArray(tools) ? tools.find(t => t.name === "search_direct_spends") : null;
        if (searchTool) break;
        await new Promise(resolve => setTimeout(resolve, 100));
      }}

      if (searchTool && typeof document.modelContext.executeTool === 'function') {{
        const toolInput = {{
          date_range: query.date_range,
          client: String(query.client_id),
          vendor: String(query.vendor_id),
        }};
        if (query.campaign_id) {{
          toolInput.campaign = String(query.campaign_id);
        }}
        const toolResult = await document.modelContext.executeTool(
          searchTool,
          JSON.stringify(toolInput)
        );
        webmcp = {{
          supported: true,
          tool: "search_direct_spends",
          result: toolResult,
        }};
        return {{ok: true, webmcp}};
      }} else {{
        webmcp.reason = "search_direct_spends tool not registered";
      }}
    }} catch (err) {{
      webmcp = {{
        supported: true,
        tool: "search_direct_spends",
        error: String(err && err.message ? err.message : err),
      }};
    }}
  }} else {{
    webmcp.reason = "document.modelContext unavailable in browser";
  }}

  // Fallback: window.location.assign
{RESOLVE_SELECT_ID_JS}

  const params = new URLSearchParams();
  if (query.date_range) params.set("date_range", query.date_range);
  const resolvedClientId = resolveSelectId("client_id", query.client_id);
  if (resolvedClientId) params.set("client_id", resolvedClientId);
  const resolvedVendorId = resolveSelectId("vendor_id", query.vendor_id);
  if (resolvedVendorId) params.set("vendor_id", resolvedVendorId);
  const resolvedCampaignId = resolveSelectId("campaign_id", query.campaign_id);
  if (resolvedCampaignId) params.set("campaign_id", resolvedCampaignId);
  window.location.assign('/spends?' + params.toString());
  return {{ok: true, webmcp, fallback: true, targetUrl: '/spends?' + params.toString()}};
}})()
"""
    result = run_browser(args.session, "eval", script, json_output=True)
    print(json.dumps(result, indent=2))


def check_webmcp_tools(args):
    ensure_origin(
        args.session,
        required_origin("BINANCE_FEEDMOB_ADMIN_ORIGIN"),
        "/spends",
        "/All Spends/i.test(document.body?.innerText || '')",
    )
    script = """
(async () => {
  if (typeof document === 'undefined' || !document.modelContext || typeof document.modelContext.getTools !== 'function') {
    return {
      supported: false,
      reason: "document.modelContext is undefined or getTools is missing. Enable chrome://flags/#enable-webmcp-testing or check origin trial token.",
      tools: []
    };
  }
  let tools = [];
  for (let i = 0; i < 20; i++) {
    tools = (await document.modelContext.getTools()) || [];
    if (tools.length > 0) break;
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  return {
    supported: true,
    tools: tools.map(t => ({
      name: t.name,
      description: t.description,
      inputSchema: t.inputSchema
    }))
  };
})()
"""
    result = run_browser(args.session, "eval", script, json_output=True)
    print(json.dumps(result, indent=2))


def appsflyer(args):
    # AppsFlyer's edge blocks headless Chrome, so this origin always runs headed.
    ensure_origin(
        args.session,
        APPSFLYER_ORIGIN,
        "/apps/myapps",
        "document.querySelector('nav[aria-label=\"Side navigation\"]') || /My Apps|Developer apps/i.test(document.body?.innerText || '')",
        headed=True,
    )
    app_ids = IOS_APP_IDS if args.platform == "ios" else ANDROID_APP_IDS
    csv_header = None
    all_data_lines = []
    app_results = []

    for app_id in app_ids:
        payload = {
            "granularity": "day",
            "measure": {"event": "revenue", "metric": "revenue", "type": "calculated", "per_user": False},
            "alt_currency": False,
            "min_installs": 1,
            "from": args.start.isoformat(),
            "to": args.end.isoformat(),
            "groupings": ["media_source", "campaign"],
            "filters": {
                "media_source": ["youappi_int"],
                "app_id": [app_id],
                "conversion_type": ["install"],
                "period": list(range(1, 8)),
            },
            "view_mode": "cumulative",
            "skip": 0,
            "take": 1000,
            "alt_timezone": False,
            "trend": False,
            "allow_partial_period_data": bool(args.partial),
        }
        script = f"""
(async () => {{
  const response = await fetch('/cohort/export-csv', {{
    method: 'POST', credentials: 'include',
    headers: {{accept: 'text/csv,application/json', 'content-type': 'application/json'}},
    body: JSON.stringify({json.dumps(payload)})
  }});
  const text = await response.text();
  return {{ok: response.ok, status: response.status, contentType: response.headers.get('content-type') || '', text}};
}})()
"""
        result = run_browser(args.session, "eval", script, json_output=True)
        if not result.get("ok"):
            raise RuntimeError(f"AppsFlyer export for app {app_id} returned HTTP {result.get('status')}: {result.get('text', '')[:300]}")
        text = result.get("text", "")
        try:
            decoded = json.loads(text)
            csv_text = decoded.get("data", "") if isinstance(decoded, dict) else ""
        except json.JSONDecodeError:
            csv_text = text
        if not csv_text.lstrip().startswith("Media Source,Campaign,Users"):
            raise RuntimeError(f"AppsFlyer response for app {app_id} is not the expected cohort CSV: {csv_text[:300]!r}")
        lines = [line.strip() for line in csv_text.splitlines() if line.strip()]
        if not lines:
            app_results.append({"app_id": app_id, "http_status": result.get("status"), "rows": 0, "zero_activity": True})
            continue
        if len(lines) == 1:
            app_results.append({"app_id": app_id, "http_status": result.get("status"), "rows": 0, "zero_activity": True})
            continue
        header = lines[0]
        if "day 0" in header.lower():
            raise RuntimeError("AppsFlyer returned Day 0; expected Day 1 through Day 7")
        missing = [day for day in range(1, 8) if f"day {day}" not in header.lower()]
        if missing:
            raise RuntimeError(f"AppsFlyer response is missing cohort days: {missing}")
        if csv_header is None:
            csv_header = header
        data_lines = lines[1:]
        all_data_lines.extend(data_lines)
        app_results.append({"app_id": app_id, "http_status": result.get("status"), "rows": len(data_lines), "zero_activity": False})

    if csv_header is None:
        raise RuntimeError(f"AppsFlyer returned no valid CSV data for platform {args.platform}")

    combined_csv = csv_header + "\n" + "\n".join(all_data_lines) + "\n"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(combined_csv, encoding="utf-8-sig")
    summary = {
        "status": "downloaded",
        "platform": args.platform,
        "apps": app_ids,
        "partial": args.partial,
        "start": args.start.isoformat(),
        "end": args.end.isoformat(),
        "end_weekday": args.end.strftime("%A"),
        "total_rows": len(all_data_lines),
        "app_results": app_results,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "output": str(args.output),
        "output_sha256": hashlib.sha256(args.output.read_bytes()).hexdigest(),
    }
    audit_output = getattr(args, "audit_output", None)
    if audit_output is not None:
        audit_output.parent.mkdir(parents=True, exist_ok=True)
        audit_output.write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", default="binance-youappi-report", help="Persistent agent-browser session name")
    subparsers = parser.add_subparsers(dest="command", required=True)

    spends = subparsers.add_parser("all-spends", help="Export FeedMob Admin All Spends CSV")
    spends.add_argument("--start", type=iso_date, required=True)
    spends.add_argument("--end", type=iso_date, required=True)
    spends.add_argument("--client", help="Client ID or name")
    spends.add_argument("--vendor", help="Vendor ID or name")
    spends.add_argument("--campaign", help="Campaign ID or name")
    spends.add_argument("--client-id", type=int, help="Client ID")
    spends.add_argument("--vendor-id", type=int, help="Vendor ID")
    spends.add_argument("--campaign-id", help="Campaign ID")
    spends.add_argument("--output", type=Path, required=True)
    spends.set_defaults(func=all_spends)

    client = subparsers.add_parser("client-reports", help="Download the generated Client Reports ZIP")
    client.add_argument("--report-type", choices=("weekly", "monthly"), required=True)
    client.add_argument("--start", type=iso_date, required=True, help="Completed period start")
    client.add_argument("--end", type=iso_date, required=True, help="Completed period end")
    client.add_argument("--partial-start", type=iso_date)
    client.add_argument("--partial-end", type=iso_date)
    client.add_argument("--monthly-range", help="Weekly export: optional monthly form value")
    client.add_argument("--weekly-range", help="Monthly export: optional weekly form value (MM/DD/YYYY - MM/DD/YYYY)")
    client.add_argument("--output", type=Path, required=True)
    client.set_defaults(func=client_reports)

    af = subparsers.add_parser("appsflyer", help="Export one AppsFlyer platform cohort CSV")
    af.add_argument("--platform", choices=("ios", "android"), required=True, help="ios=id1436799971,id6450774618; android=com.binance.dev,com.cloud.thailand")
    af.add_argument("--start", type=iso_date, required=True)
    af.add_argument("--end", type=iso_date, required=True)
    af.add_argument("--partial", action="store_true")
    af.add_argument("--output", type=Path, required=True)
    af.add_argument("--audit-output", type=Path, help="Optional path to write export request metadata and CSV checksum JSON")
    af.set_defaults(func=appsflyer)

    search = subparsers.add_parser("search-spends", help="Filter Direct Spends page via WebMCP or fallback")
    search.add_argument("--start", type=iso_date)
    search.add_argument("--end", type=iso_date)
    search.add_argument("--client", help="Client ID or name")
    search.add_argument("--vendor", help="Vendor ID or name")
    search.add_argument("--campaign", help="Campaign ID or name")
    search.add_argument("--client-id", type=int, help="Client ID")
    search.add_argument("--vendor-id", type=int, help="Vendor ID")
    search.add_argument("--campaign-id", help="Campaign ID")
    search.set_defaults(func=search_spends)

    check = subparsers.add_parser("check-webmcp", help="Inspect WebMCP tools on Direct Spends page")
    check.set_defaults(func=check_webmcp_tools)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
