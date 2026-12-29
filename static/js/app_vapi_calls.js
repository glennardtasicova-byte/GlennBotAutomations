// ============================================================================
// CALLS HUB (VAPI PROVIDER TAB: LIVE WEB TEST CALL + CALL LOGS + INSPECTOR)
// ============================================================================

const vapiCallsState = {
 initialized: false,
 activeProvider: 'vapi',
 activeTrack: 'sys05', // 'sys05' | 'live_audit'
 activeSubtab: 'logs', // 'logs' | 'prompt'
 loading: false,
 config: null,
 calls: [],
 statusFilter: 'all',
 searchQuery: '',
 selectedCallId: '',
 selectedCallDetail: null,
 detailLoading: false,
 // Assistant Prompt editor & Script.xlsx sync state
 promptLoaded: false,
 promptLoading: false,
 promptSaving: false,
 promptOriginal: { first_message: '', system_prompt: '', name: '', lead_structured_data_enabled: false, calendar_booking_tools_enabled: false },
 scriptRowsCount: 0,
 markerStart: '--- SCRIPT.XLSX KNOWLEDGE BASE START ---',
 markerEnd: '--- SCRIPT.XLSX KNOWLEDGE BASE END ---',
 // Live WebRTC test call state
 sdkModuleCtor: null,
 vapiClient: null,
 callStatus: 'idle', // 'idle' | 'connecting' | 'active' | 'ending' | 'ended' | 'error'
 isMuted: false,
 isAgentSpeaking: false,
 callStartTs: 0,
 timerInterval: null,
 liveTranscript: [], // [{ role, text, isFinal, ts }]
};

