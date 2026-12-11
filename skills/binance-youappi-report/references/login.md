# Browser Login Runbook

Use when a restored session for Client Reports, FeedMob Admin, or AppsFlyer is missing, expired, or rejected.

| Service | Session | Login entry | Logged-in marker |
| :--- | :--- | :--- | :--- |
| Client Reports (FeedMob SSO) | `binance-youappi-report` | `$BINANCE_CLIENT_REPORTS_ORIGIN` | Client Reports page is visible |
| FeedMob Admin (FeedMob SSO) | `binance-youappi-report` | `$BINANCE_FEEDMOB_ADMIN_ORIGIN/spends` | page text contains `All Spends` |
| AppsFlyer | `binance-youappi-appsflyer` | `https://hq1.appsflyer.com/auth/login` | side navigation / `My Apps` visible, not the login form |

For an approved Bitwarden login, use the username and password fields in the operator-selected FeedMob or AppsFlyer item. The operator sets `$BITWARDEN_FEEDMOB_ITEM` or `$BITWARDEN_APPSFLYER_ITEM` privately. Use that service’s username.

## Rules

- **Never print, echo, log, or reason about secret values** (passwords, TOTP codes, tokens). Do not put them on a command line or in argv (no `fill <sel> <secret>`, `keyboard inserttext <secret>`, `eval "...secret..."`), and do not write them to temp files.
- Every browser command uses `--session <session> --restore` so cookies persist.
- **Max 2 automated attempts.** Stop automating immediately on: CloudFront `403 ERROR`, `Invalid username or password`, or fields that stay empty / do not accept input. Go to the human fallback; do not loop.

## AppsFlyer runs headed

AppsFlyer exports require a headed display. The export script opens the AppsFlyer origin with `--headed` and relaunches headed once after an access error. In an unattended context with no display, stop and report.

## 1. Automated login (at most 2 attempts)

1. `agent-browser --session <session> --restore open <login entry>`, then `snapshot -i` to find the username/password field refs.
2. Deliver each secret through **stdin** using `agent-browser batch` (JSON command list on stdin, so the secret never appears in argv or output). Pipe from `bw` straight into a tiny formatter, e.g.:
   ```bash
   bw get password "$BITWARDEN_APPSFLYER_ITEM" | python3 -c 'import json,sys; print(json.dumps([["fill","@e2",sys.stdin.read().strip()]]))' \
     | agent-browser --session binance-youappi-appsflyer --restore batch --bail >/dev/null
   ```
   Use the same pattern for the username and an already authorized vault session. Discard batch output so the value stays private.
3. Submit, then check the page: confirm fields were actually filled (no empty-field error) before counting an attempt as a credential failure.
4. **TOTP only when the 2FA screen is showing**: `bw get totp <item>` piped the same way into the code field. Never fetch it earlier (30 s window).
5. Verify the logged-in marker. On a stop condition or second failure → section 2.

## 2. Human fallback (headed `--restore`)

First decide whether a person can take over the desktop now.

- **Unattended context** (scheduled routine, group chat, nobody at the desktop): do **not** open a window and wait. Stop and report: "Human login needed for <service> in a headed `--restore` window (session `<session>`); please sign in from a 1:1 chat." Keep already-downloaded sources.
- **Interactive context**:
  1. Display: use `$DISPLAY` if set; otherwise check which display the desktop uses (e.g. ask the operator / inspect the desktop session) and set it explicitly.
  2. `agent-browser --session <session> close` (clears a broken daemon).
  3. `agent-browser --session <session> --restore --headed open <login entry>`
  4. Tell the user the window is open and ask them to enter username, password, and TOTP themselves (tick "Remember me" if offered). Do not touch the session until they confirm.

## 3. Verify persistence (required before continuing)

1. `agent-browser --session <session> close`
2. `agent-browser --session <session> --restore open <login entry>` (headless is fine for FeedMob; AppsFlyer needs `--headed`, because its edge blocks headless requests)
3. Check the logged-in marker (e.g. `eval "document.body.innerText.slice(0,500)"` or `get url`). If it shows the login form, persistence failed: repeat section 2 making sure `--restore` was used on the headed open.
4. Resume the report from the downloaded sources.
