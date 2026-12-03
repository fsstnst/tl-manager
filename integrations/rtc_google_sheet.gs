/**
 * Google Sheets -> Telegram TL Task Manager (RTC)
 *
 * Bind this Apps Script to the RTC spreadsheet (Extensions -> Apps Script).
 * In Project Settings -> Script Properties set:
 *   RTC_SYNC_TOKEN = same long secret as Railway
 *   RTC_MANAGER_URL = https://tl-manager-production-35f1c89c.up.railway.app
 *
 * Open the exact RTC tab before running setupRtcSync() once.
 * Script automatically installs a once-per-minute synchronization trigger.
 *
 * A: Agent, B: Team Leader (formula), C: Work/Teams link, D: Done checkbox
 * E: hidden stable RTC Row ID (auto-created by setup)
 */
const RTC = Object.freeze({
  agentColumn: 1,
  leaderColumn: 2,
  detailsColumn: 3,
  doneColumn: 4,
  idColumn: 5,
  maxNewTasksPerRun: 20
});

function setupRtcSync() {
  const spreadsheet = SpreadsheetApp.getActiveSpreadsheet();
  const sheet = spreadsheet.getActiveSheet();
  if (!spreadsheet || !sheet) throw new Error('Open the RTC spreadsheet first.');
  const props = PropertiesService.getScriptProperties();
  const token = props.getProperty('RTC_SYNC_TOKEN');
  if (!token || token.length < 32) {
    throw new Error('Set RTC_SYNC_TOKEN (32+ chars) in Script Properties first.');
  }
  const managerUrl = props.getProperty('RTC_MANAGER_URL');
  if (!managerUrl || !/^https:\/\//.test(managerUrl)) {
    throw new Error('Set HTTPS RTC_MANAGER_URL in Script Properties first.');
  }
  if (sheet.getMaxColumns() < RTC.idColumn) {
    sheet.insertColumnsAfter(sheet.getMaxColumns(), RTC.idColumn - sheet.getMaxColumns());
  }
  const head = String(sheet.getRange(1, RTC.idColumn).getValue() || '');
  if (head && head !== 'RTC Row ID') {
    throw new Error('Column E already belongs to other data. Cannot use it for sync IDs.');
  }
  if (!head && sheet.getLastRow() > 1 &&
      sheet.getRange(2, RTC.idColumn, sheet.getLastRow() - 1, 1)
        .getDisplayValues().some(item => item[0] !== '')) {
    throw new Error('Column E contains data. Cannot hide/overwrite it.');
  }
  sheet.getRange(1, RTC.idColumn).setValue('RTC Row ID');
  sheet.hideColumns(RTC.idColumn);
  props.setProperty('RTC_SPREADSHEET_ID', spreadsheet.getId());
  props.setProperty('RTC_SHEET_ID', String(sheet.getSheetId()));
  ScriptApp.getProjectTriggers()
    .filter(t => t.getHandlerFunction() === 'rtcSync')
    .forEach(t => ScriptApp.deleteTrigger(t));
  ScriptApp.newTrigger('rtcSync').timeBased().everyMinutes(1).create();
  console.log('RTC sync configured for tab ' + sheet.getName() + '.');
  rtcSync();
}

function rtcSync() {
  const lock = LockService.getDocumentLock();
  if (!lock || !lock.tryLock(1000)) return;
  try {
    rtcSyncLocked_();
  } finally {
    lock.releaseLock();
  }
}