function _vapiEscape(val) {
 if (typeof escapeHTML === 'function') return escapeHTML(val);
 return String(val ?? '')
  .replace(/&/g, '&amp;')
  .replace(/</g, '&lt;')
  .replace(/>/g, '&gt;')
  .replace(/"/g, '&quot;')
  .replace(/'/g, '&#39;');
}

function _vapiIsSafeHttpsUrl(rawUrl) {
 const s = String(rawUrl || '').trim();
 if (!s) return false;
 try {
  const u = new URL(s);
  return u.protocol === 'https:' && Boolean(u.hostname);
 } catch (_) {
  return false;
 }
}

function _formatVapiDuration(seconds) {
 if (seconds === null || seconds === undefined || Number.isNaN(Number(seconds))) return '--';
 const total = Math.max(0, Math.round(Number(seconds)));
 const hrs = Math.floor(total / 3600);
 const mins = Math.floor((total % 3600) / 60);
 const secs = total % 60;
 if (hrs > 0) {
  return `${String(hrs).padStart(2, '0')}:${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
 }
 return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
}

function _formatVapiCost(cost) {
 if (cost === null || cost === undefined || Number.isNaN(Number(cost))) return '--';
 const num = Number(cost);
 return `$${num.toFixed(num < 0.01 && num > 0 ? 4 : 3)}`;
}

function _formatVapiTimestamp(isoStr) {
 const raw = String(isoStr || '').trim();
 if (!raw) return '--';
 const dt = new Date(raw);
 if (Number.isNaN(dt.getTime())) return raw;
 try {
  return dt.toLocaleString(undefined, {
   month: 'short',
   day: 'numeric',
   hour: '2-digit',
   minute: '2-digit',
  });
 } catch (_) {
  return dt.toISOString().slice(0, 16).replace('T', ' ');
 }
}

function _formatVapiCallType(rawType) {
 const t = String(rawType || '').trim();
 if (t === 'webCall') return { label: 'Web Call', icon: 'fa-globe', cls: 'text-gb-cyan' };
 if (t === 'inboundPhoneCall') return { label: 'Inbound', icon: 'fa-phone-volume', cls: 'text-emerald-300' };
 if (t === 'outboundPhoneCall') return { label: 'Outbound', icon: 'fa-phone-flip', cls: 'text-sky-300' };
 return { label: t || 'Call', icon: 'fa-phone', cls: 'text-slate-300' };
}

function _getVapiStatusBadgeHtml(status, endedReason = '') {
 const st = String(status || 'unknown').toLowerCase();
 const er = String(endedReason || '').toLowerCase();
 const isFailed = st === 'failed' || er.includes('error') || er.includes('failed') || er.includes('fault');
 if (isFailed) {
  return '<span class="px-2 py-0.5 rounded-md text-[10px] font-bold bg-rose-500/15 text-rose-300 border border-rose-500/40 whitespace-nowrap">Failed</span>';
 }
 if (st === 'in-progress' || st === 'ringing' || st === 'queued' || st === 'forwarding') {
  return `<span class="px-2 py-0.5 rounded-md text-[10px] font-bold bg-amber-500/15 text-amber-300 border border-amber-400/40 whitespace-nowrap">${_vapiEscape(st)}</span>`;
 }
 if (st === 'ended') {
  return '<span class="px-2 py-0.5 rounded-md text-[10px] font-bold bg-emerald-500/15 text-emerald-300 border border-emerald-500/40 whitespace-nowrap">Ended</span>';
 }
 return `<span class="px-2 py-0.5 rounded-md text-[10px] font-bold bg-slate-800 text-slate-300 border border-slate-700 whitespace-nowrap">${_vapiEscape(st)}</span>`;
}

function switchCallsProviderTab(providerKey) {
 const key = String(providerKey || 'vapi').trim().toLowerCase();
 vapiCallsState.activeProvider = key;
 const tabs = document.querySelectorAll('#calls-provider-tabs [role="tab"]');
 tabs.forEach(btn => {
  const isMatch = btn.id === `calls-provider-tab-${key}`;
  btn.setAttribute('aria-selected', isMatch ? 'true' : 'false');
  btn.classList.toggle('bg-emerald-500/20', isMatch);
  btn.classList.toggle('border-emerald-400/50', isMatch);
  btn.classList.toggle('text-emerald-200', isMatch);
  btn.classList.toggle('text-slate-400', !isMatch);
  btn.classList.toggle('border-transparent', !isMatch);
 });
 const vapiPanel = document.getElementById('calls-provider-panel-vapi');
 if (vapiPanel) vapiPanel.classList.toggle('hidden', key !== 'vapi');
}

function _setVapiStatusBanner(messageHtml, tone = 'amber') {
 const banner = document.getElementById('vapi-status-banner');
 const textEl = document.getElementById('vapi-status-banner-text');
 if (!banner || !textEl) return;
 if (!messageHtml) {
  banner.classList.add('hidden');
  textEl.innerHTML = '';
  return;
 }
 banner.classList.remove('hidden', 'border-amber-500/45', 'bg-amber-950/40', 'text-amber-200', 'border-rose-500/45', 'bg-rose-950/50', 'text-rose-200');
 if (tone === 'rose') {
  banner.classList.add('border-rose-500/45', 'bg-rose-950/50', 'text-rose-200');
 } else {
  banner.classList.add('border-amber-500/45', 'bg-amber-950/40', 'text-amber-200');
 }
 textEl.innerHTML = messageHtml;
}

function _getActiveVapiTrack() {
 return vapiCallsState.activeTrack === 'live_audit' ? 'live_audit' : 'sys05';
}

function _renderVapiTrackUiState() {
 const track = _getActiveVapiTrack();
 const isLive = track === 'live_audit';

 const btnSys05 = document.getElementById('vapi-track-btn-sys05');
 const btnLive = document.getElementById('vapi-track-btn-live_audit');
 [
  { el: btnSys05, active: !isLive, tone: 'emerald' },
  { el: btnLive, active: isLive, tone: 'cyan' },
 ].forEach(({ el, active, tone }) => {
  if (!el) return;
  el.setAttribute('aria-pressed', active ? 'true' : 'false');
  el.classList.toggle('bg-emerald-500/20', active && tone === 'emerald');
  el.classList.toggle('border-emerald-400/50', active && tone === 'emerald');
  el.classList.toggle('text-emerald-200', active && tone === 'emerald');
  el.classList.toggle('bg-cyan-500/20', active && tone === 'cyan');
  el.classList.toggle('border-cyan-400/50', active && tone === 'cyan');
  el.classList.toggle('text-cyan-200', active && tone === 'cyan');
  el.classList.toggle('font-bold', active);
  el.classList.toggle('border-transparent', !active);
  el.classList.toggle('text-slate-400', !active);
  el.classList.toggle('font-semibold', !active);
 });

 const trackBadge = document.getElementById('vapi-active-track-badge');
 if (trackBadge) {
  trackBadge.textContent = isLive
   ? 'Live Client Audit • Appointment v2.xlsx'
   : 'SYS-05 Demo • Appointment.xlsx';
  trackBadge.className = isLive
   ? 'px-2 py-0.5 rounded bg-cyan-500/15 border border-cyan-400/40 text-[10px] font-bold uppercase tracking-wider text-cyan-200 truncate'
   : 'px-2 py-0.5 rounded bg-emerald-500/15 border border-emerald-400/40 text-[10px] font-bold uppercase tracking-wider text-emerald-200 truncate';
 }

 const helperHint = document.getElementById('vapi-workspace-helper-hint');
 if (helperHint) {
  helperHint.innerHTML = isLive
   ? 'Configure <span class="font-semibold text-gb-cyan">Initial Discovery Interview + 15-Min Audit</span> prompt (<span class="font-mono text-emerald-300">Appointment v2.xlsx</span>), then test-call on the left'
   : 'Edit SYS-05 Demo prompt or sync <span class="font-mono text-emerald-300">Script.xlsx</span>, then test-call on the left';
 }

 const tmplLabel = document.getElementById('vapi-sync-script-template-label');
 if (tmplLabel) {
  tmplLabel.textContent = isLive ? 'Initial Interview + Audit Template' : 'Voice + Script Template';
 }

 const leadToggleLabel = document.getElementById('vapi-lead-json-toggle-label');
 if (leadToggleLabel) {
  leadToggleLabel.innerHTML = isLive
   ? 'Auto-extract verified Email, Lead &amp; Initial Interview JSON via VAPI Analysis <span class="text-gb-cyan font-semibold">(Company, Bottleneck, Tools, Goal)</span>'
   : 'Auto-extract verified Email &amp; Lead JSON via VAPI Analysis <span class="text-emerald-300 font-semibold">(for n8n / Automations)</span>';
 }

 const toolsLabel = document.getElementById('vapi-calendar-tools-target-label');
 if (toolsLabel) {
  toolsLabel.textContent = isLive
   ? '(Initial Interview + Live Audit Tools → /api/webhooks/vapi/live-audit-tool-calls → Appointment v2.xlsx)'
   : '(check_calendar_availability + book_calendar_meeting → Appointment.xlsx)';
 }
}

function switchVapiAccountTrack(trackKey) {
 const nextTrack = String(trackKey || 'sys05').trim().toLowerCase() === 'live_audit' ? 'live_audit' : 'sys05';
 if (vapiCallsState.callStatus === 'active' || vapiCallsState.callStatus === 'connecting') {
  if (typeof showToast === 'function') {
   showToast('End the active test call before switching VAPI assistants.');
  }
  return;
 }
 if (vapiCallsState.activeTrack === nextTrack && vapiCallsState.config) {
  _renderVapiTrackUiState();
  return;
 }

 vapiCallsState.activeTrack = nextTrack;
 vapiCallsState.selectedCallId = '';
 vapiCallsState.selectedCallDetail = null;
 vapiCallsState.calls = [];
 vapiCallsState.promptLoaded = false;
 vapiCallsState.liveTranscript = [];
 _cleanupVapiClientListeners();
 _renderVapiLiveTranscript();
 _renderVapiTrackUiState();

 const detailBody = document.getElementById('vapi-detail-body');
 const chipEl = document.getElementById('vapi-detail-id-chip');
 const copyBtn = document.getElementById('vapi-copy-transcript-btn');
 if (chipEl) chipEl.classList.add('hidden');
 if (copyBtn) copyBtn.classList.add('hidden');
 if (detailBody) {
  detailBody.innerHTML = `
   <div class="h-full flex flex-col items-center justify-center text-center text-slate-500 py-6">
    <i class="fas fa-phone-alt text-lg text-slate-600 mb-2"></i>
    <p class="text-xs text-slate-400 font-medium">Select a call from the log above</p>
    <p class="text-[11px] text-slate-500 mt-0.5">Full transcript, AI summary, interview notes, and recording playback will appear here.</p>
   </div>
  `;
 }

 refreshVapiCallsHub(true);
 if (vapiCallsState.activeSubtab === 'prompt') {
  loadVapiAssistantPrompt(true);
 }
}

function _renderVapiAssistantCard(cfgData) {
 const nameEl = document.getElementById('vapi-assistant-name');
 const metaEl = document.getElementById('vapi-assistant-meta');
 const shortIdEl = document.getElementById('vapi-assistant-id-short');
 const helperEl = document.getElementById('vapi-call-helper-text');
 const startBtn = document.getElementById('vapi-call-start-btn');

 const conf = (cfgData && cfgData.configured) || {};
 const envNames = (cfgData && cfgData.env_names) || {
  private_key: 'VAPI_PRIVATE_KEY',
  public_key: 'VAPI_PUBLIC_KEY',
  assistant_id: 'VAPI_ASSISTANT_ID',
 };
 const aid = String((cfgData && cfgData.assistant_id) || '').trim();
 const assistant = (cfgData && cfgData.assistant) || null;
 const isLive = _getActiveVapiTrack() === 'live_audit';

 if (shortIdEl) {
  shortIdEl.textContent = aid ? `${aid.slice(0, 8)}...${aid.slice(-4)}` : 'Not set';
 }
 if (nameEl) {
  if (assistant && assistant.name) {
   nameEl.textContent = assistant.name;
  } else if (aid) {
   nameEl.textContent = isLive ? 'Live Audit AI Receptionist' : 'VAPI Voice Assistant';
  } else {
   nameEl.textContent = `${envNames.assistant_id} not configured`;
  }
 }
 if (metaEl) {
  if (assistant) {
   const parts = [];
   if (assistant.model_name) parts.push(`Model: ${assistant.model_name}`);
   if (assistant.voice_provider || assistant.voice_id) {
    parts.push(`Voice: ${[assistant.voice_provider, assistant.voice_id].filter(Boolean).join('/')}`);
   }
   metaEl.textContent = parts.length ? parts.join(' • ') : 'Connected via VAPI API';
  } else if (conf.can_start_web_call) {
   metaEl.textContent = isLive
    ? 'Live Client Audit Web SDK ready (glennardtasico@gmail.com)'
    : 'Web SDK ready (Public Key + Assistant ID configured)';
  } else {
   metaEl.textContent = `Add ${envNames.public_key} & ${envNames.assistant_id} to .env`;
  }
 }

 if (startBtn && vapiCallsState.callStatus === 'idle') {
  startBtn.disabled = !conf.can_start_web_call;
 }
 if (helperEl && vapiCallsState.callStatus === 'idle') {
  if (!conf.can_start_web_call) {
   helperEl.textContent = `Set ${envNames.public_key} and ${envNames.assistant_id} in your server .env and restart GlennBot to enable live browser test calls.`;
  } else if (isLive) {
   helperEl.textContent = 'Test-calls your Live Client Audit AI Receptionist (Initial Discovery Interview → glennardtasico@gmail.com → Appointment v2.xlsx).';
  } else {
   helperEl.textContent = 'Uses your browser microphone to place a live WebRTC test call to your SYS-05 Demo VAPI Assistant.';
  }
 }
}

function _renderVapiSummaryKpis(metrics) {
 const m = metrics || {};
 const totalEl = document.getElementById('vapi-kpi-total');
 const completedEl = document.getElementById('vapi-kpi-completed');
 const avgDurEl = document.getElementById('vapi-kpi-avg-duration');
 const costEl = document.getElementById('vapi-kpi-cost');
 const navBadge = document.getElementById('calls-total-badge');

 if (totalEl) totalEl.textContent = m.total_calls !== undefined ? String(m.total_calls) : '--';
 if (completedEl) completedEl.textContent = m.completed_calls !== undefined ? String(m.completed_calls) : '--';
 if (avgDurEl) avgDurEl.textContent = m.total_calls ? _formatVapiDuration(m.avg_duration_seconds) : '--';
 if (costEl) costEl.textContent = m.total_cost !== undefined ? _formatVapiCost(m.total_cost) : '--';
 if (navBadge && typeof m.total_calls === 'number') {
  navBadge.textContent = String(m.total_calls);
 }
}

function _getFilteredVapiCalls() {
 const st = String(vapiCallsState.statusFilter || 'all').toLowerCase();
 const q = String(vapiCallsState.searchQuery || '').trim().toLowerCase();
 return (vapiCallsState.calls || []).filter(c => {
  const cSt = String(c.status || '').toLowerCase();
  const cEr = String(c.ended_reason || '').toLowerCase();
  const isFail = cSt === 'failed' || cEr.includes('error') || cEr.includes('failed') || cEr.includes('fault');
  if (st !== 'all') {
   if (st === 'failed' && !isFail) return false;
   if (st === 'in-progress' && !['in-progress', 'ringing', 'queued', 'forwarding'].includes(cSt)) return false;
   if (st !== 'failed' && st !== 'in-progress' && cSt !== st) return false;
  }
  if (q) {
   const hay = [
    c.id, c.type, c.status, c.ended_reason,
    c.customer_number, c.customer_name, c.assistant_name,
    c.summary, c.transcript_preview
   ].join(' ').toLowerCase();
   if (!hay.includes(q)) return false;
  }
  return true;
 });
}

function renderVapiCallsTable() {
 const tbody = document.getElementById('vapi-calls-tbody');
 if (!tbody) return;

 const filtered = _getFilteredVapiCalls();
 if (!filtered.length) {
  const hasAny = (vapiCallsState.calls || []).length > 0;
  const canCall = Boolean(vapiCallsState.config && vapiCallsState.config.configured && vapiCallsState.config.configured.can_start_web_call);
  tbody.innerHTML = `
   <tr>
    <td colspan="6" class="px-4 py-10 text-center">
     <div class="flex flex-col items-center justify-center gap-2 text-slate-400">
      <i class="fas fa-phone-slash text-xl text-slate-600"></i>
      <p class="text-xs font-semibold text-slate-300">${hasAny ? 'No call logs match your current filter.' : 'No VAPI call logs found yet.'}</p>
      <p class="text-[11px] text-slate-500 max-w-sm">${hasAny ? 'Try clearing the search box or switching status filter to All.' : 'Run a live browser test call from the panel on the left and your call will appear here automatically.'}</p>
      ${(!hasAny && canCall) ? '<button type="button" onclick="toggleVapiWebTestCall()" class="mt-1 px-3.5 py-1.5 rounded-lg bg-emerald-500 hover:bg-emerald-400 text-slate-950 text-xs font-extrabold cursor-pointer">Start First Test Call</button>' : ''}
     </div>
    </td>
   </tr>
  `;
  return;
 }

 tbody.innerHTML = filtered.map(c => {
  const isSelected = c.id && c.id === vapiCallsState.selectedCallId;
  const typeMeta = _formatVapiCallType(c.type);
  const callerText = c.customer_name || c.customer_number || (c.type === 'webCall' ? 'Web Browser Test' : 'Unknown Caller');
  const previewText = c.summary || c.transcript_preview || c.ended_reason || c.id;
  const recIcon = c.has_recording ? '<i class="fas fa-volume-up text-gb-cyan ml-1.5" title="Audio recording available"></i>' : '';
  const rowCls = isSelected
   ? 'bg-emerald-500/15 hover:bg-emerald-500/20'
   : 'hover:bg-slate-800/60';
  const safeIdAttr = _vapiEscape(c.id);
  return `
   <tr class="${rowCls} transition-colors cursor-pointer" onclick="selectVapiCallDetail('${safeIdAttr}')">
    <td class="px-3.5 py-2.5 font-mono tabular-nums text-[11px] text-slate-300 whitespace-nowrap">${_vapiEscape(_formatVapiTimestamp(c.started_at || c.created_at))}</td>
    <td class="px-3 py-2.5 whitespace-nowrap">
     <span class="inline-flex items-center gap-1.5 text-[11px] font-semibold ${typeMeta.cls}">
      <i class="fas ${typeMeta.icon} text-[10px]"></i>${_vapiEscape(typeMeta.label)}
     </span>
    </td>
    <td class="px-3 py-2.5 whitespace-nowrap">${_getVapiStatusBadgeHtml(c.status, c.ended_reason)}</td>
    <td class="px-3 py-2.5 text-right font-mono tabular-nums text-slate-200 whitespace-nowrap">${_vapiEscape(_formatVapiDuration(c.duration_seconds))}</td>
    <td class="px-3 py-2.5 text-right font-mono tabular-nums text-amber-300 whitespace-nowrap">${_vapiEscape(_formatVapiCost(c.cost))}</td>
    <td class="px-3.5 py-2.5 min-w-[200px] max-w-[340px]">
     <button type="button" onclick="event.stopPropagation(); selectVapiCallDetail('${safeIdAttr}')" class="text-left w-full group cursor-pointer focus:outline-none">
      <div class="font-semibold text-white group-hover:text-emerald-300 truncate flex items-center">
       <span class="truncate">${_vapiEscape(callerText)}</span>${recIcon}
      </div>
      <div class="text-[11px] text-slate-400 truncate mt-0.5">${_vapiEscape(previewText)}</div>
     </button>
    </td>
   </tr>
  `;
 }).join('');
}

function setVapiStatusFilter(statusKey) {
 vapiCallsState.statusFilter = statusKey || 'all';
 ['all', 'ended', 'in-progress', 'failed'].forEach(key => {
  const btn = document.getElementById(`vapi-filter-${key}`);
  if (!btn) return;
  const active = key === vapiCallsState.statusFilter;
  btn.setAttribute('aria-pressed', active ? 'true' : 'false');
  btn.classList.toggle('bg-emerald-500/20', active);
  btn.classList.toggle('border-emerald-400/50', active);
  btn.classList.toggle('text-emerald-200', active);
  btn.classList.toggle('font-bold', active);
  btn.classList.toggle('bg-slate-800/80', !active);
  btn.classList.toggle('border-slate-700', !active);
  btn.classList.toggle('text-slate-300', !active);
  btn.classList.toggle('font-semibold', !active);
 });
 renderVapiCallsTable();
}

function onVapiSearchInput(val) {
 vapiCallsState.searchQuery = String(val || '');
 renderVapiCallsTable();
}

async function selectVapiCallDetail(callId) {
 const cid = String(callId || '').trim();
 if (!cid) return;
 vapiCallsState.selectedCallId = cid;
 vapiCallsState.detailLoading = true;
 renderVapiCallsTable();

 const bodyEl = document.getElementById('vapi-detail-body');
 const chipEl = document.getElementById('vapi-detail-id-chip');
 const copyBtn = document.getElementById('vapi-copy-transcript-btn');
 if (chipEl) {
  chipEl.textContent = cid;
  chipEl.classList.remove('hidden');
 }
 if (copyBtn) copyBtn.classList.add('hidden');
 if (bodyEl) {
  bodyEl.innerHTML = '<div class="py-8 text-center text-slate-400"><i class="fas fa-circle-notch fa-spin mr-2 text-gb-cyan"></i>Loading call transcript &amp; recording...</div>';
 }

 try {
  const trackParam = encodeURIComponent(_getActiveVapiTrack());
  const resp = await fetch(`/api/vapi/calls/${encodeURIComponent(cid)}?track=${trackParam}`);
  const data = await resp.json();
  if (!resp.ok || data.status !== 'success' || !data.call) {
   throw new Error((data && data.message) || `HTTP ${resp.status}`);
  }
  vapiCallsState.selectedCallDetail = data.call;
  renderVapiCallDetail(data.call);
 } catch (err) {
  if (bodyEl) {
   bodyEl.innerHTML = `<div class="rounded-xl border border-rose-500/40 bg-rose-950/40 px-4 py-3 text-rose-200 text-xs">Failed to load call detail: ${_vapiEscape(err.message || String(err))}</div>`;
  }
 } finally {
  vapiCallsState.detailLoading = false;
 }
}

function renderVapiCallDetail(call) {
 const bodyEl = document.getElementById('vapi-detail-body');
 const copyBtn = document.getElementById('vapi-copy-transcript-btn');
 if (!bodyEl || !call) return;

 const hasTranscriptText = Boolean(call.transcript || (Array.isArray(call.messages) && call.messages.length));
 if (copyBtn) copyBtn.classList.toggle('hidden', !hasTranscriptText);

 const safeRecUrl = _vapiIsSafeHttpsUrl(call.stereo_recording_url)
  ? call.stereo_recording_url
  : (_vapiIsSafeHttpsUrl(call.recording_url) ? call.recording_url : '');

 const recordingHtml = safeRecUrl
  ? `
   <div class="rounded-xl bg-slate-900/80 border border-slate-800 px-3 py-2 flex flex-col sm:flex-row sm:items-center gap-2.5">
    <div class="flex items-center gap-2 text-xs font-bold text-gb-cyan shrink-0">
     <i class="fas fa-headphones"></i><span>Recording</span>
    </div>
    <audio controls preload="none" src="${_vapiEscape(safeRecUrl)}" class="flex-1 h-8 max-w-full"></audio>
    <a href="${_vapiEscape(safeRecUrl)}" target="_blank" rel="noopener noreferrer" class="px-2.5 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 border border-slate-700 text-[11px] font-semibold text-slate-200 inline-flex items-center gap-1 whitespace-nowrap shrink-0">
     <i class="fas fa-external-link-alt text-[10px]"></i><span>Open</span>
    </a>
   </div>
  `
  : '';

 const summaryHtml = call.summary
  ? `
   <div class="rounded-xl bg-slate-900/70 border border-slate-800 px-3 py-2">
    <div class="text-[10px] font-bold uppercase tracking-wider text-emerald-300 mb-0.5">AI Call Summary</div>
    <p class="text-xs text-slate-200 leading-relaxed">${_vapiEscape(call.summary)}</p>
   </div>
  `
  : '';

 const ext = (call && typeof call.extracted_data === 'object' && call.extracted_data) ? call.extracted_data : null;
 const hasExtracted = Boolean(
  ext && (ext.email || ext.phone || ext.caller_name || ext.intent || ext.email_warning || (call.structured_data && Object.keys(call.structured_data).length))
 );
 let extractedHtml = '';
 if (hasExtracted) {
  let emailBadge = '';
  if (ext.email) {
   if (ext.email_matched_known) {
    const srcLabel = ext.email_known_source ? `Matched ${ext.email_known_source}` : 'Verified';
    emailBadge = `<span class="px-1.5 py-0.5 rounded bg-emerald-500/15 border border-emerald-400/45 text-[10px] font-bold text-emerald-200 whitespace-nowrap">${_vapiEscape(srcLabel)}</span>`;
   } else if (ext.email_confirmed === true) {
    emailBadge = '<span class="px-1.5 py-0.5 rounded bg-emerald-500/15 border border-emerald-400/45 text-[10px] font-bold text-emerald-200 whitespace-nowrap">Confirmed</span>';
   } else if (ext.email_needs_verification) {
    emailBadge = '<span class="px-1.5 py-0.5 rounded bg-amber-500/15 border border-amber-400/45 text-[10px] font-bold text-amber-200 whitespace-nowrap">Check Spelling</span>';
   } else {
    emailBadge = '<span class="px-1.5 py-0.5 rounded bg-slate-800 border border-slate-700 text-[10px] font-semibold text-slate-300 whitespace-nowrap">Detected</span>';
   }
  }
  const correctedNote = ext.email_corrected_from
   ? `<div class="text-[10px] text-emerald-300/90 mt-1">Auto-corrected from STT: <code class="font-mono text-slate-400 line-through">${_vapiEscape(ext.email_corrected_from)}</code></div>`
   : '';
  const altEmails = Array.isArray(ext.email_candidates) && ext.email_candidates.length > 1
   ? `<div class="text-[10px] text-amber-200/90 mt-1 flex flex-wrap items-center gap-1"><span>Other emails heard:</span>${ext.email_candidates.slice(1).map(c => `<button type="button" onclick="selectVapiEmailCandidate('${_vapiEscape(c.email)}')" class="font-mono bg-slate-950 hover:bg-slate-800 px-1.5 py-0.5 rounded border border-slate-700 hover:border-gb-cyan text-slate-200 cursor-pointer" title="Use this email">${_vapiEscape(c.email)}</button>`).join('')}</div>`
   : '';
  const warningHtml = ext.email_warning
   ? `<div class="rounded-lg border border-amber-500/40 bg-amber-950/35 px-2.5 py-1.5 text-[11px] text-amber-200 flex items-start gap-2"><i class="fas fa-triangle-exclamation mt-0.5 text-amber-300 shrink-0"></i><span>${_vapiEscape(ext.email_warning)}</span></div>`
   : '';

  const fieldCards = [];
  if (ext.email || ext.mentions_email) {
   fieldCards.push(`
    <div class="rounded-lg bg-slate-950/90 border border-slate-800 px-2.5 py-1.5 min-w-0 sm:col-span-2">
     <div class="flex items-center justify-between gap-1.5 mb-1">
      <label for="vapi-extracted-email-input" class="text-[10px] uppercase tracking-wider text-slate-400 font-semibold">Normalized Email (Editable for n8n)</label>
      ${emailBadge}
     </div>
     <div class="flex items-center gap-1.5">
      <input id="vapi-extracted-email-input" type="email" value="${_vapiEscape(ext.email || '')}" oninput="onVapiExtractedEmailEdit(this.value)" placeholder="Type or verify email..."
       class="flex-1 min-w-0 px-2 py-1 rounded-md bg-slate-900 border border-slate-700 focus:border-gb-cyan text-xs font-mono font-bold text-gb-cyan focus:outline-none">
      <button type="button" onclick="copySelectedVapiEmail()" class="px-2 py-1 rounded-md bg-slate-800 hover:bg-slate-700 border border-slate-700 text-[10px] font-semibold text-slate-200 cursor-pointer shrink-0" title="Copy email">
       <i class="fas fa-copy"></i>
      </button>
     </div>
     ${correctedNote}
     ${altEmails}
    </div>
   `);
  }
  if (ext.phone) {
   fieldCards.push(`
    <div class="rounded-lg bg-slate-950/90 border border-slate-800 px-2.5 py-1.5 min-w-0">
     <div class="text-[10px] uppercase tracking-wider text-slate-400 font-semibold mb-0.5">Phone</div>
     <div class="text-xs font-mono font-bold text-white truncate">${_vapiEscape(ext.phone)}</div>
    </div>
   `);
  }
  if (ext.caller_name) {
   fieldCards.push(`
    <div class="rounded-lg bg-slate-950/90 border border-slate-800 px-2.5 py-1.5 min-w-0">
     <div class="text-[10px] uppercase tracking-wider text-slate-400 font-semibold mb-0.5">Caller Name</div>
     <div class="text-xs font-bold text-white truncate">${_vapiEscape(ext.caller_name)}</div>
    </div>
   `);
  }
  if (ext.intent) {
   fieldCards.push(`
    <div class="rounded-lg bg-slate-950/90 border border-slate-800 px-2.5 py-1.5 min-w-0">
     <div class="text-[10px] uppercase tracking-wider text-slate-400 font-semibold mb-0.5">Intent</div>
     <div class="text-xs font-semibold text-slate-200 truncate">${_vapiEscape(ext.intent)}</div>
    </div>
   `);
  }
  const sd = (call && typeof call.structured_data === 'object' && call.structured_data) ? call.structured_data : {};
  const interviewFields = [
   { key: 'company_business', label: 'Company / Business' },
   { key: 'current_bottleneck', label: 'Current Manual Bottleneck' },
   { key: 'current_tools_apps', label: 'Tools / Apps Used' },
   { key: 'automation_goal', label: 'Desired Automation Goal' },
   { key: 'interview_summary', label: 'Interview Summary', fullSpan: true },
  ];
  interviewFields.forEach(item => {
   const val = String(sd[item.key] || '').trim();
   if (!val) return;
   fieldCards.push(`
    <div class="rounded-lg bg-slate-950/90 border border-cyan-500/30 px-2.5 py-1.5 min-w-0 ${item.fullSpan ? 'sm:col-span-2' : ''}">
     <div class="text-[10px] uppercase tracking-wider text-gb-cyan font-semibold mb-0.5">${_vapiEscape(item.label)}</div>
     <div class="text-xs text-slate-100 leading-snug break-words">${_vapiEscape(val)}</div>
    </div>
   `);
  });

  extractedHtml = `
   <div id="vapi-extracted-automation-card" class="rounded-xl bg-slate-900/80 border border-emerald-500/30 px-3 py-2.5 space-y-2">
    <div class="flex flex-wrap items-center justify-between gap-2">
     <div class="flex items-center gap-1.5 text-[10px] font-bold uppercase tracking-wider text-emerald-300">
      <i class="fas fa-bolt"></i>
      <span>Automation-Ready Contact Data (n8n)</span>
     </div>
     <button type="button" id="vapi-copy-n8n-json-btn" onclick="copySelectedVapiAutomationJson()" class="px-2 py-0.5 rounded-md bg-slate-800 hover:bg-slate-700 border border-slate-700 text-[10px] font-bold text-slate-200 inline-flex items-center gap-1 cursor-pointer whitespace-nowrap">
      <i class="fas fa-code text-[9px] text-emerald-300"></i><span>Copy n8n JSON</span>
     </button>
    </div>
    ${warningHtml}
    ${fieldCards.length ? `<div class="grid grid-cols-1 sm:grid-cols-2 gap-2">${fieldCards.join('')}</div>` : ''}
   </div>
  `;
 }

 const breakdownEntries = Object.entries(call.cost_breakdown || {}).filter(([, v]) => typeof v === 'number' && v > 0);
 const breakdownHtml = breakdownEntries.length
  ? `<div class="flex flex-wrap gap-1.5">${breakdownEntries.map(([k, v]) => `<span class="px-2 py-0.5 rounded bg-slate-950 border border-slate-800 text-[10px] font-mono tabular-nums text-slate-300">${_vapiEscape(k)}: ${_vapiEscape(_formatVapiCost(v))}</span>`).join('')}</div>`
  : '';

 let messagesHtml = '';
 const msgs = Array.isArray(call.messages) ? call.messages : [];
 if (msgs.length) {
  messagesHtml = `
   <div class="space-y-1.5">
    <div class="text-[10px] font-bold uppercase tracking-wider text-slate-400">Conversation Transcript (${msgs.length} turns)</div>
    <div class="space-y-1.5">
     ${msgs.map(m => {
      const isAssistant = m.role === 'assistant';
      const label = isAssistant ? 'VAPI Agent' : (m.role === 'user' ? 'Caller' : 'Transcript');
      const offset = (m.seconds_from_start !== null && m.seconds_from_start !== undefined)
       ? `<span class="text-[10px] font-mono tabular-nums text-slate-500">${_vapiEscape(_formatVapiDuration(m.seconds_from_start))}</span>`
       : '';
      const boxCls = isAssistant
       ? 'bg-emerald-950/35 border-emerald-500/30 text-slate-100'
       : 'bg-slate-900/90 border-slate-700/80 text-slate-100';
      const labelCls = isAssistant ? 'text-emerald-300' : 'text-gb-cyan';
      return `
       <div class="rounded-xl border px-3 py-1.5 ${boxCls}">
        <div class="flex items-center justify-between gap-2 mb-0.5">
         <span class="text-[10px] font-extrabold uppercase tracking-wider ${labelCls}">${_vapiEscape(label)}</span>
         ${offset}
        </div>
        <div class="text-xs leading-relaxed whitespace-pre-wrap break-words">${_vapiEscape(m.message)}</div>
       </div>
      `;
     }).join('')}
    </div>
   </div>
  `;
 } else if (call.transcript) {
  messagesHtml = `
   <div class="space-y-1.5">
    <div class="text-[10px] font-bold uppercase tracking-wider text-slate-400">Transcript</div>
    <pre class="rounded-xl bg-slate-950 border border-slate-800 p-3 text-xs text-slate-200 whitespace-pre-wrap font-sans leading-relaxed">${_vapiEscape(call.transcript)}</pre>
   </div>
  `;
 } else {
  messagesHtml = '<div class="rounded-xl bg-slate-950/70 border border-slate-800 p-3 text-slate-400 text-xs">No transcript recorded for this call.</div>';
 }

 bodyEl.innerHTML = `
  <div class="space-y-2.5">
   <div class="grid grid-cols-2 sm:grid-cols-4 gap-2">
    <div class="rounded-lg bg-slate-950/80 border border-slate-800 px-2.5 py-1.5 flex items-center justify-between gap-2">
     <span class="text-[10px] text-slate-400 uppercase font-semibold">Status</span>
     ${_getVapiStatusBadgeHtml(call.status, call.ended_reason)}
    </div>
    <div class="rounded-lg bg-slate-950/80 border border-slate-800 px-2.5 py-1.5 flex items-center justify-between gap-2">
     <span class="text-[10px] text-slate-400 uppercase font-semibold">Duration</span>
     <span class="text-xs font-bold font-mono tabular-nums text-white">${_vapiEscape(_formatVapiDuration(call.duration_seconds))}</span>
    </div>
    <div class="rounded-lg bg-slate-950/80 border border-slate-800 px-2.5 py-1.5 flex items-center justify-between gap-2">
     <span class="text-[10px] text-slate-400 uppercase font-semibold">Cost</span>
     <span class="text-xs font-bold font-mono tabular-nums text-amber-300">${_vapiEscape(_formatVapiCost(call.cost))}</span>
    </div>
    <div class="rounded-lg bg-slate-950/80 border border-slate-800 px-2.5 py-1.5 flex items-center justify-between gap-2 min-w-0">
     <span class="text-[10px] text-slate-400 uppercase font-semibold shrink-0">Ended</span>
     <span class="text-[11px] font-mono text-slate-200 truncate" title="${_vapiEscape(call.ended_reason || '--')}">${_vapiEscape(call.ended_reason || '--')}</span>
    </div>
   </div>
   ${breakdownHtml}
   ${recordingHtml}
   ${extractedHtml}
   ${summaryHtml}
   ${messagesHtml}
  </div>
 `;
}

function onVapiExtractedEmailEdit(val) {
 if (vapiCallsState.selectedCallDetail && vapiCallsState.selectedCallDetail.extracted_data) {
  vapiCallsState.selectedCallDetail.extracted_data.email = String(val || '').trim();
 }
}

function selectVapiEmailCandidate(emailVal) {
 const clean = String(emailVal || '').trim();
 if (!clean) return;
 const inputEl = document.getElementById('vapi-extracted-email-input');
 if (inputEl) inputEl.value = clean;
 onVapiExtractedEmailEdit(clean);
 if (typeof showToast === 'function') showToast(`Selected email: ${clean}`);
}

function copySelectedVapiEmail() {
 const inputEl = document.getElementById('vapi-extracted-email-input');
 const ext = vapiCallsState.selectedCallDetail && vapiCallsState.selectedCallDetail.extracted_data;
 const email = String((inputEl && inputEl.value) || (ext && ext.email) || '').trim();
 if (!email) return;
 navigator.clipboard.writeText(email).then(() => {
  if (typeof showToast === 'function') showToast(`Copied email: ${email}`);
 }).catch(() => {});
}

function copySelectedVapiAutomationJson() {
 const detail = vapiCallsState.selectedCallDetail;
 if (!detail) return;
 const ext = detail.extracted_data || {};
 const inputEl = document.getElementById('vapi-extracted-email-input');
 const emailVal = String((inputEl && inputEl.value) || ext.email || '').trim();
 const payload = {
  call_id: detail.id || '',
  started_at: detail.started_at || '',
  caller_name: ext.caller_name || '',
  email: emailVal,
  email_confirmed: ext.email_confirmed,
  email_needs_verification: Boolean(ext.email_needs_verification),
  phone: ext.phone || '',
  intent: ext.intent || '',
  summary: detail.summary || '',
  structured_data: detail.structured_data || null,
 };
 navigator.clipboard.writeText(JSON.stringify(payload, null, 2)).then(() => {
  if (typeof showToast === 'function') showToast('Copied n8n-ready JSON to clipboard.');
 }).catch(() => {});
}

function copySelectedVapiTranscript() {
 const detail = vapiCallsState.selectedCallDetail;
 if (!detail) return;
 let text = String(detail.transcript || '').trim();
 if (!text && Array.isArray(detail.messages) && detail.messages.length) {
  text = detail.messages.map(m => `${m.role === 'assistant' ? 'VAPI Agent' : 'Caller'}: ${m.message}`).join('\n');
 }
 if (!text) return;
 navigator.clipboard.writeText(text).then(() => {
  if (typeof showToast === 'function') showToast('Transcript copied to clipboard.');
 }).catch(() => {});
}

function copyVapiAssistantId() {
 const aid = String((vapiCallsState.config && vapiCallsState.config.assistant_id) || '').trim();
 if (!aid) return;
 navigator.clipboard.writeText(aid).then(() => {
  if (typeof showToast === 'function') showToast('VAPI Assistant ID copied.');
 }).catch(() => {});
}

async function refreshVapiCallsHub(forceRefresh = false) {
 if (vapiCallsState.loading && !forceRefresh) return;
 vapiCallsState.loading = true;

 const icon = document.getElementById('vapi-refresh-icon');
 if (icon) icon.classList.add('fa-spin');
 const _vapiTbody = document.getElementById('vapi-calls-tbody');
 if (_vapiTbody && (!Array.isArray(vapiCallsState.calls) || vapiCallsState.calls.length === 0) && window.GlennBotSkeleton) {
  _vapiTbody.innerHTML = window.GlennBotSkeleton.tableRows(6, 6, true);
 }

 const limitSel = document.getElementById('vapi-limit-select');
 const limitVal = limitSel ? parseInt(limitSel.value, 10) || 50 : 50;

 const track = _getActiveVapiTrack();
 const trackParam = encodeURIComponent(track);
 try {
  const [cfgRes, callsRes] = await Promise.all([
   fetch(`/api/vapi/config?track=${trackParam}${forceRefresh ? '&refresh=true' : ''}`),
   fetch(`/api/vapi/calls?track=${trackParam}&limit=${encodeURIComponent(limitVal)}`),
  ]);

  const cfgData = await cfgRes.json();
  const callsData = await callsRes.json();

  if (cfgRes.ok && cfgData.status === 'success') {
   vapiCallsState.config = cfgData;
   _renderVapiAssistantCard(cfgData);
  }

  const missingKeys = [];
  const conf = (cfgData && cfgData.configured) || {};
  const envNames = (cfgData && cfgData.env_names) || {
   private_key: 'VAPI_PRIVATE_KEY',
   public_key: 'VAPI_PUBLIC_KEY',
   assistant_id: 'VAPI_ASSISTANT_ID',
  };
  if (!conf.has_private_key) missingKeys.push(envNames.private_key);
  if (!conf.has_public_key) missingKeys.push(envNames.public_key);
  if (!conf.has_assistant_id) missingKeys.push(envNames.assistant_id);

  const missingDedicated = [];
  if (track === 'live_audit' && !missingKeys.length && !conf.dedicated_credentials) {
   if (!conf.dedicated_private_key) missingDedicated.push('VAPI_LIVE_AUDIT_PRIVATE_KEY');
   if (!conf.dedicated_public_key) missingDedicated.push('VAPI_LIVE_AUDIT_PUBLIC_KEY');
   if (!conf.dedicated_assistant_id) missingDedicated.push('VAPI_LIVE_AUDIT_ASSISTANT_ID');
  }

  if (missingKeys.length) {
   _setVapiStatusBanner(
    `Missing server environment variable(s): <code class="font-mono text-amber-100">${_vapiEscape(missingKeys.join(', '))}</code>. Add them to your Hetzner <code class="font-mono text-amber-100">.env</code> and restart GlennBot to unlock full VAPI logs and live browser test calls.`,
    'amber'
   );
  } else if (missingDedicated.length) {
   _setVapiStatusBanner(
    `Live Client Audit is currently falling back to SYS-05 keys. Set dedicated <code class="font-mono text-amber-100">${_vapiEscape(missingDedicated.join(', '))}</code> in your Hetzner <code class="font-mono text-amber-100">.env</code> and restart GlennBot for full account separation.`,
    'amber'
   );
  } else if (!callsRes.ok || callsData.status === 'error') {
   _setVapiStatusBanner(_vapiEscape((callsData && callsData.message) || `VAPI API error (HTTP ${callsRes.status}).`), 'rose');
  } else {
   _setVapiStatusBanner('');
  }

  vapiCallsState.calls = Array.isArray(callsData.calls) ? callsData.calls : [];
  _renderVapiSummaryKpis(callsData.summary_metrics || {});
  const _wasVapiSkel = window.GlennBotSkeleton && window.GlennBotSkeleton.hasSkeleton(_vapiTbody);
  renderVapiCallsTable();
  if (_wasVapiSkel && window.GlennBotSkeleton) window.GlennBotSkeleton.markHandoff(_vapiTbody);

  if (vapiCallsState.selectedCallId) {
   const stillExists = vapiCallsState.calls.some(c => c.id === vapiCallsState.selectedCallId);
   if (stillExists && forceRefresh) {
    selectVapiCallDetail(vapiCallsState.selectedCallId);
   }
  } else if (vapiCallsState.calls.length > 0 && !vapiCallsState.selectedCallDetail) {
   selectVapiCallDetail(vapiCallsState.calls[0].id);
  }
 } catch (err) {
  _setVapiStatusBanner(`Unable to load VAPI hub: ${_vapiEscape(err.message || String(err))}`, 'rose');
 } finally {
  vapiCallsState.loading = false;
  if (icon) icon.classList.remove('fa-spin');
 }
}

function initCallsHubView() {
 switchCallsProviderTab(vapiCallsState.activeProvider || 'vapi');
 _renderVapiTrackUiState();
 switchVapiWorkspaceSubtab(vapiCallsState.activeSubtab || 'logs');
 if (!vapiCallsState.initialized) {
  vapiCallsState.initialized = true;
  refreshVapiCallsHub(true);
 } else {
  refreshVapiCallsHub(false);
 }
}

// ============================================================================
// LIVE VAPI BROWSER TEST CALL ENGINE (@vapi-ai/web dynamic ESM import)
// ============================================================================

async function _loadVapiWebSdkCtor() {
 if (vapiCallsState.sdkModuleCtor) return vapiCallsState.sdkModuleCtor;
 const cdnUrls = [
  'https://esm.sh/@vapi-ai/web',
  'https://cdn.jsdelivr.net/npm/@vapi-ai/web/+esm',
 ];
 let lastErr = null;
 for (const url of cdnUrls) {
  try {
   const mod = await import(/* @vite-ignore */ url);
   const ctor = mod && (mod.default || mod.Vapi || (mod.default && mod.default.default));
   if (typeof ctor === 'function') {
    vapiCallsState.sdkModuleCtor = ctor;
    return ctor;
   }
  } catch (err) {
   lastErr = err;
  }
 }
 throw new Error(`Could not load VAPI Web SDK (${lastErr ? lastErr.message : 'network error'}).`);
}

function _setVapiVolumeBars(level) {
 const bars = document.querySelectorAll('#vapi-volume-meter .vapi-vol-bar');
 if (!bars.length) return;
 const clamped = Math.max(0, Math.min(1, Number(level) || 0));
 const weights = [0.55, 0.85, 1.0, 0.85, 0.55];
 bars.forEach((bar, idx) => {
  const pct = clamped <= 0.01 ? 20 : Math.min(100, Math.max(20, Math.round(20 + clamped * 80 * weights[idx])));
  bar.style.height = `${pct}%`;
 });
}

function _updateVapiCallControlsUI() {
 const st = vapiCallsState.callStatus;
 const badge = document.getElementById('vapi-call-state-badge');
 const startBtn = document.getElementById('vapi-call-start-btn');
 const startIcon = document.getElementById('vapi-call-start-icon');
 const startLabel = document.getElementById('vapi-call-start-label');
 const muteBtn = document.getElementById('vapi-call-mute-btn');
 const muteIcon = document.getElementById('vapi-call-mute-icon');
 const muteLabel = document.getElementById('vapi-call-mute-label');
 const helperEl = document.getElementById('vapi-call-helper-text');
 const canCall = Boolean(vapiCallsState.config && vapiCallsState.config.configured && vapiCallsState.config.configured.can_start_web_call);

 if (badge) {
  if (st === 'active') {
   badge.className = 'px-2.5 py-0.5 rounded-md text-[10px] font-bold uppercase tracking-wider bg-emerald-500/20 text-emerald-300 border border-emerald-400/50 whitespace-nowrap shrink-0';
   badge.textContent = vapiCallsState.isMuted ? 'Muted' : (vapiCallsState.isAgentSpeaking ? 'Agent Speaking' : 'Live Call');
  } else if (st === 'connecting') {
   badge.className = 'px-2.5 py-0.5 rounded-md text-[10px] font-bold uppercase tracking-wider bg-amber-500/20 text-amber-300 border border-amber-400/50 whitespace-nowrap shrink-0';
   badge.textContent = 'Connecting';
  } else if (st === 'error') {
   badge.className = 'px-2.5 py-0.5 rounded-md text-[10px] font-bold uppercase tracking-wider bg-rose-500/20 text-rose-300 border border-rose-500/50 whitespace-nowrap shrink-0';
   badge.textContent = 'Error';
  } else if (st === 'ended') {
   badge.className = 'px-2.5 py-0.5 rounded-md text-[10px] font-bold uppercase tracking-wider bg-slate-800 text-slate-300 border border-slate-700 whitespace-nowrap shrink-0';
   badge.textContent = 'Ended';
  } else {
   badge.className = 'px-2.5 py-0.5 rounded-md text-[10px] font-bold uppercase tracking-wider bg-slate-800 text-slate-300 border border-slate-700 whitespace-nowrap shrink-0';
   badge.textContent = 'Idle';
  }
 }

 if (startBtn && startIcon && startLabel) {
  const isLiveOrConnecting = st === 'active' || st === 'connecting';
  startBtn.disabled = !isLiveOrConnecting && !canCall;
  startBtn.classList.toggle('bg-emerald-500', !isLiveOrConnecting);
  startBtn.classList.toggle('hover:bg-emerald-400', !isLiveOrConnecting);
  startBtn.classList.toggle('text-slate-950', !isLiveOrConnecting);
  startBtn.classList.toggle('bg-rose-600', isLiveOrConnecting);
  startBtn.classList.toggle('hover:bg-rose-500', isLiveOrConnecting);
  startBtn.classList.toggle('text-white', isLiveOrConnecting);

  if (st === 'connecting') {
   startIcon.className = 'fas fa-circle-notch fa-spin';
   startLabel.textContent = 'Connecting... (Cancel)';
  } else if (st === 'active') {
   startIcon.className = 'fas fa-phone-slash';
   startLabel.textContent = 'End Call';
  } else {
   startIcon.className = 'fas fa-phone';
   startLabel.textContent = 'Call VAPI Agent';
  }
 }

 if (muteBtn && muteIcon && muteLabel) {
  muteBtn.disabled = st !== 'active';
  muteBtn.classList.toggle('bg-amber-500/20', st === 'active' && vapiCallsState.isMuted);
  muteBtn.classList.toggle('border-amber-400/50', st === 'active' && vapiCallsState.isMuted);
  muteBtn.classList.toggle('text-amber-200', st === 'active' && vapiCallsState.isMuted);
  muteIcon.className = vapiCallsState.isMuted ? 'fas fa-microphone-slash' : 'fas fa-microphone';
  muteLabel.textContent = vapiCallsState.isMuted ? 'Unmute' : 'Mute';
 }

 if (helperEl) {
  if (st === 'connecting') {
   helperEl.textContent = 'Requesting microphone access and connecting to your VAPI Assistant...';
  } else if (st === 'active') {
   helperEl.textContent = vapiCallsState.isMuted
    ? 'Microphone muted. Click Unmute to resume talking.'
    : 'Call is live! Speak naturally into your microphone.';
  } else if (st === 'ended') {
   helperEl.textContent = 'Test call ended. Syncing latest entry into VAPI Call Logs...';
  }
 }
}

function _startVapiCallTimer() {
 _stopVapiCallTimer();
 vapiCallsState.callStartTs = Date.now();
 const timerEl = document.getElementById('vapi-call-timer');
 if (timerEl) timerEl.textContent = '00:00';
 vapiCallsState.timerInterval = setInterval(() => {
  const secs = Math.floor((Date.now() - vapiCallsState.callStartTs) / 1000);
  const el = document.getElementById('vapi-call-timer');
  if (el) el.textContent = _formatVapiDuration(secs);
 }, 500);
}

function _stopVapiCallTimer() {
 if (vapiCallsState.timerInterval) {
  clearInterval(vapiCallsState.timerInterval);
  vapiCallsState.timerInterval = null;
 }
}

function _renderVapiLiveTranscript() {
 const container = document.getElementById('vapi-live-transcript');
 if (!container) return;
 const items = vapiCallsState.liveTranscript || [];
 if (!items.length) {
  container.innerHTML = `
   <div class="h-full flex flex-col items-center justify-center text-center text-slate-500 py-4 px-2">
    <i class="fas fa-microphone-lines text-lg text-slate-600 mb-2"></i>
    <p class="text-xs text-slate-400 font-medium">No active test call yet</p>
    <p class="text-[11px] text-slate-500 mt-0.5">Click <strong class="text-slate-300">Call VAPI Agent</strong> to talk live and stream the transcript here.</p>
   </div>
  `;
  return;
 }

 container.innerHTML = items.map(item => {
  const isAgent = item.role === 'assistant';
  const boxCls = isAgent
   ? 'bg-emerald-950/40 border-emerald-500/35 text-slate-100'
   : 'bg-slate-900 border-slate-700 text-slate-100';
  const roleCls = isAgent ? 'text-emerald-300' : 'text-gb-cyan';
  const roleLabel = isAgent ? 'VAPI Agent' : 'You';
  const partialTag = item.isFinal ? '' : ' <span class="text-[9px] text-slate-500 italic">(listening...)</span>';
  return `
   <div class="rounded-lg border px-2.5 py-1.5 ${boxCls}">
    <div class="text-[10px] font-bold uppercase tracking-wider ${roleCls}">${roleLabel}${partialTag}</div>
    <div class="text-xs leading-snug mt-0.5 break-words">${_vapiEscape(item.text)}</div>
   </div>
  `;
 }).join('');
 container.scrollTop = container.scrollHeight;
}

function _appendVapiLiveTranscript(role, text, isFinal) {
 const clean = String(text || '').trim();
 if (!clean) return;
 const speaker = role === 'assistant' ? 'assistant' : 'user';
 const list = vapiCallsState.liveTranscript;
 const last = list[list.length - 1];
 if (last && last.role === speaker && !last.isFinal) {
  last.text = clean;
  last.isFinal = Boolean(isFinal);
 } else {
  list.push({ role: speaker, text: clean, isFinal: Boolean(isFinal), ts: Date.now() });
 }
 _renderVapiLiveTranscript();
}

function clearVapiLiveTranscript() {
 vapiCallsState.liveTranscript = [];
 _renderVapiLiveTranscript();
}

function _cleanupVapiClientListeners() {
 if (vapiCallsState.vapiClient) {
  try {
   if (typeof vapiCallsState.vapiClient.removeAllListeners === 'function') {
    vapiCallsState.vapiClient.removeAllListeners();
   }
  } catch (_) {}
  vapiCallsState.vapiClient = null;
 }
}

async function toggleVapiWebTestCall() {
 if (vapiCallsState.callStatus === 'active' || vapiCallsState.callStatus === 'connecting') {
  stopVapiWebTestCall();
  return;
 }

 const cfg = vapiCallsState.config;
 const conf = (cfg && cfg.configured) || {};
 if (!conf.can_start_web_call || !cfg.public_key || !cfg.assistant_id) {
  if (typeof showToast === 'function') {
   showToast('Configure VAPI_PUBLIC_KEY and VAPI_ASSISTANT_ID in your .env first.');
  }
  return;
 }

 vapiCallsState.callStatus = 'connecting';
 vapiCallsState.isMuted = false;
 vapiCallsState.isAgentSpeaking = false;
 vapiCallsState.liveTranscript = [];
 _renderVapiLiveTranscript();
 _updateVapiCallControlsUI();

 try {
  const VapiCtor = await _loadVapiWebSdkCtor();
  _cleanupVapiClientListeners();
  const client = new VapiCtor(cfg.public_key);
  vapiCallsState.vapiClient = client;

  client.on('call-start', () => {
   vapiCallsState.callStatus = 'active';
   _startVapiCallTimer();
   _updateVapiCallControlsUI();
   if (typeof showToast === 'function') showToast('Connected to VAPI Voice Agent.');
  });

  client.on('call-end', () => {
   vapiCallsState.callStatus = 'ended';
   vapiCallsState.isMuted = false;
   vapiCallsState.isAgentSpeaking = false;
   _stopVapiCallTimer();
   _setVapiVolumeBars(0);
   _updateVapiCallControlsUI();
   _cleanupVapiClientListeners();
   setTimeout(() => {
    if (vapiCallsState.callStatus === 'ended') {
     vapiCallsState.callStatus = 'idle';
     _updateVapiCallControlsUI();
    }
    refreshVapiCallsHub(true);
   }, 2500);
  });

  client.on('speech-start', () => {
   vapiCallsState.isAgentSpeaking = true;
   _updateVapiCallControlsUI();
  });

  client.on('speech-end', () => {
   vapiCallsState.isAgentSpeaking = false;
   _updateVapiCallControlsUI();
  });

  client.on('volume-level', (level) => {
   _setVapiVolumeBars(level);
  });

  client.on('message', (msg) => {
   if (!msg || typeof msg !== 'object') return;
   if (msg.type === 'transcript' && msg.transcript) {
    _appendVapiLiveTranscript(msg.role, msg.transcript, msg.transcriptType === 'final');
   }
  });

  client.on('error', (err) => {
   const errMsg = (err && (err.message || err.errorMsg || (err.error && err.error.message))) || 'VAPI call error occurred.';
   vapiCallsState.callStatus = 'error';
   _stopVapiCallTimer();
   _setVapiVolumeBars(0);
   _updateVapiCallControlsUI();
   const helperEl = document.getElementById('vapi-call-helper-text');
   if (helperEl) helperEl.textContent = `Call failed: ${errMsg}`;
   if (typeof showToast === 'function') showToast(`VAPI Call Error: ${errMsg}`);
  });

  await client.start(cfg.assistant_id);
 } catch (err) {
  const errMsg = (err && err.message) ? err.message : String(err);
  vapiCallsState.callStatus = 'error';
  _stopVapiCallTimer();
  _setVapiVolumeBars(0);
  _cleanupVapiClientListeners();
  _updateVapiCallControlsUI();
  const helperEl = document.getElementById('vapi-call-helper-text');
  if (helperEl) helperEl.textContent = `Unable to start call: ${errMsg}`;
  if (typeof showToast === 'function') showToast(`VAPI Call Error: ${errMsg}`);
 }
}

function stopVapiWebTestCall() {
 _stopVapiCallTimer();
 _setVapiVolumeBars(0);
 if (vapiCallsState.vapiClient) {
  try {
   vapiCallsState.vapiClient.stop();
  } catch (_) {}
 }
 vapiCallsState.callStatus = 'ended';
 vapiCallsState.isMuted = false;
 vapiCallsState.isAgentSpeaking = false;
 _updateVapiCallControlsUI();
 _cleanupVapiClientListeners();
 setTimeout(() => {
  if (vapiCallsState.callStatus === 'ended') {
   vapiCallsState.callStatus = 'idle';
   _updateVapiCallControlsUI();
  }
  refreshVapiCallsHub(true);
 }, 2000);
}

function toggleVapiCallMute() {
 if (vapiCallsState.callStatus !== 'active' || !vapiCallsState.vapiClient) return;
 const nextMuted = !vapiCallsState.isMuted;
 try {
  vapiCallsState.vapiClient.setMuted(nextMuted);
  vapiCallsState.isMuted = nextMuted;
  _updateVapiCallControlsUI();
 } catch (_) {}
}

// ============================================================================
// VAPI ASSISTANT SYSTEM PROMPT EDITOR & 1-CLICK SCRIPT.XLSX HYBRID SYNC
// ============================================================================

function switchVapiWorkspaceSubtab(subtabKey) {
 const key = String(subtabKey || 'logs').trim().toLowerCase() === 'prompt' ? 'prompt' : 'logs';
 vapiCallsState.activeSubtab = key;

 const tabs = [
  { key: 'logs', btn: document.getElementById('vapi-subtab-logs'), panel: document.getElementById('vapi-subpanel-logs') },
  { key: 'prompt', btn: document.getElementById('vapi-subtab-prompt'), panel: document.getElementById('vapi-subpanel-prompt') },
 ];

 tabs.forEach(item => {
  const active = item.key === key;
  if (item.btn) {
   item.btn.setAttribute('aria-selected', active ? 'true' : 'false');
   item.btn.classList.toggle('bg-emerald-500/20', active);
   item.btn.classList.toggle('border-emerald-400/50', active);
   item.btn.classList.toggle('text-emerald-200', active);
   item.btn.classList.toggle('font-bold', active);
   item.btn.classList.toggle('border-transparent', !active);
   item.btn.classList.toggle('text-slate-400', !active);
   item.btn.classList.toggle('font-semibold', !active);
  }
  if (item.panel) {
   item.panel.classList.toggle('hidden', !active);
  }
 });

 if (key === 'prompt' && !vapiCallsState.promptLoaded && !vapiCallsState.promptLoading) {
  loadVapiAssistantPrompt(false);
 }
}

function _setVapiPromptStatusMessage(msg, tone = 'slate') {
 const el = document.getElementById('vapi-prompt-save-status');
 if (!el) return;
 el.textContent = String(msg || '');
 el.classList.remove('text-slate-400', 'text-emerald-300', 'text-amber-300', 'text-rose-300');
 if (tone === 'emerald') el.classList.add('text-emerald-300');
 else if (tone === 'amber') el.classList.add('text-amber-300');
 else if (tone === 'rose') el.classList.add('text-rose-300');
 else el.classList.add('text-slate-400');
}

function _isVapiPromptDirty() {
 const fmEl = document.getElementById('vapi-prompt-first-message');
 const spEl = document.getElementById('vapi-prompt-system');
 const leadToggle = document.getElementById('vapi-prompt-lead-json-toggle');
 const calToolsToggle = document.getElementById('vapi-prompt-calendar-tools-toggle');
 if (!fmEl || !spEl) return false;
 const leadDirty = leadToggle
  ? Boolean(leadToggle.checked) !== Boolean(vapiCallsState.promptOriginal.lead_structured_data_enabled)
  : false;
 const calToolsDirty = calToolsToggle
  ? Boolean(calToolsToggle.checked) !== Boolean(vapiCallsState.promptOriginal.calendar_booking_tools_enabled)
  : false;
 return (
  fmEl.value !== (vapiCallsState.promptOriginal.first_message || '') ||
  spEl.value !== (vapiCallsState.promptOriginal.system_prompt || '') ||
  leadDirty ||
  calToolsDirty
 );
}

function onVapiPromptEditorInput() {
 const fmEl = document.getElementById('vapi-prompt-first-message');
 const spEl = document.getElementById('vapi-prompt-system');
 const fmCountEl = document.getElementById('vapi-first-msg-count');
 const spCountEl = document.getElementById('vapi-prompt-char-count');
 const dirtyBadge = document.getElementById('vapi-prompt-dirty-badge');
 const dirtyDot = document.getElementById('vapi-subtab-dirty-dot');
 const revertBtn = document.getElementById('vapi-prompt-revert-btn');

 const fmLen = fmEl ? fmEl.value.length : 0;
 const spLen = spEl ? spEl.value.length : 0;
 const overLimit = spLen > 60000 || fmLen > 1000;

 if (fmCountEl) {
  fmCountEl.textContent = `${fmLen.toLocaleString()} / 1,000`;
  fmCountEl.classList.toggle('text-rose-400', fmLen > 1000);
  fmCountEl.classList.toggle('text-slate-500', fmLen <= 1000);
 }
 if (spCountEl) {
  spCountEl.textContent = `${spLen.toLocaleString()} / 60,000 chars`;
  spCountEl.classList.toggle('text-rose-400', spLen > 60000);
  spCountEl.classList.toggle('text-slate-400', spLen <= 60000);
 }

 const dirty = _isVapiPromptDirty();
 if (dirtyBadge) dirtyBadge.classList.toggle('hidden', !dirty);
 if (dirtyDot) dirtyDot.classList.toggle('hidden', !dirty);
 if (revertBtn) revertBtn.disabled = !dirty || vapiCallsState.promptSaving;

 const saveBtn = document.getElementById('vapi-prompt-save-btn');
 if (saveBtn && !vapiCallsState.promptSaving) {
  saveBtn.disabled = overLimit;
 }
}

function revertVapiPromptChanges() {
 const fmEl = document.getElementById('vapi-prompt-first-message');
 const spEl = document.getElementById('vapi-prompt-system');
 const leadToggle = document.getElementById('vapi-prompt-lead-json-toggle');
 const calToolsToggle = document.getElementById('vapi-prompt-calendar-tools-toggle');
 if (fmEl) fmEl.value = vapiCallsState.promptOriginal.first_message || '';
 if (spEl) spEl.value = vapiCallsState.promptOriginal.system_prompt || '';
 if (leadToggle) leadToggle.checked = Boolean(vapiCallsState.promptOriginal.lead_structured_data_enabled);
 if (calToolsToggle) calToolsToggle.checked = Boolean(vapiCallsState.promptOriginal.calendar_booking_tools_enabled);
 onVapiPromptEditorInput();
 _setVapiPromptStatusMessage('Reverted unsaved changes.', 'slate');
}

function _mergeScriptBlockIntoPromptText(existingPrompt, knowledgeBlock, templatePrompt, mode = 'merge') {
 if (String(mode || 'merge').toLowerCase() === 'template') {
  return String(templatePrompt || knowledgeBlock || '').trim();
 }
 const base = String(existingPrompt || '').trim();
 if (!base) {
  return String(templatePrompt || knowledgeBlock || '').trim();
 }
 const startMarker = vapiCallsState.markerStart || '--- SCRIPT.XLSX KNOWLEDGE BASE START ---';
 const endMarker = vapiCallsState.markerEnd || '--- SCRIPT.XLSX KNOWLEDGE BASE END ---';
 const startIdx = base.indexOf(startMarker);
 const endIdx = base.indexOf(endMarker);
 if (startIdx !== -1 && endIdx !== -1 && endIdx >= startIdx) {
  const before = base.slice(0, startIdx).trimEnd();
  const after = base.slice(endIdx + endMarker.length).trimStart();
  return [before, knowledgeBlock, after].filter(Boolean).join('\n\n');
 }
 return `${base}\n\n${knowledgeBlock}`.trim();
}

async function loadVapiAssistantPrompt(forceReload = false) {
 if (vapiCallsState.promptLoading && !forceReload) return;
 vapiCallsState.promptLoading = true;

 const reloadIcon = document.getElementById('vapi-prompt-reload-icon');
 const fmEl = document.getElementById('vapi-prompt-first-message');
 const spEl = document.getElementById('vapi-prompt-system');
 const modelChip = document.getElementById('vapi-prompt-model-chip');
 const rowsMeta = document.getElementById('vapi-script-rows-meta');
 const saveBtn = document.getElementById('vapi-prompt-save-btn');

 if (reloadIcon) reloadIcon.classList.add('fa-spin');
 _setVapiPromptStatusMessage('Loading live prompt from VAPI...', 'slate');

 try {
  const track = _getActiveVapiTrack();
  const resp = await fetch(`/api/vapi/assistant?track=${encodeURIComponent(track)}`);
  const data = await resp.json();

  if (data.status === 'unconfigured') {
   vapiCallsState.promptLoaded = true;
   _setVapiPromptStatusMessage(data.message || 'Configure VAPI credentials in .env first.', 'amber');
   if (saveBtn) saveBtn.disabled = true;
   return;
  }

  if (!resp.ok || data.status !== 'success' || !data.assistant) {
   throw new Error((data && data.message) || `HTTP ${resp.status}`);
  }

  const asst = data.assistant;
  if (data.marker_start) vapiCallsState.markerStart = data.marker_start;
  if (data.marker_end) vapiCallsState.markerEnd = data.marker_end;
  if (typeof data.script_rows_count === 'number') {
   vapiCallsState.scriptRowsCount = data.script_rows_count;
  }

  vapiCallsState.promptOriginal = {
   first_message: String(asst.first_message || ''),
   system_prompt: String(asst.system_prompt || ''),
   name: String(asst.name || ''),
   lead_structured_data_enabled: Boolean(asst.lead_structured_data_enabled),
   calendar_booking_tools_enabled: Boolean(asst.calendar_booking_tools_enabled),
  };
  vapiCallsState.promptLoaded = true;

  if (fmEl) fmEl.value = vapiCallsState.promptOriginal.first_message;
  if (spEl) spEl.value = vapiCallsState.promptOriginal.system_prompt;
  const leadToggle = document.getElementById('vapi-prompt-lead-json-toggle');
  if (leadToggle) leadToggle.checked = Boolean(vapiCallsState.promptOriginal.lead_structured_data_enabled);
  const calToolsToggle = document.getElementById('vapi-prompt-calendar-tools-toggle');
  if (calToolsToggle) calToolsToggle.checked = Boolean(vapiCallsState.promptOriginal.calendar_booking_tools_enabled);

  if (modelChip) {
   const label = [asst.model_provider, asst.model_name].filter(Boolean).join(' / ');
   if (label) {
    modelChip.textContent = label;
    modelChip.classList.remove('hidden');
   } else {
    modelChip.classList.add('hidden');
   }
  }

  if (rowsMeta) {
   const cnt = vapiCallsState.scriptRowsCount;
   rowsMeta.textContent = cnt > 0
    ? `${cnt} live Q&A row${cnt === 1 ? '' : 's'} ready from Script.xlsx`
    : 'Script.xlsx currently has 0 rows';
  }

  if (saveBtn) saveBtn.disabled = false;
  onVapiPromptEditorInput();
  _setVapiPromptStatusMessage(
   track === 'live_audit'
    ? 'Loaded Live Client Audit assistant prompt from VAPI.'
    : 'Loaded SYS-05 Demo assistant prompt from VAPI.',
   'emerald'
  );
 } catch (err) {
  _setVapiPromptStatusMessage(`Failed to load VAPI prompt: ${err.message || String(err)}`, 'rose');
 } finally {
  vapiCallsState.promptLoading = false;
  if (reloadIcon) reloadIcon.classList.remove('fa-spin');
 }
}

async function syncScriptXlsxIntoVapiPrompt(mode = 'merge') {
 const mergeBtn = document.getElementById('vapi-sync-script-merge-btn');
 const tmplBtn = document.getElementById('vapi-sync-script-template-btn');
 const fmEl = document.getElementById('vapi-prompt-first-message');
 const spEl = document.getElementById('vapi-prompt-system');
 const rowsMeta = document.getElementById('vapi-script-rows-meta');
 if (!spEl) return;

 const track = _getActiveVapiTrack();
 if (mergeBtn) mergeBtn.disabled = true;
 if (tmplBtn) tmplBtn.disabled = true;
 _setVapiPromptStatusMessage('Pulling latest rows from Script.xlsx...', 'slate');

 try {
  const resp = await fetch(`/api/vapi/script-prompt?track=${encodeURIComponent(track)}`);
  const data = await resp.json();
  if (!resp.ok || data.status !== 'success') {
   throw new Error((data && data.message) || `HTTP ${resp.status}`);
  }

  if (data.marker_start) vapiCallsState.markerStart = data.marker_start;
  if (data.marker_end) vapiCallsState.markerEnd = data.marker_end;
  const rowsCount = Number(data.rows_count || 0);
  vapiCallsState.scriptRowsCount = rowsCount;

  if (rowsMeta) {
   rowsMeta.textContent = `${rowsCount} live Q&A row${rowsCount === 1 ? '' : 's'} synced from Script.xlsx`;
  }

  const nextPrompt = _mergeScriptBlockIntoPromptText(
   spEl.value,
   String(data.knowledge_block || ''),
   String(data.template_prompt || ''),
   mode
  );
  spEl.value = nextPrompt;

  if (mode === 'template' && track === 'live_audit') {
   if (fmEl && data.recommended_first_message) {
    fmEl.value = String(data.recommended_first_message);
   }
   const leadToggle = document.getElementById('vapi-prompt-lead-json-toggle');
   const calToolsToggle = document.getElementById('vapi-prompt-calendar-tools-toggle');
   if (leadToggle) leadToggle.checked = true;
   if (calToolsToggle) calToolsToggle.checked = true;
  }
  onVapiPromptEditorInput();

  const label = mode === 'template'
   ? (track === 'live_audit'
      ? `Loaded Initial Discovery Interview + 15-Min Audit Template + ${rowsCount} Script.xlsx rows — click Save to VAPI to publish live.`
      : `Loaded Voice Template + ${rowsCount} Script.xlsx rows — click Save to VAPI to publish live.`)
   : `Synced ${rowsCount} Script.xlsx rows into prompt — click Save to VAPI to publish live.`;
  _setVapiPromptStatusMessage(label, 'amber');
  if (typeof showToast === 'function') showToast(label);
 } catch (err) {
  const msg = `Script.xlsx sync failed: ${err.message || String(err)}`;
  _setVapiPromptStatusMessage(msg, 'rose');
  if (typeof showToast === 'function') showToast(msg);
 } finally {
  if (mergeBtn) mergeBtn.disabled = false;
  if (tmplBtn) tmplBtn.disabled = false;
 }
}

async function saveVapiAssistantPrompt() {
 if (vapiCallsState.promptSaving) return;

 const fmEl = document.getElementById('vapi-prompt-first-message');
 const spEl = document.getElementById('vapi-prompt-system');
 const saveBtn = document.getElementById('vapi-prompt-save-btn');
 const saveIcon = document.getElementById('vapi-prompt-save-icon');
 const saveLabel = document.getElementById('vapi-prompt-save-label');
 if (!fmEl || !spEl) return;

 const firstMessage = fmEl.value.trim();
 const systemPrompt = spEl.value.trim();
 if (systemPrompt.length > 60000) {
  _setVapiPromptStatusMessage('System prompt exceeds 60,000 character limit.', 'rose');
  return;
 }
 if (firstMessage.length > 1000) {
  _setVapiPromptStatusMessage('First message exceeds 1,000 character limit.', 'rose');
  return;
 }

 const track = _getActiveVapiTrack();
 vapiCallsState.promptSaving = true;
 if (saveBtn) saveBtn.disabled = true;
 if (saveIcon) saveIcon.className = 'fas fa-circle-notch fa-spin text-[11px]';
 if (saveLabel) saveLabel.textContent = 'Saving...';
 _setVapiPromptStatusMessage('Pushing updated prompt to VAPI...', 'slate');

 try {
  const leadToggle = document.getElementById('vapi-prompt-lead-json-toggle');
  const calToolsToggle = document.getElementById('vapi-prompt-calendar-tools-toggle');
  const patchPayload = {
   track,
   first_message: firstMessage,
   system_prompt: systemPrompt,
  };
  if (leadToggle) {
   patchPayload.enable_lead_structured_data = Boolean(leadToggle.checked);
  }
  if (calToolsToggle) {
   patchPayload.enable_calendar_booking_tools = Boolean(calToolsToggle.checked);
  }
  const resp = await fetch(`/api/vapi/assistant?track=${encodeURIComponent(track)}`, {
   method: 'PATCH',
   headers: { 'Content-Type': 'application/json' },
   body: JSON.stringify(patchPayload),
  });
  const data = await resp.json();
  if (!resp.ok || data.status !== 'success' || !data.assistant) {
   throw new Error((data && data.message) || `HTTP ${resp.status}`);
  }

  const savedAsst = data.assistant;
  vapiCallsState.promptOriginal = {
   first_message: String(savedAsst.first_message || firstMessage),
   system_prompt: String(savedAsst.system_prompt || systemPrompt),
   name: String(savedAsst.name || vapiCallsState.promptOriginal.name || ''),
   lead_structured_data_enabled: Boolean(savedAsst.lead_structured_data_enabled),
   calendar_booking_tools_enabled: Boolean(savedAsst.calendar_booking_tools_enabled),
  };
  fmEl.value = vapiCallsState.promptOriginal.first_message;
  spEl.value = vapiCallsState.promptOriginal.system_prompt;
  if (leadToggle) leadToggle.checked = Boolean(vapiCallsState.promptOriginal.lead_structured_data_enabled);
  if (calToolsToggle) calToolsToggle.checked = Boolean(vapiCallsState.promptOriginal.calendar_booking_tools_enabled);

  if (vapiCallsState.config) {
   vapiCallsState.config.assistant = Object.assign({}, vapiCallsState.config.assistant || {}, {
    name: savedAsst.name,
    first_message: savedAsst.first_message,
    model_provider: savedAsst.model_provider,
    model_name: savedAsst.model_name,
    voice_provider: savedAsst.voice_provider,
    voice_id: savedAsst.voice_id,
   });
   _renderVapiAssistantCard(vapiCallsState.config);
  }

  onVapiPromptEditorInput();
  _setVapiPromptStatusMessage('Saved live to VAPI — click Call VAPI Agent on the left to test!', 'emerald');
  if (typeof showToast === 'function') {
   showToast('VAPI Assistant System Prompt saved live!');
  }
 } catch (err) {
  const msg = `Failed to save to VAPI: ${err.message || String(err)}`;
  _setVapiPromptStatusMessage(msg, 'rose');
  if (typeof showToast === 'function') showToast(msg);
 } finally {
  vapiCallsState.promptSaving = false;
  if (saveIcon) saveIcon.className = 'fas fa-cloud-arrow-up text-[11px]';
  if (saveLabel) saveLabel.textContent = 'Save to VAPI';
  onVapiPromptEditorInput();
 }
}
