// =============================================================================
// GlennBot Shared Excel Access Portal Bridge + Cell Revision History Bubble
// Runs the EXACT Spread Sheet Modal engine (`view_spreadsheet.html` + `app_files_sheets_sms.js`)
// inside `/excel-portal` with Unified Auth, Per-PC Auto-Unlock, 10-min Inactivity Auto-Lock,
// and Live 2-Way Sync (MS Excel <-> Spread Sheet Modal <-> /excel-portal).
// =============================================================================

var activeTab = 'spreadsheet';
window.gbActivePopoutMode = 'spreadsheet';
window.gbCurrentAuthUser = null;

function escapeHTML(str) {
  return String(str == null ? '' : str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

var _epToastTimer = null;
function showToast(msg) {
  const el = document.getElementById('gb-toast');
  const txt = document.getElementById('gb-toast-text');
  if (!el || !txt) return;
  txt.textContent = String(msg || '');
  el.classList.remove('hidden');
  if (_epToastTimer) clearTimeout(_epToastTimer);
  _epToastTimer = setTimeout(() => {
    el.classList.add('hidden');
  }, 3400);
}

async function _gbFetchWithTimeout(url, options, timeoutMs) {
  const ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null;
  const timer = ctrl && timeoutMs ? setTimeout(() => ctrl.abort(), timeoutMs) : null;
  try {
    const opts = Object.assign({}, options || {});
    if (ctrl) opts.signal = ctrl.signal;
    return await fetch(url, opts);
  } finally {
    if (timer) clearTimeout(timer);
  }
}

function openExpandedSpreadsheetWindow(event) {
  if (event && event.preventDefault) event.preventDefault();
}

(function () {
  const BOOT = window.__GB_EXCEL_PORTAL_BOOT__ || {};
  const LS_SESSION_TOKEN = 'gb_session_token';
  const LS_PORTAL_SID = 'gb_excel_portal_session_id';
  const LS_BROWSER_ID = 'gb_excel_portal_browser_id';
  const LS_PC_NAME = 'gb_excel_portal_pc_name';

  let state = {
    authenticated: Boolean(BOOT.authenticated),
    user: BOOT.user || null,
    config: BOOT.config || { target_file_id: 'file_9e592f16f450', inactivity_timeout_seconds: 600 },
    session: null,
    remainingSeconds: 600,
    countdownTimer: null,
    statusPollTimer: null,
    lastHeartbeatMs: 0,
    bubbleEnabled: true,
    bubbleOpenCoord: null,
    bubbleOpenSheet: null,
    revisionCounts: {},
    lastRevFetchKey: '',
    lastRevFetchTs: 0,
    revReqSeq: 0,
    spreadsheetBooted: false,
  };

  function getBrowserId() {
    let bid = localStorage.getItem(LS_BROWSER_ID);
    if (!bid) {
      bid = 'brw_' + Math.random().toString(36).slice(2, 10) + Date.now().toString(36);
      localStorage.setItem(LS_BROWSER_ID, bid);
    }
    return bid;
  }

  function getAuthToken() {
    return localStorage.getItem(LS_SESSION_TOKEN) || '';
  }

  function setAuthToken(tok) {
    if (tok) localStorage.setItem(LS_SESSION_TOKEN, tok);
    else localStorage.removeItem(LS_SESSION_TOKEN);
  }

  // Wrap fetch ONCE so Spread Sheet Modal's existing /api/spreadsheets/* calls automatically
  // carry portal headers (X-Excel-Portal-Mode, X-GlennBot-Session, X-Excel-Portal-Session-Id)
  const _origFetch = window.fetch.bind(window);
  window.fetch = function (input, init) {
    try {
      const urlStr = typeof input === 'string' ? input : (input && input.url ? input.url : '');
      if (urlStr && (urlStr.startsWith('/api/spreadsheets') || urlStr.startsWith('/api/excel-portal') || urlStr.startsWith('/api/auth'))) {
        const nextInit = Object.assign({}, init || {});
        const hdrs = new Headers(nextInit.headers || (typeof input !== 'string' && input && input.headers ? input.headers : undefined));
        hdrs.set('X-Excel-Portal-Mode', '1');
        const tok = getAuthToken();
        if (tok && !hdrs.has('X-GlennBot-Session')) {
          hdrs.set('X-GlennBot-Session', tok);
        }
        const psid = (state.session && state.session.session_id) || localStorage.getItem(LS_PORTAL_SID) || '';
        if (psid && !hdrs.has('X-Excel-Portal-Session-Id')) {
          hdrs.set('X-Excel-Portal-Session-Id', psid);
        }
        nextInit.headers = hdrs;
        if (!nextInit.credentials) nextInit.credentials = 'same-origin';
        return _origFetch(input, nextInit);
      }
    } catch (_) {}
    return _origFetch(input, init);
  };

  function apiHeaders(extra) {
    const h = Object.assign({ 'Content-Type': 'application/json', 'X-Excel-Portal-Mode': '1' }, extra || {});
    const tok = getAuthToken();
    if (tok) h['X-GlennBot-Session'] = tok;
    const psid = (state.session && state.session.session_id) || localStorage.getItem(LS_PORTAL_SID) || '';
    if (psid) h['X-Excel-Portal-Session-Id'] = psid;
    return h;
  }

  function showAuthError(msg) {
    const el = document.getElementById('ep-auth-error');
    if (!el) return;
    if (!msg) {
      el.classList.add('hidden');
      el.textContent = '';
    } else {
      el.textContent = msg;
      el.classList.remove('hidden');
    }
  }

  function showAuthNotice(msg) {
    const box = document.getElementById('ep-auth-notice');
    const txt = document.getElementById('ep-auth-notice-text');
    if (!box || !txt) return;
    if (!msg) {
      box.classList.add('hidden');
      txt.textContent = '';
    } else {
      txt.textContent = msg;
      box.classList.remove('hidden');
    }
  }

  function switchAuthMode(mode) {
    const isReg = mode === 'register';
    const tabLogin = document.getElementById('ep-tab-login');
    const tabReg = document.getElementById('ep-tab-register');
    const loginForm = document.getElementById('ep-login-form');
    const regForm = document.getElementById('ep-register-form');
    if (tabLogin && tabReg) {
      tabLogin.className = isReg
        ? 'py-2 rounded-lg text-slate-400 hover:text-white transition-all'
        : 'py-2 rounded-lg bg-gb-cyan/20 text-gb-cyan border border-gb-cyan/40 transition-all';
      tabReg.className = isReg
        ? 'py-2 rounded-lg bg-gb-cyan/20 text-gb-cyan border border-gb-cyan/40 transition-all'
        : 'py-2 rounded-lg text-slate-400 hover:text-white transition-all';
    }
    if (loginForm) loginForm.classList.toggle('hidden', isReg);
    if (regForm) regForm.classList.toggle('hidden', !isReg);
    showAuthError('');
  }

  function formatCountdown(sec) {
    const s = Math.max(0, Math.floor(Number(sec) || 0));
    const m = Math.floor(s / 60);
    const r = s % 60;
    return `${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')}`;
  }

  function renderSessionHeader() {
    const u = state.user || {};
    const s = state.session || {};
    const userEl = document.getElementById('ep-user-label');
    if (userEl) {
      const name = u.display_name || u.user_id || 'Editor';
      const email = u.email ? ` • ${u.email}` : '';
      userEl.textContent = `${name}${email}`;
    }
    const codeEl = document.getElementById('ep-session-code');
    if (codeEl) codeEl.textContent = s.session_code || '------';
    const unlockEl = document.getElementById('ep-unlock-status');
    if (unlockEl) {
      unlockEl.textContent = s.active ? 'Unlocked' : 'Locked';
      unlockEl.className = s.active ? 'text-[11px] font-extrabold text-emerald-400' : 'text-[11px] font-extrabold text-rose-400';
    }
    const pcInp = document.getElementById('ep-live-pc-input');
    if (pcInp && document.activeElement !== pcInp) {
      pcInp.value = s.pc_name || localStorage.getItem(LS_PC_NAME) || '';
    }
    const timerEl = document.getElementById('ep-inactivity-timer');
    if (timerEl) {
      timerEl.textContent = formatCountdown(state.remainingSeconds);
      timerEl.className = state.remainingSeconds <= 60
        ? 'font-mono font-extrabold text-rose-400'
        : 'font-mono font-extrabold text-amber-300';
    }
  }

  function stopTimers() {
    if (state.countdownTimer) {
      clearInterval(state.countdownTimer);
      state.countdownTimer = null;
    }
    if (state.statusPollTimer) {
      clearInterval(state.statusPollTimer);
      state.statusPollTimer = null;
    }
  }

  function enterAuthGate(noticeMsg) {
    stopTimers();
    hideRevisionBubble();
    state.authenticated = false;
    state.session = null;
    window.gbCurrentAuthUser = null;
    localStorage.removeItem(LS_PORTAL_SID);
    const gate = document.getElementById('ep-auth-gate');
    const ws = document.getElementById('ep-workspace');
    if (ws) ws.classList.add('hidden');
    if (gate) gate.classList.remove('hidden');
    showAuthNotice(noticeMsg || '');
    showAuthError('');
  }

  function getActiveSheetMeta() {
    try {
      const wb = typeof currentSpreadsheetWorkbook !== 'undefined' ? currentSpreadsheetWorkbook : null;
      const idx = typeof activeSheetIndex !== 'undefined' ? activeSheetIndex : 0;
      const sh = wb && Array.isArray(wb.sheets) ? (wb.sheets[idx] || wb.sheets[0]) : null;
      const fid = String((wb && wb.file_id) || '').trim();
      const wid = String((wb && wb.workbook_id) || '').trim();
      const hasLoadedWorkbook = Boolean(
        wb && (fid || (wid && wid !== 'wb_default_glennbot'))
      );
      return {
        hasLoadedWorkbook,
        fileId: hasLoadedWorkbook ? fid : '',
        workbookId: hasLoadedWorkbook ? wid : '',
        sheetName: (sh && sh.name) || 'Sheet1',
        cells: (sh && sh.cells) || {},
      };
    } catch (_) {
      return {
        hasLoadedWorkbook: false,
        fileId: '',
        workbookId: '',
        sheetName: 'Sheet1',
        cells: {},
      };
    }
  }

  function paintRevisionIndicatorsOnGrid() {
    const table = document.getElementById('ss-grid-table');
    if (!table) return;
    const meta = getActiveSheetMeta();
    const counts = meta.hasLoadedWorkbook ? (state.revisionCounts || {}) : {};
    table.querySelectorAll('td[data-coord]').forEach((td) => {
      const coord = String(td.getAttribute('data-coord') || '').toUpperCase();
      if (coord && Number(counts[coord] || 0) > 0) {
        td.classList.add('ep-cell-has-rev');
      } else {
        td.classList.remove('ep-cell-has-rev');
      }
    });
  }

  async function refreshRevisionCounts(force) {
    if (!state.authenticated) return;
    const meta = getActiveSheetMeta();
    if (!meta.hasLoadedWorkbook) {
      state.revisionCounts = {};
      paintRevisionIndicatorsOnGrid();
      hideRevisionBubble();
      return;
    }
    const key = `${meta.fileId}|${meta.workbookId}|${meta.sheetName}`;
    const now = Date.now();
    if (!force && key === state.lastRevFetchKey && (now - state.lastRevFetchTs) < 1800) {
      paintRevisionIndicatorsOnGrid();
      return;
    }
    state.lastRevFetchKey = key;
    state.lastRevFetchTs = now;
    try {
      const q = new URLSearchParams({
        file_id: meta.fileId || '',
        workbook_id: meta.workbookId || '',
        sheet_name: meta.sheetName || 'Sheet1',
      });
      const res = await fetch(`/api/excel-portal/revision-counts?${q.toString()}`, {
        headers: apiHeaders(),
        cache: 'no-store',
      });
      if (res.ok) {
        const data = await res.json();
        if (data.status === 'success') {
          state.revisionCounts = data.revision_counts || {};
          paintRevisionIndicatorsOnGrid();
        }
      }
    } catch (_) {}
  }

  // Hooks called by app_files_sheets_sms.js
  window.onExcelPortalAfterGridRender = function () {
    paintRevisionIndicatorsOnGrid();
  };

  window.onExcelPortalAfterSync = function () {
    refreshRevisionCounts(true);
    if (state.bubbleOpenCoord && state.bubbleEnabled) {
      const bubble = document.getElementById('ep-rev-bubble');
      if (bubble && !bubble.classList.contains('hidden')) {
        loadCellHistoryIntoBubble(state.bubbleOpenCoord, true);
      }
    }
  };

  function hideRevisionBubble() {
    const bubble = document.getElementById('ep-rev-bubble');
    if (bubble) bubble.classList.add('hidden');
    state.bubbleOpenCoord = null;
    state.bubbleOpenSheet = null;
  }

  function positionBubbleNearCell(tdEl) {
    const bubble = document.getElementById('ep-rev-bubble');
    if (!bubble || !tdEl) return;
    bubble.classList.remove('hidden');
    const rect = tdEl.getBoundingClientRect();
    const bw = bubble.offsetWidth || 350;
    const bh = bubble.offsetHeight || 280;
    const vw = window.innerWidth;
    const vh = window.innerHeight;

    // Prefer right of the cell so we NEVER cover the active cell for typing/double-click!
    let left = rect.right + 12;
    if (left + bw > vw - 12) {
      left = rect.left - bw - 12;
    }
    if (left < 12) {
      left = Math.max(12, Math.min(vw - bw - 12, rect.left));
    }

    let top = rect.top - 8;
    if (top + bh > vh - 12) {
      top = Math.max(12, vh - bh - 12);
    }
    if (top < 12) top = 12;

    bubble.style.left = `${Math.round(left)}px`;
    bubble.style.top = `${Math.round(top)}px`;
  }

  function formatEditSourceLabel(src) {
    const s = String(src || '').toLowerCase();
    if (s === 'excel_desktop') return 'MS Excel Desktop';
    if (s === 'excel_portal_web') return 'Excel Portal';
    if (s === 'spreadsheet_modal') return 'Spread Sheet Modal';
    return src || 'Sync';
  }

  async function loadCellHistoryIntoBubble(coord, silent) {
    const meta = getActiveSheetMeta();
    if (!meta.hasLoadedWorkbook) {
      hideRevisionBubble();
      return;
    }
    const cleanCoord = String(coord || '').toUpperCase();
    state.bubbleOpenCoord = cleanCoord;
    state.bubbleOpenSheet = meta.sheetName;

    const coordEl = document.getElementById('ep-bubble-coord');
    const sheetEl = document.getElementById('ep-bubble-sheet');
    const countEl = document.getElementById('ep-bubble-count');
    const curValEl = document.getElementById('ep-bubble-current-val');
    const listEl = document.getElementById('ep-bubble-history-list');

    if (coordEl) coordEl.textContent = cleanCoord;
    if (sheetEl) sheetEl.textContent = meta.sheetName;
    const curRaw = meta.cells[cleanCoord];
    if (curValEl) curValEl.textContent = (curRaw !== undefined && curRaw !== null && String(curRaw) !== '') ? String(curRaw) : '(blank)';
    if (listEl && !silent) {
      listEl.innerHTML = '<div class="py-4 text-center text-slate-400"><i class="fas fa-circle-notch fa-spin mr-1.5 text-gb-cyan"></i>Loading cell history...</div>';
    }

    const reqSeq = ++state.revReqSeq;
    try {
      const q = new URLSearchParams({
        file_id: meta.fileId || '',
        workbook_id: meta.workbookId || '',
        sheet_name: meta.sheetName || 'Sheet1',
        cell_coord: cleanCoord,
        limit: '5',
      });
      const res = await fetch(`/api/excel-portal/cell-history?${q.toString()}`, {
        headers: apiHeaders(),
        cache: 'no-store',
      });
      if (!res.ok || reqSeq !== state.revReqSeq) return;
      const data = await res.json();
      if (reqSeq !== state.revReqSeq) return;
      const rawRevs = Array.isArray(data.revisions) ? data.revisions : [];
      const revs = rawRevs
        .filter((rv) => String((rv && rv.cell_coord) || '').trim().toUpperCase() === cleanCoord)
        .slice(0, 5);
      if (countEl) countEl.textContent = `${revs.length}/5 rev${revs.length === 1 ? '' : 's'}`;
      if (!listEl) return;
      if (revs.length === 0) {
        listEl.innerHTML = `
          <div class="py-5 text-center text-slate-400 space-y-1">
            <div class="text-slate-300 font-semibold">No revision history yet for ${escapeHTML(cleanCoord)}</div>
            <div class="text-[11px]">Edits &amp; deletions from MS Excel, Spread Sheet Modal, or this Portal will appear here with editor attribution.</div>
          </div>`;
        return;
      }
      listEl.innerHTML = revs.map((rv) => {
        const who = escapeHTML(rv.edited_by_name || rv.edited_by_user_id || 'Unknown');
        const src = escapeHTML(formatEditSourceLabel(rv.edit_source));
        const pc = rv.pc_name ? ` • ${escapeHTML(rv.pc_name)}` : '';
        const when = escapeHTML(rv.created_at_str || '');
        const oldVal = rv.old_value ? escapeHTML(rv.old_value) : '<span class="italic text-slate-500">(blank)</span>';
        const isDelete = !rv.new_value;
        const newVal = isDelete
          ? '<span class="italic text-rose-400 font-semibold">(deleted / blank)</span>'
          : `<span class="text-emerald-300 font-semibold">${escapeHTML(rv.new_value)}</span>`;
        return `
          <div class="py-2.5 space-y-1">
            <div class="flex items-center justify-between gap-2">
              <span class="font-bold text-white truncate">${who}</span>
              <span class="text-[10px] font-mono text-slate-400 shrink-0">${when}</span>
            </div>
            <div class="text-[10px] text-gb-cyan/90 font-semibold">${src}${pc}</div>
            <div class="font-mono text-[11px] bg-slate-900/90 border border-slate-800 rounded-lg px-2 py-1.5 break-all">
              <span class="text-slate-400">${oldVal}</span>
              <span class="text-slate-500 mx-1.5">→</span>
              ${newVal}
            </div>
          </div>`;
      }).join('');
    } catch (_) {
      if (listEl && !silent) {
        listEl.innerHTML = '<div class="py-3 text-center text-rose-300">Could not load cell history.</div>';
      }
    }
  }

  function renderSyncedFilesSwitcher(list, activeWorkbook) {
    const bar = document.getElementById('ep-synced-files-bar');
    if (!bar) return;
    const syncedIds = Array.isArray(state.config && state.config.synced_file_ids) && state.config.synced_file_ids.length
      ? state.config.synced_file_ids
      : [String((state.config && state.config.target_file_id) || 'file_9e592f16f450')];

    // Build displayed tabs strictly from Triggers-configured synced files
    const items = (Array.isArray(list) && list.length)
      ? list
      : syncedIds.map((fid) => ({
          file_id: fid,
          workbook_id: `wb_${fid}`,
          title: fid === 'file_9e592f16f450' ? 'Excel Sync Test.xlsx' : `${fid}.xlsx`,
        }));

    if (!items.length) {
      bar.classList.add('hidden');
      bar.innerHTML = '';
      return;
    }
    const activeFid = String((activeWorkbook && activeWorkbook.file_id) || '').trim();
    const activeWid = String((activeWorkbook && activeWorkbook.workbook_id) || '').trim();
    bar.innerHTML = `<span class="text-[10px] uppercase tracking-wider text-slate-400 font-bold mr-1">Synced Excel Files (Triggers):</span>` + items.map((w) => {
      const fid = String(w.file_id || '').trim();
      const wid = String(w.workbook_id || fid).trim();
      const title = escapeHTML(w.title || w.name || `${fid}.xlsx`);
      const isAct = Boolean((fid && fid === activeFid) || (wid && wid === activeWid));
      return `<button type="button" data-ep-wb="${escapeHTML(wid)}" data-ep-fid="${escapeHTML(fid)}" class="ep-wb-tab px-2.5 py-1 rounded-lg text-xs font-semibold transition-all cursor-pointer ${
        isAct
          ? 'bg-emerald-500/20 border border-emerald-400/60 text-emerald-300'
          : 'bg-slate-900 hover:bg-slate-800 border border-slate-700 text-slate-300'
      }"><i class="fas fa-file-excel mr-1.5 text-[10px]"></i>${title} <span class="text-[10px] opacity-70 font-mono ml-1">[${escapeHTML(fid || wid)}]</span></button>`;
    }).join('');
    bar.classList.remove('hidden');
    bar.querySelectorAll('button.ep-wb-tab').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const targetWid = btn.getAttribute('data-ep-wb') || btn.getAttribute('data-ep-fid');
        if (!targetWid || typeof onSelectSavedSpreadsheetWorkbook !== 'function') return;
        hideRevisionBubble();
        await onSelectSavedSpreadsheetWorkbook(targetWid);
        const curWb = typeof currentSpreadsheetWorkbook !== 'undefined' ? currentSpreadsheetWorkbook : null;
        renderSyncedFilesSwitcher(items, curWb);
        await refreshRevisionCounts(true);
      });
    });
  }

  async function bootSpreadSheetEngineForPortal() {
    const viewEl = document.getElementById('view-spreadsheet');
    if (viewEl) viewEl.classList.remove('hidden');

    if (typeof startSpreadsheetLiveAutoSyncPoller === 'function') {
      startSpreadsheetLiveAutoSyncPoller();
    }
    // Use fast-path listing (force=false, syncGdrive=false) so it NEVER times out scanning all Google Drive folders!
    if (typeof fetchSavedSpreadsheets === 'function') {
      await fetchSavedSpreadsheets(false, { syncGdrive: false });
    }
    const targetFid = String((state.config && state.config.target_file_id) || 'file_9e592f16f450').trim();
    const rawList = (typeof savedSpreadsheetsList !== 'undefined' && Array.isArray(savedSpreadsheetsList)) ? savedSpreadsheetsList : [];
    const list = rawList.filter((w) => {
      const t = String((w && (w.title || w.name)) || '').trim().toLowerCase();
      return t !== 'accounts.xlsx' && t !== 'accounts.xls' && t !== 'accounts';
    });
    const matched = list.find((w) => String(w.file_id || '') === targetFid || String(w.workbook_id || '') === targetFid || String(w.workbook_id || '') === `wb_${targetFid}`) || list[0];
    const loadTargetId = (matched && (matched.workbook_id || matched.file_id)) || targetFid;

    // Render Triggers Synced Files bar immediately so user can ALWAYS see & click/reload their synced Excel file(s)
    renderSyncedFilesSwitcher(list, matched || null);

    if (loadTargetId && typeof onSelectSavedSpreadsheetWorkbook === 'function') {
      await onSelectSavedSpreadsheetWorkbook(loadTargetId);
      const curWb = typeof currentSpreadsheetWorkbook !== 'undefined' ? currentSpreadsheetWorkbook : null;
      const refreshedList = (typeof savedSpreadsheetsList !== 'undefined' && Array.isArray(savedSpreadsheetsList) && savedSpreadsheetsList.length)
        ? savedSpreadsheetsList.filter((w) => {
            const t = String((w && (w.title || w.name)) || '').trim().toLowerCase();
            return t !== 'accounts.xlsx' && t !== 'accounts.xls' && t !== 'accounts';
          })
        : list;
      renderSyncedFilesSwitcher(refreshedList, curWb || matched);
    } else if (typeof initSpreadsheetView === 'function') {
      initSpreadsheetView();
    }
    await refreshRevisionCounts(true);
    state.spreadsheetBooted = true;
  }

  async function sendHeartbeatIfDue(force) {
    if (!state.authenticated || !state.session || !state.session.session_id) return;
    const now = Date.now();
    if (!force && (now - state.lastHeartbeatMs) < 30000) return;
    state.lastHeartbeatMs = now;
    try {
      const res = await fetch('/api/excel-portal/session/heartbeat', {
        method: 'POST',
        headers: apiHeaders(),
        body: JSON.stringify({ session_id: state.session.session_id }),
      });
      const data = await res.json();
      if (!res.ok || data.authenticated === false) {
        enterAuthGate(data.message || 'Signed out automatically after 10 minutes of inactivity.');
        return;
      }
      if (data.session) {
        state.session = data.session;
        state.remainingSeconds = Number(data.session.remaining_seconds || 600);
        renderSessionHeader();
      }
    } catch (_) {}
  }

  async function pollSessionStatus() {
    if (!state.authenticated || !state.session || !state.session.session_id) return;
    try {
      const q = new URLSearchParams({ session_id: state.session.session_id });
      const res = await fetch(`/api/excel-portal/session/status?${q.toString()}`, {
        headers: apiHeaders(),
        cache: 'no-store',
      });
      const data = await res.json();
      if (!res.ok || data.authenticated === false) {
        enterAuthGate(data.message || 'Your Excel Portal session has ended.');
        return;
      }
      if (data.session) {
        state.session = data.session;
        state.remainingSeconds = Number(data.session.remaining_seconds || 0);
        renderSessionHeader();
      }
      if (Array.isArray(data.active_editors)) {
        const cntEl = document.getElementById('ep-active-count');
        if (cntEl) {
          const n = data.active_editors.length;
          cntEl.textContent = `${n} active PC${n === 1 ? '' : 's'}`;
        }
      }
    } catch (_) {}
  }

  function startPortalTimers() {
    stopTimers();
    state.countdownTimer = setInterval(() => {
      if (!state.authenticated) return;
      state.remainingSeconds = Math.max(0, state.remainingSeconds - 1);
      renderSessionHeader();
      if (state.remainingSeconds <= 0) {
        pollSessionStatus();
      }
    }, 1000);
    state.statusPollTimer = setInterval(pollSessionStatus, 5000);
  }

  async function startPortalSession(preferredPcName) {
    const pcName = String(preferredPcName || localStorage.getItem(LS_PC_NAME) || '').trim();
    const prevSid = localStorage.getItem(LS_PORTAL_SID) || '';
    const res = await fetch('/api/excel-portal/session/start', {
      method: 'POST',
      headers: apiHeaders(),
      body: JSON.stringify({
        session_id: prevSid,
        pc_name: pcName,
        browser_id: getBrowserId(),
        file_id: (state.config && state.config.target_file_id) || 'file_9e592f16f450',
      }),
    });
    const data = await res.json();
    if (!res.ok || data.status !== 'success') {
      enterAuthGate(data.message || 'Please sign in with your GlennBot account.');
      return false;
    }
    state.authenticated = true;
    state.user = data.user || state.user;
    window.gbCurrentAuthUser = state.user;
    state.session = data.session;
    state.config = data.config || state.config;
    state.remainingSeconds = Number((data.session && data.session.remaining_seconds) || 600);
    state.lastHeartbeatMs = Date.now();
    if (data.session && data.session.session_id) {
      localStorage.setItem(LS_PORTAL_SID, data.session.session_id);
    }
    if (data.session && data.session.pc_name) {
      localStorage.setItem(LS_PC_NAME, data.session.pc_name);
    }

    const gate = document.getElementById('ep-auth-gate');
    const ws = document.getElementById('ep-workspace');
    if (gate) gate.classList.add('hidden');
    if (ws) ws.classList.remove('hidden');

    renderSessionHeader();
    if (Array.isArray(data.active_editors)) {
      const cntEl = document.getElementById('ep-active-count');
      if (cntEl) {
        const n = data.active_editors.length;
        cntEl.textContent = `${n} active PC${n === 1 ? '' : 's'}`;
      }
    }
    startPortalTimers();
    await bootSpreadSheetEngineForPortal();
    return true;
  }

  function wireEvents() {
    document.getElementById('ep-tab-login')?.addEventListener('click', () => switchAuthMode('login'));
    document.getElementById('ep-tab-register')?.addEventListener('click', () => switchAuthMode('register'));

    const savedPc = localStorage.getItem(LS_PC_NAME) || '';
    const pcInitInp = document.getElementById('ep-pc-name-input');
    if (pcInitInp && savedPc) pcInitInp.value = savedPc;

    // Login Form
    document.getElementById('ep-login-form')?.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      showAuthError('');
      showAuthNotice('');
      const u = (document.getElementById('ep-login-user')?.value || '').trim();
      const p = document.getElementById('ep-login-pass')?.value || '';
      const pc = (document.getElementById('ep-pc-name-input')?.value || '').trim();
      if (!u || !p) {
        showAuthError('Enter your GlennBot username/email and password.');
        return;
      }
      if (pc) localStorage.setItem(LS_PC_NAME, pc);
      const btn = document.getElementById('ep-login-submit');
      if (btn) { btn.disabled = true; btn.textContent = 'Signing in...'; }
      try {
        const res = await fetch('/api/auth/login', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ username: u, password: p }),
        });
        const data = await res.json();
        if (!res.ok || data.status !== 'success') {
          showAuthError(data.message || 'Invalid GlennBot credentials.');
          return;
        }
        if (data.session_token) setAuthToken(data.session_token);
        await startPortalSession(pc);
      } catch (_) {
        showAuthError('Network error while signing in.');
      } finally {
        if (btn) { btn.disabled = false; btn.textContent = 'Sign In & Unlock Excel'; }
      }
    });

    // Register Form
    document.getElementById('ep-register-form')?.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      showAuthError('');
      showAuthNotice('');
      const name = (document.getElementById('ep-reg-name')?.value || '').trim();
      const email = (document.getElementById('ep-reg-email')?.value || '').trim();
      const p1 = document.getElementById('ep-reg-pass')?.value || '';
      const p2 = document.getElementById('ep-reg-pass2')?.value || '';
      const pc = (document.getElementById('ep-pc-name-input')?.value || '').trim();
      if (!name || !email || p1.length < 6) {
        showAuthError('Full name, valid email, and password (min 6 chars) are required.');
        return;
      }
      if (p1 !== p2) {
        showAuthError('Passwords do not match.');
        return;
      }
      if (pc) localStorage.setItem(LS_PC_NAME, pc);
      const btn = document.getElementById('ep-reg-submit');
      if (btn) { btn.disabled = true; btn.textContent = 'Creating account...'; }
      const nameParts = name.split(/\s+/).filter(Boolean);
      const firstName = nameParts[0] || name;
      const lastName = nameParts.length > 1 ? nameParts.slice(1).join(' ') : firstName;
      const derivedUsername = email.split('@')[0].replace(/[^a-zA-Z0-9._-]/g, '').slice(0, 32) || firstName.toLowerCase();
      try {
        const res = await fetch('/api/auth/register', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            first_name: firstName,
            last_name: lastName,
            username: derivedUsername,
            email: email,
            password: p1,
            confirm_password: p2,
          }),
        });
        const data = await res.json();
        if (!res.ok || data.status !== 'success') {
          showAuthError(data.message || 'Unable to create account.');
          return;
        }
        if (data.session_token) setAuthToken(data.session_token);
        await startPortalSession(pc);
      } catch (_) {
        showAuthError('Network error while creating account.');
      } finally {
        if (btn) { btn.disabled = false; btn.textContent = 'Create GlennBot Account & Unlock Excel'; }
      }
    });

    // Google Sign-In
    document.getElementById('ep-google-btn')?.addEventListener('click', () => {
      const pc = (document.getElementById('ep-pc-name-input')?.value || '').trim();
      if (pc) localStorage.setItem(LS_PC_NAME, pc);
      window.location.href = '/api/auth/google/start?next=/excel-portal';
    });

    // Copy Session Code
    document.getElementById('ep-copy-code-btn')?.addEventListener('click', async () => {
      const code = (state.session && state.session.session_code) || '';
      if (!code) return;
      try {
        await navigator.clipboard.writeText(code);
        showToast(`Copied Session Code ${code}`);
      } catch (_) {
        showToast(`Session Code: ${code}`);
      }
    });

    // Bind Windows PC Name
    document.getElementById('ep-bind-pc-form')?.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      if (!state.session || !state.session.session_id) return;
      const pc = (document.getElementById('ep-live-pc-input')?.value || '').trim();
      if (!pc) return;
      localStorage.setItem(LS_PC_NAME, pc);
      try {
        const res = await fetch('/api/excel-portal/session/bind-pc', {
          method: 'POST',
          headers: apiHeaders(),
          body: JSON.stringify({ session_id: state.session.session_id, pc_name: pc }),
        });
        const data = await res.json();
        if (res.ok && data.status === 'success' && data.session) {
          state.session = data.session;
          renderSessionHeader();
          showToast(`Linked Desktop Excel PC: ${data.session.pc_name}`);
        } else {
          showToast(data.message || 'Could not link PC.');
        }
      } catch (_) {}
    });

    // Toggle History Bubble ON/OFF
    document.getElementById('ep-toggle-bubble-btn')?.addEventListener('click', () => {
      state.bubbleEnabled = !state.bubbleEnabled;
      const lbl = document.getElementById('ep-toggle-bubble-label');
      const btn = document.getElementById('ep-toggle-bubble-btn');
      if (lbl) lbl.textContent = state.bubbleEnabled ? 'History Bubble: ON' : 'History Bubble: OFF';
      if (btn) {
        btn.className = state.bubbleEnabled
          ? 'px-2.5 py-1.5 rounded-xl bg-gb-cyan/15 hover:bg-gb-cyan/25 border border-gb-cyan/50 text-gb-cyan text-xs font-bold flex items-center gap-1.5 transition-all'
          : 'px-2.5 py-1.5 rounded-xl bg-slate-800 hover:bg-slate-700 border border-slate-600 text-slate-300 text-xs font-bold flex items-center gap-1.5 transition-all';
      }
      if (!state.bubbleEnabled) hideRevisionBubble();
    });

    // Bubble close & refresh
    document.getElementById('ep-bubble-close-btn')?.addEventListener('click', hideRevisionBubble);
    document.getElementById('ep-bubble-refresh-btn')?.addEventListener('click', () => {
      if (state.bubbleOpenCoord) loadCellHistoryIntoBubble(state.bubbleOpenCoord, false);
    });

    // Sign Out & Lock
    document.getElementById('ep-logout-btn')?.addEventListener('click', async () => {
      const sid = (state.session && state.session.session_id) || localStorage.getItem(LS_PORTAL_SID) || '';
      try {
        await fetch('/api/excel-portal/session/logout', {
          method: 'POST',
          headers: apiHeaders(),
          body: JSON.stringify({ session_id: sid }),
        });
      } catch (_) {}
      setAuthToken('');
      enterAuthGate('Signed out — Desktop Excel sheets have been re-locked.');
    });

    // Click ANY spreadsheet cell -> open Floating Cell Revision History Bubble beside it!
    document.addEventListener('click', (ev) => {
      if (!state.authenticated || !state.bubbleEnabled) return;
      const bubble = document.getElementById('ep-rev-bubble');
      if (bubble && bubble.contains(ev.target)) return;

      const td = ev.target && ev.target.closest ? ev.target.closest('#ss-grid-table td.ss-data-cell') : null;
      if (!td) {
        // Don't close when clicking formula bar so user can inspect history while checking formula
        const fbar = document.getElementById('ss-formula-bar-input');
        if (fbar && (ev.target === fbar || fbar.contains(ev.target))) return;
        hideRevisionBubble();
        return;
      }
      // If user is currently selecting cells inside a formula (`=SUM(...)`) or multi-selecting, skip bubble popup
      if (ev.ctrlKey || ev.metaKey || ev.shiftKey) return;
      if (typeof ssSelectedCells !== 'undefined' && ssSelectedCells && ssSelectedCells.size > 1) return;
      if (typeof ssEditingCellCoord !== 'undefined' && ssEditingCellCoord) return;

      // Never open revision bubble if no real workbook is loaded yet
      const meta = getActiveSheetMeta();
      if (!meta.hasLoadedWorkbook) {
        hideRevisionBubble();
        return;
      }

      const coord = String(td.getAttribute('data-coord') || '').toUpperCase();
      if (!coord) return;
      positionBubbleNearCell(td);
      loadCellHistoryIntoBubble(coord, false);
    });

    // Close bubble on Escape
    document.addEventListener('keydown', (ev) => {
      if (ev.key === 'Escape') hideRevisionBubble();
    });

    // Throttled user activity -> extend 10-minute inactivity window
    ['mousemove', 'keydown', 'mousedown', 'touchstart'].forEach((evtName) => {
      document.addEventListener(evtName, () => {
        if (state.authenticated) sendHeartbeatIfDue(false);
      }, { passive: true });
    });
  }

  async function boot() {
    wireEvents();
    if (state.authenticated || getAuthToken()) {
      await startPortalSession(localStorage.getItem(LS_PC_NAME) || '');
    } else {
      enterAuthGate('');
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
