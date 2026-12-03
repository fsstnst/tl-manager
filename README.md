# Glovo TL Task Manager

Telegram Mini App for 3 administrators and 9 team leads in the Ukraine/Poland workstreams.

## Current implementation

- Signed Telegram Mini App `initData` verification on **every** authenticated API call.
- Manager access from `ADMIN_TELEGRAM_IDS`; nine TLs bound to fixed numeric Telegram IDs upon first verified login. Admins see both directions; TLs only their own assignments.
- PostgreSQL tasks, per-TL completion/problems, timestamps and event history. Managers can choose Ukraine (6 TL), Poland (3 TL), or one shared Ukraine + Poland task for any selection of all 9 TL; each TL's completion and approved deadline remain independent. Managers can edit task details and assignees or soft-delete an incorrectly created task. Changes and deletion are audit-logged. Deleted tasks are omitted from active views, deadline reminders and bonus reports.
- Telegram bot `/start` webhook registration; new-task messages, manager notifications on completion/issues, overdue alerts and reminders at ~24h, ~2h, deadline and each ~4 hours. Worker checks approximately every 45 seconds.
- Existing responsive design and Shrek status images. CSAT and demo selectors removed.

## Important setup in Railway (browser only)

**The backend will not work until PostgreSQL is connected.**

1. Open your existing Railway project `skillful-wholeness` and click `+ New` (or `Add`) on the canvas → **Database → PostgreSQL**.
2. Wait for the database service to be deployed. It usually appears as `Postgres`.
3. Open the **tl-manager** service → **Variables** → **New Variable**.
   - Name: `DATABASE_URL`
   - Value: `${{Postgres.DATABASE_URL}}` (Railway reference syntax; adjust `Postgres` if the database service has a different name). Choose the database variable in the UI if offered.
