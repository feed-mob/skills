#!/usr/bin/env python3
"""Create a reviewable Gmail draft from the delivery email draft via gog.

Reads To/CC/Subject headers and the body from the email draft text file,
attaches the final workbooks, and creates a Gmail draft through
`gog gmail drafts create` with `--gmail-no-send` always enforced. Fails
closed unless the created draft carries the DRAFT label, the exact
recipients, the exact subject, and every requested attachment. Email
remains a human send: the draft waits in Gmail Drafts for review.
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

NO_SEND_FLAG = "--gmail-no-send"


def parse_email_draft(text):
    lines = text.splitlines()
    headers = {}
    header_end = 0
    for index, line in enumerate(lines):
        if not line.strip():
            header_end = index
            break
        match = re.match(r"^([A-Za-z-]+):\s*(.*)$", line)
        if not match:
            raise RuntimeError(f"invalid email draft header line: {line!r}")
        headers[match.group(1).lower()] = match.group(2).strip()
        header_end = index + 1
    else:
        raise RuntimeError("email draft is missing the blank line between headers and body")
    to = headers.get("to", "")
    cc = headers.get("cc", "")
    subject = headers.get("subject", "")
    if not to:
        raise RuntimeError("email draft is missing the To: header")
    if not subject:
        raise RuntimeError("email draft is missing the Subject: header")
    body = "\n".join(lines[header_end:]).strip("\n")
    if not body.strip():
        raise RuntimeError("email draft body is empty")
    return {"to": to, "cc": cc, "subject": subject, "body": body}


def recipient_list(value):
    return [item.strip().lower() for item in value.split(",") if item.strip()]


def run_gog(gog, args, label):
    command = [gog, *args]
    result = subprocess.run(command, text=True, capture_output=True, timeout=120)
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"gog {label} failed: {detail}")
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"gog {label} returned invalid JSON: {result.stdout[:500]}") from exc


def delete_draft(gog, account, draft_id):
    run_gog(gog, ["--account", account, NO_SEND_FLAG, "gmail", "drafts", "delete", draft_id, "--json"], f"drafts delete {draft_id}")


def create_draft(gog, account, draft, attachments):
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as handle:
        handle.write(draft["body"])
        body_path = handle.name
    args = [
        "--account", account, NO_SEND_FLAG, "gmail", "drafts", "create",
        "--to", draft["to"],
        "--json",
    ]
    if draft["cc"]:
        args += ["--cc", draft["cc"]]
    args += ["--subject", draft["subject"], "--body-file", body_path]
    for attachment in attachments:
        args += ["--attach", str(attachment)]
    try:
        return run_gog(gog, args, "drafts create")
    finally:
        Path(body_path).unlink(missing_ok=True)


def update_draft(gog, account, draft_id, draft, attachments):
    """Update an existing draft in place.

    gog rebuilds the whole message on update: omitted --cc clears it and
    --attach replaces existing attachments, so every field is passed
    explicitly for deterministic results.
    """
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as handle:
        handle.write(draft["body"])
        body_path = handle.name
    args = [
        "--account", account, NO_SEND_FLAG, "gmail", "drafts", "update", draft_id,
        "--to", draft["to"],
        "--cc", draft["cc"],
        "--subject", draft["subject"],
        "--body-file", body_path,
        "--json",
    ]
    for attachment in attachments:
        args += ["--attach", str(attachment)]
    try:
        return run_gog(gog, args, f"drafts update {draft_id}")
    finally:
        Path(body_path).unlink(missing_ok=True)


def get_draft(gog, account, draft_id):
    return run_gog(gog, ["--account", account, NO_SEND_FLAG, "gmail", "drafts", "get", draft_id, "--json"], f"drafts get {draft_id}")


def draft_headers(get_result):
    headers = {}
    payload = ((get_result.get("draft") or {}).get("message") or {}).get("payload") or {}
    for header in payload.get("headers") or []:
        headers[str(header.get("name", "")).lower()] = str(header.get("value", "")).strip()
    return headers


def validate_created_draft(create_result, get_result, draft, attachments):
    draft_id = str(create_result.get("draftId") or "")
    if not draft_id:
        raise RuntimeError("gog did not return a draftId")
    label_ids = ((create_result.get("message") or {}).get("labelIds")) or []
    get_label_ids = ((((get_result.get("draft") or {}).get("message")) or {}).get("labelIds")) or []
    if "DRAFT" not in label_ids and "DRAFT" not in get_label_ids:
        raise RuntimeError(f"created message is not a draft: labelIds={label_ids or get_label_ids}")

    expected_headers = {"to": recipient_list(draft["to"])}
    if draft["cc"]:
        expected_headers["cc"] = recipient_list(draft["cc"])
    expected_headers["subject"] = draft["subject"]
    actual_headers = draft_headers(get_result)
    for key, expected in expected_headers.items():
        if key == "subject":
            if actual_headers.get("subject") != expected:
                raise RuntimeError(f"draft subject mismatch: {actual_headers.get('subject')!r} != {expected!r}")
            continue
        actual = recipient_list(actual_headers.get(key, ""))
        if sorted(actual) != sorted(expected):
            raise RuntimeError(f"draft {key} mismatch: {actual} != {expected}")

    uploaded = {}
    for item in create_result.get("attachments") or []:
        uploaded[str(item.get("filename"))] = int(item.get("size") or 0)
    if not uploaded:
        # Fall back to attachment part filenames from the fetched draft payload.
        parts = ((((get_result.get("draft") or {}).get("message") or {}).get("payload") or {}).get("parts")) or []
        for part in parts:
            for header in part.get("headers") or []:
                if str(header.get("name", "")).lower() == "content-disposition":
                    match = re.search(r'filename="?([^";]+)"?', str(header.get("value", "")))
                    if match:
                        uploaded.setdefault(match.group(1), None)
    for attachment in attachments:
        attachment = Path(attachment)
        if attachment.name not in uploaded:
            raise RuntimeError(f"draft is missing attachment {attachment}")
        expected_size = attachment.stat().st_size
        actual_size = uploaded.get(attachment.name)
        if actual_size is not None and actual_size != expected_size:
            raise RuntimeError(f"attachment size mismatch for {attachment}: {actual_size} != {expected_size}")
    return draft_id


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email-draft", required=True, type=Path, help="Delivery email draft text file with To/CC/Subject headers")
    parser.add_argument("--attach", required=True, action="append", type=Path, help="Attachment file path (repeatable)")
    parser.add_argument("--output", required=True, type=Path, help="Audit JSON output path")
    parser.add_argument("--account", required=True, help="Approved Gmail account for the draft")
    parser.add_argument("--gog", default="gog", help="gog binary path")
    parser.add_argument("--replace-draft-id", default="", help="Delete this existing draft before creating the new one (permanent; requires gog --force which this script does not pass - prefer --update-draft-id)")
    parser.add_argument("--update-draft-id", default="", help="Update this existing draft in place instead of creating a new one")
    args = parser.parse_args()
    if not args.account.strip():
        parser.error("--account must name the approved Gmail account")

    if not args.email_draft.is_file():
        raise RuntimeError(f"missing email draft: {args.email_draft}")
    draft = parse_email_draft(args.email_draft.read_text())
    missing = [str(path) for path in args.attach if not path.is_file()]
    if missing:
        raise RuntimeError(f"missing attachments: {missing}")
    if shutil.which(args.gog) is None:
        raise RuntimeError(f"gog binary not found: {args.gog}")

    if args.replace_draft_id:
        delete_draft(args.gog, args.account, args.replace_draft_id)

    if args.update_draft_id:
        result = update_draft(args.gog, args.account, args.update_draft_id, draft, args.attach)
        draft_id = args.update_draft_id
    else:
        result = create_draft(args.gog, args.account, draft, args.attach)
        draft_id = str(result.get("draftId") or "")
    get_result = get_draft(args.gog, args.account, draft_id)
    validate_created_draft({**result, "draftId": draft_id}, get_result, draft, args.attach)

    audit = {
        "status": "updated" if args.update_draft_id else "created",
        "account": args.account,
        "draft_id": draft_id,
        "message_id": (result.get("message") or {}).get("id"),
        "to": recipient_list(draft["to"]),
        "cc": recipient_list(draft["cc"]),
        "subject": draft["subject"],
        "attachments": [
            {"filename": path.name, "size": path.stat().st_size} for path in args.attach
        ],
        "no_send_enforced": True,
        "human_send_required": True,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(audit, indent=2) + "\n")
    print(json.dumps(audit, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
