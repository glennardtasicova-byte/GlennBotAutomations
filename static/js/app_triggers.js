(function () {
 'use strict';

 const TRIGGERS_ADMIN_EMAIL = 'glennardtasico@gmail.com';
 let _triggersDefaultPrompt = '';
 let _triggersLastConfig = null;
 let _triggersPollTimer = null;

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

  const pageSelect = document.getElementById('triggers-asmr-fb-page');
  const pageSummary = document.getElementById('triggers-fb-page-summary');
  const pages = Array.isArray(data.facebook_pages) ? data.facebook_pages : [];
  if (pageSelect) {
   const prevVal = pageSelect.value;
   if (pages.length) {
    pageSelect.innerHTML = pages.map(p => {
     const label = escHtml(p.account_name || 'Facebook Page');
     const val = escHtml(p.account_id || p.account_name || 'GlennBot Automations');
     const sel = p.is_default_glennbot ? 'selected' : '';
     return `<option value="${val}" data-page-name="${label}" class="bg-slate-900 text-white" ${sel}>${label}</option>`;
    }).join('');
    if (prevVal && Array.from(pageSelect.options).some(o => o.value === prevVal)) {
     pageSelect.value = prevVal;
    }
    const selOpt = pageSelect.options[pageSelect.selectedIndex];
    if (pageSummary && selOpt) {
     pageSummary.textContent = selOpt.getAttribute('data-page-name') || selOpt.textContent || 'GlennBot Automations';
    }
   } else {
    pageSelect.innerHTML = '<option value="" data-page-name="GlennBot Automations" class="bg-slate-900 text-white" selected>GlennBot Automations</option>';
    if (pageSummary) pageSummary.textContent = 'GlennBot Automations';
   }
  }

  if (data.default_prompt) {
   _triggersDefaultPrompt = String(data.default_prompt);
   const promptEl = document.getElementById('triggers-asmr-prompt');
   if (promptEl && !promptEl.value.trim()) {
    promptEl.value = _triggersDefaultPrompt;
   }
  }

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
  const pageSelect = document.getElementById('triggers-asmr-fb-page');
  const modelSelect = document.getElementById('triggers-asmr-model');
  const resSelect = document.getElementById('triggers-asmr-resolution');
  const durInput = document.getElementById('triggers-asmr-duration');
  const promptEl = document.getElementById('triggers-asmr-prompt');
  const dateInput = document.getElementById('triggers-asmr-date');
  const timeInput = document.getElementById('triggers-asmr-time');
  const tzSelect = document.getElementById('triggers-asmr-timezone');

  const selectedOpt = pageSelect && pageSelect.options[pageSelect.selectedIndex];
  const accountId = pageSelect ? String(pageSelect.value || '').trim() : '';
  const targetPageName = (selectedOpt && selectedOpt.getAttribute('data-page-name')) || 'GlennBot Automations';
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

  try {
   const payload = {
    mode: cleanMode,
    target_page_name: targetPageName,
    account_id: accountId === targetPageName ? '' : accountId,
    model: modelSelect ? modelSelect.value : 'minimax-h3',
    resolution: resSelect ? resSelect.value : '480p',
    duration_seconds: durInput ? Number(durInput.value || 10) : 10,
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
})();
