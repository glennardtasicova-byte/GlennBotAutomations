(function () {
 'use strict';

 const bodyEl = document.body;
 const DEFAULT_FILE_ID = (bodyEl && bodyEl.dataset.targetFileId) || 'file_9e592f16f450';
 const DEFAULT_TIMEOUT_SEC = parseInt((bodyEl && bodyEl.dataset.timeoutSeconds) || '600', 10) || 600;
 const PC_STORAGE_KEY = 'glennbot_excel_portal_pc_name';
 const BROWSER_ID_KEY = 'glennbot_excel_portal_browser_id';

 let state = {
  authenticated: false,
  user: null,
  session: null,
  config: {
   target_file_id: DEFAULT_FILE_ID,
   inactivity_timeout_seconds: DEFAULT_TIMEOUT_SEC,
   sheet_password_configured: false,
  },
  workbooks: [],
  workbook: null,
  activeSheet: null,
  revisionCounts: {},
  selectedCoord: '',
  selectedCellEl: null,
  remainingSeconds: DEFAULT_TIMEOUT_SEC,
  lastHeartbeatSentAt: 0,
  lastLocalActivityAt: Date.now(),
  statusPollTimer: null,
  countdownTimer: null,
 };

 function getOrCreateBrowserId() {
  try {
   let bid = localStorage.getItem(BROWSER_ID_KEY);
   if (!bid) {
    bid = 'brw_' + Math.random().toString(36).slice(2, 10) + '_' + Date.now().toString(36);
    localStorage.setItem(BROWSER_ID_KEY, bid);
   }
   return bid;
  } catch (e) {
   return 'brw_ephemeral_' + Date.now().toString(36);
  }
 }

 function getSavedPcName() {
  try {
   return String(localStorage.getItem(PC_STORAGE_KEY) || '').trim();
  } catch (e) {
   return '';
  }
 }

 function savePcNameLocally(val) {
  try {
   if (val) localStorage.setItem(PC_STORAGE_KEY, val);
   else localStorage.removeItem(PC_STORAGE_KEY);
  } catch (e) {}
 }

 function colIndexToLetter(idx) {
  let n = idx + 1;
  let letters = '';
  while (n > 0) {
   const rem = (n - 1) % 26;
   letters = String.fromCharCode(65 + rem) + letters;
   n = Math.floor((n - 1) / 26);
  }
  return letters;
 }

 function formatCountdown(sec) {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return String(m).padStart(2, '0') + ':' + String(r).padStart(2, '0');
 }

 function showAuthNotice(kind, message) {
  const box = document.getElementById('xlp-auth-notice');
  if (!box) return;
  if (!message) {
   box.classList.add('hidden');
   box.textContent = '';
   return;
  }
  box.className = 'mb-5 px-4 py-3 rounded-lg border text-xs leading-relaxed ';
  if (kind === 'error') {
   box.className += 'bg-rose-950/50 border-rose-700/70 text-rose-200';
  } else if (kind === 'warning') {
   box.className += 'bg-amber-950/50 border-amber-700/70 text-amber-200';
  } else {
   box.className += 'bg-emerald-950/50 border-emerald-700/70 text-emerald-200';
  }
  box.textContent = message;
  box.classList.remove('hidden');
 }

 function showWorkspaceFeedback(kind, message) {
  const box = document.getElementById('xlp-workspace-feedback');
  if (!box) return;
  if (!message) {
   box.classList.add('hidden');
   box.textContent = '';
   return;
  }
  box.className = 'flex-none px-5 py-2 text-xs border-b ';
  if (kind === 'error') {
   box.className += 'bg-rose-950/50 border-rose-800 text-rose-200';
  } else if (kind === 'warning') {
   box.className += 'bg-amber-950/40 border-amber-800 text-amber-200';
  } else {
   box.className += 'bg-emerald-950/40 border-emerald-800 text-emerald-200';
  }
  box.textContent = message;
  box.classList.remove('hidden');
  clearTimeout(box._hideTimer);
  box._hideTimer = setTimeout(() => {
   box.classList.add('hidden');
  }, 5000);
 }

 function switchAuthMode(mode) {
  const isReg = mode === 'register';
  const loginForm = document.getElementById('xlp-login-form');
  const regForm = document.getElementById('xlp-register-form');
  const tabLogin = document.getElementById('xlp-tab-login');
  const tabReg = document.getElementById('xlp-tab-register');
  const heading = document.getElementById('xlp-auth-heading');
  const sub = document.getElementById('xlp-auth-sub');
  if (loginForm) loginForm.classList.toggle('hidden', isReg);
  if (regForm) regForm.classList.toggle('hidden', !isReg);
  if (tabLogin) {
   tabLogin.setAttribute('aria-selected', isReg ? 'false' : 'true');
   tabLogin.className = 'px-3 py-1.5 rounded-md text-xs font-medium whitespace-nowrap shrink-0 cursor-pointer ' + (isReg ? 'text-slate-400 hover:text-white' : 'bg-slate-800 text-white');
  }
  if (tabReg) {
   tabReg.setAttribute('aria-selected', isReg ? 'true' : 'false');
   tabReg.className = 'px-3 py-1.5 rounded-md text-xs font-medium whitespace-nowrap shrink-0 cursor-pointer ' + (isReg ? 'bg-slate-800 text-white' : 'text-slate-400 hover:text-white');
  }
  if (heading) heading.textContent = isReg ? 'Create a GlennBot Account' : 'Sign in to GlennBot';
  if (sub) sub.textContent = isReg
   ? 'One GlennBot account works for both the main dashboard and Excel editing.'
   : 'Use your GlennBot username, email, or create a new account.';
  showAuthNotice('', '');
 }

 function stopBackgroundTimers() {
  if (state.statusPollTimer) {
   clearInterval(state.statusPollTimer);
   state.statusPollTimer = null;
  }
  if (state.countdownTimer) {
   clearInterval(state.countdownTimer);
   state.countdownTimer = null;
  }
 }

 function enterAuthView(noticeKind, noticeMessage) {
  stopBackgroundTimers();
  closeCellBubble();
  state.authenticated = false;
  state.user = null;
  state.session = null;
  const authView = document.getElementById('xlp-auth-view');
  const wsView = document.getElementById('xlp-workspace-view');
  if (wsView) wsView.classList.add('hidden');
  if (authView) authView.classList.remove('hidden');
  if (noticeMessage) showAuthNotice(noticeKind || 'warning', noticeMessage);
 }

 function enterWorkspaceView() {
  const authView = document.getElementById('xlp-auth-view');
  const wsView = document.getElementById('xlp-workspace-view');
  if (authView) authView.classList.add('hidden');
  if (wsView) wsView.classList.remove('hidden');
 }

 function updateOperationalStrip(activeEditors) {
  const userEl = document.getElementById('xlp-user-summary');
  const codeEl = document.getElementById('xlp-session-code');
  const unlockEl = document.getElementById('xlp-unlock-status');
  const pcIn = document.getElementById('xlp-pc-bind-input');
  const cdEl = document.getElementById('xlp-countdown');
  const edEl = document.getElementById('xlp-active-editors-count');

  if (userEl && state.user) {
   const parts = [state.user.display_name || state.user.user_id];
   if (state.user.email) parts.push(state.user.email);
   userEl.textContent = parts.join(' · ');
  }
  if (codeEl && state.session) {
   codeEl.textContent = state.session.session_code || '—';
  }
  if (unlockEl) {
   const keyReady = Boolean(state.config && state.config.sheet_password_configured);
   unlockEl.textContent = keyReady ? 'Unlocked' : 'Active (Key Not Configured)';
   unlockEl.className = 'font-medium whitespace-nowrap ' + (keyReady ? 'text-emerald-400' : 'text-amber-300');
  }
  if (pcIn && state.session && document.activeElement !== pcIn) {
   pcIn.value = state.session.pc_name || getSavedPcName();
  }
  if (cdEl) {
   cdEl.textContent = formatCountdown(state.remainingSeconds);
   cdEl.className = 'font-semibold ' + (state.remainingSeconds <= 120 ? 'text-rose-400' : 'text-amber-300');
  }
  if (edEl && Array.isArray(activeEditors)) {
   const n = activeEditors.length;
   edEl.textContent = n === 1 ? '1 active PC' : `${n} active PCs`;
   edEl.title = activeEditors.map(e => `${e.display_name} (${e.pc_name})`).join(', ');
  }
 }

 async function startPortalSession(explicitPcName) {
  const pcName = (explicitPcName !== undefined ? explicitPcName : getSavedPcName()).trim();
  const res = await fetch('/api/excel-portal/session/start', {
   method: 'POST',
   headers: { 'Content-Type': 'application/json' },
   body: JSON.stringify({
    session_id: (state.session && state.session.session_id) || '',
    pc_name: pcName,
    browser_id: getOrCreateBrowserId(),
    file_id: DEFAULT_FILE_ID,
   }),
  });
  if (res.status === 401) {
   enterAuthView('', '');
   return false;
  }
  const data = await res.json();
  if (!data || data.status !== 'success') {
   enterAuthView('error', (data && data.message) || 'Could not start Excel Portal session.');
   return false;
  }
  state.authenticated = true;
  state.user = data.user;
  state.session = data.session;
  state.config = data.config || state.config;
  state.remainingSeconds = Number((data.session && data.session.remaining_seconds) || DEFAULT_TIMEOUT_SEC);
  state.lastLocalActivityAt = Date.now();
  if (data.session && data.session.pc_name) {
   savePcNameLocally(data.session.pc_name);
  }
  enterWorkspaceView();
  updateOperationalStrip(data.active_editors || []);
  startSessionMonitoring();
  await loadWorkbook((state.config && state.config.target_file_id) || DEFAULT_FILE_ID, '', false);
  return true;
 }

 function startSessionMonitoring() {
  stopBackgroundTimers();
  state.countdownTimer = setInterval(() => {
   if (!state.authenticated) return;
   state.remainingSeconds = Math.max(0, state.remainingSeconds - 1);
   const cdEl = document.getElementById('xlp-countdown');
   if (cdEl) {
    cdEl.textContent = formatCountdown(state.remainingSeconds);
    cdEl.className = 'font-semibold ' + (state.remainingSeconds <= 120 ? 'text-rose-400' : 'text-amber-300');
   }
  }, 1000);

  state.statusPollTimer = setInterval(async () => {
   if (!state.authenticated || !state.session || !state.session.session_id) return;
   try {
    const r = await fetch(`/api/excel-portal/session/status?session_id=${encodeURIComponent(state.session.session_id)}`, {
     cache: 'no-store',
    });
    const d = await r.json();
    if (!r.ok || !d || d.authenticated === false) {
     const msg = (d && d.message) || 'Your session ended due to inactivity or Excel closing.';
     await fetch('/api/excel-portal/session/logout', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: state.session.session_id, reason: (d && d.reason) || 'inactivity_timeout', clear_auth_cookie: true }),
     }).catch(() => {});
     enterAuthView('warning', msg);
     return;
    }
    if (d.session) {
     state.session = d.session;
     state.remainingSeconds = Number(d.session.remaining_seconds || 0);
     state.config = d.config || state.config;
     updateOperationalStrip(d.active_editors || []);
    }
   } catch (e) {}
  }, 5000);
 }

 function registerLocalUserActivity() {
  if (!state.authenticated || !state.session || !state.session.session_id) return;
  const now = Date.now();
  state.lastLocalActivityAt = now;
  if (now - state.lastHeartbeatSentAt < 30000) return;
  state.lastHeartbeatSentAt = now;
  fetch('/api/excel-portal/session/heartbeat', {
   method: 'POST',
   headers: { 'Content-Type': 'application/json' },
   body: JSON.stringify({ session_id: state.session.session_id }),
  })
   .then(r => r.json().then(d => ({ ok: r.ok, d })))
   .then(({ ok, d }) => {
    if (!ok || !d || d.authenticated === false) {
     enterAuthView('warning', (d && d.message) || 'Signed out automatically after 10 minutes of inactivity.');
     return;
    }
    if (d.session) {
     state.session = d.session;
     state.remainingSeconds = Number(d.session.remaining_seconds || DEFAULT_TIMEOUT_SEC);
    }
   })
   .catch(() => {});
 }

 async function loadWorkbook(fileId, sheetName, forceRefresh) {
  const loadingEl = document.getElementById('xlp-grid-loading');
  const emptyEl = document.getElementById('xlp-grid-empty');
  const tableEl = document.getElementById('xlp-grid-table');
  if (loadingEl) loadingEl.classList.remove('hidden');
  if (emptyEl) emptyEl.classList.add('hidden');
  if (tableEl) tableEl.classList.add('hidden');

  const params = new URLSearchParams();
  if (fileId) params.set('file_id', fileId);
  if (sheetName) params.set('sheet_name', sheetName);
  if (state.session && state.session.session_id) params.set('session_id', state.session.session_id);
  if (forceRefresh) params.set('refresh', 'true');

  try {
   const res = await fetch('/api/excel-portal/workbook?' + params.toString(), { cache: 'no-store' });
   if (res.status === 401) {
    enterAuthView('warning', 'Session expired. Please sign in again.');
    return;
   }
   const data = await res.json();
   if (loadingEl) loadingEl.classList.add('hidden');
   state.workbooks = Array.isArray(data.workbooks) ? data.workbooks : [];
   state.workbook = data.workbook || null;
   state.activeSheet = data.active_sheet || null;
   state.revisionCounts = data.revision_counts || {};
   renderWorkbookSelectors();
   if (!state.workbook || !state.activeSheet) {
    if (emptyEl) emptyEl.classList.remove('hidden');
    return;
   }
   renderSpreadsheetGrid();
  } catch (err) {
   if (loadingEl) loadingEl.classList.add('hidden');
   showWorkspaceFeedback('error', 'Failed to load Excel workbook: ' + (err.message || err));
  }
 }

 function renderWorkbookSelectors() {
  const sel = document.getElementById('xlp-workbook-select');
  const tabsEl = document.getElementById('xlp-sheet-tabs');
  if (sel) {
   sel.textContent = '';
   const curId = (state.workbook && (state.workbook.file_id || state.workbook.workbook_id)) || '';
   state.workbooks.forEach(w => {
    const opt = document.createElement('option');
    const val = w.file_id || w.workbook_id;
    opt.value = val;
    opt.textContent = w.title + (w.file_id ? ` (${w.file_id})` : '');
    if (val === curId) opt.selected = true;
    sel.appendChild(opt);
   });
  }
  if (tabsEl) {
   tabsEl.textContent = '';
   const sheets = (state.workbook && Array.isArray(state.workbook.sheets)) ? state.workbook.sheets : [];
   const activeName = (state.activeSheet && state.activeSheet.name) || '';
   sheets.forEach(sh => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.role = 'tab';
    const isAct = sh.name === activeName;
    btn.setAttribute('aria-selected', isAct ? 'true' : 'false');
    btn.className = 'px-2.5 py-1 rounded text-xs font-medium whitespace-nowrap shrink-0 cursor-pointer transition-colors ' + (
     isAct ? 'bg-slate-800 text-white' : 'text-slate-400 hover:text-white hover:bg-slate-800/50'
    );
    btn.textContent = sh.name;
    btn.addEventListener('click', () => {
     closeCellBubble();
     loadWorkbook((state.workbook && (state.workbook.file_id || state.workbook.workbook_id)) || '', sh.name, false);
    });
    tabsEl.appendChild(btn);
   });
  }
 }

 function renderSpreadsheetGrid() {
  const tableEl = document.getElementById('xlp-grid-table');
  const thead = document.getElementById('xlp-grid-thead');
  const tbody = document.getElementById('xlp-grid-tbody');
  if (!tableEl || !thead || !tbody || !state.activeSheet) return;

  const cells = state.activeSheet.cells || {};
  const revCounts = state.revisionCounts || {};
  const searchTerm = String((document.getElementById('xlp-search-input') || {}).value || '').trim().toLowerCase();
  const onlyRevised = Boolean((document.getElementById('xlp-only-revised-toggle') || {}).checked);

  let maxCol = Math.max(10, Math.min(26, Number(state.activeSheet.col_count || 10)));
  let maxRow = Math.max(25, Math.min(120, Number(state.activeSheet.row_count || 25)));
  Object.keys(cells).forEach(coord => {
   const m = /^([A-Z]+)([0-9]+)$/.exec(String(coord).toUpperCase());
   if (!m) return;
   const rNum = parseInt(m[2], 10);
   let cNum = 0;
   for (let i = 0; i < m[1].length; i++) {
    cNum = cNum * 26 + (m[1].charCodeAt(i) - 64);
   }
   if (rNum > maxRow && rNum <= 200) maxRow = rNum;
   if (cNum > maxCol && cNum <= 30) maxCol = cNum;
  });

  thead.textContent = '';
  const hr = document.createElement('tr');
  const cornerTh = document.createElement('th');
  cornerTh.className = 'w-12 min-w-[48px] text-center py-2 bg-[#0f172a] text-slate-500 sticky left-0 z-30';
  cornerTh.textContent = '#';
  hr.appendChild(cornerTh);
  for (let c = 0; c < maxCol; c++) {
   const th = document.createElement('th');
   th.className = 'py-2 px-2.5 text-center font-mono text-[11px] font-medium text-slate-400';
   th.textContent = colIndexToLetter(c);
   hr.appendChild(th);
  }
  thead.appendChild(hr);

  tbody.textContent = '';
  for (let r = 1; r <= maxRow; r++) {
   if (searchTerm || onlyRevised) {
    let rowMatch = false;
    for (let c = 0; c < maxCol; c++) {
     const coord = colIndexToLetter(c) + r;
     const val = String(cells[coord] == null ? '' : cells[coord]);
     const hasRev = Number(revCounts[coord] || 0) > 0;
     if (onlyRevised && !hasRev) continue;
     if (searchTerm && !val.toLowerCase().includes(searchTerm) && !coord.toLowerCase().includes(searchTerm)) continue;
     rowMatch = true;
     break;
    }
    if (!rowMatch) continue;
   }

   const tr = document.createElement('tr');
   const rowTh = document.createElement('td');
   rowTh.className = 'w-12 min-w-[48px] text-center text-[11px] text-slate-500 bg-[#0f172a] sticky left-0 z-10 select-none';
   rowTh.textContent = String(r);
   tr.appendChild(rowTh);

   for (let c = 0; c < maxCol; c++) {
    const coord = colIndexToLetter(c) + r;
    const rawVal = String(cells[coord] == null ? '' : cells[coord]);
    const revCount = Number(revCounts[coord] || 0);
    const td = document.createElement('td');
    td.className = 'xl-cell truncate' + (revCount > 0 ? ' xl-has-rev' : '') + (state.selectedCoord === coord ? ' xl-cell-selected' : '');
    td.dataset.coord = coord;
    td.textContent = rawVal;
    if (revCount > 0) {
     td.title = `${coord} · ${revCount} revision${revCount === 1 ? '' : 's'} — Click to inspect history`;
    } else {
     td.title = `${coord} — Click to inspect revision history or edit`;
    }
    td.addEventListener('click', (ev) => {
     ev.stopPropagation();
     openCellBubble(coord, td);
    });
    tr.appendChild(td);
   }
   tbody.appendChild(tr);
  }
  tableEl.classList.remove('hidden');
 }

 function positionBubbleNearCell(bubbleEl, cellEl) {
  const rect = cellEl.getBoundingClientRect();
  const bw = 360;
  const bh = Math.min(420, bubbleEl.offsetHeight || 340);
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  let left = rect.right + 10;
  if (left + bw > vw - 12) {
   left = Math.max(12, rect.left - bw - 10);
  }
  if (left + bw > vw - 12) {
   left = Math.max(12, vw - bw - 12);
  }
  let top = rect.top - 8;
  if (top + bh > vh - 12) {
   top = Math.max(60, vh - bh - 12);
  }
  bubbleEl.style.left = Math.round(left) + 'px';
  bubbleEl.style.top = Math.round(top) + 'px';
 }

 function closeCellBubble() {
  const bubbleEl = document.getElementById('xlp-cell-bubble');
  if (bubbleEl) bubbleEl.classList.add('hidden');
  if (state.selectedCellEl) {
   state.selectedCellEl.classList.remove('xl-cell-selected');
   state.selectedCellEl = null;
  }
  state.selectedCoord = '';
 }

 async function openCellBubble(coord, cellEl) {
  registerLocalUserActivity();
  if (state.selectedCellEl) state.selectedCellEl.classList.remove('xl-cell-selected');
  state.selectedCoord = coord;
  state.selectedCellEl = cellEl;
  cellEl.classList.add('xl-cell-selected');

  const currentVal = String(((state.activeSheet && state.activeSheet.cells) || {})[coord] || '');
  const coordLbl = document.getElementById('xlp-selected-coord-label');
  const formPrev = document.getElementById('xlp-selected-formula-preview');
  if (coordLbl) coordLbl.textContent = coord;
  if (formPrev) formPrev.textContent = currentVal || '(empty cell)';

  const bubbleEl = document.getElementById('xlp-cell-bubble');
  const bCoord = document.getElementById('xlp-bubble-coord');
  const bSheet = document.getElementById('xlp-bubble-sheet');
  const bCount = document.getElementById('xlp-bubble-count');
  const bList = document.getElementById('xlp-bubble-list');
  const editIn = document.getElementById('xlp-bubble-edit-input');
  if (!bubbleEl || !bList) return;

  if (bCoord) bCoord.textContent = coord;
  if (bSheet) bSheet.textContent = (state.activeSheet && state.activeSheet.name) || 'Sheet1';
  if (bCount) bCount.textContent = 'Loading revision history...';
  if (editIn) editIn.value = currentVal;
  bList.textContent = '';
  const loadingDiv = document.createElement('div');
  loadingDiv.className = 'py-4 text-slate-400 text-center';
  loadingDiv.textContent = 'Fetching revisions...';
  bList.appendChild(loadingDiv);

  bubbleEl.classList.remove('hidden');
  positionBubbleNearCell(bubbleEl, cellEl);

  const params = new URLSearchParams({
   file_id: (state.workbook && state.workbook.file_id) || '',
   workbook_id: (state.workbook && state.workbook.workbook_id) || '',
   sheet_name: (state.activeSheet && state.activeSheet.name) || 'Sheet1',
   cell_coord: coord,
  });
  try {
   const res = await fetch('/api/excel-portal/cell-history?' + params.toString(), { cache: 'no-store' });
   if (res.status === 401) {
    enterAuthView('warning', 'Session expired. Please sign in again.');
    return;
   }
   const data = await res.json();
   const revs = Array.isArray(data.revisions) ? data.revisions : [];
   renderBubbleRevisions(coord, revs);
   positionBubbleNearCell(bubbleEl, cellEl);
  } catch (err) {
   bList.textContent = '';
   const errDiv = document.createElement('div');
   errDiv.className = 'py-3 text-rose-300';
   errDiv.textContent = 'Could not load revision history.';
   bList.appendChild(errDiv);
  }
 }

 function renderBubbleRevisions(coord, revs) {
  const bCount = document.getElementById('xlp-bubble-count');
  const bList = document.getElementById('xlp-bubble-list');
  if (!bList) return;
  if (bCount) {
   bCount.textContent = revs.length === 0
    ? 'No revisions recorded yet'
    : `${revs.length} recorded revision${revs.length === 1 ? '' : 's'}`;
  }
  bList.textContent = '';
  if (revs.length === 0) {
   const emptyDiv = document.createElement('div');
   emptyDiv.className = 'py-5 text-center text-slate-400';
   emptyDiv.textContent = `No edits recorded for ${coord} yet. Edits from Desktop Excel or this portal will appear here.`;
   bList.appendChild(emptyDiv);
   return;
  }
  revs.forEach(rev => {
   const item = document.createElement('div');
   item.className = 'py-2.5 space-y-1';

   const topRow = document.createElement('div');
   topRow.className = 'flex items-center justify-between gap-2';
   const authorSpan = document.createElement('span');
   authorSpan.className = 'font-medium text-white truncate';
   authorSpan.textContent = rev.edited_by_name || rev.edited_by_user_id || 'Unknown User';
   const srcSpan = document.createElement('span');
   srcSpan.className = 'text-[11px] text-slate-400 whitespace-nowrap shrink-0';
   const srcLabel = rev.edit_source === 'excel_portal_web' ? 'Web Portal' : 'Excel Desktop';
   srcSpan.textContent = rev.pc_name ? `${srcLabel} · ${rev.pc_name}` : srcLabel;
   topRow.appendChild(authorSpan);
   topRow.appendChild(srcSpan);

   const diffRow = document.createElement('div');
   diffRow.className = 'font-mono text-[11px] flex flex-wrap items-center gap-1.5 bg-slate-950/80 border border-slate-800 rounded px-2 py-1.5';
   const oldSpan = document.createElement('span');
   oldSpan.className = 'text-rose-300/90 line-through break-all';
   oldSpan.textContent = rev.old_value ? rev.old_value : '(blank)';
   const arrowSpan = document.createElement('span');
   arrowSpan.className = 'text-slate-500';
   arrowSpan.textContent = '→';
   const newSpan = document.createElement('span');
   newSpan.className = 'text-emerald-300 break-all';
   newSpan.textContent = rev.new_value ? rev.new_value : '(blank)';
   diffRow.appendChild(oldSpan);
   diffRow.appendChild(arrowSpan);
   diffRow.appendChild(newSpan);

   const timeRow = document.createElement('div');
   timeRow.className = 'text-[11px] text-slate-500 font-mono tabular-nums';
   timeRow.textContent = rev.created_at_str || '';

   item.appendChild(topRow);
   item.appendChild(diffRow);
   item.appendChild(timeRow);
   bList.appendChild(item);
  });
 }

 async function handleLoginSubmit(ev) {
  ev.preventDefault();
  const uid = String((document.getElementById('xlp-login-uid') || {}).value || '').trim();
  const pwd = String((document.getElementById('xlp-login-pwd') || {}).value || '');
  const pcName = String((document.getElementById('xlp-login-pc') || {}).value || '').trim();
  const btn = document.getElementById('xlp-login-submit');
  if (!uid || !pwd) {
   showAuthNotice('error', 'Please enter your GlennBot username/email and password.');
   return;
  }
  if (btn) { btn.disabled = true; btn.textContent = 'Signing in...'; }
  showAuthNotice('', '');
  try {
   const res = await fetch('/api/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ user_id: uid, password: pwd }),
   });
   const data = await res.json();
   if (!res.ok || !data || data.status !== 'success') {
    showAuthNotice('error', (data && data.message) || 'Invalid username or password.');
    return;
   }
   if (pcName) savePcNameLocally(pcName);
   await startPortalSession(pcName);
  } catch (err) {
   showAuthNotice('error', 'Login request failed: ' + (err.message || err));
  } finally {
   if (btn) { btn.disabled = false; btn.textContent = 'Sign In & Unlock Excel'; }
  }
 }

 async function handleRegisterSubmit(ev) {
  ev.preventDefault();
  const first_name = String((document.getElementById('xlp-reg-first') || {}).value || '').trim();
  const last_name = String((document.getElementById('xlp-reg-last') || {}).value || '').trim();
  const username = String((document.getElementById('xlp-reg-user') || {}).value || '').trim();
  const email = String((document.getElementById('xlp-reg-email') || {}).value || '').trim();
  const password = String((document.getElementById('xlp-reg-pwd') || {}).value || '');
  const confirm_password = String((document.getElementById('xlp-reg-pwd2') || {}).value || '');
  const pcName = String((document.getElementById('xlp-reg-pc') || {}).value || '').trim();
  const btn = document.getElementById('xlp-register-submit');

  if (password !== confirm_password) {
   showAuthNotice('error', 'Password and Confirm Password do not match.');
   return;
  }
  if (btn) { btn.disabled = true; btn.textContent = 'Creating account...'; }
  showAuthNotice('', '');
  try {
   const res = await fetch('/api/auth/register', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ first_name, last_name, username, email, password, confirm_password }),
   });
   const data = await res.json();
   if (!res.ok || !data || data.status !== 'success') {
    showAuthNotice('error', (data && data.message) || 'Could not create GlennBot account.');
    return;
   }
   if (pcName) savePcNameLocally(pcName);
   await startPortalSession(pcName);
  } catch (err) {
   showAuthNotice('error', 'Registration failed: ' + (err.message || err));
  } finally {
   if (btn) { btn.disabled = false; btn.textContent = 'Create GlennBot Account & Unlock Excel'; }
  }
 }

 async function handleGoogleSignIn() {
  const pcName = String((document.getElementById('xlp-login-pc') || {}).value || '').trim();
  if (pcName) savePcNameLocally(pcName);
  const stateTok = 'xlp_g_' + Math.random().toString(36).slice(2, 10) + '_' + Date.now();
  const popup = window.open(`/api/auth/google/redirect?state=${encodeURIComponent(stateTok)}`, 'glennbot_google_auth', 'width=520,height=640');
  if (!popup) {
   window.location.href = `/api/auth/google/redirect?state=${encodeURIComponent(stateTok)}`;
   return;
  }
  showAuthNotice('info', 'Complete Google Sign-In in the popup window...');
  let attempts = 0;
  const poll = setInterval(async () => {
   attempts += 1;
   if (attempts > 90) {
    clearInterval(poll);
    showAuthNotice('warning', 'Google Sign-In timed out. Please try again.');
    return;
   }
   try {
    const r = await fetch(`/api/auth/google/poll?state=${encodeURIComponent(stateTok)}`, { cache: 'no-store' });
    const d = await r.json();
    if (d && d.status === 'success' && d.authenticated) {
     clearInterval(poll);
     try { popup.close(); } catch (e) {}
     await startPortalSession(pcName);
    } else if (d && d.status === 'error') {
     clearInterval(poll);
     showAuthNotice('error', d.message || 'Google Sign-In failed.');
    }
   } catch (e) {}
  }, 1500);
 }

 async function handleBubbleEditSave(ev) {
  ev.preventDefault();
  if (!state.selectedCoord || !state.activeSheet || !state.workbook) return;
  const inputEl = document.getElementById('xlp-bubble-edit-input');
  const saveBtn = document.getElementById('xlp-bubble-save-btn');
  const newVal = inputEl ? inputEl.value : '';
  if (saveBtn) { saveBtn.disabled = true; saveBtn.textContent = 'Saving...'; }
  try {
   const res = await fetch('/api/excel-portal/edit-cell', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
     session_id: (state.session && state.session.session_id) || '',
     file_id: state.workbook.file_id || state.workbook.workbook_id,
     sheet_name: state.activeSheet.name,
     cell_coord: state.selectedCoord,
     value: newVal,
    }),
   });
   const data = await res.json();
   if (res.status === 401 || data.status === 'expired') {
    enterAuthView('warning', data.message || 'Session expired. Please sign in again.');
    return;
   }
   if (!res.ok || data.status !== 'success') {
    showWorkspaceFeedback('error', data.message || 'Failed to update cell.');
    return;
   }
   if (newVal === '') {
    delete state.activeSheet.cells[state.selectedCoord];
   } else {
    state.activeSheet.cells[state.selectedCoord] = newVal;
   }
   const revs = Array.isArray(data.cell_revisions) ? data.cell_revisions : [];
   state.revisionCounts[state.selectedCoord] = revs.length;
   if (state.selectedCellEl) {
    state.selectedCellEl.textContent = newVal;
    if (revs.length > 0) state.selectedCellEl.classList.add('xl-has-rev');
   }
   const formPrev = document.getElementById('xlp-selected-formula-preview');
   if (formPrev) formPrev.textContent = newVal || '(empty cell)';
   if (data.session) {
    state.session = data.session;
    state.remainingSeconds = Number(data.session.remaining_seconds || DEFAULT_TIMEOUT_SEC);
   }
   renderBubbleRevisions(state.selectedCoord, revs);
   showWorkspaceFeedback('success', `Saved ${state.selectedCoord} and recorded revision under ${state.user ? state.user.display_name : 'your account'}.`);
  } catch (err) {
   showWorkspaceFeedback('error', 'Save failed: ' + (err.message || err));
  } finally {
   if (saveBtn) { saveBtn.disabled = false; saveBtn.textContent = 'Save'; }
  }
 }

 async function handleManualSignOut() {
  const sid = (state.session && state.session.session_id) || '';
  try {
   await fetch('/api/excel-portal/session/logout', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ session_id: sid, reason: 'manual_logout', clear_auth_cookie: true }),
   });
  } catch (e) {}
  enterAuthView('info', 'Signed out. Desktop Excel sheets will automatically re-lock.');
 }

 async function handleBindPc() {
  const pcIn = document.getElementById('xlp-pc-bind-input');
  const pcVal = String((pcIn && pcIn.value) || '').trim();
  if (!state.session || !state.session.session_id) return;
  try {
   const res = await fetch('/api/excel-portal/session/bind-pc', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ session_id: state.session.session_id, pc_name: pcVal }),
   });
   const data = await res.json();
   if (res.ok && data.status === 'success') {
    state.session = data.session;
    savePcNameLocally(data.session.pc_name || '');
    updateOperationalStrip();
    showWorkspaceFeedback('success', data.message || 'PC linked.');
   } else {
    showWorkspaceFeedback('error', (data && data.message) || 'Could not link PC.');
   }
  } catch (err) {
   showWorkspaceFeedback('error', 'PC link failed: ' + (err.message || err));
  }
 }

 function bindEvents() {
  const tabLogin = document.getElementById('xlp-tab-login');
  const tabReg = document.getElementById('xlp-tab-register');
  if (tabLogin) tabLogin.addEventListener('click', () => switchAuthMode('login'));
  if (tabReg) tabReg.addEventListener('click', () => switchAuthMode('register'));

  const togglePwd = document.getElementById('xlp-toggle-login-pwd');
  if (togglePwd) {
   togglePwd.addEventListener('click', () => {
    const inp = document.getElementById('xlp-login-pwd');
    if (inp) inp.type = inp.type === 'password' ? 'text' : 'password';
   });
  }

  const loginForm = document.getElementById('xlp-login-form');
  if (loginForm) loginForm.addEventListener('submit', handleLoginSubmit);

  const regForm = document.getElementById('xlp-register-form');
  if (regForm) regForm.addEventListener('submit', handleRegisterSubmit);

  const gBtn = document.getElementById('xlp-google-signin-btn');
  if (gBtn) gBtn.addEventListener('click', handleGoogleSignIn);

  const signOutBtn = document.getElementById('xlp-signout-btn');
  if (signOutBtn) signOutBtn.addEventListener('click', handleManualSignOut);

  const pcBtn = document.getElementById('xlp-pc-bind-btn');
  if (pcBtn) pcBtn.addEventListener('click', handleBindPc);

  const copyCodeBtn = document.getElementById('xlp-copy-code-btn');
  if (copyCodeBtn) {
   copyCodeBtn.addEventListener('click', () => {
    const code = (state.session && state.session.session_code) || '';
    if (!code) return;
    navigator.clipboard && navigator.clipboard.writeText(code).then(() => {
     showWorkspaceFeedback('success', `Copied Session Code ${code}`);
    }).catch(() => {});
   });
  }

  const refreshBtn = document.getElementById('xlp-refresh-sheet-btn');
  if (refreshBtn) {
   refreshBtn.addEventListener('click', () => {
    registerLocalUserActivity();
    closeCellBubble();
    loadWorkbook(
     (state.workbook && (state.workbook.file_id || state.workbook.workbook_id)) || DEFAULT_FILE_ID,
     (state.activeSheet && state.activeSheet.name) || '',
     true
    );
   });
  }

  const wbSel = document.getElementById('xlp-workbook-select');
  if (wbSel) {
   wbSel.addEventListener('change', () => {
    registerLocalUserActivity();
    closeCellBubble();
    loadWorkbook(wbSel.value, '', false);
   });
  }

  const searchIn = document.getElementById('xlp-search-input');
  if (searchIn) searchIn.addEventListener('input', () => renderSpreadsheetGrid());

  const revOnly = document.getElementById('xlp-only-revised-toggle');
  if (revOnly) revOnly.addEventListener('change', () => renderSpreadsheetGrid());

  const closeBub = document.getElementById('xlp-bubble-close');
  if (closeBub) closeBub.addEventListener('click', closeCellBubble);

  const editForm = document.getElementById('xlp-bubble-edit-form');
  if (editForm) editForm.addEventListener('submit', handleBubbleEditSave);

  document.addEventListener('click', (ev) => {
   const bubbleEl = document.getElementById('xlp-cell-bubble');
   if (!bubbleEl || bubbleEl.classList.contains('hidden')) return;
   if (bubbleEl.contains(ev.target)) return;
   if (ev.target && ev.target.closest && ev.target.closest('.xl-cell')) return;
   closeCellBubble();
  });

  document.addEventListener('keydown', (ev) => {
   if (ev.key === 'Escape') closeCellBubble();
   registerLocalUserActivity();
  });
  ['mousemove', 'mousedown', 'touchstart', 'scroll'].forEach(evt => {
   window.addEventListener(evt, registerLocalUserActivity, { passive: true });
  });
 }

 async function init() {
  const savedPc = getSavedPcName();
  const loginPc = document.getElementById('xlp-login-pc');
  const regPc = document.getElementById('xlp-reg-pc');
  if (loginPc && savedPc) loginPc.value = savedPc;
  if (regPc && savedPc) regPc.value = savedPc;

  bindEvents();

  if (bodyEl && bodyEl.dataset.initialAuth === 'true') {
   await startPortalSession(savedPc);
  } else {
   try {
    const r = await fetch('/api/auth/session', { cache: 'no-store' });
    const d = await r.json();
    if (d && d.authenticated) {
     await startPortalSession(savedPc);
     return;
    }
   } catch (e) {}
   enterAuthView('', '');
  }
 }

 init();
})();