4. Make sure existing `BOT_TOKEN` is the token of `@TLTaskManager_bot`.
5. Add/update `ADMIN_TELEGRAM_IDS` with **real numeric Telegram IDs** of the 3 managers separated by commas. It's fine to start with only one manager ID.
6. The app's domain is `https://tl-manager-production-35f1c89c.up.railway.app`. The code uses Railway's `RAILWAY_PUBLIC_DOMAIN` or this configured fallback. You may explicitly add `APP_BASE_URL` with the full HTTPS URL if needed.
7. Apply changes and **deploy the latest GitHub main commit** (don't redeploy an older version). Confirm that Railway logs show:
   - `Database schema ready, 9 TLs seeded`
   - `Telegram webhook configured`
8. Every TL and manager should send **/start** in `@TLTaskManager_bot` **after the webhook is active**, then open the Mini App. The bot cannot send messages to an account that hasn't started its chat.
9. Create **one non-sensitive test task**, assign it to a TL, verify it appears in both managers' and that TL's view, check completion and a Telegram notification, and inspect CSV export.

### Variables

| Variable | Where | Required | Contents |
| --- | --- | --- | --- |
| `BOT_TOKEN` | tl-manager Variables | Yes | Secret from @BotFather. Never commit it. |
| `DATABASE_URL` | tl-manager Variables | Yes | Reference to Postgres `DATABASE_URL`. |
| `ADMIN_TELEGRAM_IDS` | tl-manager Variables | Yes for manager access | Comma-separated numeric IDs. |
| `APP_BASE_URL` | tl-manager Variables | Optional | Existing public https URL, for webhook setup. |
| `TELEGRAM_WEBHOOK_SECRET` | tl-manager Variables | Optional | Automatically derived from BOT_TOKEN if omitted. |

### Reports and future integrations

Monthly manager reporting uses a separate PostgreSQL-backed per-TL scorecard. Select a month from November 2026 onward and optionally filter UA/PL; the table and its **CSV for bonus review** contain assigned, completed, completed on time, late-completed, unfinished and overdue counts, as well as **completion percentage** and **on-time percentage**.

The cohort is each TL assignment whose **effective (possibly manager-approved) deadline falls in the selected month in Europe/Kyiv**. One task assigned to 3 TLs contributes one assignment to each. The default completion numerator is assignments completed **by the end of that month**, denominator is all assignments due in that month. On-time numerator counts only those completed by their own due time. A month in progress is **provisional**; an employee with zero assignments shows **—**, not an invented percentage. Moving or deleting tasks can affect historical reports; edits/deletions have audit snapshots, but **final monthly payroll snapshot / cutoff locking has NOT been implemented**.

**Approved bonus KPI:** monthly percentage of assignments completed **at or before the TL's approved deadline**. The on-time percentage is the primary figure in the report and the bonus CSV; overall closure percentage remains informational. A late completion does NOT count toward the bonus KPI. Zero assignments show “—”, not zero or full credit.

No automatic bonus payout or bonus coefficient is applied. Payroll policy, minimum task counts, exceptions, quality thresholds and approval of final monthly scores should be specified before the numbers determine money. Direct Google Sheets synchronization is **not yet implemented**; CSV export is available. Schedule integration is not part of the app.

Recurring tasks are **not implemented**. Editing a task cannot change its scope (UA / PL / Ukraine + Poland); create a new task to change the scope. Shared tasks are included in each relevant country's manager views and in each assigned TL's monthly bonus calculations.

For production, turn on Postgres automated backups, review Railway billing and restrict repository visibility if appropriate. Bot-token secrets remain in Railway Variables, never in source.

### Architecture

- `app.py` – HTTP router, authenticated API, CSV download, Telegram webhook endpoint
- `backend.py` – database schema, Telegram ID binding, task actions, notification queue/worker
- `public/index.html` – Mini App interface, original Shrek images
- `requirements.txt` and `Dockerfile` – Railway build

**Do not load confidential team information until authentication, database write/read and notification flows have been verified end-to-end in your own Telegram accounts.**

## RTC Google Sheets synchronization

The RTC table has **A = Agent**, **B = Team Leader** (formula), **C = work text and Teams link**, **D = completed checkbox**. A private Apps Script checks new rows once a minute. When A/B/C are filled and D is unchecked, it creates exactly one task with a **24-hour deadline**, assigned to the matched TL. When that TL clicks **Done** in the Mini App, the script ticks D in that same row on the next pass. Links in C are retained; links behind rich-text labels are also extracted.

**Setup (once):**

1. In Railway → tl-manager → Variables, set `RTC_SPREADSHEET_ID` to the source spreadsheet ID and `RTC_SYNC_TOKEN` to a long randomly generated value (at least 32 characters). Keep this key secret and never place it in GitHub.
2. Wait for the new Docker image to deploy. Existing tasks, database records and bonus report remain intact.
3. Open the **specific spreadsheet** and select the RTC tasks tab, then Extensions → Apps Script.
4. Copy the contents of [`integrations/rtc_google_sheet.gs`](integrations/rtc_google_sheet.gs) into the bound Apps Script project. Do not paste the token into source code.
5. In Apps Script Project Settings → Script Properties set `RTC_SYNC_TOKEN` to the same Railway value and `RTC_MANAGER_URL` to `https://tl-manager-production-35f1c89c.up.railway.app`.
6. Run `setupRtcSync` once and approve Google's required authorization. The script saves the tab ID, creates a hidden **E: RTC Row ID** column (only if free), and installs a 1-minute timer.
7. Test with one non-sensitive row; confirm a Telegram task for the correct TL, then mark the task Done and verify that D becomes checked.

**Operational rules:** The sheet stores a stable row UUID in hidden E and the task ID as a note; the backend also keeps a unique row-to-task link, so retries do not create duplicates. Always sort/move the **entire row including hidden E**; sorting only A:D can break the link. Existing filled unchecked rows are eligible for import when sync starts. The script processes up to 20 new rows and up to 20 retries per run. Once created, editing A/B/C does **not** silently reassign or rewrite the task; edit the task in the manager app or coordinate changes with RTC. Checkbox D is a one-way result of the TL's action, not a command to complete the Telegram task. A deleted task is not marked complete.

The integration uses `X-RTC-Sync-Token` and server-side spreadsheet allowlisting; no public browser-accessible data or Telegram token is required in the sheet. Endpoints: `POST /api/integrations/rtc/tasks` and `GET /api/integrations/rtc/statuses?spreadsheetId=...`. The script requires authorization to read/edit the specific spreadsheet and make external requests.