function rtcSyncLocked_() {
  const props = PropertiesService.getScriptProperties();
  const sheetId = Number(props.getProperty('RTC_SHEET_ID'));
  const spreadsheetId = props.getProperty('RTC_SPREADSHEET_ID');
  const token = props.getProperty('RTC_SYNC_TOKEN');
  const base = String(props.getProperty('RTC_MANAGER_URL') || '').replace(/\/+$/, '');
  const spreadsheet = SpreadsheetApp.getActiveSpreadsheet();
  if (!spreadsheetId || spreadsheet.getId() !== spreadsheetId) {
    throw new Error('RTC spreadsheet ID is missing or does not match.');
  }
  const sheet = spreadsheet.getSheetById(sheetId);
  if (!sheet || !token || !base) throw new Error('RTC synchronization is not configured.');

  const last = sheet.getLastRow();
  if (last < 2) return;
  const count = last - 1;
  const rows = sheet.getRange(2, 1, count, RTC.idColumn).getDisplayValues();
  const doneValues = sheet.getRange(2, RTC.doneColumn, count, 1).getValues();
  const richDetails = sheet.getRange(2, RTC.detailsColumn, count, 1).getRichTextValues();
  const taskNotes = sheet.getRange(2, RTC.idColumn, count, 1).getNotes();

  let createdCount = 0;
  for (let i = 0; i < rows.length && createdCount < RTC.maxNewTasksPerRun; i++) {
    const data = rows[i];
    const agent = data[RTC.agentColumn - 1].trim();
    const leader = data[RTC.leaderColumn - 1].trim();
    const details = data[RTC.detailsColumn - 1].trim();
    const checked = doneValues[i][0] === true;
    if (!agent || !leader || !details || checked) continue;
    let rowId = data[RTC.idColumn - 1].trim();
    if (rowId) continue; // Already linked to a task, never create a duplicate.
    rowId = Utilities.getUuid();
    const rowNumber = i + 2;
    sheet.getRange(rowNumber, RTC.idColumn).setValue(rowId);
    SpreadsheetApp.flush(); // Persist id before attempting network request.
    try {
      const description = detailsWithLinks_(details, richDetails[i][0]);
      const task = sendRtc_(base + '/api/integrations/rtc/tasks', token, 'post', {
        spreadsheetId, rowId, agent, teamLeader: leader, details: description
      });
      sheet.getRange(rowNumber, RTC.idColumn).setNote('Task #' + task.taskId);
      createdCount++;
    } catch (err) {
      // Preserve Row ID so retries are idempotent; retry it in the next pass.
      console.error('RTC row ' + rowNumber + ': ' + String(err));
    }
  }

  // Retry any rows that obtained a Row ID but whose initial submission failed.
  // Server-side idempotency guarantees that retries never duplicate tasks.
  let attempts = 0;
  for (let i = 0; i < rows.length && attempts < RTC.maxNewTasksPerRun; i++) {
    const data = rows[i];
    const agent = data[RTC.agentColumn - 1].trim();
    const leader = data[RTC.leaderColumn - 1].trim();
    const details = data[RTC.detailsColumn - 1].trim();
    const rowId = data[RTC.idColumn - 1].trim();
    if (!rowId || taskNotes[i][0] || !agent || !leader || !details ||
        doneValues[i][0] === true) continue;
    attempts++;
    try {
      const task = sendRtc_(base + '/api/integrations/rtc/tasks', token, 'post', {
        spreadsheetId, rowId, agent, teamLeader: leader,
        details: detailsWithLinks_(details, richDetails[i][0])
      });
      sheet.getRange(i + 2, RTC.idColumn).setNote('Task #' + task.taskId);
    } catch (err) {
      console.error('RTC row ' + (i+2) + ' retry: ' + String(err));
    }
  }

  // Read task completion status back and tick the matching source row.
  const statuses = sendRtc_(
    base + '/api/integrations/rtc/statuses?spreadsheetId=' +
      encodeURIComponent(spreadsheetId), token, 'get'
  );
  const byRowId = new Map();
  for (const x of statuses.rows || []) byRowId.set(String(x.rowId), x);
  const currentIds = sheet.getRange(2, RTC.idColumn, count, 1).getDisplayValues();
  for (let i = 0; i < currentIds.length; i++) {
    const id = currentIds[i][0].trim();
    const task = byRowId.get(id);
    if (task && task.done && doneValues[i][0] !== true) {
      sheet.getRange(i + 2, RTC.doneColumn).setValue(true);
    }
  }
}

function detailsWithLinks_(details, richText) {
  if (!richText) return details;
  const links = new Set();
  const whole = richText.getLinkUrl();
  if (whole) links.add(whole);
  for (const run of richText.getRuns()) {
    const url = run.getLinkUrl();
    if (url) links.add(url);
  }
  return details + [...links].filter(url => !details.includes(url))
    .map(url => '\n' + url).join('');
}

function sendRtc_(url, token, method, body) {
  const options = {
    method, muteHttpExceptions: true,
    headers: { 'X-RTC-Sync-Token': token }
  };
  if (method === 'post') {
    options.contentType = 'application/json; charset=utf-8';
    options.payload = JSON.stringify(body);
  }
  const response = UrlFetchApp.fetch(url, options);
  const status = response.getResponseCode();
  let data;
  try { data = JSON.parse(response.getContentText()); }
  catch (_) { throw new Error('Non-JSON RTC server response (' + status + ')'); }
  if (status < 200 || status >= 300) {
    throw new Error('RTC server ' + status + ': ' + String(data.error || 'unknown error'));
  }
  return data;
}
