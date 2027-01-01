(function () {
 'use strict';

 const TRIGGERS_ADMIN_EMAIL = 'glennardtasico@gmail.com';
 let _triggersDefaultPrompt = '';
 let _triggersKieDefaultPrompt = '';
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

 function initDateTimePair(dateId, timeId, tzId) {
  const dateInput = document.getElementById(dateId);
  const timeInput = document.getElementById(timeId);
  const tzSelect = document.getElementById(tzId);
  if (tzSelect && tzSelect.options.length <= 1 && window.GlennBotTimezoneUtils && typeof window.GlennBotTimezoneUtils.buildTimezoneOptionsHTML === 'function') {
   tzSelect.innerHTML = window.GlennBotTimezoneUtils.buildTimezoneOptionsHTML('Asia/Manila');
  }
  const future = new Date(Date.now() + 2 * 3600 * 1000);
  if (dateInput && !dateInput.value) {
   const yyyy = future.getFullYear();
   const mm = String(future.getMonth() + 1).padStart(2, '0');
   const dd = String(future.getDate()).padStart(2, '0');
   dateInput.value = `${yyyy}-${mm}-${dd}`;
  }
  if (timeInput && !timeInput.value) {
   const hh = String(future.getHours()).padStart(2, '0');
   const mi = String(future.getMinutes()).padStart(2, '0');
   timeInput.value = `${hh}:${mi}`;
  }
 }

 function initTriggersDateTimeDefaults() {
  initDateTimePair('triggers-asmr-date', 'triggers-asmr-time', 'triggers-asmr-timezone');
  initDateTimePair('triggers-kie-date', 'triggers-kie-time', 'triggers-kie-timezone');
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

 function updateKieSpecSummary() {
  const specEl = document.getElementById('triggers-kie-spec-summary');
  const resSelect = document.getElementById('triggers-kie-resolution');
  const durSelect = document.getElementById('triggers-kie-duration');
  const arSelect = document.getElementById('triggers-kie-aspect');
  const resVal = String((resSelect && resSelect.value) || '720p').toLowerCase() === '1080p' ? '1080p' : '720p';
  const rawDur = parseInt((durSelect && durSelect.value) || '16', 10) || 16;
  const arVal = String((arSelect && arSelect.value) || '9:16');
  const segments = rawDur <= 10 ? 1 : (rawDur <= 18 ? 2 : 3);
  const extendSteps = segments - 1;
  const totalSec = segments * 8;
  const baseCredits = resVal === '1080p' ? 35 : 30;
  const estCredits = baseCredits + (extendSteps * 30);
  if (specEl) {
   specEl.textContent = extendSteps === 0
    ? `${arVal} · 1×8s (${resVal}) · ~${estCredits} cr`
    : `${arVal} · 8s + ${extendSteps}×Extend = ${totalSec}s (${resVal}) · ~${estCredits} cr`;
  }
 }

 function showBoxFeedback(boxId, type, message) {
  const box = document.getElementById(boxId);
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

 function showTriggersFeedback(type, message) {
  showBoxFeedback('triggers-asmr-feedback', type, message);
 }

 function showKieTriggersFeedback(type, message) {
  showBoxFeedback('triggers-kie-feedback', type, message);
 }

 function setMenuOpenState(menuId, btnId, chevId, isOpen) {
  const menu = document.getElementById(menuId);
  const btn = document.getElementById(btnId);
  const chev = document.getElementById(chevId);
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

 function setTriggersPagesMenuOpen(isOpen) {
  setMenuOpenState('triggers-asmr-pages-menu', 'triggers-asmr-pages-btn', 'triggers-asmr-pages-chevron', isOpen);
 }

 function setKiePagesMenuOpen(isOpen) {
  setMenuOpenState('triggers-kie-pages-menu', 'triggers-kie-pages-btn', 'triggers-kie-pages-chevron', isOpen);
 }

 function toggleTriggersPagesMenu() {
  const menu = document.getElementById('triggers-asmr-pages-menu');
  if (!menu) return;
  setKiePagesMenuOpen(false);
  setTriggersPagesMenuOpen(menu.classList.contains('hidden'));
 }

 function toggleKiePagesMenu() {
  const menu = document.getElementById('triggers-kie-pages-menu');
  if (!menu) return;
  setTriggersPagesMenuOpen(false);
  setKiePagesMenuOpen(menu.classList.contains('hidden'));
 }

 function getSelectedTriggerSocialPages() {
  return _triggersSocialPages.filter(p => _triggersSelectedPageKeys.has(getSocialPageKey(p)));
 }

 function updateTriggersPagesSummaryUI() {
  const selected = getSelectedTriggerSocialPages();
  const total = _triggersSocialPages.length;

  ['triggers-asmr-pages-count', 'triggers-kie-pages-count'].forEach(id => {
   const el = document.getElementById(id);
   if (el) el.textContent = `${selected.length} of ${total} selected`;
  });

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

  ['triggers-asmr-pages-btn-label', 'triggers-kie-pages-btn-label'].forEach(id => {
   const el = document.getElementById(id);
   if (el) {
    el.textContent = buttonText;
    el.title = summaryText;
   }
  });
  const topSummary = document.getElementById('triggers-social-pages-summary');
  if (topSummary) {
   topSummary.textContent = summaryText;
   topSummary.title = summaryText;
  }
 }

 function buildSocialPagesListHtml(prefix) {
  if (!_triggersSocialPages.length) {
   return `
    <div class="px-3.5 py-4 text-xs text-slate-400 leading-relaxed">
     No connected Facebook, Instagram, or YouTube pages detected yet. Connect accounts in <span class="text-slate-200 font-medium">Create Post → Connected Accounts</span>, then click <span class="text-slate-200 font-medium">Refresh</span>.
    </div>`;
  }
  return _triggersSocialPages.map((page, idx) => {
   const key = getSocialPageKey(page);
   const checked = _triggersSelectedPageKeys.has(key);
   const plat = String(page.platform || 'facebook').toLowerCase();
   const meta = PLATFORM_META[plat] || { label: plat, short: plat.toUpperCase(), icon: 'fas fa-share-alt', colorClass: 'text-slate-300' };
   const nameSafe = escHtml(page.account_name || `${meta.label} Page`);
   const keyAttr = escHtml(key);
   const cbId = `${prefix}-social-page-cb-${idx}`;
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
 }

 function renderTriggerSocialPagesList() {
  const asmrListEl = document.getElementById('triggers-asmr-pages-list');
  if (asmrListEl) asmrListEl.innerHTML = buildSocialPagesListHtml('triggers-asmr');
  const kieListEl = document.getElementById('triggers-kie-pages-list');
  if (kieListEl) kieListEl.innerHTML = buildSocialPagesListHtml('triggers-kie');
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

  Array.from(_triggersSelectedPageKeys).forEach(k => {
   if (!liveKeys.has(k)) _triggersSelectedPageKeys.delete(k);
  });

  if (!_triggersPagesInitialized && normalized.length > 0 && _triggersSelectedPageKeys.size === 0) {
   const defPage = normalized.find(p => p.is_default_glennbot) || normalized[0];
   if (defPage) _triggersSelectedPageKeys.add(getSocialPageKey(defPage));
   _triggersPagesInitialized = true;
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
  renderTriggerSocialPagesList();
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
  const asmrWrap = document.getElementById('triggers-asmr-pages-dropdown');
  const asmrMenu = document.getElementById('triggers-asmr-pages-menu');
  if (asmrWrap && asmrMenu && !asmrMenu.classList.contains('hidden') && !asmrWrap.contains(ev.target)) {
   setTriggersPagesMenuOpen(false);
  }
  const kieWrap = document.getElementById('triggers-kie-pages-dropdown');
  const kieMenu = document.getElementById('triggers-kie-pages-menu');
  if (kieWrap && kieMenu && !kieMenu.classList.contains('hidden') && !kieWrap.contains(ev.target)) {
   setKiePagesMenuOpen(false);
  }
 });

 document.addEventListener('keydown', function (ev) {
  if (ev.key === 'Escape') {
   setTriggersPagesMenuOpen(false);
   setKiePagesMenuOpen(false);
  }
 });

 function renderRecentTriggerRuns(runs) {
  const listEl = document.getElementById('triggers-recent-runs-list');
  if (!listEl) return;
  const items = Array.isArray(runs) ? runs : [];
  if (!items.length) {
   listEl.innerHTML = '<div class="p-5 text-xs text-slate-400">No trigger runs yet. Click a button on the left to dispatch either Magic Hour ASMR or Kie.ai Kitten Couple.</div>';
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
   const evtType = String(item.event_type || '').toLowerCase();
   const wfNameLow = String(item.workflow_name || '').toLowerCase();
   const slotLow = String(item.canonical_slot || '').toLowerCase();
   const isLoom = evtType.includes('loom_studio') || wfNameLow.includes('loom studio') || slotLow.includes('loom_studio');
   const isKie = !isLoom && (evtType.includes('kie_kitten') || wfNameLow.includes('kitten') || slotLow.includes('kie_kitten'));
   const providerLabel = isLoom ? 'Loom Studio (AI Studio)' : (isKie ? 'Kie.ai Veo 3.1 Lite' : 'Magic Hour ASMR');
   const providerClass = isLoom ? 'text-violet-300' : (isKie ? 'text-amber-300' : 'text-gb-cyan');
   const inspectFn = isLoom ? 'openLoomStudioWorkflowInAutomations(true)' : (isKie ? 'openKieKittenWorkflowInAutomations(true)' : 'openAsmrWorkflowInAutomations(true)');
   const summary = escHtml(item.summary || item.workflow_name || providerLabel);
   return `
    <div class="px-5 py-3.5 hover:bg-slate-800/30 transition-colors">
     <div class="flex items-center justify-between gap-2 text-xs">
      <span class="font-medium ${statusColor}">${statusLabel} <span class="text-slate-500 font-normal">·</span> <span class="${providerClass} font-normal">${providerLabel}</span></span>
      <span class="text-slate-400 font-mono tabular-nums shrink-0">${started}</span>
     </div>
     <div class="mt-1 text-xs text-slate-200 truncate" title="${summary}">${summary}</div>
     <div class="mt-1.5 flex items-center justify-between gap-2 text-[11px] text-slate-400 tabular-nums">
      <span>${steps}${dur ? ` · ${dur}` : ''}</span>
      <button type="button" onclick="${inspectFn}" class="text-gb-cyan hover:text-cyan-300 font-medium whitespace-nowrap cursor-pointer">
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
    mhEl.innerHTML = `<span class="text-rose-400">Not Configured</span><span class="text-slate-400"> · Add MAGIC_HOUR_API_KEY</span>`;
   }
  }

  const kie = data.kie_ai || {};
  const kieEl = document.getElementById('triggers-kie-status-text');
  if (kieEl) {
   const poolKeys = Array.isArray(kie.pool_keys) ? kie.pool_keys : [];
   const backupCnt = Number(kie.backup_keys_count || 0);
   const totalPoolCr = kie.pool_total_credits != null ? Number(kie.pool_total_credits) : null;
   if (poolKeys.length) {
    kieEl.title = poolKeys.map(k => {
     const cStr = k.credits != null ? `${Number(k.credits).toLocaleString()} cr` : (k.status || 'err');
     return `${k.label || k.key_id} (${k.masked || '****'}): ${cStr}`;
    }).join(' | ');
   } else {
    kieEl.title = '';
   }
   if (kie.configured && kie.status === 'success') {
    if (backupCnt > 0 && totalPoolCr != null) {
     const totalKeys = Number(kie.pool_keys_count || (backupCnt + 1));
     kieEl.innerHTML = `<span class="text-emerald-400">Connected</span><span class="text-slate-300"> · ${escHtml(totalPoolCr.toLocaleString())} cr (${totalKeys} keys)</span>`;
    } else {
     const crVal = kie.credits != null ? ` · ${Number(kie.credits).toLocaleString()} credits` : ' · Ready';
     kieEl.innerHTML = `<span class="text-emerald-400">Connected</span><span class="text-slate-300">${escHtml(crVal)}</span>`;
    }
   } else if (kie.configured && kie.status === 'configured') {
    if (!kieEl.textContent.includes('Connected')) {
     const poolNote = backupCnt > 0 ? ` · ${backupCnt + 1} keys` : ' · Ready';
     kieEl.innerHTML = `<span class="text-emerald-400">Connected</span><span class="text-slate-400">${escHtml(poolNote)}</span>`;
    }
   } else if (kie.configured) {
    kieEl.innerHTML = `<span class="text-amber-300">Key Error</span><span class="text-slate-400"> · ${escHtml(kie.message || 'Check key')}</span>`;
   } else {
    kieEl.innerHTML = `<span class="text-rose-400">Not Configured</span><span class="text-slate-400"> · Add KIE_AI_API_KEY</span>`;
   }
  }

  const wf = data.asmr_workflow || {};
  const kieWf = data.kie_kitten_workflow || {};
  const loomWf = data.loom_studio_workflow || {};
  const wfEl = document.getElementById('triggers-wf-status-text');
  if (wfEl) {
   const asmrBadge = wf.active ? '<span class="text-emerald-400">ASMR</span>' : '<span class="text-amber-300">ASMR Paused</span>';
   const kieBadge = kieWf.active ? '<span class="text-emerald-400">Kitten</span>' : '<span class="text-amber-300">Kitten Paused</span>';
   const loomBadge = loomWf.active ? '<span class="text-emerald-400">Loom</span>' : '<span class="text-amber-300">Loom Paused</span>';
   wfEl.innerHTML = `${asmrBadge}<span class="text-slate-500"> · </span>${kieBadge}<span class="text-slate-500"> · </span>${loomBadge}`;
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

  if (data.kie_default_prompt) {
   _triggersKieDefaultPrompt = String(data.kie_default_prompt);
   const kiePromptEl = document.getElementById('triggers-kie-prompt');
   if (kiePromptEl && !kiePromptEl.value.trim()) {
    kiePromptEl.value = _triggersKieDefaultPrompt;
   }
  }

  if (typeof data.ffmpeg_available === 'boolean') {
   _triggersFfmpegAvailable = data.ffmpeg_available;
  }
  updateTriggersSpecSummary();
  updateKieSpecSummary();

  renderRecentTriggerRuns(data.recent_executions || []);
  loadExcelPortalAdminOverview();
  loadLoomStudioStatus();

  if (!mh.configured) {
   showTriggersFeedback('warning', 'MAGIC_HOUR_API_KEY is not set in .env yet. Add your Magic Hour API key to .env and restart GlennBot before running this trigger.');
  } else if (!wf.active) {
   showTriggersFeedback('warning', 'The ASMR Video Factory pure JSON workflow is currently Paused in Automations Modal. Activate it in Automations before running.');
  }

  if (!kie.configured) {
   showKieTriggersFeedback('warning', 'KIE_AI_API_KEY is not set in .env yet. Add KIE_AI_API_KEY to .env and restart GlennBot before running this trigger.');
  } else if (!kieWf.active) {
   showKieTriggersFeedback('warning', 'The Kitten Couple Comedy Series pure JSON workflow is currently Paused in Automations Modal. Activate it in Automations before running.');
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
    const errMsg = data.message || `Failed to load Triggers config (HTTP ${res.status}).`;
    showTriggersFeedback('error', errMsg);
    ['triggers-mh-status-text', 'triggers-kie-status-text', 'triggers-wf-status-text'].forEach(id => {
     const el = document.getElementById(id);
     if (el && el.textContent.trim() === 'Checking...') {
      el.innerHTML = `<span class="text-rose-400">Load Error</span>`;
     }
    });
    return;
   }
   renderTriggersConfig(data);
  } catch (err) {
   showTriggersFeedback('error', `Could not reach Triggers API: ${err.message || err}`);
   ['triggers-mh-status-text', 'triggers-kie-status-text', 'triggers-wf-status-text'].forEach(id => {
    const el = document.getElementById(id);
    if (el && el.textContent.trim() === 'Checking...') {
     el.innerHTML = `<span class="text-rose-400">Offline</span>`;
    }
   });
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

 function resetKieDefaultPrompt() {
  const promptEl = document.getElementById('triggers-kie-prompt');
  if (promptEl && _triggersKieDefaultPrompt) {
   promptEl.value = _triggersKieDefaultPrompt;
   if (typeof showToast === 'function') showToast('Restored default Kitten Couple Comedy Series prompt.');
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

 async function runKieKittenTrigger(mode) {
  if (!isStrictTriggersAdmin()) {
   showKieTriggersFeedback('error', 'Restricted Access: Only glennardtasico@gmail.com can run Triggers.');
   return;
  }
  const cleanMode = mode === 'post_later' ? 'post_later' : 'post_now';
  const modelSelect = document.getElementById('triggers-kie-model');
  const resSelect = document.getElementById('triggers-kie-resolution');
  const durSelect = document.getElementById('triggers-kie-duration');
  const arSelect = document.getElementById('triggers-kie-aspect');
  const promptEl = document.getElementById('triggers-kie-prompt');
  const dateInput = document.getElementById('triggers-kie-date');
  const timeInput = document.getElementById('triggers-kie-time');
  const tzSelect = document.getElementById('triggers-kie-timezone');

  const selectedPages = getSelectedTriggerSocialPages();
  if (!selectedPages.length) {
   showKieTriggersFeedback('error', 'Please tick at least one Social Media Page (Facebook, Instagram, or YouTube) before triggering.');
   setTimeout(() => setKiePagesMenuOpen(true), 0);
   return;
  }
  setKiePagesMenuOpen(false);

  const primaryPage = selectedPages[0];
  const targetAccountsPayload = selectedPages.map(p => ({
   platform: p.platform,
   account_id: p.account_id || '',
   account_name: p.account_name || '',
  }));

  const promptVal = promptEl ? String(promptEl.value || '').trim() : '';
  if (!promptVal) {
   showKieTriggersFeedback('error', 'Please enter a Kitten Couple prompt before triggering.');
   return;
  }

  const dateVal = dateInput ? String(dateInput.value || '').trim() : '';
  const timeVal = timeInput ? String(timeInput.value || '').trim() : '';
  const tzVal = tzSelect ? String(tzSelect.value || 'Asia/Manila').trim() : 'Asia/Manila';
  if (cleanMode === 'post_later' && (!dateVal || !timeVal)) {
   showKieTriggersFeedback('error', 'Please select both Date and Time for "Generate Kitten Video and Post Later".');
   return;
  }

  const btnNow = document.getElementById('triggers-kie-btn-post-now');
  const btnLater = document.getElementById('triggers-kie-btn-post-later');
  const activeBtn = cleanMode === 'post_later' ? btnLater : btnNow;
  const origHtml = activeBtn ? activeBtn.innerHTML : '';
  if (btnNow) btnNow.disabled = true;
  if (btnLater) btnLater.disabled = true;
  if (activeBtn) {
   activeBtn.innerHTML = '<i class="fas fa-circle-notch fa-spin text-xs"></i><span>Dispatching Kie.ai Workflow...</span>';
  }

  try {
   const payload = {
    mode: cleanMode,
    target_accounts: targetAccountsPayload,
    target_page_name: primaryPage.account_name || 'GlennBot Automations',
    account_id: primaryPage.account_id || '',
    platform: primaryPage.platform || 'facebook',
    model: modelSelect ? modelSelect.value : 'veo3_lite',
    resolution: resSelect ? resSelect.value : '720p',
    target_duration_seconds: durSelect ? Number(durSelect.value || 16) : 16,
    aspect_ratio: arSelect ? arSelect.value : '9:16',
    prompt: promptVal,
    date: cleanMode === 'post_later' ? dateVal : '',
    time: cleanMode === 'post_later' ? timeVal : '',
    timezone: tzVal,
   };
   const res = await fetch('/api/triggers/kie-kitten/run', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(payload),
   });
   const data = await res.json();
   if (!res.ok) {
    showKieTriggersFeedback('error', data.message || `Trigger failed (HTTP ${res.status}).`);
    return;
   }
   showKieTriggersFeedback('success', data.message || 'Dispatched Kie.ai Kitten Couple workflow to Automations!');
   if (typeof showToast === 'function') {
    showToast(cleanMode === 'post_now' ? 'Kie.ai Kitten Couple triggered (Post Now)!' : 'Kie.ai Kitten Couple triggered (Post Later)!');
   }
   loadTriggersConfig(false);
   scheduleTriggersPoll();
  } catch (err) {
   showKieTriggersFeedback('error', `Network error triggering Kie.ai workflow: ${err.message || err}`);
  } finally {
   if (btnNow) btnNow.disabled = false;
   if (btnLater) btnLater.disabled = false;
   if (activeBtn) activeBtn.innerHTML = origHtml;
  }
 }

 async function openTriggerWorkflowInAutomations(wfId, openExecutions = false) {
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

 async function openAsmrWorkflowInAutomations(openExecutions = false) {
  const wfId = (_triggersLastConfig && _triggersLastConfig.asmr_workflow && _triggersLastConfig.asmr_workflow.workflow_id) || 'auto_wf_glennbot_asmr_magichour_autopost';
  await openTriggerWorkflowInAutomations(wfId, openExecutions);
 }

 async function openKieKittenWorkflowInAutomations(openExecutions = false) {
  const wfId = (_triggersLastConfig && _triggersLastConfig.kie_kitten_workflow && _triggersLastConfig.kie_kitten_workflow.workflow_id) || 'auto_wf_glennbot_kie_kitten_autopost';
  await openTriggerWorkflowInAutomations(wfId, openExecutions);
 }

 async function openLoomStudioWorkflowInAutomations(openExecutions = false) {
  const wfId = (_loomLastStatus && _loomLastStatus.workflow && _loomLastStatus.workflow.workflow_id)
   || (_triggersLastConfig && _triggersLastConfig.loom_studio_workflow && _triggersLastConfig.loom_studio_workflow.workflow_id)
   || 'auto_wf_glennbot_loom_studio_video_editor';
  await openTriggerWorkflowInAutomations(wfId, openExecutions);
 }

 let _xlpSyncedFileIds = ['file_9e592f16f450'];
 let _xlpTargetFileId = 'file_9e592f16f450';
 let _xlpAvailableWorkbooks = [];
 let _xlpShareBaseUrl = '';

 function _xlpTitleForFileId(fid) {
  const clean = String(fid || '').trim();
  const found = _xlpAvailableWorkbooks.find(w => String(w.file_id || '') === clean);
  if (found && found.title) return found.title;
  if (clean === 'file_9e592f16f450') return 'Excel Sync Test.xlsx';
  return clean ? `${clean}.xlsx` : 'Workbook.xlsx';
 }

 function renderExcelPortalSyncedFilesList() {
  const box = document.getElementById('triggers-xlp-synced-files-list');
  const sel = document.getElementById('triggers-xlp-add-file-select');
  if (sel) {
   const curVal = sel.value;
   const opts = ['<option value="">-- Choose an Excel file from Spread Sheet Modal --</option>'];
   _xlpAvailableWorkbooks.forEach(w => {
    const fid = String(w.file_id || '').trim();
    if (!fid) return;
    const already = _xlpSyncedFileIds.includes(fid);
    const title = escHtml(w.title || `${fid}.xlsx`);
    opts.push(`<option value="${escHtml(fid)}" ${already ? 'disabled' : ''}>${title} [${escHtml(fid)}]${already ? ' (Already listed)' : ''}</option>`);
   });
   sel.innerHTML = opts.join('');
   if (curVal && !_xlpSyncedFileIds.includes(curVal)) sel.value = curVal;
  }
  if (!box) return;
  if (!_xlpSyncedFileIds.length) {
   box.innerHTML = '<div class="px-3.5 py-3 text-slate-400">No synced Excel files added yet. Select a file below and click Add Excel File.</div>';
   return;
  }
  const baseShare = _xlpShareBaseUrl || (window.location.origin + '/excel-portal');
  box.innerHTML = _xlpSyncedFileIds.map(fid => {
   const isDefault = fid === _xlpTargetFileId;
   const title = escHtml(_xlpTitleForFileId(fid));
   const safeFid = escHtml(fid);
   const directUrl = `${baseShare}?file_id=${encodeURIComponent(fid)}`;
   return `<div class="px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-2">
    <div class="min-w-0 flex items-center gap-2.5">
     <i class="fas fa-file-excel text-emerald-400 shrink-0"></i>
     <div class="min-w-0">
      <div class="font-semibold text-white truncate flex items-center gap-2">
       <span class="truncate">${title}</span>
       ${isDefault ? '<span class="text-[10px] font-bold px-1.5 py-0.5 rounded bg-emerald-500/20 border border-emerald-500/40 text-emerald-300 shrink-0">ACTIVE DEFAULT</span>' : ''}
      </div>
      <div class="text-[11px] text-slate-400 font-mono truncate">${safeFid}</div>
     </div>
    </div>
    <div class="flex flex-wrap items-center gap-1.5 shrink-0">
     ${isDefault ? '' : `<button type="button" onclick="setExcelPortalDefaultFile('${safeFid}')" class="px-2 py-1 rounded bg-slate-800 hover:bg-emerald-500/20 border border-slate-700 hover:border-emerald-500/50 text-[11px] font-medium text-slate-200 hover:text-emerald-300 cursor-pointer">Set Active</button>`}
     <button type="button" onclick="copyExcelPortalFileLink('${safeFid}')" class="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 border border-slate-700 text-[11px] font-medium text-gb-cyan cursor-pointer" title="Copy direct shareable portal URL for this file">Copy Link</button>
     <a href="${escHtml(directUrl)}" target="_blank" rel="noopener noreferrer" class="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 border border-slate-700 text-[11px] font-medium text-slate-200">Open</a>
     <button type="button" onclick="copyExcelPortalVbaMacro('${safeFid}')" class="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 border border-slate-700 text-[11px] font-medium text-emerald-300 cursor-pointer" title="Copy .xlsm VBA Macro configured for this File ID">VBA</button>
     <button type="button" onclick="clearExcelPortalRevisionHistory('${safeFid}', this)" class="px-2 py-1 rounded bg-slate-800 hover:bg-rose-900/80 border border-slate-700 hover:border-rose-500/50 text-[11px] font-medium text-rose-300 hover:text-white cursor-pointer" title="Clear saved cell revision history for this Excel file">Clear History</button>
     ${_xlpSyncedFileIds.length > 1 ? `<button type="button" onclick="removeExcelPortalSyncedFile('${safeFid}')" class="px-2 py-1 rounded bg-slate-800 hover:bg-rose-600/80 border border-slate-700 text-[11px] font-medium text-slate-300 hover:text-white cursor-pointer" title="Remove from Excel Portal sync list">Remove</button>` : ''}
    </div>
   </div>`;
  }).join('');
 }

 function addExcelPortalSyncedFile() {
  const sel = document.getElementById('triggers-xlp-add-file-select');
  const man = document.getElementById('triggers-xlp-add-file-manual');
  const picked = ((man && man.value.trim()) || (sel && sel.value.trim()) || '').trim();
  if (!picked) {
   showBoxFeedback('triggers-xlp-feedback', 'error', 'Choose an Excel file from the list or paste a File ID first.');
   return;
  }
  if (!_xlpSyncedFileIds.includes(picked)) {
   _xlpSyncedFileIds.push(picked);
  }
  if (!_xlpTargetFileId) _xlpTargetFileId = picked;
  if (sel) sel.value = '';
  if (man) man.value = '';
  renderExcelPortalSyncedFilesList();
  showBoxFeedback('triggers-xlp-feedback', 'success', `Added ${_xlpTitleForFileId(picked)} to the sync list. Click "Save Excel Portal Settings" to apply.`);
 }

 function setExcelPortalDefaultFile(fid) {
  const clean = String(fid || '').trim();
  if (!clean) return;
  _xlpTargetFileId = clean;
  if (!_xlpSyncedFileIds.includes(clean)) _xlpSyncedFileIds.unshift(clean);
  renderExcelPortalSyncedFilesList();
  showBoxFeedback('triggers-xlp-feedback', 'success', `Set ${_xlpTitleForFileId(clean)} as the Active Default file. Click "Save Excel Portal Settings" to apply.`);
 }

 function removeExcelPortalSyncedFile(fid) {
  const clean = String(fid || '').trim();
  if (_xlpSyncedFileIds.length <= 1) return;
  _xlpSyncedFileIds = _xlpSyncedFileIds.filter(x => x !== clean);
  if (_xlpTargetFileId === clean) {
   _xlpTargetFileId = _xlpSyncedFileIds[0] || 'file_9e592f16f450';
  }
  renderExcelPortalSyncedFilesList();
  showBoxFeedback('triggers-xlp-feedback', 'success', `Removed ${clean} from the sync list. Click "Save Excel Portal Settings" to apply.`);
 }

 function copyExcelPortalFileLink(fid) {
  const baseShare = _xlpShareBaseUrl || (window.location.origin + '/excel-portal');
  const url = `${baseShare}?file_id=${encodeURIComponent(fid)}`;
  if (navigator.clipboard) {
   navigator.clipboard.writeText(url).then(() => {
    showBoxFeedback('triggers-xlp-feedback', 'success', 'Copied direct Excel Portal link: ' + url);
   }).catch(() => {});
  }
 }

 async function loadExcelPortalAdminOverview() {
  const statusEl = document.getElementById('triggers-xlp-status-summary');
  const urlIn = document.getElementById('triggers-xlp-share-url');
  const openBtn = document.getElementById('triggers-xlp-open-url-btn');
  const minIn = document.getElementById('triggers-xlp-timeout-min');
  const keyHint = document.getElementById('triggers-xlp-key-hint');
  const sessBox = document.getElementById('triggers-xlp-sessions-list');
  try {
   const res = await fetch('/api/excel-portal/admin/overview', { credentials: 'include', cache: 'no-store' });
   if (!res.ok) return;
   const data = await res.json();
   if (!data || data.status !== 'success') return;
   const cfg = data.config || {};
   const shareUrl = data.shareable_url || (window.location.origin + '/excel-portal');
   _xlpShareBaseUrl = shareUrl;
   if (urlIn) urlIn.value = shareUrl;
   if (openBtn) openBtn.href = shareUrl;
   _xlpAvailableWorkbooks = Array.isArray(data.workbooks) ? data.workbooks : [];
   _xlpTargetFileId = String(cfg.target_file_id || 'file_9e592f16f450').trim();
   _xlpSyncedFileIds = Array.isArray(cfg.synced_file_ids) && cfg.synced_file_ids.length
    ? cfg.synced_file_ids.map(x => String(x || '').trim()).filter(Boolean)
    : [_xlpTargetFileId];
   if (!_xlpSyncedFileIds.includes(_xlpTargetFileId)) {
    _xlpSyncedFileIds.unshift(_xlpTargetFileId);
   }
   renderExcelPortalSyncedFilesList();

   if (minIn && document.activeElement !== minIn) minIn.value = String(Math.max(1, Math.round(Number(cfg.inactivity_timeout_seconds || 600) / 60)));
   const activeList = Array.isArray(data.active_sessions) ? data.active_sessions : [];
   const revHint = document.getElementById('triggers-xlp-rev-count-hint');
   if (revHint) {
    const revTotal = Number(data.total_revisions || 0);
    const maxPerCell = Number(data.max_revisions_per_cell || 5);
    revHint.textContent = `${revTotal} saved rev${revTotal === 1 ? '' : 's'} in PostgreSQL · max ${maxPerCell}/cell`;
   }
   if (statusEl) {
    const keyState = cfg.sheet_password_configured ? 'Unlock Key Ready' : 'Unlock Key Not Set';
    statusEl.textContent = `${keyState} · ${_xlpSyncedFileIds.length} synced file${_xlpSyncedFileIds.length === 1 ? '' : 's'} · ${activeList.length} active PC${activeList.length === 1 ? '' : 's'}`;
   }
   if (keyHint) {
    if (cfg.sheet_password_configured) {
     const srcTxt = cfg.sheet_password_source === 'env' ? '.env (EXCEL_PORTAL_SHEET_PASSWORD)' : 'Admin-saved in PostgreSQL';
     keyHint.textContent = `Configured via ${srcTxt}. Leave blank to keep current password.`;
    } else {
     keyHint.textContent = 'Not set yet. Enter your .xlsm Protected Sheet password above and click Save.';
    }
   }
   if (sessBox) {
    if (activeList.length === 0) {
     sessBox.innerHTML = '<div class="px-3.5 py-3 text-slate-400">No active Excel Portal sessions right now.</div>';
    } else {
     sessBox.innerHTML = activeList.map(s => {
      const remMin = Math.floor(Number(s.remaining_seconds || 0) / 60);
      const remSec = Number(s.remaining_seconds || 0) % 60;
      const remStr = String(remMin).padStart(2, '0') + ':' + String(remSec).padStart(2, '0');
      const pcLabel = s.pc_name ? escHtml(s.pc_name) : 'Web Only (Code ' + escHtml(s.session_code || '') + ')';
      return `<div class="px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-2">
       <div class="min-w-0">
        <div class="font-medium text-white truncate">${escHtml(s.display_name || s.user_id)} <span class="text-slate-400 font-normal">· ${pcLabel}</span></div>
        <div class="text-[11px] text-slate-400 font-mono tabular-nums mt-0.5">Code: ${escHtml(s.session_code || '')} · Expires in ${remStr}</div>
       </div>
       <button type="button" onclick="forceLogoutExcelPortalSession('${escHtml(s.session_id)}')" class="px-2.5 py-1 rounded bg-slate-800 hover:bg-rose-600/90 border border-slate-700 text-[11px] font-medium text-slate-200 hover:text-white whitespace-nowrap shrink-0 cursor-pointer">Force Logout</button>
      </div>`;
     }).join('');
    }
   }
  } catch (e) {}
 }

 async function saveExcelPortalAdminConfig() {
  const pwdIn = document.getElementById('triggers-xlp-sheet-pwd');
  const minIn = document.getElementById('triggers-xlp-timeout-min');
  const btn = document.getElementById('triggers-xlp-save-btn');
  const payload = {
   target_file_id: _xlpTargetFileId || (_xlpSyncedFileIds[0] || 'file_9e592f16f450'),
   synced_file_ids: _xlpSyncedFileIds.length ? _xlpSyncedFileIds : ['file_9e592f16f450'],
   inactivity_timeout_seconds: Math.max(60, Math.min(7200, (parseInt((minIn && minIn.value) || '10', 10) || 10) * 60)),
  };
  if (pwdIn && pwdIn.value.trim()) {
   payload.sheet_password = pwdIn.value.trim();
  }
  if (btn) btn.disabled = true;
  try {
   const res = await fetch('/api/excel-portal/admin/config', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(payload),
   });
   const data = await res.json();
   if (!res.ok || data.status !== 'success') {
    showBoxFeedback('triggers-xlp-feedback', 'error', (data && data.message) || 'Failed to save Excel Portal settings.');
    return;
   }
   if (pwdIn) pwdIn.value = '';
   showBoxFeedback('triggers-xlp-feedback', 'success', 'Excel Access Portal settings & synced Excel files list saved!');
   await loadExcelPortalAdminOverview();
  } catch (err) {
   showBoxFeedback('triggers-xlp-feedback', 'error', 'Save failed: ' + (err.message || err));
  } finally {
   if (btn) btn.disabled = false;
  }
 }

 function copyExcelPortalShareUrl() {
  const urlIn = document.getElementById('triggers-xlp-share-url');
  const val = urlIn ? urlIn.value : (window.location.origin + '/excel-portal');
  if (navigator.clipboard) {
   navigator.clipboard.writeText(val).then(() => {
    showBoxFeedback('triggers-xlp-feedback', 'success', 'Copied shareable Excel Portal URL: ' + val);
   }).catch(() => {});
  }
 }

 async function _xlpWriteClipboardText(text) {
  if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
   try {
    await navigator.clipboard.writeText(text);
    return true;
   } catch (e) {}
  }
  try {
   const ta = document.createElement('textarea');
   ta.value = text;
   ta.setAttribute('readonly', '');
   ta.style.position = 'fixed';
   ta.style.opacity = '0';
   document.body.appendChild(ta);
   ta.select();
   const ok = document.execCommand('copy');
   document.body.removeChild(ta);
   return !!ok;
  } catch (e) {
   return false;
  }
 }

 async function copyExcelPortalVbaMacro(specificFileId) {
  try {
   const q = specificFileId ? `?file_id=${encodeURIComponent(specificFileId)}` : '';
   const res = await fetch(`/api/excel-portal/admin/vba-macro${q}`, { credentials: 'include', cache: 'no-store' });
   const data = await res.json();
   if (!res.ok || !data || !data.vba_code) {
    showBoxFeedback('triggers-xlp-feedback', 'error', (data && data.message) || 'Could not generate VBA macro.');
    return;
   }
   await _xlpWriteClipboardText(data.vba_code);
   showBoxFeedback('triggers-xlp-feedback', 'success', `Copied Desktop .xlsm VBA Macro for ${data.file_id}! Paste into modGlennBotSync, set GBP_API_KEY, and Save.`);
  } catch (err) {
   showBoxFeedback('triggers-xlp-feedback', 'error', 'Copy VBA failed: ' + (err.message || err));
  }
 }

 async function copyExcelPortalThisWorkbookCode() {
  try {
   const res = await fetch('/api/excel-portal/admin/vba-macro', { credentials: 'include', cache: 'no-store' });
   const data = await res.json();
   if (!res.ok || !data || !data.this_workbook_vba) {
    showBoxFeedback('triggers-xlp-feedback', 'error', (data && data.message) || 'Could not load ThisWorkbook VBA code.');
    return;
   }
   await _xlpWriteClipboardText(data.this_workbook_vba);
   showBoxFeedback('triggers-xlp-feedback', 'success', 'Copied ThisWorkbook VBA Code! In Excel VBA (Alt+F11), double-click "ThisWorkbook", press Ctrl+A, Paste, and Ctrl+S.');
  } catch (err) {
   showBoxFeedback('triggers-xlp-feedback', 'error', 'Copy ThisWorkbook failed: ' + (err.message || err));
  }
 }

 async function downloadExcelPortalSyncWorkflowJson(specificFileId) {
  try {
   const q = specificFileId ? `?file_id=${encodeURIComponent(specificFileId)}` : '';
   const res = await fetch(`/api/excel-portal/admin/sync-workflow-json${q}`, { credentials: 'include', cache: 'no-store' });
   if (!res.ok) {
    let msg = 'Could not download Excel Sync workflow JSON.';
    try { const j = await res.json(); if (j && j.message) msg = j.message; } catch (_) {}
    showBoxFeedback('triggers-xlp-feedback', 'error', msg);
    return;
   }
   const blob = await res.blob();
   const disp = res.headers.get('Content-Disposition') || '';
   const m = disp.match(/filename="([^"]+)"/i);
   const filename = (m && m[1]) ? m[1] : 'Excel_XLSM_TwoWay_Workbook_Sync_Workflow.json';
   const url = URL.createObjectURL(blob);
   const a = document.createElement('a');
   a.href = url;
   a.download = filename;
   document.body.appendChild(a);
   a.click();
   document.body.removeChild(a);
   setTimeout(() => URL.revokeObjectURL(url), 1000);
   showBoxFeedback('triggers-xlp-feedback', 'success', `Downloaded ${filename}! Upload and Activate it in Automations Modal so all Excel Push/Pull sync runs appear in Execution Logs.`);
  } catch (err) {
   showBoxFeedback('triggers-xlp-feedback', 'error', 'Download Sync .JSON failed: ' + (err.message || err));
  }
 }

 async function forceLogoutExcelPortalSession(sessionId) {
  if (!sessionId) return;
  try {
   const res = await fetch('/api/excel-portal/admin/force-logout', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify({ session_id: sessionId }),
   });
   if (res.ok) {
    showBoxFeedback('triggers-xlp-feedback', 'success', 'Session ended. That PC will automatically sign out and re-lock Excel.');
    await loadExcelPortalAdminOverview();
   }
  } catch (e) {}
 }

 let _xlpClearConfirmKey = '';
 let _xlpClearConfirmTimer = null;

 async function clearExcelPortalRevisionHistory(specificFileId, triggerBtn) {
  const fid = String(specificFileId || '').trim();
  const confirmKey = fid || '__ALL__';
  const mainLbl = document.getElementById('triggers-xlp-clear-history-label');
  if (_xlpClearConfirmKey !== confirmKey) {
   _xlpClearConfirmKey = confirmKey;
   if (_xlpClearConfirmTimer) clearTimeout(_xlpClearConfirmTimer);
   if (triggerBtn) {
    triggerBtn.dataset.origText = triggerBtn.dataset.origText || triggerBtn.textContent;
    triggerBtn.textContent = 'Confirm Clear?';
   } else if (mainLbl) {
    mainLbl.textContent = 'Click Again to Confirm Clear';
   }
   showBoxFeedback('triggers-xlp-feedback', 'info', fid ? `Click "Confirm Clear?" again within 5s to erase cell history for ${fid}.` : 'Click "Click Again to Confirm Clear" within 5s to erase all stored cell revision history.');
   _xlpClearConfirmTimer = setTimeout(() => {
    _xlpClearConfirmKey = '';
    if (triggerBtn && triggerBtn.dataset.origText) triggerBtn.textContent = triggerBtn.dataset.origText;
    if (mainLbl) mainLbl.textContent = 'Clear All History';
   }, 5000);
   return;
  }
  _xlpClearConfirmKey = '';
  if (_xlpClearConfirmTimer) {
   clearTimeout(_xlpClearConfirmTimer);
   _xlpClearConfirmTimer = null;
  }
  if (triggerBtn && triggerBtn.dataset.origText) triggerBtn.textContent = triggerBtn.dataset.origText;
  if (mainLbl) mainLbl.textContent = 'Clear All History';

  try {
   const res = await fetch('/api/excel-portal/admin/clear-history', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify({ file_id: fid }),
   });
   const data = await res.json();
   if (!res.ok || data.status !== 'success') {
    showBoxFeedback('triggers-xlp-feedback', 'error', (data && data.message) || 'Failed to clear revision history.');
    return;
   }
   showBoxFeedback('triggers-xlp-feedback', 'success', data.message || 'Revision history cleared from PostgreSQL.');
   await loadExcelPortalAdminOverview();
  } catch (err) {
   showBoxFeedback('triggers-xlp-feedback', 'error', 'Clear history failed: ' + (err.message || err));
  }
 }

 // ============================================================================
 // LOOM STUDIO (AI STUDIO HANDOFF + PURE JSON WORKFLOW)
 // ============================================================================
 let _loomLastStatus = null;
 let _loomTrackedJobId = '';
 let _loomPollTimer = null;

 function clearLoomStudioPoll() {
  if (_loomPollTimer) {
   clearTimeout(_loomPollTimer);
   _loomPollTimer = null;
  }
 }

 function scheduleLoomStudioPoll(delayMs = 3000) {
  clearLoomStudioPoll();
  _loomPollTimer = setTimeout(() => {
   if (typeof activeTab !== 'undefined' && activeTab === 'triggers') {
    loadLoomStudioStatus(_loomTrackedJobId, true);
   }
  }, delayMs);
 }

 function showLoomFeedback(type, message) {
  showBoxFeedback('triggers-loom-feedback', type, message);
 }

 function renderLoomStudioStatus(data) {
  _loomLastStatus = data || null;
  if (!data) return;

  const wf = data.workflow || {};
  const deps = data.runtime_deps || {};
  const videos = Array.isArray(data.vault_videos) ? data.vault_videos : [];
  const activeJob = data.active_job || null;

  const sumEl = document.getElementById('triggers-loom-status-summary');
  if (sumEl) {
   if (wf.active) {
    sumEl.innerHTML = `<span class="text-emerald-400">Pure JSON Active</span> · ${videos.length} video${videos.length === 1 ? '' : 's'} in Vault`;
   } else {
    sumEl.innerHTML = `<span class="text-amber-300">Workflow Paused</span> · ${videos.length} video${videos.length === 1 ? '' : 's'} in Vault`;
   }
  }

  const depsEl = document.getElementById('triggers-loom-deps-hint');
  if (depsEl) {
   if (deps.ready_for_render) {
    depsEl.innerHTML = '<span class="text-emerald-400">Engine Ready:</span> FFmpeg + OpenCV + Pillow + Edge-TTS + Faster-Whisper';
   } else {
    const missing = Array.isArray(deps.missing_render) ? deps.missing_render : [];
    depsEl.innerHTML = `<span class="text-amber-300">Missing server packages:</span> ${escHtml(missing.join(', '))} <span class="text-slate-500">(${escHtml(deps.install_hint || '')})</span>`;
   }
  }

  const sel = document.getElementById('triggers-loom-video-select');
  if (sel) {
   const prev = sel.value;
   if (!videos.length) {
    sel.innerHTML = '<option value="" class="bg-slate-900 text-slate-400">-- No video files in Admin Files Modal yet --</option>';
   } else {
    const opts = ['<option value="" class="bg-slate-900 text-slate-300">-- Select a raw Loom video from Files Modal --</option>'];
    videos.forEach(v => {
     const fid = String(v.file_id || '').trim();
     if (!fid) return;
     const label = `${v.filename || fid} (${v.size_human || ''})`;
     opts.push(`<option value="${escHtml(fid)}" class="bg-slate-900 text-white">${escHtml(label)}</option>`);
    });
    sel.innerHTML = opts.join('');
    if (prev && videos.some(v => String(v.file_id) === prev)) {
     sel.value = prev;
    } else if (videos.length === 1) {
     sel.value = String(videos[0].file_id || '');
    }
   }
  }

  const scriptSel = document.getElementById('triggers-loom-script-source');
  if (scriptSel) {
   const prevScript = scriptSel.value || 'auto';
   const scriptSources = Array.isArray(data.script_sources) ? data.script_sources : [];
   const defaultScript = scriptSources.find(s => s && s.is_default_script);
   const autoLabel = defaultScript
    ? `Auto — ${defaultScript.title} (${Number(defaultScript.row_count || 0) > 0 ? `${defaultScript.row_count} rows · ` : ''}Recommended)`
    : 'Auto — Script.xlsx (Recommended · Matches Video Concept)';
   const sOpts = [
    `<option value="auto" class="bg-slate-900 text-white">${escHtml(autoLabel)}</option>`,
   ];
   scriptSources.forEach(s => {
    const sid = String(s.source_id || '').trim();
    if (!sid) return;
    const where = s.source_type === 'spreadsheet_modal' ? 'Spreadsheets' : 'Files Vault';
    const meta = Number(s.row_count || 0) > 0 ? `${s.row_count} rows · ${where}` : where;
    sOpts.push(`<option value="${escHtml(sid)}" class="bg-slate-900 text-white">${escHtml(`${s.title} (${meta})`)}</option>`);
   });
   sOpts.push('<option value="none" class="bg-slate-900 text-slate-400">None (Visual Keyframes Only)</option>');
   scriptSel.innerHTML = sOpts.join('');
   if (prevScript === 'auto' || prevScript === 'none' || scriptSources.some(s => String(s.source_id) === prevScript)) {
    scriptSel.value = prevScript;
   } else {
    scriptSel.value = 'auto';
   }
  }

  if (!wf.active) {
   showLoomFeedback('warning', 'The Loom Studio Pure JSON workflow is currently Paused in Automations Modal. Activate it in Automations before running.');
  } else {
   const fbEl = document.getElementById('triggers-loom-feedback');
   if (fbEl && fbEl.textContent && fbEl.textContent.includes('currently Paused')) {
    showLoomFeedback('info', '');
   }
  }

  const box = document.getElementById('triggers-loom-active-job-box');
  if (!box) return;
  if (!activeJob) {
   box.classList.add('hidden');
   clearLoomStudioPoll();
   return;
  }

  _loomTrackedJobId = String(activeJob.job_id || '');
  box.classList.remove('hidden');

  const st = String(activeJob.status || '').toLowerCase();
  const isPolishMode = String(activeJob.handoff_mode || '').toLowerCase() === 'polish';
  const polishRound = Number(activeJob.polish_round || 0);
  const badgeMap = {
   extracting: { label: 'Extracting Keyframes', cls: 'text-amber-300' },
   awaiting_plan: { label: 'Ready for AI Studio', cls: 'text-violet-300' },
   awaiting_polish_plan: { label: `Polish Round #${Math.max(1, polishRound)} · Ready for AI Studio`, cls: 'text-violet-300' },
   plan_received: { label: 'Plan Received', cls: 'text-gb-cyan' },
   rendering_qa: { label: 'Rendering Blur QA', cls: 'text-amber-300' },
   awaiting_qa_approval: { label: 'Awaiting Blur QA Approval', cls: 'text-emerald-300' },
   rendering_final: { label: 'Rendering 1080p Final', cls: 'text-amber-300' },
   completed: { label: 'Completed · Saved to Files', cls: 'text-emerald-400' },
   error: { label: 'Error', cls: 'text-rose-400' },
   cancelled: { label: 'Cancelled', cls: 'text-slate-400' },
  };
  const bInfo = badgeMap[st] || { label: st || 'Active', cls: 'text-slate-300' };
  const badgeEl = document.getElementById('triggers-loom-job-badge');
  if (badgeEl) {
   badgeEl.textContent = bInfo.label;
   badgeEl.className = `font-semibold uppercase tracking-wide ${bInfo.cls}`;
  }
  const jidEl = document.getElementById('triggers-loom-job-id-label');
  if (jidEl) jidEl.textContent = activeJob.job_id || '';
  const jfEl = document.getElementById('triggers-loom-job-file-label');
  if (jfEl) jfEl.textContent = activeJob.source_filename ? `${activeJob.source_filename} (${activeJob.source_size_human || ''})` : '';
  const stTxtEl = document.getElementById('triggers-loom-job-status-text');
  if (stTxtEl) stTxtEl.textContent = activeJob.status_text || activeJob.error || '';
  const barEl = document.getElementById('triggers-loom-progress-bar');
  if (barEl) barEl.style.width = `${Math.max(0, Math.min(100, Number(activeJob.progress || 0)))}%`;

  const cancelBtn = document.getElementById('triggers-loom-cancel-btn');
  if (cancelBtn) {
   const canCancel = ['extracting', 'awaiting_plan', 'awaiting_polish_plan', 'plan_received', 'awaiting_qa_approval'].includes(st);
   cancelBtn.classList.toggle('hidden', !canCancel);
  }

  // 1-Line Magic Trigger Box (Initial OR Post-Render Polish)
  const magicBox = document.getElementById('triggers-loom-magic-box');
  const magicTitleEl = document.getElementById('triggers-loom-magic-title');
  const magicDescEl = document.getElementById('triggers-loom-magic-desc');
  const magicInput = document.getElementById('triggers-loom-magic-input');
  const kfCountEl = document.getElementById('triggers-loom-keyframes-count');
  const showMagic = Boolean(
   activeJob.magic_trigger
   && activeJob.token_active
   && ['awaiting_plan', 'awaiting_polish_plan', 'awaiting_qa_approval', 'completed', 'error'].includes(st)
  );
  if (magicBox) magicBox.classList.toggle('hidden', !showMagic);
  if (magicInput && showMagic) magicInput.value = activeJob.magic_trigger;
  if (magicTitleEl && showMagic) {
   magicTitleEl.innerHTML = isPolishMode
    ? `<i class="fas fa-sparkles text-[11px] mr-1.5 text-violet-400"></i>1-Line Polish Magic Trigger for AI Studio (Round #${Math.max(1, polishRound)} · Post-Render Audit)`
    : '<i class="fas fa-terminal text-[11px] mr-1.5 text-violet-400"></i>1-Line Magic Trigger for AI Studio (Single-Job Expiring Token)';
  }
  if (magicDescEl && showMagic) {
   magicDescEl.innerHTML = isPolishMode
    ? 'Paste this single line into AI Studio to <strong>audit the finished 1080p video</strong> alongside <code class="font-mono text-slate-300">previous_edit_plan</code> &amp; raw keyframes, fix any flaws, and automatically re-render a polished version.'
    : 'Paste this single line into any new or active AI Studio chat. AI Studio will fetch the keyframes, plan cuts &amp; privacy blurs, and push <code class="font-mono text-slate-300">edit_plan.json</code> straight back to this workflow.';
  }
  if (kfCountEl && showMagic) {
   const vinfo = activeJob.video_info || {};
   const dims = vinfo.width && vinfo.height ? `${vinfo.width}x${vinfo.height} · ${Number(vinfo.duration_sec || 0).toFixed(1)}s · ` : '';
   const auditCnt = Array.isArray(activeJob.audit_frames) ? activeJob.audit_frames.length : 0;
   const scriptBadge = activeJob.script_source_name
    ? ` · ${activeJob.script_source_name} (${Number(activeJob.script_matched_count || 0)} matched)`
    : '';
   kfCountEl.textContent = isPolishMode && auditCnt > 0
    ? `${auditCnt} rendered audit frames · ${Number(activeJob.keyframe_count || 0)} raw keyframes${scriptBadge}`
    : `${dims}${Number(activeJob.keyframe_count || 0)} pixel-grid frames${scriptBadge}`;
  }

  // Privacy Blur QA Preview Gallery + Retry 1080p Render support if a render failed after edit_plan was received
  const qaBox = document.getElementById('triggers-loom-qa-box');
  const qaGrid = document.getElementById('triggers-loom-qa-grid');
  const approveBtn = document.getElementById('triggers-loom-approve-btn');
  const qaFrames = Array.isArray(activeJob.qa_previews) ? activeJob.qa_previews : [];
  const canRetryRender = st === 'error' && Boolean(activeJob.has_edit_plan);
  const showQa = (qaFrames.length > 0 && st === 'awaiting_qa_approval') || canRetryRender;
  if (qaBox) qaBox.classList.toggle('hidden', !showQa);
  if (approveBtn) {
   approveBtn.innerHTML = canRetryRender
    ? '<i class="fas fa-redo text-xs"></i><span>Retry 1080p Render</span>'
    : '<i class="fas fa-check-circle text-xs"></i><span>Approve &amp; Render 1080p</span>';
  }
  if (qaGrid && showQa) {
   if (qaFrames.length > 0) {
    const safeJid = encodeURIComponent(String(activeJob.job_id || ''));
    qaGrid.innerHTML = qaFrames.slice(0, 12).map(fname => {
     const url = `/api/triggers/loom-studio/jobs/${safeJid}/preview/qa_previews/${encodeURIComponent(fname)}`;
     return `
      <a href="${url}" target="_blank" rel="noopener noreferrer" class="group block rounded-lg overflow-hidden border border-slate-800 hover:border-emerald-400/70 bg-slate-900 transition-colors">
       <img src="${url}" alt="${escHtml(fname)}" loading="lazy" class="w-full h-24 object-cover group-hover:scale-[1.02] transition-transform">
       <div class="px-2 py-1 text-[10px] font-mono text-slate-300 truncate">${escHtml(fname)}</div>
      </a>
     `;
    }).join('');
   } else {
    qaGrid.innerHTML = '<div class="col-span-full text-[11px] text-slate-400">Your edit_plan.json is saved on the server. Click Retry 1080p Render to resume without re-running AI Studio.</div>';
   }
  }

  // Saved Admin Files Modal Outputs + Post-Render Audit Contact Sheet
  const outBox = document.getElementById('triggers-loom-outputs-box');
  const outList = document.getElementById('triggers-loom-outputs-list');
  const savedOuts = Array.isArray(activeJob.saved_vault_outputs) ? activeJob.saved_vault_outputs : [];
  const showOuts = savedOuts.length > 0 && ['completed', 'awaiting_polish_plan'].includes(st);
  if (outBox) outBox.classList.toggle('hidden', !showOuts);
  if (outList && showOuts) {
   outList.innerHTML = savedOuts.map(item => {
    const safeName = escHtml(item.filename || item.file_id || 'output');
    const safeFid = escHtml(item.file_id || '');
    const safeSize = escHtml(item.size_human || '');
    const streamUrl = String(item.stream_url || '').startsWith('/') ? item.stream_url : '';
    const dlUrl = String(item.download_url || '').startsWith('/') ? item.download_url : '';
    return `
     <div class="px-3 py-2 flex flex-wrap items-center justify-between gap-2">
      <div class="min-w-0">
       <div class="font-medium text-white truncate">${safeName}</div>
       <div class="text-[10px] font-mono text-slate-400">${safeFid}${safeSize ? ` · ${safeSize}` : ''}</div>
      </div>
      <div class="flex items-center gap-2 shrink-0">
       ${streamUrl ? `<a href="${escHtml(streamUrl)}" target="_blank" rel="noopener noreferrer" class="px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 text-[11px] text-gb-cyan">Open</a>` : ''}
       ${dlUrl ? `<a href="${escHtml(dlUrl)}" target="_blank" rel="noopener noreferrer" class="px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 text-[11px] text-emerald-300">Download</a>` : ''}
      </div>
     </div>
    `;
   }).join('');
  }

  const auditWrap = document.getElementById('triggers-loom-audit-preview-wrap');
  const auditGrid = document.getElementById('triggers-loom-audit-preview-grid');
  const auditSheets = Array.isArray(activeJob.audit_sheets) ? activeJob.audit_sheets : [];
  const showAuditPreview = showOuts && auditSheets.length > 0;
  if (auditWrap) auditWrap.classList.toggle('hidden', !showAuditPreview);
  if (auditGrid && showAuditPreview) {
   const safeJid = encodeURIComponent(String(activeJob.job_id || ''));
   auditGrid.innerHTML = auditSheets.slice(0, 2).map(fname => {
    const url = `/api/triggers/loom-studio/jobs/${safeJid}/preview/qa_final/${encodeURIComponent(fname)}`;
    return `
     <a href="${url}" target="_blank" rel="noopener noreferrer" class="group block rounded-lg overflow-hidden border border-slate-800 hover:border-violet-400/70 bg-slate-900 transition-colors">
      <img src="${url}" alt="${escHtml(fname)}" loading="lazy" class="w-full h-32 object-cover group-hover:scale-[1.01] transition-transform">
      <div class="px-2 py-1 text-[10px] font-mono text-slate-300 truncate">${escHtml(fname)} (click to zoom)</div>
     </a>
    `;
   }).join('');
  }

  // Keep polling smoothly while job is actively working or waiting for AI Studio handoff (initial or polish)
  if (['extracting', 'awaiting_plan', 'awaiting_polish_plan', 'plan_received', 'rendering_qa', 'rendering_final'].includes(st)) {
   scheduleLoomStudioPoll((st === 'awaiting_plan' || st === 'awaiting_polish_plan') ? 5000 : 2500);
  } else if (st === 'completed' && isPolishMode && activeJob.token_active) {
   // Also gently poll while a post-render Polish token is active so submitting a refined plan updates automatically
   scheduleLoomStudioPoll(6000);
  } else {
   clearLoomStudioPoll();
  }
 }

 async function _safeReadJsonResponse(res) {
  const txt = await res.text();
  if (!txt) return null;
  try {
   return JSON.parse(txt);
  } catch (_) {
   return null;
  }
 }

 async function loadLoomStudioStatus(jobId = '', silent = false) {
  if (!isStrictTriggersAdmin()) return;
  const q = jobId ? `?job_id=${encodeURIComponent(jobId)}` : (_loomTrackedJobId ? `?job_id=${encodeURIComponent(_loomTrackedJobId)}` : '');
  try {
   const res = await fetch(`/api/triggers/loom-studio/status${q}`, { credentials: 'include' });
   const data = await _safeReadJsonResponse(res);
   if (res.ok && data && data.status === 'success') {
    renderLoomStudioStatus(data);
   } else if (res.status >= 502 && res.status <= 504) {
    // Transient reverse-proxy busy response during heavy FFmpeg render — retry smoothly
    scheduleLoomStudioPoll(4000);
    if (!silent) {
     showLoomFeedback('warning', `Server is busy rendering (HTTP ${res.status}) — auto-retrying status check...`);
    }
   } else if (!silent) {
    showLoomFeedback('error', (data && data.message) || `Could not load Loom Studio status (HTTP ${res.status}).`);
   }
  } catch (err) {
   if (silent) {
    scheduleLoomStudioPoll(4500);
   } else {
    showLoomFeedback('error', `Loom Studio status error: ${err.message || err}`);
   }
  }
 }

 async function prepareLoomStudioTrigger() {
  if (!isStrictTriggersAdmin()) {
   showLoomFeedback('error', 'Restricted Access: Only glennardtasico@gmail.com can trigger Loom Studio.');
   return;
  }
  const sel = document.getElementById('triggers-loom-video-select');
  const modeEl = document.getElementById('triggers-loom-mode');
  const voiceEl = document.getElementById('triggers-loom-voice');
  const scriptEl = document.getElementById('triggers-loom-script-source');
  const guidanceEl = document.getElementById('triggers-loom-guidance');
  const savePlanEl = document.getElementById('triggers-loom-save-plan');
  const btn = document.getElementById('triggers-loom-prepare-btn');

  const fileId = sel ? String(sel.value || '').trim() : '';
  if (!fileId) {
   showLoomFeedback('error', 'Please select a raw Loom video from the Admin Files Modal dropdown first.');
   return;
  }

  const origHtml = btn ? btn.innerHTML : '';
  if (btn) {
   btn.disabled = true;
   btn.innerHTML = '<i class="fas fa-circle-notch fa-spin text-xs"></i><span>Preparing Keyframes...</span>';
  }
  showLoomFeedback('info', 'Dispatching Pure-JSON Loom Studio workflow to extract pixel-grid keyframes...');

  try {
   const res = await fetch('/api/triggers/loom-studio/prepare', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify({
     source_file_id: fileId,
     mode: modeEl ? modeEl.value : 'pause_qa',
     voice: voiceEl ? voiceEl.value : 'en-US-AndrewNeural',
     script_source: scriptEl ? String(scriptEl.value || 'auto') : 'auto',
     guidance: guidanceEl ? String(guidanceEl.value || '').trim() : '',
     save_edit_plan_to_vault: savePlanEl ? Boolean(savePlanEl.checked) : true,
    }),
   });
   const data = await _safeReadJsonResponse(res);
   if (!res.ok || !data || data.status !== 'success') {
    showLoomFeedback('error', (data && data.message) || `Prepare failed (HTTP ${res.status}).`);
    return;
   }
   _loomTrackedJobId = String(data.job_id || '');
   showLoomFeedback('success', data.message || 'Keyframes extraction started! Your 1-line Magic Trigger will appear below shortly.');
   if (typeof showToast === 'function') showToast('Loom Studio Pure-JSON Prepare dispatched!');
   setTimeout(() => loadLoomStudioStatus(_loomTrackedJobId, true), 1200);
   scheduleLoomStudioPoll(2500);
   loadTriggersConfig(false);
  } catch (err) {
   showLoomFeedback('error', `Network error starting Loom Studio: ${err.message || err}`);
  } finally {
   if (btn) {
    btn.disabled = false;
    btn.innerHTML = origHtml;
   }
  }
 }

 async function copyLoomStudioMagicTrigger() {
  const inp = document.getElementById('triggers-loom-magic-input');
  const txt = inp ? String(inp.value || '').trim() : '';
  if (!txt) return;
  try {
   await navigator.clipboard.writeText(txt);
   if (typeof showToast === 'function') showToast('Copied 1-line Loom Studio Magic Trigger! Paste it into AI Studio.');
   showLoomFeedback('success', 'Copied 1-line Magic Trigger! Paste it into any AI Studio chat—this card will auto-update once AI Studio submits edit_plan.json.');
  } catch (_) {
   if (inp) {
    inp.select();
    document.execCommand('copy');
   }
   if (typeof showToast === 'function') showToast('Copied 1-line Magic Trigger!');
  }
 }

 async function approveLoomStudioRender() {
  if (!_loomTrackedJobId) return;
  const btn = document.getElementById('triggers-loom-approve-btn');
  const origHtml = btn ? btn.innerHTML : '';
  if (btn) {
   btn.disabled = true;
   btn.innerHTML = '<i class="fas fa-circle-notch fa-spin text-xs"></i><span>Dispatching 1080p Render...</span>';
  }
  try {
   const res = await fetch('/api/triggers/loom-studio/approve-render', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify({ job_id: _loomTrackedJobId }),
   });
   const data = await _safeReadJsonResponse(res);
   if (!res.ok || !data || data.status !== 'success') {
    showLoomFeedback('error', (data && data.message) || `Approve render failed (HTTP ${res.status}).`);
    return;
   }
   showLoomFeedback('success', data.message || 'Approved! Rendering 1080p studio demo and saving straight to Admin Files Modal...');
   if (typeof showToast === 'function') showToast('Loom Studio 1080p render dispatched!');
   scheduleLoomStudioPoll(2500);
   loadTriggersConfig(false);
  } catch (err) {
   showLoomFeedback('error', `Network error approving render: ${err.message || err}`);
  } finally {
   if (btn) {
    btn.disabled = false;
    btn.innerHTML = origHtml;
   }
  }
 }

 async function prepareLoomStudioPolish() {
  if (!_loomTrackedJobId) return;
  const btn = document.getElementById('triggers-loom-polish-btn');
  const fbEl = document.getElementById('triggers-loom-polish-feedback');
  const modeEl = document.getElementById('triggers-loom-mode');
  const origHtml = btn ? btn.innerHTML : '';
  if (btn) {
   btn.disabled = true;
   btn.innerHTML = '<i class="fas fa-circle-notch fa-spin text-[11px]"></i><span>Auditing Rendered Video...</span>';
  }
  showLoomFeedback('info', 'Dispatching Pure-JSON Post-Render Audit to extract edited-video frames & generate a fresh Polish Magic Trigger...');
  try {
   const res = await fetch('/api/triggers/loom-studio/prepare-polish', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify({
     job_id: _loomTrackedJobId,
     polish_feedback: fbEl ? String(fbEl.value || '').trim() : '',
     mode: modeEl ? modeEl.value : '',
    }),
   });
   const data = await _safeReadJsonResponse(res);
   if (!res.ok || !data || data.status !== 'success') {
    showLoomFeedback('error', (data && data.message) || `Polish audit failed (HTTP ${res.status}).`);
    return;
   }
   showLoomFeedback('success', data.message || 'Post-Render Polish Audit dispatched! Your new 1-Line Polish Magic Trigger will appear above shortly.');
   if (typeof showToast === 'function') showToast('Post-Render Polish Audit started!');
   setTimeout(() => loadLoomStudioStatus(_loomTrackedJobId, true), 1500);
   scheduleLoomStudioPoll(2500);
   loadTriggersConfig(false);
  } catch (err) {
   showLoomFeedback('error', `Network error starting polish audit: ${err.message || err}`);
  } finally {
   if (btn) {
    btn.disabled = false;
    btn.innerHTML = origHtml;
   }
  }
 }

 async function cancelLoomStudioJob() {
  if (!_loomTrackedJobId) return;
  try {
   const res = await fetch(`/api/triggers/loom-studio/jobs/${encodeURIComponent(_loomTrackedJobId)}/cancel`, {
    method: 'POST',
    credentials: 'include',
   });
   const data = await _safeReadJsonResponse(res);
   if (res.ok && data && data.status === 'success') {
    showLoomFeedback('info', data.message || 'Job cancelled and temp workspace cleaned.');
    _loomTrackedJobId = '';
    clearLoomStudioPoll();
    loadLoomStudioStatus('', true);
   }
  } catch (_) {}
 }

 window.isStrictTriggersAdmin = isStrictTriggersAdmin;
 window.initTriggersView = initTriggersView;
 window.loadTriggersConfig = loadTriggersConfig;
 window.loadLoomStudioStatus = loadLoomStudioStatus;
 window.prepareLoomStudioTrigger = prepareLoomStudioTrigger;
 window.prepareLoomStudioPolish = prepareLoomStudioPolish;
 window.copyLoomStudioMagicTrigger = copyLoomStudioMagicTrigger;
 window.approveLoomStudioRender = approveLoomStudioRender;
 window.cancelLoomStudioJob = cancelLoomStudioJob;
 window.loadExcelPortalAdminOverview = loadExcelPortalAdminOverview;
 window.saveExcelPortalAdminConfig = saveExcelPortalAdminConfig;
 window.addExcelPortalSyncedFile = addExcelPortalSyncedFile;
 window.setExcelPortalDefaultFile = setExcelPortalDefaultFile;
 window.removeExcelPortalSyncedFile = removeExcelPortalSyncedFile;
 window.copyExcelPortalFileLink = copyExcelPortalFileLink;
 window.copyExcelPortalShareUrl = copyExcelPortalShareUrl;
 window.copyExcelPortalVbaMacro = copyExcelPortalVbaMacro;
 window.copyExcelPortalThisWorkbookCode = copyExcelPortalThisWorkbookCode;
 window.downloadExcelPortalSyncWorkflowJson = downloadExcelPortalSyncWorkflowJson;
 window.clearExcelPortalRevisionHistory = clearExcelPortalRevisionHistory;
 window.forceLogoutExcelPortalSession = forceLogoutExcelPortalSession;
 window.resetAsmrDefaultPrompt = resetAsmrDefaultPrompt;
 window.resetKieDefaultPrompt = resetKieDefaultPrompt;
 window.runAsmrVideoTrigger = runAsmrVideoTrigger;
 window.runKieKittenTrigger = runKieKittenTrigger;
 window.openAsmrWorkflowInAutomations = openAsmrWorkflowInAutomations;
 window.openKieKittenWorkflowInAutomations = openKieKittenWorkflowInAutomations;
 window.openLoomStudioWorkflowInAutomations = openLoomStudioWorkflowInAutomations;
 window.toggleTriggersPagesMenu = toggleTriggersPagesMenu;
 window.toggleKiePagesMenu = toggleKiePagesMenu;
 window.toggleTriggerSocialPage = toggleTriggerSocialPage;
 window.selectAllTriggerSocialPages = selectAllTriggerSocialPages;
 window.clearAllTriggerSocialPages = clearAllTriggerSocialPages;
 window.updateTriggersSpecSummary = updateTriggersSpecSummary;
 window.updateKieSpecSummary = updateKieSpecSummary;
})();
