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
