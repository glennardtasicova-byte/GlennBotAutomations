(function () {
 'use strict';

 const TRIGGERS_ADMIN_EMAIL = 'glennardtasico@gmail.com';
 let _triggersDefaultPrompt = '';
 let _triggersLastConfig = null;
 let _triggersPollTimer = null;
 let _triggersSocialPages = [];
 let _triggersSelectedPageKeys = new Set();
 let _triggersPagesInitialized = false;
 let _triggersFfmpegAvailable = true;

 const PLATFORM_META = {
  facebook: { label: 'Facebook', short: 'FB', icon: 'fab fa-facebook', colorClass: 'text-blue-400' },
  instagram: { label: 'Instagram', short: 'IG', icon: 'fab fa-instagram', colorClass: 'text-pink-400' },
  youtube: { label: 'YouTube', short: 'YT', icon: 'fab fa-youtube', colorClass: 'text-rose-400' },
 };

 function getSocialPageKey(page) {
  const plat = String((page && page.platform) || 'facebook').trim().toLowerCase();
  const aid = String((page && page.account_id) || '').trim();
  const name = String((page && page.account_name) || '').trim().toLowerCase();
  return `${plat}::${aid || name}`;
 }

 function isStrictTriggersAdmin(userObj) {
  const u = userObj || window.gbCurrentAuthUser;
  if (!u || !u.is_admin) return false;
  const email = String(u.email || '').trim().toLowerCase();
  if (email && email !== TRIGGERS_ADMIN_EMAIL) return false;
  return true;
 }

 function escHtml(str) {
  if (typeof escapeHTML === 'function') return escapeHTML(String(str == null ? '' : str));
  return String(str == null ? '' : str)
   .replace(/&/g, '&amp;')
   .replace(/</g, '&lt;')
   .replace(/>/g, '&gt;')
   .replace(/"/g, '&quot;')
   .replace(/'/g, '&#39;');
 }

 function initTriggersDateTimeDefaults() {
  const dateInput = document.getElementById('triggers-asmr-date');
  const timeInput = document.getElementById('triggers-asmr-time');
  const tzSelect = document.getElementById('triggers-asmr-timezone');
  if (tzSelect && tzSelect.options.length <= 1 && window.GlennBotTimezoneUtils && typeof window.GlennBotTimezoneUtils.buildTimezoneOptionsHTML === 'function') {
   tzSelect.innerHTML = window.GlennBotTimezoneUtils.buildTimezoneOptionsHTML('Asia/Manila');
  }
  if (dateInput && !dateInput.value) {
   const future = new Date(Date.now() + 2 * 3600 * 1000);
   const yyyy = future.getFullYear();
   const mm = String(future.getMonth() + 1).padStart(2, '0');
   const dd = String(future.getDate()).padStart(2, '0');
   dateInput.value = `${yyyy}-${mm}-${dd}`;
  }
  if (timeInput && !timeInput.value) {
   const future = new Date(Date.now() + 2 * 3600 * 1000);
   const hh = String(future.getHours()).padStart(2, '0');
   const mi = String(future.getMinutes()).padStart(2, '0');
   timeInput.value = `${hh}:${mi}`;
  }
 }

 function updateTriggersSpecSummary() {
  const specEl = document.getElementById('triggers-asmr-spec-summary');
  const clipSelect = document.getElementById('triggers-asmr-clip-count');
  const durInput = document.getElementById('triggers-asmr-duration');
  const resSelect = document.getElementById('triggers-asmr-resolution');
  const clipCount = Math.max(1, Math.min(parseInt((clipSelect && clipSelect.value) || '1', 10) || 1, 4));
  const durSec = Math.max(3, Math.min(parseInt((durInput && durInput.value) || '10', 10) || 10, 20));
  const resVal = String((resSelect && resSelect.value) || '480p').toLowerCase();
  const totalSec = clipCount * durSec;
  const crPerSec = resVal === '480p' ? 24 : (resVal === '720p' ? 48 : 96);
  const estCredits = totalSec * crPerSec;
  if (specEl) {
   specEl.textContent = clipCount >= 2
    ? `9:16 · ${clipCount}×${durSec}s = ${totalSec}s (FFmpeg) · ~${estCredits} cr`
    : `9:16 · 1×${durSec}s (No FFmpeg) · ~${estCredits} cr`;
  }
  const fb = document.getElementById('triggers-asmr-feedback');
  if (clipCount >= 2 && _triggersFfmpegAvailable === false) {
   showTriggersFeedback('warning', 'FFmpeg is not installed on this server yet. Install FFmpeg (sudo apt install -y ffmpeg) or switch Video Clips to 1 clip (No FFmpeg).');
  } else if (fb && fb.textContent && fb.textContent.includes('FFmpeg is not installed')) {
   showTriggersFeedback('info', '');
  }
 }

 function showTriggersFeedback(type, message) {
  const box = document.getElementById('triggers-asmr-feedback');
  if (!box) return;
  if (!message) {
   box.classList.add('hidden');
   box.textContent = '';
   return;
  }
  const styles = {
   success: 'bg-emerald-950/60 border-emerald-500/40 text-emerald-200',
   warning: 'bg-amber-950/60 border-amber-500/40 text-amber-200',
   error: 'bg-rose-950/60 border-rose-500/40 text-rose-200',
   info: 'bg-slate-900 border-slate-700 text-slate-200',
  };
  box.className = `px-4 py-3 rounded-lg border text-xs leading-relaxed ${styles[type] || styles.info}`;
  box.textContent = message;
  box.classList.remove('hidden');
 }

 function setTriggersPagesMenuOpen(isOpen) {
  const menu = document.getElementById('triggers-asmr-pages-menu');
  const btn = document.getElementById('triggers-asmr-pages-btn');
  const chev = document.getElementById('triggers-asmr-pages-chevron');
  if (!menu || !btn) return;
  if (isOpen) {
   menu.classList.remove('hidden');
   btn.setAttribute('aria-expanded', 'true');
   if (chev) chev.classList.add('rotate-180');
  } else {
   menu.classList.add('hidden');
   btn.setAttribute('aria-expanded', 'false');
   if (chev) chev.classList.remove('rotate-180');
  }
 }

 function toggleTriggersPagesMenu() {
  const menu = document.getElementById('triggers-asmr-pages-menu');
  if (!menu) return;
  setTriggersPagesMenuOpen(menu.classList.contains('hidden'));
 }

 function getSelectedTriggerSocialPages() {
  return _triggersSocialPages.filter(p => _triggersSelectedPageKeys.has(getSocialPageKey(p)));
 }

 function updateTriggersPagesSummaryUI() {
  const btnLabel = document.getElementById('triggers-asmr-pages-btn-label');
  const topSummary = document.getElementById('triggers-social-pages-summary');
  const countEl = document.getElementById('triggers-asmr-pages-count');
  const selected = getSelectedTriggerSocialPages();
  const total = _triggersSocialPages.length;

  if (countEl) {
   countEl.textContent = `${selected.length} of ${total} selected`;
  }

  let buttonText = 'Select pages...';
  let summaryText = 'None selected';

  if (total === 0) {
   buttonText = 'No connected FB/IG/YT pages';
   summaryText = 'No connected pages';
  } else if (selected.length === 0) {
   buttonText = '0 pages selected';
   summaryText = '0 pages selected';
  } else if (selected.length === 1) {
   const p = selected[0];
   const meta = PLATFORM_META[p.platform] || { short: String(p.platform || '').toUpperCase() };
   buttonText = `${p.account_name} (${meta.short})`;
   summaryText = `${p.account_name} (${meta.short})`;
  } else {
   const platShorts = [];
   selected.forEach(p => {
    const sh = (PLATFORM_META[p.platform] && PLATFORM_META[p.platform].short) || String(p.platform || '').toUpperCase();
    if (!platShorts.includes(sh)) platShorts.push(sh);
   });
   buttonText = `${selected.length} pages (${platShorts.join(', ')})`;
   summaryText = `${selected.length} pages · ${selected.map(p => p.account_name).join(', ')}`;
  }

  if (btnLabel) {
   btnLabel.textContent = buttonText;
   btnLabel.title = summaryText;
  }
  if (topSummary) {
   topSummary.textContent = summaryText;
   topSummary.title = summaryText;
  }
 }

 function renderTriggerSocialPagesList() {
  const listEl = document.getElementById('triggers-asmr-pages-list');
  if (!listEl) return;

  if (!_triggersSocialPages.length) {
   listEl.innerHTML = `
    <div class="px-3.5 py-4 text-xs text-slate-400 leading-relaxed">
     No connected Facebook, Instagram, or YouTube pages detected yet. Connect accounts in <span class="text-slate-200 font-medium">Create Post → Connected Accounts</span>, then click <span class="text-slate-200 font-medium">Refresh</span>.
    </div>`;
   updateTriggersPagesSummaryUI();
   return;
  }

  listEl.innerHTML = _triggersSocialPages.map((page, idx) => {
   const key = getSocialPageKey(page);
   const checked = _triggersSelectedPageKeys.has(key);
   const plat = String(page.platform || 'facebook').toLowerCase();
   const meta = PLATFORM_META[plat] || { label: plat, short: plat.toUpperCase(), icon: 'fas fa-share-alt', colorClass: 'text-slate-300' };
   const nameSafe = escHtml(page.account_name || `${meta.label} Page`);
   const keyAttr = escHtml(key);
   const cbId = `triggers-social-page-cb-${idx}`;
   return `
    <label for="${cbId}" class="flex items-center gap-2.5 px-3 py-2.5 hover:bg-slate-900/90 transition-colors cursor-pointer select-none">
     <input id="${cbId}" type="checkbox" data-page-key="${keyAttr}" ${checked ? 'checked' : ''} onchange="toggleTriggerSocialPage(this.getAttribute('data-page-key'), this.checked)" class="w-3.5 h-3.5 rounded border-slate-600 bg-slate-900 text-gb-cyan focus:ring-gb-cyan focus:ring-offset-0 shrink-0 cursor-pointer accent-cyan-400">
     <i class="${meta.icon} ${meta.colorClass} text-sm w-4 text-center shrink-0" aria-hidden="true"></i>
     <span class="min-w-0 flex-1">
      <span class="block text-xs text-slate-100 font-medium truncate">${nameSafe}</span>
      <span class="block text-[10px] text-slate-400">${escHtml(meta.label)}</span>
     </span>
    </label>
   `;
  }).join('');

  updateTriggersPagesSummaryUI();
 }

 function syncTriggersSocialPages(rawPages) {
  const incoming = Array.isArray(rawPages) ? rawPages : [];
  const normalized = [];
  const seen = new Set();
  incoming.forEach(item => {
   if (!item || typeof item !== 'object') return;
   const plat = String(item.platform || 'facebook').trim().toLowerCase();
   if (!PLATFORM_META[plat]) return;
   const accountId = String(item.account_id || '').trim();
   const accountName = String(item.account_name || '').trim() || `${PLATFORM_META[plat].label} Account`;
   const rec = {
    platform: plat,
    account_id: accountId,
    account_name: accountName,
    is_default_glennbot: Boolean(item.is_default_glennbot),
   };
   const key = getSocialPageKey(rec);
   if (seen.has(key)) return;
   seen.add(key);
   normalized.push(rec);
  });

  _triggersSocialPages = normalized;
  const liveKeys = new Set(normalized.map(getSocialPageKey));

  // Prune any previously ticked accounts that have since been disconnected
  Array.from(_triggersSelectedPageKeys).forEach(k => {
   if (!liveKeys.has(k)) _triggersSelectedPageKeys.delete(k);
  });

  // On initial load (when nothing is selected yet), pre-tick default GlennBot Automations or first connected page
  if (!_triggersPagesInitialized && normalized.length > 0 && _triggersSelectedPageKeys.size === 0) {
   const defPage = normalized.find(p => p.is_default_glennbot) || normalized[0];
   if (defPage) _triggersSelectedPageKeys.add(getSocialPageKey(defPage));
   _triggersPagesInitialized = true;
  } else if (normalized.length > 0 && _triggersPagesInitialized && _triggersSelectedPageKeys.size === 0 && !document.getElementById('triggers-asmr-pages-menu')?.classList.contains('hidden')) {
   // Respect explicit user Clear while menu is open
  }

  renderTriggerSocialPagesList();
 }

 function toggleTriggerSocialPage(pageKey, isChecked) {
  const key = String(pageKey || '').trim();
  if (!key) return;
  if (isChecked) {
   _triggersSelectedPageKeys.add(key);
  } else {
   _triggersSelectedPageKeys.delete(key);
  }
  updateTriggersPagesSummaryUI();
 }

 function selectAllTriggerSocialPages() {
  _triggersSocialPages.forEach(p => _triggersSelectedPageKeys.add(getSocialPageKey(p)));
  _triggersPagesInitialized = true;
  renderTriggerSocialPagesList();
 }

 function clearAllTriggerSocialPages() {
  _triggersSelectedPageKeys.clear();
  _triggersPagesInitialized = true;
  renderTriggerSocialPagesList();
 }

 document.addEventListener('click', function (ev) {
  const wrap = document.getElementById('triggers-asmr-pages-dropdown');
  const menu = document.getElementById('triggers-asmr-pages-menu');
  if (!wrap || !menu || menu.classList.contains('hidden')) return;
  if (!wrap.contains(ev.target)) {
   setTriggersPagesMenuOpen(false);
  }
 });

 document.addEventListener('keydown', function (ev) {
  if (ev.key === 'Escape') {
   setTriggersPagesMenuOpen(false);
  }
 });

 function renderRecentTriggerRuns(runs) {
  const listEl = document.getElementById('triggers-recent-runs-list');
  if (!listEl) return;
  const items = Array.isArray(runs) ? runs : [];
  if (!items.length) {
   listEl.innerHTML = '<div class="p-5 text-xs text-slate-400">No trigger runs yet. Click a button on the left to dispatch the ASMR workflow.</div>';
   return;
  }
  listEl.innerHTML = items.map(item => {
   const statusRaw = String(item.status || 'running').toLowerCase();
   const statusColor = statusRaw === 'success'
    ? 'text-emerald-400'
    : (statusRaw === 'error' ? 'text-rose-400' : 'text-amber-300');
   const statusLabel = statusRaw === 'success'
    ? 'Completed'
    : (statusRaw === 'error' ? 'Failed' : 'Running');
   const started = escHtml(item.display_time || item.started_at || '');
   const steps = typeof item.steps_count === 'number' ? `${item.steps_count} nodes` : (item.scheduled_label ? escHtml(item.scheduled_label) : 'Dispatched');
   const dur = typeof item.duration_ms === 'number' && item.duration_ms > 0
    ? `${(item.duration_ms / 1000).toFixed(1)}s`
    : '';
   const summary = escHtml(item.summary || item.workflow_name || 'ASMR Video Factory');
   return `
    <div class="px-5 py-3.5 hover:bg-slate-800/30 transition-colors">
     <div class="flex items-center justify-between gap-2 text-xs">
      <span class="font-medium ${statusColor}">${statusLabel}</span>
      <span class="text-slate-400 font-mono tabular-nums">${started}</span>
     </div>
     <div class="mt-1 text-xs text-slate-200 truncate" title="${summary}">${summary}</div>
     <div class="mt-1.5 flex items-center justify-between gap-2 text-[11px] text-slate-400 tabular-nums">
      <span>${steps}${dur ? ` · ${dur}` : ''}</span>
      <button type="button" onclick="openAsmrWorkflowInAutomations(true)" class="text-gb-cyan hover:text-cyan-300 font-medium whitespace-nowrap cursor-pointer">
       Inspect
      </button>
     </div>
    </div>
   `;
  }).join('');
 }

 function renderTriggersConfig(data) {
  _triggersLastConfig = data || null;
  if (!data) return;

  const mh = data.magic_hour || {};
  const mhEl = document.getElementById('triggers-mh-status-text');
  if (mhEl) {
   if (mh.configured && mh.status === 'success') {
    const creditsStr = mh.credits != null ? ` · ${Number(mh.credits).toLocaleString()} credits` : ' · Ready';
    mhEl.innerHTML = `<span class="text-emerald-400">Connected</span><span class="text-slate-300">${escHtml(creditsStr)}</span>`;
   } else if (mh.configured && mh.status === 'configured') {
    if (!mhEl.textContent.includes('Connected')) {
     mhEl.innerHTML = `<span class="text-emerald-400">Connected</span><span class="text-slate-400"> · Ready</span>`;
    }
   } else if (mh.configured) {
    mhEl.innerHTML = `<span class="text-emerald-400">Key Active</span><span class="text-slate-400"> · Ready</span>`;
   } else {
    mhEl.innerHTML = `<span class="text-rose-400">Not Configured</span><span class="text-slate-400"> · Add MAGIC_HOUR_API_KEY in .env</span>`;
   }
  }

  const wf = data.asmr_workflow || {};
  const wfEl = document.getElementById('triggers-wf-status-text');
  if (wfEl) {
   if (wf.active) {
    wfEl.innerHTML = `<span class="text-emerald-400">Active</span><span class="text-slate-400"> · trigger.asmr_video</span>`;
   } else {
    wfEl.innerHTML = `<span class="text-amber-300">Paused</span><span class="text-slate-400"> · Activate in Automations</span>`;
   }
  }

  const livePages = Array.isArray(data.social_pages)
   ? data.social_pages
   : (Array.isArray(data.facebook_pages) ? data.facebook_pages : []);
  syncTriggersSocialPages(livePages);

  if (data.default_prompt) {
   _triggersDefaultPrompt = String(data.default_prompt);
   const promptEl = document.getElementById('triggers-asmr-prompt');
   if (promptEl && !promptEl.value.trim()) {
    promptEl.value = _triggersDefaultPrompt;
   }
  }

  if (typeof data.ffmpeg_available === 'boolean') {
   _triggersFfmpegAvailable = data.ffmpeg_available;
  }
  updateTriggersSpecSummary();

  renderRecentTriggerRuns(data.recent_executions || []);

  if (!mh.configured) {
   showTriggersFeedback('warning', 'MAGIC_HOUR_API_KEY is not set in .env yet. Add your Magic Hour API key to .env and restart GlennBot before running this trigger.');
  } else if (!wf.active) {
   showTriggersFeedback('warning', 'The ASMR Video Factory pure JSON workflow is currently Paused in Automations Modal. Activate it in Automations before running.');
  }

  const hasRunning = (data.recent_executions || []).some(r => String(r.status || '').toLowerCase() === 'running');
  if (hasRunning && typeof activeTab !== 'undefined' && activeTab === 'triggers') {
   scheduleTriggersPoll();
  } else {
   clearTriggersPoll();
  }
 }

 function scheduleTriggersPoll() {
  clearTriggersPoll();
  _triggersPollTimer = setTimeout(() => {
   if (typeof activeTab !== 'undefined' && activeTab === 'triggers') {
    loadTriggersConfig(false);
   }
  }, 5000);
 }

 function clearTriggersPoll() {
  if (_triggersPollTimer) {
   clearTimeout(_triggersPollTimer);
   _triggersPollTimer = null;
  }
 }

 async function loadTriggersConfig(checkCredits = true) {
  if (!isStrictTriggersAdmin()) return;
  initTriggersDateTimeDefaults();
  const refreshBtn = document.getElementById('triggers-refresh-btn');
  if (refreshBtn) refreshBtn.disabled = true;
  try {
   const res = await fetch(`/api/triggers/config?check_credits=${checkCredits ? 'true' : 'false'}`, {
    credentials: 'include',
   });
   const data = await res.json();
   if (!res.ok) {
    showTriggersFeedback('error', data.message || `Failed to load Triggers config (HTTP ${res.status}).`);
    return;
   }
   renderTriggersConfig(data);
  } catch (err) {
   showTriggersFeedback('error', `Could not reach Triggers API: ${err.message || err}`);
  } finally {
   if (refreshBtn) refreshBtn.disabled = false;
  }
 }

 function initTriggersView() {
  if (!isStrictTriggersAdmin()) {
   if (typeof showToast === 'function') {
    showToast('Restricted Access: Triggers is reserved for glennardtasico@gmail.com.');
   }
   if (typeof switchTab === 'function') switchTab('scheduler');
   return;
  }
  initTriggersDateTimeDefaults();
  loadTriggersConfig(true);
 }

 function resetAsmrDefaultPrompt() {
  const promptEl = document.getElementById('triggers-asmr-prompt');
  if (promptEl && _triggersDefaultPrompt) {
   promptEl.value = _triggersDefaultPrompt;
   if (typeof showToast === 'function') showToast('Restored default 10s ASMR Text-to-Video prompt.');
  }
 }

 async function runAsmrVideoTrigger(mode) {
  if (!isStrictTriggersAdmin()) {
   showTriggersFeedback('error', 'Restricted Access: Only glennardtasico@gmail.com can run Triggers.');
   return;
  }
  const cleanMode = mode === 'post_later' ? 'post_later' : 'post_now';
  const modelSelect = document.getElementById('triggers-asmr-model');
  const resSelect = document.getElementById('triggers-asmr-resolution');
  const durInput = document.getElementById('triggers-asmr-duration');
  const promptEl = document.getElementById('triggers-asmr-prompt');
  const dateInput = document.getElementById('triggers-asmr-date');
  const timeInput = document.getElementById('triggers-asmr-time');
  const tzSelect = document.getElementById('triggers-asmr-timezone');

  const selectedPages = getSelectedTriggerSocialPages();
  if (!selectedPages.length) {
   showTriggersFeedback('error', 'Please tick at least one Social Media Page (Facebook, Instagram, or YouTube) before triggering.');
   setTimeout(() => setTriggersPagesMenuOpen(true), 0);
   return;
  }
  setTriggersPagesMenuOpen(false);

  const primaryPage = selectedPages[0];
  const targetAccountsPayload = selectedPages.map(p => ({
   platform: p.platform,
   account_id: p.account_id || '',
   account_name: p.account_name || '',
  }));

  const promptVal = promptEl ? String(promptEl.value || '').trim() : '';
  if (!promptVal) {
   showTriggersFeedback('error', 'Please enter a Text-to-Video prompt before triggering.');
   return;
  }

  const dateVal = dateInput ? String(dateInput.value || '').trim() : '';
  const timeVal = timeInput ? String(timeInput.value || '').trim() : '';
  const tzVal = tzSelect ? String(tzSelect.value || 'Asia/Manila').trim() : 'Asia/Manila';
  if (cleanMode === 'post_later' && (!dateVal || !timeVal)) {
   showTriggersFeedback('error', 'Please select both Date and Time for "Generate Video and Post Later".');
   return;
  }

  const btnNow = document.getElementById('triggers-btn-post-now');
  const btnLater = document.getElementById('triggers-btn-post-later');
  const activeBtn = cleanMode === 'post_later' ? btnLater : btnNow;
  const origHtml = activeBtn ? activeBtn.innerHTML : '';
  if (btnNow) btnNow.disabled = true;
  if (btnLater) btnLater.disabled = true;
  if (activeBtn) {
   activeBtn.innerHTML = '<i class="fas fa-circle-notch fa-spin text-xs"></i><span>Dispatching Workflow...</span>';
  }

  const clipSelect = document.getElementById('triggers-asmr-clip-count');
  const clipCount = Math.max(1, Math.min(parseInt((clipSelect && clipSelect.value) || '1', 10) || 1, 4));

  try {
   const payload = {
    mode: cleanMode,
    target_accounts: targetAccountsPayload,
    target_page_name: primaryPage.account_name || 'GlennBot Automations',
    account_id: primaryPage.account_id || '',
    platform: primaryPage.platform || 'facebook',
    model: modelSelect ? modelSelect.value : 'minimax-h3',
    resolution: resSelect ? resSelect.value : '480p',
    duration_seconds: durInput ? Number(durInput.value || 10) : 10,
    clip_count: clipCount,
    prompt: promptVal,
    date: cleanMode === 'post_later' ? dateVal : '',
    time: cleanMode === 'post_later' ? timeVal : '',
    timezone: tzVal,
   };
   const res = await fetch('/api/triggers/asmr-video/run', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(payload),
   });
   const data = await res.json();
   if (!res.ok) {
    showTriggersFeedback('error', data.message || `Trigger failed (HTTP ${res.status}).`);
    return;
   }
   showTriggersFeedback('success', data.message || 'Dispatched ASMR workflow to Automations!');
   if (typeof showToast === 'function') {
    showToast(cleanMode === 'post_now' ? 'ASMR Video Factory triggered (Post Now)!' : 'ASMR Video Factory triggered (Post Later)!');
   }
   loadTriggersConfig(false);
   scheduleTriggersPoll();
  } catch (err) {
   showTriggersFeedback('error', `Network error triggering workflow: ${err.message || err}`);
  } finally {
   if (btnNow) btnNow.disabled = false;
   if (btnLater) btnLater.disabled = false;
   if (activeBtn) activeBtn.innerHTML = origHtml;
  }
 }

 async function openAsmrWorkflowInAutomations(openExecutions = false) {
  const wfId = (_triggersLastConfig && _triggersLastConfig.asmr_workflow && _triggersLastConfig.asmr_workflow.workflow_id) || 'auto_wf_glennbot_asmr_magichour_autopost';
  if (typeof switchTab === 'function') {
   switchTab('automations');
  }
  if (typeof initAutomationsCanvasView === 'function') {
   try {
    await initAutomationsCanvasView();
   } catch (e) {}
  }
  const sel = document.getElementById('auto-canvas-saved-wf-select');
  if (sel && wfId) {
   sel.value = wfId;
  }
  if (wfId && typeof loadSavedAutomationWorkflowFromSelect === 'function') {
   loadSavedAutomationWorkflowFromSelect(wfId);
  }
  if (openExecutions && typeof setAutomationsViewMode === 'function') {
   setAutomationsViewMode('executions');
  }
 }

 window.isStrictTriggersAdmin = isStrictTriggersAdmin;
 window.initTriggersView = initTriggersView;
 window.loadTriggersConfig = loadTriggersConfig;
 window.resetAsmrDefaultPrompt = resetAsmrDefaultPrompt;
 window.runAsmrVideoTrigger = runAsmrVideoTrigger;
 window.openAsmrWorkflowInAutomations = openAsmrWorkflowInAutomations;
 window.toggleTriggersPagesMenu = toggleTriggersPagesMenu;
 window.toggleTriggerSocialPage = toggleTriggerSocialPage;
 window.selectAllTriggerSocialPages = selectAllTriggerSocialPages;
 window.clearAllTriggerSocialPages = clearAllTriggerSocialPages;
 window.updateTriggersSpecSummary = updateTriggersSpecSummary;
})();
