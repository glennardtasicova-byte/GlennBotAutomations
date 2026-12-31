  // ============================================================================
  // --- VIEW 11: AUTOMATIONS VISUAL CANVAS & NATIVE N8N JSON EDITOR ENGINE ---
  // Starts as a strictly locked Blank Canvas until the user uploads a .JSON file
  // or generates one via "Ask AI". Supports Dashboard Event Trigger (Webhook),
  // IF, Wait, Code, HTTP Request, and Set nodes!
  // ============================================================================
  let automationsCanvasSavedWorkflows = [];
  let automationsCanvasExecutionHistory = [];
  let automationsCanvasCurrentId = '';
  let automationsCanvasCurrentJson = null; // null = Blank Locked Canvas!
  let automationsCanvasIsActive = true;
  let automationsCanvasSelectedNodeName = '';
  let automationsCanvasLastTraceByNode = {};
  let automationsCanvasLastEdgesTaken = [];
  let automationsCanvasViewMode = 'editor'; // 'editor' | 'executions'
  let automationsExecAutoRefresh = true;
  let automationsExecStatusFilter = 'all'; // 'all' | 'running' | 'success' | 'error'
  let automationsExecOnlyCurrentWf = true;
  let automationsSelectedExecId = '';
  let automationsCanvasZoom = 1;
  let automationsCanvasPanX = 30;
  let automationsCanvasPanY = 30;
  let automationsCanvasDragState = null;
  let automationsCanvasIsFullscreen = false;
  let automationsCanvasFloatingDrawerOpen = false;
  let automationsCanvasServerReadOnly = null;
  function isAutomationsCanvasReadOnly() {
   if (automationsCanvasServerReadOnly === true) return true;
   const u = window.gbCurrentAuthUser;
   return !(u && u.is_admin === true);
  }
  function applyAutomationsCanvasReadOnlyUI() {
   const readOnly = isAutomationsCanvasReadOnly();
   const banner = document.getElementById('auto-canvas-readonly-banner');
   if (banner) banner.classList.toggle('hidden', !readOnly);
   const roLockedNote = document.getElementById('auto-canvas-readonly-locked-note');
   if (roLockedNote) roLockedNote.classList.toggle('hidden', !readOnly);
   document.querySelectorAll('[data-auto-admin-only="true"]').forEach(el => {
    el.classList.toggle('hidden', readOnly);
    if ('disabled' in el) el.disabled = readOnly;
   });
   const nameInput = document.getElementById('auto-canvas-wf-name-input');
   const fsNameInput = document.getElementById('auto-canvas-fs-name-input');
   const rawJsonArea = document.getElementById('auto-inspector-raw-json-textarea');
   if (nameInput) nameInput.readOnly = readOnly;
   if (fsNameInput) fsNameInput.readOnly = readOnly;
   if (rawJsonArea) rawJsonArea.readOnly = readOnly;
   const runsTabBtn = document.getElementById('auto-insp-tab-runs');
   if (runsTabBtn) runsTabBtn.classList.remove('hidden');
  }
  function guardAutomationsReadOnlyAction() {
   if (isAutomationsCanvasReadOnly()) {
    if (typeof showToast === 'function') {
     showToast('🔒 Read-Only Mode: Only Administrator can upload, edit, run, or delete Automations.');
    }
    return true;
   }
   return false;
  }
  function parseFlexibleN8nWorkflowJson(rawInput) {
   if (rawInput && typeof rawInput === 'object') {
    if (Array.isArray(rawInput) && rawInput.length > 0) return parseFlexibleN8nWorkflowJson(rawInput[0]);
    if (rawInput.workflow_json && typeof rawInput.workflow_json === 'object') return rawInput.workflow_json;
    if (rawInput.data && typeof rawInput.data === 'object' && Array.isArray(rawInput.data.nodes)) return rawInput.data;
    return rawInput;
   }
   let s = String(rawInput || '').replace(/^\uFEFF/, '').trim();
   if (!s) throw new Error('Empty JSON content.');
   // Strip markdown code fences if present
   if (s.startsWith('```')) {
    s = s.replace(/^```(?:json)?\s*/i, '').replace(/\s*```$/, '').trim();
   }
   let parsed;
   try {
    parsed = JSON.parse(s);
   } catch (firstErr) {
    // If wrapped in outer quotes like "{ \"name\": ... }"
    if ((s.startsWith('"') && s.endsWith('"')) || (s.startsWith("'") && s.endsWith("'"))) {
     const unquoted = s.slice(1, -1).trim();
     parsed = JSON.parse(unquoted);
    } else {
     throw firstErr;
    }
   }
   if (typeof parsed === 'string') {
    parsed = JSON.parse(parsed);
   }
   return parseFlexibleN8nWorkflowJson(parsed);
  }
  let automationsCanvasLivePollTimer = null;
  let automationsCanvasLastSeenExecId = '';
  let _automationsWorkflowsInitInFlight = false;
  let _automationsWorkflowsRetryTimer = null;
   async function initAutomationsCanvasView(isRetry = false) {
   const sel = document.getElementById('auto-canvas-saved-wf-select');
   if (sel && (!Array.isArray(automationsCanvasSavedWorkflows) || automationsCanvasSavedWorkflows.length === 0)) {
    sel.innerHTML = `<option value="">⏳ Loading Workflows...</option>`;
   }
   if (!_automationsWorkflowsInitInFlight) {
    _automationsWorkflowsInitInFlight = true;
    try {
     const url = `/api/automations/workflows?include_executions=false&_ts=${Date.now()}`;
     const fetcher = (typeof _gbFetchWithTimeout === 'function')
      ? _gbFetchWithTimeout(url, { cache: 'no-store' }, 10000)
      : fetch(url, { cache: 'no-store' });
     const res = await fetcher;
     const data = await res.json();
     if (data && data.status === 'success') {
      automationsCanvasServerReadOnly = Boolean(data.read_only);
      automationsCanvasSavedWorkflows = Array.isArray(data.workflows) ? data.workflows : [];
      if (Array.isArray(data.execution_history) && data.execution_history.length > 0) {
       automationsCanvasExecutionHistory = data.execution_history;
       automationsCanvasLastSeenExecId = String(automationsCanvasExecutionHistory[0].execution_id || '');
      }
      renderAutomationsSavedWorkflowSelect();
      renderAutomationsExecutionHistoryPane();
      renderAutomationsExecutionsLeftSidebar();
      if (_automationsWorkflowsRetryTimer) {
       clearTimeout(_automationsWorkflowsRetryTimer);
       _automationsWorkflowsRetryTimer = null;
      }
     } else {
      renderAutomationsSavedWorkflowSelect();
     }
    } catch (e) {
     console.warn('Automations canvas init warning:', e);
     renderAutomationsSavedWorkflowSelect();
     // Auto-retry once quickly if initial load hit a transient error while empty
     if (!isRetry && (!Array.isArray(automationsCanvasSavedWorkflows) || automationsCanvasSavedWorkflows.length === 0)) {
      if (_automationsWorkflowsRetryTimer) clearTimeout(_automationsWorkflowsRetryTimer);
      _automationsWorkflowsRetryTimer = setTimeout(() => {
       _automationsWorkflowsRetryTimer = null;
       if (typeof activeTab !== 'undefined' && activeTab === 'automations') {
        initAutomationsCanvasView(true);
       }
      }, 1500);
     }
    } finally {
     _automationsWorkflowsInitInFlight = false;
    }
   }
   applyAutomationsCanvasReadOnlyUI();
   syncAutomationsViewModeUI();
   renderAutomationsCanvasAll();
   // Hydrate execution logs asynchronously without delaying the workflow dropdown!
   pollAutomationsCanvasLiveExecutions(true);
   if (!automationsCanvasLivePollTimer) {
    automationsCanvasLivePollTimer = setInterval(pollAutomationsCanvasLiveExecutions, 2000);
   }
  }
  function formatAutomationsExecDuration(ms) {
   const n = Number(ms);
   if (!Number.isFinite(n) || n < 0) return '0.000s';
   return (n / 1000).toFixed(3) + 's';
  }
  function formatAutomationsExecDisplayTime(exec) {
   if (exec && exec.display_time) return String(exec.display_time);
   const raw = exec && (exec.started_at || exec.timestamp);
   if (!raw) return 'Just now';
   try {
    const d = new Date(raw);
    if (!isNaN(d.getTime())) {
     const months = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
     const pad = v => String(v).padStart(2, '0');
     return `${months[d.getMonth()]} ${pad(d.getDate())}, ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
    }
   } catch (_e) {}
   return String(raw).slice(0, 19);
  }
  function inferAutomationsEdgesTakenFromTrace(exec) {
   if (exec && Array.isArray(exec.edges_taken) && exec.edges_taken.length > 0) {
    return exec.edges_taken;
   }
   if (!exec || !Array.isArray(exec.trace) || !automationsCanvasCurrentJson || !automationsCanvasCurrentJson.connections) {
    return [];
   }
   const traceMap = {};
   exec.trace.forEach(step => {
    if (step && step.node_name) traceMap[step.node_name] = step;
   });
   const inferred = [];
   const conns = automationsCanvasCurrentJson.connections || {};
   Object.keys(conns).forEach(srcName => {
    const srcStep = traceMap[srcName];
    if (!srcStep || srcStep.status === 'error') return;
    const branches = (conns[srcName] && conns[srcName].main) || [];
    branches.forEach((branchEdges, bIdx) => {
     if (!Array.isArray(branchEdges)) return;
     if (srcStep.branch_taken === 'true' && bIdx !== 0) return;
     if (srcStep.branch_taken === 'false' && bIdx !== 1) return;
     branchEdges.forEach(edge => {
      if (edge && edge.node && traceMap[edge.node]) {
       const dstStep = traceMap[edge.node];
       inferred.push({
        from: srcName,
        to: edge.node,
        branch_index: bIdx,
        items_count: Number(dstStep.items_count || 1),
        status: dstStep.status || 'success'
       });
      }
     });
    });
   });
   return inferred;
  }
  function getFilteredAutomationsExecutions() {
   const list = Array.isArray(automationsCanvasExecutionHistory) ? automationsCanvasExecutionHistory : [];
   const curWfId = String(automationsCanvasCurrentId || '').trim();
   const curWfName = String((automationsCanvasCurrentJson && automationsCanvasCurrentJson.name) || '').trim().toLowerCase();
   return list.filter(ex => {
    if (!ex || typeof ex !== 'object') return false;
    const st = String(ex.status || 'success').toLowerCase();
    if (automationsExecStatusFilter !== 'all' && st !== automationsExecStatusFilter) return false;
    if (automationsExecOnlyCurrentWf && automationsCanvasCurrentJson) {
     const exId = String(ex.workflow_id || '').trim();
     const exName = String(ex.workflow_name || '').trim().toLowerCase();
     const matchesId = Boolean(curWfId && exId && curWfId === exId);
     const matchesName = Boolean(curWfName && exName && (exName === curWfName || exName.includes(curWfName) || curWfName.includes(exName)));
     if (!matchesId && !matchesName) return false;
    }
    return true;
   });
  }
  function syncAutomationsExecutionsLiveBadge() {
   const list = Array.isArray(automationsCanvasExecutionHistory) ? automationsCanvasExecutionHistory : [];
   const runningCount = list.filter(e => String(e && e.status || '').toLowerCase() === 'running').length;
   const errorCount = list.filter(e => String(e && e.status || '').toLowerCase() === 'error').length;
   ['auto-mode-exec-live-badge', 'auto-fs-mode-exec-live-badge'].forEach(id => {
    const el = document.getElementById(id);
    if (!el) return;
    if (runningCount > 0) {
     el.textContent = `${runningCount} LIVE`;
     el.className = 'inline-flex items-center px-1.5 py-0.5 rounded text-[9px] font-extrabold bg-sky-500/25 text-sky-300 border border-sky-400/50 animate-pulse';
    } else if (list.length > 0) {
     el.textContent = String(list.length);
     el.className = errorCount > 0
      ? 'inline-flex items-center px-1.5 py-0.5 rounded text-[9px] font-bold bg-zinc-700 text-zinc-200'
      : 'inline-flex items-center px-1.5 py-0.5 rounded text-[9px] font-bold bg-emerald-500/20 text-emerald-300';
    } else {
     el.classList.add('hidden');
    }
   });
  }
  function applyAutomationsExecutionRunToCanvas(exec) {
   automationsCanvasLastTraceByNode = {};
   automationsCanvasLastEdgesTaken = [];
   const summaryEl = document.getElementById('auto-canvas-last-trace-summary');
   if (!exec) {
    if (summaryEl) {
     summaryEl.innerHTML = `<span class="text-zinc-400">Select an execution in the left panel to inspect node-by-node status.</span>`;
    }
    renderAutomationsCanvasNodesAndEdges();
    renderAutomationsNodeInspector();
    return;
   }
   automationsSelectedExecId = String(exec.execution_id || '');
   (exec.trace || []).forEach(step => {
    if (step && step.node_name) {
     automationsCanvasLastTraceByNode[step.node_name] = step;
    }
   });
   automationsCanvasLastEdgesTaken = inferAutomationsEdgesTakenFromTrace(exec);
   if (summaryEl) {
    const st = String(exec.status || 'success').toLowerCase();
    const badgeColor = st === 'running' ? 'text-sky-300' : (st === 'success' ? 'text-emerald-300' : 'text-rose-300');
    const stText = st === 'running'
     ? `Running live (${exec.steps_count || (exec.trace || []).length} nodes so far)`
     : (st === 'success'
      ? `Succeeded in ${formatAutomationsExecDuration(exec.duration_ms)}`
      : `Error in ${formatAutomationsExecDuration(exec.duration_ms)}`);
    summaryEl.innerHTML = `
     <span class="${badgeColor} font-extrabold">● ${escapeHtml(formatAutomationsExecDisplayTime(exec))} — ${stText}</span>
     <span class="text-zinc-400">• ${(exec.trace || []).map(t => `${escapeHtml(t.node_name)} (${t.status === 'success' ? '✓' : (t.status === 'running' ? '⟳' : '✕')})`).join(' → ')}</span>
    `;
   }
   renderAutomationsCanvasNodesAndEdges();
   renderAutomationsNodeInspector();
  }
  function selectAutomationsExecutionRun(execId) {
   const targetId = String(execId || '');
   const found = (automationsCanvasExecutionHistory || []).find(e => String(e && e.execution_id || '') === targetId);
   if (!found) return;
   automationsSelectedExecId = targetId;
   if (automationsCanvasViewMode !== 'executions') {
    automationsCanvasViewMode = 'executions';
    syncAutomationsViewModeUI();
   }
   // If this execution belongs to a different saved workflow and user wants to inspect it, load that workflow if available
   if (found.workflow_id && automationsCanvasCurrentId !== found.workflow_id) {
    const wfRec = (automationsCanvasSavedWorkflows || []).find(w => String(w.id || '') === String(found.workflow_id));
    if (wfRec && wfRec.workflow_json) {
     unlockAndLoadJsonIntoAutomationsCanvas(wfRec.workflow_json, {
      id: wfRec.id,
      name: wfRec.name,
      active: wfRec.active,
      preserveExecSelection: targetId
     });
    }
   }
   applyAutomationsExecutionRunToCanvas(found);
   renderAutomationsExecutionsLeftSidebar();
  }
  function syncAutomationsViewModeUI() {
   const isExec = automationsCanvasViewMode === 'executions';
   ['auto-mode-tab-editor', 'auto-fs-mode-tab-editor'].forEach(id => {
    const el = document.getElementById(id);
    if (el) {
     el.classList.toggle('is-active', !isExec);
     el.setAttribute('aria-selected', String(!isExec));
    }
   });
   ['auto-mode-tab-executions', 'auto-fs-mode-tab-executions'].forEach(id => {
    const el = document.getElementById(id);
    if (el) {
     el.classList.toggle('is-active', isExec);
     el.setAttribute('aria-selected', String(isExec));
    }
   });
   const sidebar = document.getElementById('auto-canvas-executions-sidebar');
   if (sidebar) sidebar.classList.toggle('hidden', !isExec);
   const vp = document.getElementById('auto-canvas-viewport');
   if (vp) vp.classList.toggle('is-executions-mode', isExec);
   syncAutomationsExecutionsLiveBadge();
  }
  async function setAutomationsCanvasViewMode(mode) {
   const nextMode = mode === 'executions' ? 'executions' : 'editor';
   automationsCanvasViewMode = nextMode;
   syncAutomationsViewModeUI();
   if (nextMode === 'executions') {
    await pollAutomationsCanvasLiveExecutions(true);
    const filtered = getFilteredAutomationsExecutions();
    const currentSelected = filtered.find(e => String(e.execution_id || '') === automationsSelectedExecId);
    const toApply = currentSelected || filtered[0] || automationsCanvasExecutionHistory[0] || null;
    applyAutomationsExecutionRunToCanvas(toApply);
    renderAutomationsExecutionsLeftSidebar();
    setTimeout(fitAutomationsCanvasNodesToViewport, 35);
   } else {
    renderAutomationsCanvasNodesAndEdges();
    renderAutomationsNodeInspector();
    setTimeout(fitAutomationsCanvasNodesToViewport, 35);
   }
  }
  function toggleAutomationsExecAutoRefresh(checked) {
   automationsExecAutoRefresh = (checked === undefined) ? !automationsExecAutoRefresh : Boolean(checked);
   const track = document.getElementById('auto-exec-autorefresh-track');
   if (track) track.classList.toggle('is-on', automationsExecAutoRefresh);
   if (automationsExecAutoRefresh) {
    pollAutomationsCanvasLiveExecutions(true);
   }
  }
  function toggleAutomationsExecFilterMenu(e) {
   if (e) e.stopPropagation();
   const pop = document.getElementById('auto-exec-filter-popover');
   if (pop) pop.classList.toggle('is-open');
  }
  function setAutomationsExecStatusFilter(status) {
   automationsExecStatusFilter = ['all', 'running', 'success', 'error'].includes(status) ? status : 'all';
   const btn = document.getElementById('auto-exec-filter-btn');
   if (btn) btn.classList.toggle('is-filtered', automationsExecStatusFilter !== 'all');
   const pop = document.getElementById('auto-exec-filter-popover');
   if (pop) pop.classList.remove('is-open');
   renderAutomationsExecutionsLeftSidebar();
  }
  function toggleAutomationsExecScopeCurrentWf(checked) {
   automationsExecOnlyCurrentWf = (checked === undefined) ? !automationsExecOnlyCurrentWf : Boolean(checked);
   const icon = document.getElementById('auto-exec-scope-icon');
   if (icon) {
    icon.className = automationsExecOnlyCurrentWf
     ? 'fas fa-check-square text-pink-400 w-3.5'
     : 'far fa-square text-zinc-500 w-3.5';
   }
   renderAutomationsExecutionsLeftSidebar();
  }
  function renderAutomationsExecutionsLeftSidebar() {
   syncAutomationsExecutionsLiveBadge();
   const listEl = document.getElementById('auto-exec-sidebar-list');
   const track = document.getElementById('auto-exec-autorefresh-track');
   const scopeIcon = document.getElementById('auto-exec-scope-icon');
   if (track) track.classList.toggle('is-on', Boolean(automationsExecAutoRefresh));
   if (scopeIcon) {
    scopeIcon.className = automationsExecOnlyCurrentWf
     ? 'fas fa-check-square text-pink-400 w-3.5'
     : 'far fa-square text-zinc-500 w-3.5';
   }
   if (!listEl) return;
   const filtered = getFilteredAutomationsExecutions();
   if (!filtered.length) {
    const totalAll = (automationsCanvasExecutionHistory || []).length;
    listEl.innerHTML = `
     <div class="p-4 text-center text-[11px] text-zinc-500">
      <i class="fas fa-history text-base mb-1.5 block opacity-60"></i>
      <div class="font-semibold text-zinc-400">No executions found</div>
      <div class="mt-1">${totalAll > 0 && automationsExecOnlyCurrentWf ? 'Try unchecking "Current Workflow Only" in Filter to see all workflows.' : 'Trigger a workflow or click Test Run to watch live node checks.'}</div>
     </div>
    `;
    return;
   }
   listEl.innerHTML = filtered.map(ex => {
    const exId = String(ex.execution_id || '');
    const st = String(ex.status || 'success').toLowerCase();
    const rowStatusCls = st === 'running' ? 'is-running' : (st === 'error' ? 'is-error' : 'is-success');
    const isSelected = exId && exId === automationsSelectedExecId;
    const durText = formatAutomationsExecDuration(ex.duration_ms);
    const subtitle = st === 'running'
     ? `<span class="text-sky-300 font-semibold"><i class="fas fa-circle-notch fa-spin mr-1 text-[10px]"></i>Running (${ex.steps_count || (ex.trace || []).length} steps)...</span>`
     : (st === 'error'
      ? `<span class="text-rose-400 font-semibold">Error in ${durText}</span>`
      : `Succeeded in ${durText}`);
    const wfLine = !automationsExecOnlyCurrentWf && ex.workflow_name
     ? `<div class="mt-1 text-[10px] text-zinc-500 truncate">${escapeHtml(ex.workflow_name)}</div>`
     : '';
    return `
     <div class="n8n-exec-row ${rowStatusCls}${isSelected ? ' is-active' : ''}"
      data-exec-id="${escapeHtml(exId)}"
      onclick="selectAutomationsExecutionRun('${escapeHtml(exId)}')">
      <div class="n8n-exec-row-time">${escapeHtml(formatAutomationsExecDisplayTime(ex))}</div>
      <div class="n8n-exec-row-meta">${subtitle}</div>
      ${wfLine}
     </div>
    `;
   }).join('');
  }
  async function pollAutomationsCanvasLiveExecutions(forceFetch = false) {
   if (!forceFetch && document.hidden) return;
   if (!forceFetch && typeof activeTab !== 'undefined' && activeTab !== 'automations') return;
   if (!forceFetch && !automationsExecAutoRefresh) return;
   const _execSidebarEl = document.getElementById('auto-exec-sidebar-list');
   if (forceFetch && _execSidebarEl && (!Array.isArray(automationsCanvasExecutionHistory) || automationsCanvasExecutionHistory.length === 0) && window.GlennBotSkeleton && !window.GlennBotSkeleton.hasSkeleton(_execSidebarEl)) {
    _execSidebarEl.innerHTML = window.GlennBotSkeleton.listRows(5, { avatar: false, compact: true });
   }
   try {
    const res = await fetch('/api/automations/executions?limit=80');
    const data = await res.json();
    if (data.status === 'success' && Array.isArray(data.executions)) {
     const prevSelected = (automationsCanvasExecutionHistory || []).find(e => String(e.execution_id || '') === automationsSelectedExecId);
     const prevSelectedSig = prevSelected ? `${prevSelected.status}|${prevSelected.steps_count}|${prevSelected.duration_ms}` : '';
     automationsCanvasExecutionHistory = data.executions;
     const latest = automationsCanvasExecutionHistory[0];
     const isNewRun = Boolean(latest && latest.execution_id && String(latest.execution_id) !== automationsCanvasLastSeenExecId);
     if (isNewRun) {
      automationsCanvasLastSeenExecId = String(latest.execution_id);
      if (!latest.is_test_run && typeof showToast === 'function') {
       showToast(`⚡ Live Automation Triggered (${latest.event_type}): "${latest.workflow_name}"!`);
      }
     }
     const _wasExecSkel = window.GlennBotSkeleton && window.GlennBotSkeleton.hasSkeleton(_execSidebarEl);
     renderAutomationsExecutionsLeftSidebar();
     if (_wasExecSkel && window.GlennBotSkeleton) window.GlennBotSkeleton.markHandoff(_execSidebarEl);
     renderAutomationsExecutionHistoryPane();
     if (automationsCanvasViewMode === 'executions' && automationsCanvasCurrentJson) {
      const filtered = getFilteredAutomationsExecutions();
      let selectedObj = filtered.find(e => String(e.execution_id || '') === automationsSelectedExecId);
      if (!selectedObj && isNewRun) {
       selectedObj = filtered[0] || latest;
      }
      if (selectedObj) {
       const nextSig = `${selectedObj.status}|${selectedObj.steps_count}|${selectedObj.duration_ms}`;
       if (isNewRun || nextSig !== prevSelectedSig || String(selectedObj.execution_id) !== automationsSelectedExecId) {
        applyAutomationsExecutionRunToCanvas(selectedObj);
       }
      }
     }
    }
   } catch (_) {}
  }
  function syncAutomationsDeleteWorkflowButtons() {
   const sel = document.getElementById('auto-canvas-saved-wf-select');
   const selectedId = String(automationsCanvasCurrentId || (sel && sel.value) || '').trim();
   const hasSavedSelection = Boolean(selectedId);
   const delBtn = document.getElementById('auto-canvas-delete-wf-btn');
   const toolbarDelBtn = document.getElementById('auto-canvas-toolbar-delete-wf-btn');
   const fsDelBtn = document.getElementById('auto-canvas-fs-delete-wf-btn');
   if (delBtn) delBtn.disabled = !hasSavedSelection;
   if (toolbarDelBtn) {
    toolbarDelBtn.disabled = !hasSavedSelection;
    toolbarDelBtn.classList.toggle('opacity-40', !hasSavedSelection);
    toolbarDelBtn.classList.toggle('pointer-events-none', !hasSavedSelection);
   }
   if (fsDelBtn) {
    fsDelBtn.disabled = !hasSavedSelection;
    fsDelBtn.classList.toggle('opacity-40', !hasSavedSelection);
    fsDelBtn.classList.toggle('pointer-events-none', !hasSavedSelection);
   }
  }
  function renderAutomationsSavedWorkflowSelect() {
   const sel = document.getElementById('auto-canvas-saved-wf-select');
   if (!sel) return;
   let html = `<option value="">-- Blank Canvas (Locked / No .JSON) --</option>`;
   automationsCanvasSavedWorkflows.forEach(wf => {
    const isSel = automationsCanvasCurrentId && String(wf.id) === String(automationsCanvasCurrentId) ? 'selected' : '';
    const stTag = wf.active ? '🟢 ACTIVE' : '⏸️ PAUSED';
    html += `<option value="${escapeHtml(String(wf.id))}" ${isSel}>${escapeHtml(wf.name || 'Workflow')} (${stTag})</option>`;
   });
   sel.innerHTML = html;
   syncAutomationsDeleteWorkflowButtons();
  }
  function loadSavedAutomationWorkflowFromSelect(wfId) {
   if (!wfId) {
    clearAutomationsCanvasToBlankLocked();
    return;
   }
   const found = automationsCanvasSavedWorkflows.find(w => String(w.id) === String(wfId));
   if (found && found.workflow_json) {
    unlockAndLoadJsonIntoAutomationsCanvas(found.workflow_json, {
     id: found.id,
     name: found.name || found.workflow_json.name || 'Automation Workflow',
     active: Boolean(found.active)
    });
   }
   syncAutomationsDeleteWorkflowButtons();
  }
  function clearAutomationsCanvasToBlankLocked() {
   automationsCanvasCurrentId = '';
   automationsCanvasCurrentJson = null;
   automationsCanvasSelectedNodeName = '';
   automationsCanvasLastTraceByNode = {};
   const sel = document.getElementById('auto-canvas-saved-wf-select');
   if (sel) sel.value = '';
   renderAutomationsCanvasAll();
   showToast('🔒 Automations Canvas reset to Blank Locked state.');
  }
  function unlockAndLoadJsonIntoAutomationsCanvas(rawWorkflowObj, meta = {}) {
   let wfObj = rawWorkflowObj;
   try {
    wfObj = parseFlexibleN8nWorkflowJson(rawWorkflowObj);
   } catch (e) {
    alert('Invalid JSON object: ' + (e.message || e));
    return false;
   }
   if (!wfObj || typeof wfObj !== 'object') {
    alert('Invalid JSON object.');
    return false;
   }
   let wfJson = JSON.parse(JSON.stringify(wfObj));
   try {
    const liveOrigin = (window.location && window.location.origin ? window.location.origin : '').replace(/\/+$/, '');
    if (liveOrigin) {
     let rawWfStr = JSON.stringify(wfJson);
     rawWfStr = rawWfStr.replace(/https?:\/\/[a-zA-Z0-9._-]*glennard-tasico[a-zA-Z0-9._-]*\.onrender\.com/gi, 'https://glennard-tasico.2.29.196.54.sslip.io');
     rawWfStr = rawWfStr.replace(/https?:\/\/[a-zA-Z0-9._-]*onrender\.com/gi, liveOrigin);
     rawWfStr = rawWfStr.replace(
      /https?:\/\/([^"'\s\/]+)(?=\/api\/(?:v1|email|emails|ai|paypal|automations|webhooks|calendar|crm|sms|posts|files|spreadsheets|comments|messages)\/)/gi,
      (fullMatch, host) => {
       const h = String(host || '').toLowerCase();
       const thirdParty = ['zernio.com', 'supabase.co', 'supabase.com', 'googleapis.com', 'google.com', 'openai.com', 'anthropic.com', 'paypal.com', 'composio.dev', 'cloudinary.com', 'textbee.dev', 'graph.facebook.com', 'facebook.com', 'instagram.com', 'api.telegram.org', 'discord.com', 'slack.com', 'stripe.com', 'twilio.com', 'github.com'];
       if (thirdParty.some(ext => h === ext || h.endsWith('.' + ext))) return fullMatch;
       return liveOrigin;
      }
     );
     wfJson = JSON.parse(rawWfStr);
    }
   } catch (_e) {}
   if (!Array.isArray(wfJson.nodes)) {
    alert('Ang uploaded .JSON ay walang valid n8n "nodes" array. Mag-upload ng .JSON galing sa Ask AI o n8n.');
    return false;
   }
   if (!wfJson.connections || typeof wfJson.connections !== 'object') {
    wfJson.connections = {};
   }
   // Ensure every node has position [x, y] and a unique name
   wfJson.nodes.forEach((n, idx) => {
    if (!n.id) n.id = 'node_' + idx + '_' + Date.now();
    if (!n.name) n.name = 'Node ' + (idx + 1);
    if (!Array.isArray(n.position) || n.position.length < 2) {
     n.position = [120 + idx * 290, 220];
    }
    if (!n.parameters || typeof n.parameters !== 'object') {
     n.parameters = {};
    }
   });
   automationsCanvasCurrentId = meta.id || wfJson.id || '';
   wfJson.name = meta.name || wfJson.name || 'Imported n8n Automation';
   automationsCanvasIsActive = meta.active !== undefined ? Boolean(meta.active) : Boolean(wfJson.active ?? true);
   wfJson.active = automationsCanvasIsActive;
   automationsCanvasCurrentJson = wfJson;
   automationsCanvasLastTraceByNode = {};
   automationsCanvasLastEdgesTaken = [];
   if (!meta.preserveExecSelection) {
    automationsSelectedExecId = '';
   }
   automationsCanvasSelectedNodeName = wfJson.nodes.length > 0 ? wfJson.nodes[0].name : '';
   if (typeof renderAutomationsExecutionsLeftSidebar === 'function') {
    renderAutomationsExecutionsLeftSidebar();
    if (automationsCanvasViewMode === 'executions' && !meta.preserveExecSelection) {
     const filtered = getFilteredAutomationsExecutions();
     if (filtered.length > 0) {
      applyAutomationsExecutionRunToCanvas(filtered[0]);
     }
    }
   }
   // Reset viewport so all nodes are cleanly centered and fitted
   if (wfJson.nodes.length > 0) {
    const minX = Math.min(...wfJson.nodes.map(n => Number(n.position[0]) || 0));
    const minY = Math.min(...wfJson.nodes.map(n => Number(n.position[1]) || 0));
    automationsCanvasZoom = 0.92;
    automationsCanvasPanX = Math.max(24, 60 - minX * 0.92);
    automationsCanvasPanY = Math.max(24, 60 - minY * 0.92);
   }
   renderAutomationsCanvasAll();
   setTimeout(() => fitAutomationsCanvasNodesToViewport(), 35);
   return true;
  }
  async function handleAutomationsCanvasFileUpload(inputEl) {
   if (guardAutomationsReadOnlyAction()) {
    if (inputEl) inputEl.value = '';
    return;
   }
   const file = inputEl && inputEl.files && inputEl.files[0];
   if (!file) return;
   try {
    const text = await file.text();
    const parsed = parseFlexibleN8nWorkflowJson(text);
    // Also run backend credential injection so X-API-Key & live /api/v1/* URLs are up-to-date
    let patched = parsed;
    try {
     const r = await fetch('/api/internal-api/n8n-workflows/analyze', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ workflow_json: parsed })
     });
     const d = await r.json();
     if (d.status === 'success' && d.patched_workflow_json && Array.isArray(d.patched_workflow_json.nodes)) {
      patched = d.patched_workflow_json;
     }
    } catch (_) {}
    const fallbackName = file.name.replace(/\.json$/i, '');
    if (unlockAndLoadJsonIntoAutomationsCanvas(patched, { name: patched.name || fallbackName, active: true })) {
     await saveCurrentAutomationsCanvasWorkflow(true);
     showToast(`🔓 Unlocked & Activated "${patched.name || fallbackName}" (${(patched.nodes || []).length} nodes) in Production Mode!`);
    }
   } catch (e) {
    console.error('Automations Canvas JSON upload error:', e);
    alert('Failed to parse .JSON file: ' + (e.message || e));
   } finally {
    inputEl.value = '';
   }
  }
  async function openPasteAutomationJsonPrompt() {
   if (guardAutomationsReadOnlyAction()) return;
   const raw = prompt('Paste your n8n Workflow .JSON (from Ask AI or n8n) below to unlock the Automations Canvas:');
   if (!raw || !raw.trim()) return;
   try {
    const parsed = parseFlexibleN8nWorkflowJson(raw);
    if (unlockAndLoadJsonIntoAutomationsCanvas(parsed, { name: parsed.name || 'Pasted n8n Workflow', active: true })) {
     await saveCurrentAutomationsCanvasWorkflow(true);
     showToast('🔓 Unlocked & Activated pasted .JSON in Production Mode!');
    }
   } catch (e) {
    alert('Invalid JSON format: ' + (e.message || e));
   }
  }
  async function openAiGeneratedWorkflowInAutomationsCanvas() {
   if (guardAutomationsReadOnlyAction()) return;
   const codeEl = document.getElementById('ask-ai-n8n-json-code');
   const nameEl = document.getElementById('ask-ai-n8n-wf-name');
   const rawText = codeEl ? codeEl.value.trim() : '';
   if (!rawText) {
    alert('Mag-generate muna ng .JSON workflow gamit ang Ask AI bago buksan sa Automations Canvas.');
    return;
   }
   try {
    const parsed = parseFlexibleN8nWorkflowJson(rawText);
    const wfName = (nameEl && nameEl.textContent.trim()) || parsed.name || 'AI Generated Automation';
    closeAskAiN8nModal();
    switchTab('automations');
    if (unlockAndLoadJsonIntoAutomationsCanvas(parsed, { name: wfName, active: true })) {
     await saveCurrentAutomationsCanvasWorkflow(true);
     showToast(`🔓 Loaded & Activated "${wfName}" from Ask AI in Production Mode!`);
    }
   } catch (e) {
    alert('Invalid JSON in Ask AI output: ' + (e.message || e));
   }
  }
  function loadSavvyFindsPresetIntoAutomationsCanvas() {
   if (guardAutomationsReadOnlyAction()) return;
   const presetJson = {
    "name": "Savvy Finds Comment & Page Reply Thread Logger (Single Row per Conversation)",
    "nodes": [
     {
      "parameters": {
       "httpMethod": "POST",
       "path": "savvy-finds-comment-logger",
       "responseMode": "onReceived",
       "options": {}
      },
      "id": "node-webhook-trigger",
      "name": "Webhook Trigger",
      "type": "n8n-nodes-base.webhook",
      "typeVersion": 2,
      "position": [120, 240],
      "webhookId": "savvy-finds-comment-logger"
     },
     {
      "parameters": {
       "conditions": {
        "string": [
         {
          "value1": "={{ $json.body.account_name || $json.account_name || '' }}",
          "operation": "contains",
          "value2": "Savvy Finds"
         },
         {
          "value1": "={{ $json.body.platform || $json.platform || '' }}",
          "operation": "contains",
          "value2": "facebook"
         }
        ],
        "boolean": [
         {
          "value1": "={{ Boolean(!($json.body.is_own_comment ?? $json.is_own_comment) || ($json.body.is_reply_to_comment ?? $json.is_reply_to_comment) || ($json.body.parent_comment_id ?? $json.parent_comment_id)) }}",
          "value2": true
         }
        ]
       },
       "combineOperation": "all"
      },
      "id": "node-filter-savvy-finds",
      "name": "Filter Savvy Finds FB Comments",
      "type": "n8n-nodes-base.if",
      "typeVersion": 1,
      "position": [430, 240]
     },
     {
      "parameters": {
       "method": "GET",
       "url": "={{ window.location.origin + '/api/v1/spreadsheets/read?workbook_id=file_011d8d793a98&sheet_name=Sheet1&sync_gdrive=false' }}",
       "sendHeaders": true,
       "headerParameters": {
        "parameters": [
         { "name": "X-API-Key", "value": "gb_live_99b6d02bdd6093ac7d58fb09c034ee05b04b" }
        ]
       },
       "options": {}
      },
      "id": "node-read-sheet",
      "name": "Read Existing Sheet1 Rows",
      "type": "n8n-nodes-base.httpRequest",
      "typeVersion": 4.2,
      "position": [740, 240]
     },
     {
      "parameters": {
       "jsCode": "const wb = $('Webhook Trigger').first().json.body || $('Webhook Trigger').first().json || {};\nconst sheetResp = $input.first().json || {};\nconst existingRows = Array.isArray(sheetResp.rows) ? sheetResp.rows : [];\nconst norm = (id) => { const s = String(id || '').trim(); return s.includes('_') ? s.split('_').slice(1).join('_') : s; };\nconst cid = String(wb.comment_id || '').trim();\nconst parentCid = String(wb.parent_comment_id || wb.replied_to_id || '').trim();\nconst threadId = norm(wb.thread_id || wb.root_comment_id || parentCid || cid) || 'unknown_thread';\nconst threadTag = `[Thread: ${threadId}]`;\nconst isOwn = Boolean(wb.is_own_comment);\nconst commenterId = String(isOwn ? (wb.parent_author_id || wb.author_id || '') : (wb.author_id || wb.author_name || 'Commenter')).trim();\nconst commenterName = String(isOwn ? (wb.parent_author_name || 'Commenter') : (wb.author_name || 'Commenter')).trim();\nconst speaker = isOwn ? 'Savvy Finds (Page)' : commenterName;\nconst newLine = `${speaker}: ${String(wb.message || '').trim()}`;\nlet matchedRowNumber = null;\nlet existingColB = '';\nfor (const r of existingRows) {\n  if (!r || Number(r.row_number) <= 1) continue;\n  const aVal = String((r.values || {}).A || '').trim();\n  const bVal = String((r.values || {}).B || '').trim();\n  if (aVal.includes(threadTag)) { matchedRowNumber = Number(r.row_number); existingColB = bVal; break; }\n}\nconst targetRowNumber = matchedRowNumber !== null ? matchedRowNumber : Math.max(2, existingRows.length + 1);\nconst finalColA = `${commenterId} ${threadTag}`.trim();\nconst rawTranscript = wb.thread_transcript ? String(wb.thread_transcript).trim().replace(/\\r?\\n+/g, '  |  ') : '';\nconst finalColB = rawTranscript ? rawTranscript : (existingColB ? (existingColB.includes(newLine) ? existingColB : `${existingColB}  |  ${newLine}`) : newLine);\nreturn [{ json: { targetRowNumber, threadId, colA: finalColA, colB: finalColB } }];"
      },
      "id": "node-group-thread-code",
      "name": "Group Thread & Find Matching Row",
      "type": "n8n-nodes-base.code",
      "typeVersion": 2,
      "position": [1050, 240]
     },
     {
      "parameters": {
       "method": "POST",
       "url": "={{ window.location.origin + '/api/v1/spreadsheets/append-row' }}",
       "sendHeaders": true,
       "headerParameters": {
        "parameters": [
         { "name": "X-API-Key", "value": "gb_live_99b6d02bdd6093ac7d58fb09c034ee05b04b" },
         { "name": "Content-Type", "value": "application/json" }
        ]
       },
       "sendBody": true,
       "specifyBody": "json",
       "jsonBody": "={{ JSON.stringify({ workbook_id: 'file_011d8d793a98', sheet_name: 'Sheet1', row_number: $json.targetRowNumber, thread_id: $json.threadId, row: { A: $json.colA, B: $json.colB } }) }}",
       "options": {}
      },
      "id": "node-upsert-thread-row",
      "name": "Upsert Single-Row Thread in Conversations.xlsx",
      "type": "n8n-nodes-base.httpRequest",
      "typeVersion": 4.2,
      "position": [1360, 240]
     }
    ],
    "connections": {
     "Webhook Trigger": {
      "main": [[{ "node": "Filter Savvy Finds FB Comments", "type": "main", "index": 0 }]]
     },
     "Filter Savvy Finds FB Comments": {
      "main": [[{ "node": "Read Existing Sheet1 Rows", "type": "main", "index": 0 }]]
     },
     "Read Existing Sheet1 Rows": {
      "main": [[{ "node": "Group Thread & Find Matching Row", "type": "main", "index": 0 }]]
     },
     "Group Thread & Find Matching Row": {
      "main": [[{ "node": "Upsert Single-Row Thread in Conversations.xlsx", "type": "main", "index": 0 }]]
     }
    },
    "active": true,
    "settings": { "executionOrder": "v1" }
   };
   if (unlockAndLoadJsonIntoAutomationsCanvas(presetJson, {
    name: presetJson.name,
    active: true
   })) {
    saveCurrentAutomationsCanvasWorkflow(true);
   }
   showToast('🔓 Loaded & Activated Savvy Finds Single-Row Thread Grouping .JSON in Production Mode!');
  }
  let automationsCanvasOpenMenuNode = '';
  let automationsCanvasOpenLeafAddNode = '';
  document.addEventListener('click', function() {
   if (automationsCanvasOpenMenuNode || automationsCanvasOpenLeafAddNode) {
    automationsCanvasOpenMenuNode = '';
    automationsCanvasOpenLeafAddNode = '';
    renderAutomationsCanvasNodesAndEdges();
   }
  });
  function getAutomationsN8nNodeSvgIcon(iconKind) {
   if (iconKind === 'webhook') {
    return `<svg viewBox="0 0 48 48" width="52" height="52" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
     <path d="M20.5 14.5a6.5 6.5 0 1 1 9.5 5.8L25.5 29" stroke="#f43f8e" stroke-width="2.9" stroke-linecap="round" stroke-linejoin="round"/>
     <path d="M29.8 25.2a6.5 6.5 0 1 1-2.5 10.6L17.6 32" stroke="#f43f8e" stroke-width="2.9" stroke-linecap="round" stroke-linejoin="round"/>
     <path d="M19.5 34.5a6.5 6.5 0 1 1-4.8-10.2l5.8-8.2" stroke="#f43f8e" stroke-width="2.9" stroke-linecap="round" stroke-linejoin="round"/>
     <circle cx="24" cy="14.5" r="2.9" fill="#f43f8e"/>
     <circle cx="33.2" cy="30.8" r="2.9" fill="#f43f8e"/>
     <circle cx="14.8" cy="30.8" r="2.9" fill="#f43f8e"/>
    </svg>`;
   }
   if (iconKind === 'code') {
    return `<svg viewBox="0 0 48 48" width="52" height="52" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
     <path d="M19.5 11.5c-3.2 0-4.8 1.6-4.8 4.8v3.7c0 2.1-1.5 3.7-3.7 4 2.2.3 3.7 1.9 3.7 4v3.7c0 3.2 1.6 4.8 4.8 4.8" stroke="#e59a24" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round"/>
     <path d="M28.5 11.5c3.2 0 4.8 1.6 4.8 4.8v3.7c0 2.1 1.5 3.7 3.7 4-2.2.3-3.7 1.9-3.7 4v3.7c0 3.2-1.6 4.8-4.8 4.8" stroke="#e59a24" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round"/>
    </svg>`;
   }
   if (iconKind === 'http') {
    return `<svg viewBox="0 0 48 48" width="52" height="52" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
     <circle cx="24" cy="24" r="14.5" stroke="#7c7ff6" stroke-width="2.6"/>
     <ellipse cx="24" cy="24" rx="6.6" ry="14.5" stroke="#7c7ff6" stroke-width="2.4"/>
     <path d="M10 19.5h28M10 28.5h28" stroke="#7c7ff6" stroke-width="2.4" stroke-linecap="round"/>
    </svg>`;
   }
   if (iconKind === 'if') {
    return `<svg viewBox="0 0 48 48" width="52" height="52" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
     <path d="M9 24h10c2.6 0 4-1.5 5.2-4.8l1.3-3.4c1-2.5 2.5-3.5 5.2-3.5H37" stroke="#22c55e" stroke-width="2.9" stroke-linecap="round" stroke-linejoin="round"/>
     <path d="M32.4 8.4L37.5 12.3l-5.1 4" stroke="#22c55e" stroke-width="2.9" stroke-linecap="round" stroke-linejoin="round"/>
     <path d="M19 24c2.6 0 4 1.5 5.2 4.8l1.3 3.4c1 2.5 2.5 3.5 5.2 3.5H37" stroke="#22c55e" stroke-width="2.9" stroke-linecap="round" stroke-linejoin="round"/>
     <path d="M32.4 31.7L37.5 35.7l-5.1 4" stroke="#22c55e" stroke-width="2.9" stroke-linecap="round" stroke-linejoin="round"/>
    </svg>`;
   }
   if (iconKind === 'wait') {
    return `<svg viewBox="0 0 48 48" width="50" height="50" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
     <circle cx="24" cy="24" r="14" stroke="#38bdf8" stroke-width="2.7"/>
     <path d="M24 15.5v9l6 3.8" stroke="#38bdf8" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round"/>
    </svg>`;
   }
   if (iconKind === 'set') {
    return `<svg viewBox="0 0 48 48" width="50" height="50" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
     <path d="M14 34l2.4-8.4L30.2 11.8a2.6 2.6 0 0 1 3.7 0l2.3 2.3a2.6 2.6 0 0 1 0 3.7L22.4 31.6 14 34z" stroke="#818cf8" stroke-width="2.7" stroke-linejoin="round"/>
     <path d="M27.6 14.4l6 6" stroke="#818cf8" stroke-width="2.6" stroke-linecap="round"/>
    </svg>`;
   }
   if (iconKind === 'ai') {
    return `<svg viewBox="0 0 48 48" width="50" height="50" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
     <path d="M24 9l3.5 10.5L38 23l-10.5 3.5L24 37l-3.5-10.5L10 23l10.5-3.5L24 9z" stroke="#c084fc" stroke-width="2.6" stroke-linejoin="round"/>
    </svg>`;
   }
   return `<svg viewBox="0 0 48 48" width="50" height="50" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
    <path d="M24 10l12.5 7v14L24 38l-12.5-7V17L24 10z" stroke="#94a3b8" stroke-width="2.6" stroke-linejoin="round"/>
    <path d="M24 24l12.5-7M24 24L11.5 17M24 24v14" stroke="#94a3b8" stroke-width="2.4" stroke-linejoin="round"/>
   </svg>`;
  }
  function getAutomationsNodeVisualMeta(nodeType) {
   const t = String(nodeType || '').toLowerCase();
   if (t.includes('respondtowebhook')) {
    return {
     category: 'RESPOND TO WEBHOOK',
     icon: 'fa-reply',
     iconKind: 'webhook',
     badgeBg: 'rgba(244, 63, 142, 0.16)',
     borderColor: '#52525b',
     accentColor: '#f43f8e',
     isIf: false,
     isTrigger: false
    };
   }
   if (t.includes('scheduletrigger') || t.endsWith('.cron')) {
    return {
     category: 'SCHEDULE TRIGGER',
     icon: 'fa-clock',
     iconKind: 'wait',
     badgeBg: 'rgba(16, 185, 129, 0.16)',
     borderColor: '#52525b',
     accentColor: '#10b981',
     isIf: false,
     isTrigger: true
    };
   }
   if (t.includes('webhook') || t.includes('trigger') || t.includes('manual')) {
    return {
     category: 'WEBHOOK TRIGGER',
     icon: 'fa-bolt',
     iconKind: 'webhook',
     badgeBg: 'rgba(244, 63, 142, 0.16)',
     borderColor: '#52525b',
     accentColor: '#f43f8e',
     isIf: false,
     isTrigger: true
    };
   }
   if (t.endsWith('.if') || t.endsWith('.filter') || t.endsWith('.switch') || t === 'if') {
    return {
     category: 'IF / CONDITION',
     icon: 'fa-code-branch',
     iconKind: 'if',
     badgeBg: 'rgba(34, 197, 94, 0.16)',
     borderColor: '#52525b',
     accentColor: '#22c55e',
     isIf: true,
     isTrigger: false
    };
   }
   if (t.endsWith('.wait') || t === 'wait') {
    return {
     category: 'WAIT TIMER',
     icon: 'fa-hourglass-half',
     iconKind: 'wait',
     badgeBg: 'rgba(56, 189, 248, 0.16)',
     borderColor: '#52525b',
     accentColor: '#38bdf8',
     isIf: false,
     isTrigger: false
    };
   }
   if (t.endsWith('.code') || t.endsWith('.function') || t === 'code') {
    return {
     category: 'CODE (JS / PYTHON)',
     icon: 'fa-code',
     iconKind: 'code',
     badgeBg: 'rgba(245, 158, 11, 0.16)',
     borderColor: '#52525b',
     accentColor: '#e59a24',
     isIf: false,
     isTrigger: false
    };
   }
   if (t.includes('httprequest') || t === 'http') {
    return {
     category: 'HTTP REQUEST',
     icon: 'fa-globe',
     iconKind: 'http',
     badgeBg: 'rgba(124, 127, 246, 0.16)',
     borderColor: '#52525b',
     accentColor: '#7c7ff6',
     isIf: false,
     isTrigger: false
    };
   }
   if (t.endsWith('.set') || t === 'set') {
    return {
     category: 'EDIT FIELDS (SET)',
     icon: 'fa-pen-fancy',
     iconKind: 'set',
     badgeBg: 'rgba(129, 140, 248, 0.16)',
     borderColor: '#52525b',
     accentColor: '#818cf8',
     isIf: false,
     isTrigger: false
    };
   }
   if (t.includes('gemini') || t.includes('openai') || t.includes('agent') || t.includes('langchain')) {
    return {
     category: 'AI NODE',
     icon: 'fa-sparkles',
     iconKind: 'ai',
     badgeBg: 'rgba(192, 132, 252, 0.16)',
     borderColor: '#52525b',
     accentColor: '#c084fc',
     isIf: false,
     isTrigger: false
    };
   }
   return {
    category: 'N8N NODE',
    icon: 'fa-cube',
    iconKind: 'default',
    badgeBg: 'rgba(148, 163, 184, 0.16)',
    borderColor: '#52525b',
    accentColor: '#94a3b8',
    isIf: false,
    isTrigger: false
   };
  }
  function summarizeAutomationsNodeSubtitle(node) {
   if (node && node.disabled) {
    return '(Deactivated)';
   }
   const t = String(node.type || '').toLowerCase();
   const p = node.parameters || {};
   if (t.includes('httprequest')) {
    const m = String(p.method || 'GET').toUpperCase();
    const u = String(p.url || '').replace(/^=/, '').trim();
    if (!u) return `${m}: request`;
    return `${m}: ${u}`;
   }
   if (t.endsWith('.wait')) {
    return `Wait ${p.amount || 1} ${p.unit || 'minutes'}`;
   }
   if (t.endsWith('.set')) {
    return 'Edit Fields';
   }
   return '';
  }
  function renderAutomationsCanvasAll() {
   applyAutomationsCanvasReadOnlyUI();
   const isReadOnly = isAutomationsCanvasReadOnly();
   const isUnlocked = Boolean(automationsCanvasCurrentJson && Array.isArray(automationsCanvasCurrentJson.nodes));
   const overlay = document.getElementById('auto-canvas-locked-overlay');
   const toolbar = document.getElementById('auto-canvas-editing-toolbar');
   const statusPill = document.getElementById('auto-canvas-status-pill');
   const sidebarBadge = document.getElementById('automations-canvas-lock-badge');
   const autoLayoutBtn = document.getElementById('auto-canvas-autolayout-btn');
   const nameInput = document.getElementById('auto-canvas-wf-name-input');
   const bridgeInfo = document.getElementById('auto-canvas-trigger-bridge-info');
   const rawJsonArea = document.getElementById('auto-inspector-raw-json-textarea');
   if (overlay) overlay.classList.toggle('hidden', isUnlocked);
   if (toolbar && !isReadOnly) {
    toolbar.classList.toggle('opacity-45', !isUnlocked);
    toolbar.classList.toggle('pointer-events-none', !isUnlocked);
    toolbar.classList.toggle('select-none', !isUnlocked);
   }
   if (autoLayoutBtn) autoLayoutBtn.disabled = !isUnlocked || isReadOnly;
   const fsNameInput = document.getElementById('auto-canvas-fs-name-input');
   const fsAddNodesGroup = document.getElementById('auto-canvas-fs-add-nodes-group');
   if (fsAddNodesGroup && !isReadOnly) {
    fsAddNodesGroup.classList.toggle('opacity-40', !isUnlocked);
    fsAddNodesGroup.classList.toggle('pointer-events-none', !isUnlocked);
   }
   syncAutomationsDeleteWorkflowButtons();
   if (!isUnlocked) {
    if (statusPill) {
     statusPill.className = isReadOnly
      ? 'px-2 py-0.5 rounded text-[10px] font-bold uppercase tracking-wider bg-amber-500/15 text-amber-300 border border-amber-400/35 flex items-center gap-1.5'
      : 'px-2 py-0.5 rounded text-[10px] font-bold uppercase tracking-wider bg-rose-500/15 text-rose-300 border border-rose-500/35 flex items-center gap-1.5';
     statusPill.innerHTML = isReadOnly
      ? `<i class="fas fa-eye text-[9px]"></i><span>Read-Only Mode</span>`
      : `<i class="fas fa-lock text-[9px]"></i><span>Blank Canvas (Locked)</span>`;
    }
    if (sidebarBadge) {
     sidebarBadge.className = 'bg-slate-800 text-slate-400 border border-slate-700 px-2 py-0.5 rounded-full text-[10px] font-bold';
     sidebarBadge.textContent = isReadOnly ? 'READ ONLY' : 'LOCKED';
    }
    if (nameInput) nameInput.value = '';
    if (fsNameInput) fsNameInput.value = '';
    if (bridgeInfo) bridgeInfo.textContent = isReadOnly
     ? 'Read-Only Mode — Select a saved workflow above to inspect nodes'
     : 'No .JSON loaded — Upload or Ask AI to bind internal dashboard events';
    if (rawJsonArea) rawJsonArea.value = '';
    const nodesLayer = document.getElementById('auto-canvas-nodes-layer');
    const edgesSvg = document.getElementById('auto-canvas-edges-svg');
    if (nodesLayer) nodesLayer.innerHTML = '';
    if (edgesSvg) edgesSvg.innerHTML = '';
    const countBadge = document.getElementById('auto-canvas-node-count-badge');
    if (countBadge) countBadge.textContent = '0 nodes • 0 connections';
    renderAutomationsNodeInspector();
    return;
   }
   const wf = automationsCanvasCurrentJson;
   const nodes = wf.nodes || [];
   if (statusPill) {
    statusPill.className = 'px-2 py-0.5 rounded text-[10px] font-bold uppercase tracking-wider bg-emerald-500/15 text-emerald-300 border border-emerald-500/40 flex items-center gap-1.5';
    statusPill.innerHTML = `<i class="fas fa-unlock text-[9px]"></i><span>Unlocked (${nodes.length} Nodes)</span>`;
   }
   if (sidebarBadge) {
    sidebarBadge.className = 'bg-purple-500/20 text-purple-300 border border-purple-400/50 px-2 py-0.5 rounded-full text-[10px] font-bold';
    sidebarBadge.textContent = `${nodes.length} NODES`;
   }
   if (nameInput && document.activeElement !== nameInput) {
    nameInput.value = wf.name || 'Automation Workflow';
   }
   if (fsNameInput && document.activeElement !== fsNameInput) {
    fsNameInput.value = wf.name || 'Automation Workflow';
   }
   // Update Active Toggle UI (Both normal & fullscreen docked buttons)
   const toggleBtn = document.getElementById('auto-canvas-active-toggle-btn');
   const toggleDot = document.getElementById('auto-canvas-active-dot');
   const toggleLbl = document.getElementById('auto-canvas-active-label');
   const fsToggleBtn = document.getElementById('auto-canvas-fs-active-btn');
   const fsToggleDot = document.getElementById('auto-canvas-fs-active-dot');
   const fsToggleLbl = document.getElementById('auto-canvas-fs-active-label');
   if (toggleBtn && toggleDot && toggleLbl) {
    if (automationsCanvasIsActive) {
     toggleBtn.className = 'px-2.5 py-1 rounded-lg bg-emerald-500/15 border border-emerald-500/40 text-emerald-300 text-[11px] font-bold flex items-center gap-1.5 transition-colors cursor-pointer';
     toggleDot.className = 'w-1.5 h-1.5 rounded-full bg-emerald-400';
     toggleLbl.textContent = 'ACTIVE IN DASHBOARD';
    } else {
     toggleBtn.className = 'px-2.5 py-1 rounded-lg bg-[#2a2a2f] border border-[#3f3f46] text-zinc-400 text-[11px] font-bold flex items-center gap-1.5 transition-colors cursor-pointer';
     toggleDot.className = 'w-1.5 h-1.5 rounded-full bg-zinc-500';
     toggleLbl.textContent = 'PAUSED';
    }
   }
   if (fsToggleBtn && fsToggleDot && fsToggleLbl) {
    if (automationsCanvasIsActive) {
     fsToggleBtn.className = 'px-2.5 py-1 rounded-md bg-emerald-500/15 border border-emerald-500/40 text-emerald-300 text-[11px] font-bold flex items-center gap-1.5 cursor-pointer transition-colors';
     fsToggleDot.className = 'w-1.5 h-1.5 rounded-full bg-emerald-400';
     fsToggleLbl.textContent = 'ACTIVE';
    } else {
     fsToggleBtn.className = 'px-2.5 py-1 rounded-md bg-[#2a2a2f] border border-[#3f3f46] text-zinc-400 text-[11px] font-bold flex items-center gap-1.5 cursor-pointer transition-colors';
     fsToggleDot.className = 'w-1.5 h-1.5 rounded-full bg-zinc-500';
     fsToggleLbl.textContent = 'PAUSED';
    }
   }
   // Update Dashboard Webhook / Schedule Bridge Info
   const schedNode = nodes.find(n => {
    const nt = String(n.type || '').toLowerCase();
    return nt.includes('scheduletrigger') || nt.endsWith('.cron');
   });
   const whNode = nodes.find(n => String(n.type || '').toLowerCase().includes('webhook'));
   if (bridgeInfo) {
    if (schedNode) {
     const sp = schedNode.parameters || {};
     const tzLbl = sp.timezone || (wf.settings && wf.settings.timezone) || 'Asia/Manila';
     const firstInt = (sp.rule && Array.isArray(sp.rule.interval) && sp.rule.interval[0]) || null;
     let schedTxt = 'Scheduled Timer';
     if (firstInt) {
      const fLow = String(firstInt.field || 'days').toLowerCase();
      if (fLow === 'cronexpression' && firstInt.expression) {
       schedTxt = `Cron (${firstInt.expression})`;
      } else if (fLow === 'minutes') {
       schedTxt = `Every ${firstInt.minutesInterval || 15} min`;
      } else if (fLow === 'hours') {
       schedTxt = `Every ${firstInt.hoursInterval || 1} hr at :${String(firstInt.triggerAtMinute || 0).padStart(2, '0')}`;
      } else {
       const hr = Number.isFinite(Number(firstInt.triggerAtHour)) ? Number(firstInt.triggerAtHour) : 3;
       const mn = Number.isFinite(Number(firstInt.triggerAtMinute)) ? Number(firstInt.triggerAtMinute) : 0;
       const suf = hr < 12 ? 'AM' : 'PM';
       const h12 = (hr % 12) || 12;
       schedTxt = `Daily at ${String(h12).padStart(2, '0')}:${String(mn).padStart(2, '0')} ${suf}`;
      }
     }
     const savedMeta = (automationsCanvasSavedWorkflows || []).find(w =>
      (automationsCanvasCurrentId && String(w.id || '') === String(automationsCanvasCurrentId))
      || (wf.name && String(w.name || '').trim().toLowerCase() === String(wf.name || '').trim().toLowerCase())
     ) || null;
     const nextRunTxt = savedMeta && savedMeta.scheduled_next_run ? String(savedMeta.scheduled_next_run) : '';
     const isArmed = Boolean(automationsCanvasIsActive && savedMeta && savedMeta.scheduled_job_armed);
     const lastBak = savedMeta && savedMeta.last_backup_sync ? savedMeta.last_backup_sync : null;
     const statusBadge = !automationsCanvasIsActive
      ? `<span class="text-zinc-400 font-bold">⏸️ Schedule Disarmed (Paused)</span>`
      : (isArmed && nextRunTxt
       ? `<span class="text-emerald-300 font-bold">● Armed</span> • <span class="text-gb-cyan font-semibold">Next: ${escapeHtml(nextRunTxt)}</span>`
       : `<span class="text-emerald-300 font-bold">● Native Schedule Trigger</span>`);
     const lastBakHtml = (lastBak && lastBak.timestamp_manila)
      ? ` • <span class="text-zinc-300">Last: ${escapeHtml(String(lastBak.status || '').toUpperCase())} (${escapeHtml(String(lastBak.timestamp_manila))})</span>`
      : '';
     bridgeInfo.innerHTML = `${statusBadge} • <strong class="text-white">${escapeHtml(schedTxt)}</strong> <span class="text-zinc-400">(${escapeHtml(tzLbl)})</span>${lastBakHtml}`;
     bridgeInfo.title = bridgeInfo.textContent || '';
    } else if (whNode) {
     const whPath = (whNode.parameters && whNode.parameters.path) || whNode.webhookId || 'auto-trigger';
     bridgeInfo.innerHTML = `<span class="text-emerald-300 font-bold">● Native In-Dashboard Trigger</span> • Node <strong class="text-white">"${escapeHtml(whNode.name)}"</strong> listens directly to GlennBot events + n8n path <code class="text-gb-cyan">/webhook/${escapeHtml(whPath)}</code>`;
     bridgeInfo.title = bridgeInfo.textContent || '';
    } else {
     bridgeInfo.textContent = 'Manual / Custom Trigger active inside GlennBot Dashboard';
     bridgeInfo.title = bridgeInfo.textContent;
    }
   }
   if (rawJsonArea && document.activeElement !== rawJsonArea) {
    rawJsonArea.value = JSON.stringify(wf, null, 2);
   }
   applyAutomationsCanvasTransform();
   renderAutomationsCanvasNodesAndEdges();
   renderAutomationsNodeInspector();
  }
  function applyAutomationsCanvasTransform() {
   const stage = document.getElementById('auto-canvas-stage');
   const zoomLbl = document.getElementById('auto-canvas-zoom-label');
   const fsZoomLbl = document.getElementById('auto-canvas-fs-zoom-label');
   if (stage) {
    stage.style.transform = `translate(${Math.round(automationsCanvasPanX)}px, ${Math.round(automationsCanvasPanY)}px) scale(${automationsCanvasZoom.toFixed(2)})`;
   }
   const pctText = `${Math.round(automationsCanvasZoom * 100)}%`;
   if (zoomLbl) zoomLbl.textContent = pctText;
   if (fsZoomLbl) fsZoomLbl.textContent = pctText;
  }
  function zoomAutomationsCanvas(delta) {
   automationsCanvasZoom = Math.min(1.8, Math.max(0.25, automationsCanvasZoom + delta));
   applyAutomationsCanvasTransform();
  }
  function onAutomationsCanvasWheel(e) {
   if (!automationsCanvasCurrentJson) return;
   e.preventDefault();
   const delta = e.deltaY < 0 ? 0.08 : -0.08;
   zoomAutomationsCanvas(delta);
  }
  function resetAutomationsCanvasViewport() {
   fitAutomationsCanvasNodesToViewport();
  }
  function fitAutomationsCanvasNodesToViewport() {
   const viewport = document.getElementById('auto-canvas-viewport');
   const nodes = (automationsCanvasCurrentJson && automationsCanvasCurrentJson.nodes) || [];
   if (!viewport || nodes.length === 0) {
    automationsCanvasZoom = 0.95;
    automationsCanvasPanX = 40;
    automationsCanvasPanY = automationsCanvasIsFullscreen ? 95 : 40;
    applyAutomationsCanvasTransform();
    return;
   }
   const NODE_W = 92;
   const NODE_H = 152;
   let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
   nodes.forEach(n => {
    const x = Number(n.position && n.position[0]) || 0;
    const y = Number(n.position && n.position[1]) || 0;
    if (x - 40 < minX) minX = x - 40;
    if (y - 36 < minY) minY = y - 36;
    if (x + NODE_W + 64 > maxX) maxX = x + NODE_W + 64;
    if (y + NODE_H > maxY) maxY = y + NODE_H;
   });
   const graphW = Math.max(300, maxX - minX);
   const graphH = Math.max(180, maxY - minY);
   const rect = viewport.getBoundingClientRect();
   const vw = Math.max(400, rect.width || window.innerWidth);
   const vh = Math.max(300, rect.height || window.innerHeight);
   const topPad = 36;
   const bottomPad = 36;
   const rightPad = (automationsCanvasIsFullscreen && automationsCanvasFloatingDrawerOpen) ? 430 : 32;
   const leftPad = 32;
   const availW = Math.max(260, vw - leftPad - rightPad);
   const availH = Math.max(180, vh - topPad - bottomPad);
   const scaleX = availW / graphW;
   const scaleY = availH / graphH;
   automationsCanvasZoom = Math.min(1.15, Math.max(0.25, Math.min(scaleX, scaleY)));
   automationsCanvasPanX = Math.round(leftPad + (availW - graphW * automationsCanvasZoom) / 2 - minX * automationsCanvasZoom);
   automationsCanvasPanY = Math.round(topPad + (availH - graphH * automationsCanvasZoom) / 2 - minY * automationsCanvasZoom);
   applyAutomationsCanvasTransform();
  }
  function autoLayoutAutomationsCanvasNodes() {
   if (guardAutomationsReadOnlyAction()) return;
   if (!automationsCanvasCurrentJson || !Array.isArray(automationsCanvasCurrentJson.nodes)) return;
   automationsCanvasCurrentJson.nodes.forEach((n, idx) => {
    n.position = [100 + idx * 250, 240];
   });
   renderAutomationsCanvasNodesAndEdges();
   fitAutomationsCanvasNodesToViewport();
   syncRawJsonTextareaFromCanvas();
  }
  function toggleAutomationsCanvasFullscreen(forceState) {
   automationsCanvasIsFullscreen = typeof forceState === 'boolean' ? forceState : !automationsCanvasIsFullscreen;
   const mainCard = document.getElementById('auto-canvas-main-card');
   const normalSubbar = document.getElementById('auto-canvas-normal-subbar');
   const floatingHud = document.getElementById('auto-canvas-floating-hud');
   const traceFooter = document.getElementById('auto-canvas-trace-footer');
   const inspectorPanel = document.getElementById('auto-canvas-inspector-panel');
   const closeDrawerBtn = document.getElementById('auto-insp-close-floating-btn');
   if (!mainCard) return;
   if (automationsCanvasIsFullscreen) {
    // Fullscreen n8n Mode: 100vw x 100vh with docked charcoal top bar & footer (ZERO overlap with Executions sidebar!)
    mainCard.className = 'fixed inset-0 z-[9990] w-screen h-screen bg-[#1a1a1a] overflow-hidden flex flex-col';
    mainCard.style.height = '100vh';
    if (normalSubbar) normalSubbar.classList.add('hidden');
    if (floatingHud) floatingHud.classList.remove('hidden');
    if (traceFooter) {
     traceFooter.className = 'shrink-0 px-4 py-1.5 bg-[#222226] border-t border-[#323238] text-[11px] text-zinc-400 flex items-center justify-between gap-4 z-30';
    }
    if (closeDrawerBtn) {
     closeDrawerBtn.classList.remove('hidden');
     closeDrawerBtn.classList.add('flex');
    }
    // Start with pure unobstructed canvas by default; user can click any node or click "Inspector / Logs"
    automationsCanvasFloatingDrawerOpen = false;
    syncAutomationsCanvasFloatingDrawerUI();
    setTimeout(() => fitAutomationsCanvasNodesToViewport(), 50);
    showToast('⛶ Fullscreen n8n Canvas Mode active! Click any node or Inspector / Logs, or press ESC to exit.');
   } else {
    // Restore Normal Dashboard Split Mode (Authentic n8n Charcoal Split Workspace)
    mainCard.className = 'xl:col-span-8 bg-[#1a1a1a] rounded-xl border border-[#323238] overflow-hidden relative flex flex-col min-h-[540px] lg:h-full shadow-[0_8px_30px_rgba(0,0,0,0.45)]';
    mainCard.style.height = '';
    if (normalSubbar) normalSubbar.classList.remove('hidden');
    if (floatingHud) floatingHud.classList.add('hidden');
    if (traceFooter) {
     traceFooter.className = 'shrink-0 px-4 py-1.5 bg-[#222226] border-t border-[#323238] text-[11px] text-zinc-400 flex items-center justify-between gap-4 z-30';
    }
    if (closeDrawerBtn) {
     closeDrawerBtn.classList.add('hidden');
     closeDrawerBtn.classList.remove('flex');
    }
    if (inspectorPanel) {
     inspectorPanel.className = 'xl:col-span-4 bg-[#1e1e22] rounded-xl border border-[#323238] flex flex-col overflow-hidden min-h-[540px] lg:h-full shadow-[0_8px_30px_rgba(0,0,0,0.45)]';
     inspectorPanel.style.top = '';
     inspectorPanel.style.bottom = '';
     inspectorPanel.style.height = '';
    }
    setTimeout(() => fitAutomationsCanvasNodesToViewport(), 50);
   }
  }
  function toggleAutomationsCanvasFloatingDrawer(forceOpen) {
   if (!automationsCanvasIsFullscreen) return;
   automationsCanvasFloatingDrawerOpen = typeof forceOpen === 'boolean' ? forceOpen : !automationsCanvasFloatingDrawerOpen;
   syncAutomationsCanvasFloatingDrawerUI();
   setTimeout(() => fitAutomationsCanvasNodesToViewport(), 40);
  }
  function syncAutomationsCanvasFloatingDrawerUI() {
   const inspectorPanel = document.getElementById('auto-canvas-inspector-panel');
   const drawerBtn = document.getElementById('auto-canvas-fs-drawer-btn');
   const floatingHud = document.getElementById('auto-canvas-floating-hud');
   const traceFooter = document.getElementById('auto-canvas-trace-footer');
   if (!inspectorPanel || !automationsCanvasIsFullscreen) return;
   if (automationsCanvasFloatingDrawerOpen) {
    const topOffset = floatingHud ? Math.max(48, floatingHud.offsetHeight) : 84;
    const bottomOffset = traceFooter ? Math.max(32, traceFooter.offsetHeight) : 36;
    inspectorPanel.className = 'fixed right-0 w-[410px] max-w-[92vw] z-[9995] bg-[#1e1e22] border-l border-[#323238] shadow-[-12px_0_40px_rgba(0,0,0,0.55)] flex flex-col overflow-hidden';
    inspectorPanel.style.top = `${topOffset}px`;
    inspectorPanel.style.bottom = `${bottomOffset}px`;
    inspectorPanel.style.height = 'auto';
    if (drawerBtn) {
     drawerBtn.className = 'px-2.5 py-1 rounded-md bg-[#ff6d5a]/18 border border-[#ff6d5a]/55 text-[#ffd4ce] text-[11px] font-bold flex items-center gap-1.5 cursor-pointer transition-colors';
    }
   } else {
    inspectorPanel.className = 'hidden';
    inspectorPanel.style.top = '';
    inspectorPanel.style.bottom = '';
    inspectorPanel.style.height = '';
    if (drawerBtn) {
     drawerBtn.className = 'px-2.5 py-1 rounded-md bg-[#2a2a2f] hover:bg-[#36363d] border border-[#3f3f46] text-zinc-100 text-[11px] font-bold flex items-center gap-1.5 cursor-pointer transition-colors';
    }
   }
  }
  document.addEventListener('keydown', function(e) {
   if (e.key === 'Escape' && automationsCanvasIsFullscreen) {
    if (automationsCanvasFloatingDrawerOpen) {
     toggleAutomationsCanvasFloatingDrawer(false);
    } else {
     toggleAutomationsCanvasFullscreen(false);
    }
   }
  });
  window.addEventListener('resize', function() {
   if (automationsCanvasIsFullscreen && automationsCanvasFloatingDrawerOpen) {
    syncAutomationsCanvasFloatingDrawerUI();
   }
  });
  function renderAutomationsCanvasNodesAndEdges() {
   const nodesLayer = document.getElementById('auto-canvas-nodes-layer');
   const edgesSvg = document.getElementById('auto-canvas-edges-svg');
   const countBadge = document.getElementById('auto-canvas-node-count-badge');
   if (!nodesLayer || !edgesSvg || !automationsCanvasCurrentJson) return;
   const isReadOnly = isAutomationsCanvasReadOnly();
   const nodes = automationsCanvasCurrentJson.nodes || [];
   const connections = automationsCanvasCurrentJson.connections || {};
   const nodeMap = {};
   const outgoingCountMap = {};
   nodes.forEach(n => {
    nodeMap[n.name] = n;
    outgoingCountMap[n.name] = 0;
   });
   const NODE_W = 92;
   const NODE_H = 92;
   const showExecTrace = automationsCanvasViewMode === 'executions';
   const takenEdgeMap = {};
   if (showExecTrace && Array.isArray(automationsCanvasLastEdgesTaken)) {
    automationsCanvasLastEdgesTaken.forEach(te => {
     if (te && te.from && te.to) {
      const key = `${te.from}>>>${te.to}>>>${Number(te.branch_index || 0)}`;
      takenEdgeMap[key] = te;
      const fallbackKey = `${te.from}>>>${te.to}`;
      if (!takenEdgeMap[fallbackKey]) takenEdgeMap[fallbackKey] = te;
     }
    });
   }
   // 1. Render Authentic n8n Neutral-Gray / Green Execution Bezier Edges & Crisp Arrowheads
   let edgeCount = 0;
   let svgHtml = `
    <defs>
     <marker id="n8n-arrow-gray" markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto">
      <path d="M0,0.5 L6.5,3.5 L0,6.5 Z" fill="#858891" />
     </marker>
     <marker id="n8n-arrow-green" markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto">
      <path d="M0,0.5 L6.5,3.5 L0,6.5 Z" fill="#2ecc71" />
     </marker>
     <marker id="n8n-arrow-red" markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto">
      <path d="M0,0.5 L6.5,3.5 L0,6.5 Z" fill="#ef4444" />
     </marker>
     <marker id="n8n-arrow-cyan" markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto">
      <path d="M0,0.5 L6.5,3.5 L0,6.5 Z" fill="#38bdf8" />
     </marker>
    </defs>
   `;
   Object.keys(connections).forEach(srcName => {
    const srcNode = nodeMap[srcName];
    if (!srcNode) return;
    const srcMeta = getAutomationsNodeVisualMeta(srcNode.type);
    const mainBranches = (connections[srcName] && connections[srcName].main) || [];
    mainBranches.forEach((branchEdges, branchIdx) => {
     if (!Array.isArray(branchEdges)) return;
     branchEdges.forEach(edge => {
      if (!edge || !edge.node || !nodeMap[edge.node]) return;
      const dstNode = nodeMap[edge.node];
      edgeCount++;
      outgoingCountMap[srcName] = (outgoingCountMap[srcName] || 0) + 1;
      const x1 = (Number(srcNode.position[0]) || 0) + NODE_W + 4;
      const y1 = (Number(srcNode.position[1]) || 0) + (srcMeta.isIf ? (branchIdx === 0 ? 30 : 62) : NODE_H / 2);
      const x2 = (Number(dstNode.position[0]) || 0) - 4;
      const y2 = (Number(dstNode.position[1]) || 0) + NODE_H / 2;
      const dist = Math.abs(x2 - x1);
      const dx = Math.max(48, Math.min(160, dist * 0.45));
      const pathD = `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`;
      const takenEdge = showExecTrace
       ? (takenEdgeMap[`${srcName}>>>${edge.node}>>>${branchIdx}`] || (!srcMeta.isIf ? takenEdgeMap[`${srcName}>>>${edge.node}`] : null))
       : null;
      const dstTrace = showExecTrace ? automationsCanvasLastTraceByNode[edge.node] : null;
      let edgeStroke = '#858891';
      let markerId = 'n8n-arrow-gray';
      let strokeWidth = '2';
      if (takenEdge) {
       const edgeSt = String((dstTrace && dstTrace.status) || takenEdge.status || 'success').toLowerCase();
       if (edgeSt === 'error') {
        edgeStroke = '#ef4444';
        markerId = 'n8n-arrow-red';
       } else if (edgeSt === 'running') {
        edgeStroke = '#38bdf8';
        markerId = 'n8n-arrow-cyan';
       } else {
        edgeStroke = '#2ecc71';
        markerId = 'n8n-arrow-green';
       }
       strokeWidth = '2.2';
      }
      const strokeOpacity = (srcNode.disabled || dstNode.disabled) ? '0.38' : '0.94';
      svgHtml += `<path d="${pathD}" fill="none" stroke="${edgeStroke}" stroke-width="${strokeWidth}" stroke-opacity="${strokeOpacity}" marker-end="url(#${markerId})" />`;
      if (takenEdge) {
       const itemsCount = Number(takenEdge.items_count || 1);
       const itemLbl = itemsCount === 1 ? '1 item' : `${itemsCount} items`;
       const midX = (x1 + x2) / 2;
       const midY = (y1 + y2) / 2 - 7;
       svgHtml += `<text x="${midX}" y="${midY}" text-anchor="middle" fill="#a1a1aa" font-size="9.5" font-weight="600" font-family="system-ui, -apple-system, sans-serif" style="paint-order:stroke;stroke:#1a1a1a;stroke-width:5px;stroke-linejoin:round;">${itemLbl}</text>`;
      }
      if (srcMeta.isIf) {
       const lbl = branchIdx === 0 ? 'true' : 'false';
       svgHtml += `<text x="${x1 + 11}" y="${y1 + 3.5}" fill="${takenEdge ? '#d4d4d8' : '#a1a1aa'}" font-size="10.5" font-weight="500" font-family="system-ui, -apple-system, sans-serif" style="paint-order:stroke;stroke:#1a1a1a;stroke-width:5px;stroke-linejoin:round;">${lbl}</text>`;
      } else if (srcMeta.isTrigger && branchIdx === 0 && outgoingCountMap[srcName] === 1) {
       const methodLbl = String((srcNode.parameters && srcNode.parameters.httpMethod) || 'POST').toUpperCase();
       svgHtml += `<text x="${x1 + 12}" y="${y1 + 3.5}" fill="#a1a1aa" font-size="9.5" font-weight="600" font-family="system-ui, -apple-system, sans-serif" style="paint-order:stroke;stroke:#1a1a1a;stroke-width:5px;stroke-linejoin:round;">${escapeHtml(methodLbl)}</text>`;
      }
     });
    });
   });
   edgesSvg.innerHTML = svgHtml;
   // 2. Render Authentic n8n Square/Trigger Node Tiles + Floating 5-Icon Hover Bubble Menus
   let nodesHtml = '';
   nodes.forEach((node) => {
    const meta = getAutomationsNodeVisualMeta(node.type);
    const x = Number(node.position[0]) || 0;
    const y = Number(node.position[1]) || 0;
    const isSelected = automationsCanvasSelectedNodeName === node.name;
    const isDisabled = Boolean(node.disabled);
    const isMenuOpen = automationsCanvasOpenMenuNode === node.name || automationsCanvasOpenLeafAddNode === node.name;
    const traceInfo = showExecTrace ? automationsCanvasLastTraceByNode[node.name] : null;
    const subtitle = summarizeAutomationsNodeSubtitle(node);
    const encodedName = encodeURIComponent(node.name);
    const isLeafNode = !meta.isIf && (outgoingCountMap[node.name] || 0) === 0;
    let traceClass = '';
    let traceBadgeHtml = '';
    if (traceInfo) {
     const st = String(traceInfo.status || '').toLowerCase();
     if (st === 'success') {
      traceClass = ' is-trace-ok';
      traceBadgeHtml = `<span class="n8n-exec-status-badge is-ok" title="Succeeded in ${traceInfo.duration_ms || 0}ms"><svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M3 8.5l3.2 3.2L13 4.8"/></svg></span>`;
     } else if (st === 'error') {
      traceClass = ' is-trace-err';
      traceBadgeHtml = `<span class="n8n-exec-status-badge is-err" title="Error: ${escapeHtml(traceInfo.detail || 'Node failed')}"><svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M8 2.2L14.2 13H1.8L8 2.2z"/><path d="M8 6.2v3.2"/><circle cx="8" cy="11.4" r="0.6" fill="currentColor"/></svg></span>`;
     } else if (st === 'running') {
      traceClass = ' is-trace-running';
      traceBadgeHtml = `<span class="n8n-exec-status-badge is-running" title="Running live..."><i class="fas fa-circle-notch fa-spin text-[12px]"></i></span>`;
     }
    }
    // Micro setting badges (retry / continueOnFail) matching n8n top-right corner icons
    let microBadges = '';
    if (node.retryOnFail) {
     microBadges += `<svg viewBox="0 0 16 16" width="11" height="11" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" title="Retry On Fail"><path d="M13 8a5 5 0 1 1-1.3-3.4"/><path d="M13 3.2v2.6h-2.6"/></svg>`;
    }
    if (node.onError === 'continueRegularOutput' || node.onError === 'continueErrorOutput' || node.continueOnFail) {
     microBadges += `<svg viewBox="0 0 16 16" width="11" height="11" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" title="Continue On Error"><path d="M3 8h9"/><path d="M9 4.5L12.5 8 9 11.5"/></svg>`;
    }
    // Floating Hover Bubble Menu above node (Play, Power, Trash, Sparkle, Executions, More)
    const hoverBarHtml = isReadOnly ? `
     <div class="n8n-hover-bridge" onmousedown="event.stopPropagation()" onclick="event.stopPropagation()">
      <div class="n8n-hover-bar">
       <button type="button" class="n8n-hover-btn" title="Inspect Node Parameters" aria-label="Inspect ${escapeHtml(node.name)}"
        onclick="selectAutomationNodeFromBubble(event, decodeURIComponent('${encodedName}'))">
        <svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M2.5 4.5h11M2.5 8h11M2.5 11.5h11"/><circle cx="6" cy="4.5" r="1.5" fill="currentColor"/><circle cx="10.5" cy="8" r="1.5" fill="currentColor"/><circle cx="5" cy="11.5" r="1.5" fill="currentColor"/></svg>
       </button>
       <button type="button" class="n8n-hover-btn" title="View Live Executions" aria-label="View Executions for ${escapeHtml(node.name)}"
        onclick="setAutomationsCanvasViewMode('executions')">
        <svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><circle cx="8" cy="8" r="5.8"/><path d="M8 4.8v3.4l2.4 1.5"/></svg>
       </button>
       <button type="button" class="n8n-hover-btn" title="Copy Node JSON" aria-label="Copy JSON for ${escapeHtml(node.name)}"
        onclick="copyAutomationNodeJsonByName(event, decodeURIComponent('${encodedName}'))">
        <svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><rect x="5.5" y="5.5" width="8" height="8" rx="1.5"/><path d="M3.5 10.5h-.5a1.5 1.5 0 0 1-1.5-1.5V3A1.5 1.5 0 0 1 3 1.5h6A1.5 1.5 0 0 1 10.5 3v.5"/></svg>
       </button>
      </div>
     </div>
    ` : `
     <div class="n8n-hover-bridge" onmousedown="event.stopPropagation()" onclick="event.stopPropagation()">
      <div class="n8n-hover-bar">
       <button type="button" class="n8n-hover-btn" title="Execute / Test Workflow" aria-label="Run workflow from ${escapeHtml(node.name)}"
        onclick="executeAutomationsCanvasWorkflowTest()">
        <svg viewBox="0 0 16 16" width="12" height="12" fill="currentColor"><path d="M4.2 2.8a.7.7 0 0 1 1.05-.6l8.1 5.2a.7.7 0 0 1 0 1.2l-8.1 5.2a.7.7 0 0 1-1.05-.6V2.8z"/></svg>
       </button>
       <button type="button" class="n8n-hover-btn ${isDisabled ? 'is-active-warn' : ''}" title="${isDisabled ? 'Activate Node' : 'Deactivate Node'}" aria-label="Toggle ${escapeHtml(node.name)}"
        onclick="toggleAutomationNodeDisabled(event, decodeURIComponent('${encodedName}'))">
        <svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"><path d="M8 2.2v5.2"/><path d="M4.6 4.4a5.2 5.2 0 1 0 6.8 0"/></svg>
       </button>
       <button type="button" class="n8n-hover-btn is-danger" title="Delete Node" aria-label="Delete ${escapeHtml(node.name)}"
        onclick="deleteAutomationNodeByName(event, decodeURIComponent('${encodedName}'))">
        <svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M2.5 4.2h11"/><path d="M6 4.2V2.8a.8.8 0 0 1 .8-.8h2.4a.8.8 0 0 1 .8.8v1.4"/><path d="M4 4.2l.7 8.8a1.2 1.2 0 0 0 1.2 1.1h4.2a1.2 1.2 0 0 0 1.2-1.1l.7-8.8"/><path d="M6.6 7v4.2M9.4 7v4.2"/></svg>
       </button>
       <button type="button" class="n8n-hover-btn" title="View Live Executions" aria-label="View Executions"
        onclick="setAutomationsCanvasViewMode('executions')">
        <svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><circle cx="8" cy="8" r="5.8"/><path d="M8 4.8v3.4l2.4 1.5"/></svg>
       </button>
       <button type="button" class="n8n-hover-btn" title="Edit with Ask AI" aria-label="Ask AI about ${escapeHtml(node.name)}"
        onclick="openAskAiN8nModal()">
        <svg viewBox="0 0 16 16" width="13" height="13" fill="currentColor"><path d="M8 1.5l1.6 4.9L14.5 8l-4.9 1.6L8 14.5l-1.6-4.9L1.5 8l4.9-1.6L8 1.5z"/></svg>
       </button>
       <div style="position:relative;">
        <button type="button" class="n8n-hover-btn" title="More Actions" aria-label="More actions for ${escapeHtml(node.name)}"
         onclick="toggleAutomationNodeMoreMenu(event, decodeURIComponent('${encodedName}'))">
         <svg viewBox="0 0 16 16" width="13" height="13" fill="currentColor"><circle cx="3.2" cy="8" r="1.4"/><circle cx="8" cy="8" r="1.4"/><circle cx="12.8" cy="8" r="1.4"/></svg>
        </button>
        <div class="n8n-node-popover ${automationsCanvasOpenMenuNode === node.name ? 'is-open' : ''}">
         <button type="button" onclick="selectAutomationNodeFromBubble(event, decodeURIComponent('${encodedName}'))"><i class="fas fa-sliders-h text-purple-400 w-3.5"></i><span>Inspect Node</span></button>
         <button type="button" onclick="duplicateAutomationNodeByName(event, decodeURIComponent('${encodedName}'))"><i class="fas fa-clone text-sky-400 w-3.5"></i><span>Duplicate Node</span></button>
         <button type="button" onclick="copyAutomationNodeJsonByName(event, decodeURIComponent('${encodedName}'))"><i class="fas fa-copy text-emerald-400 w-3.5"></i><span>Copy Node JSON</span></button>
        </div>
       </div>
      </div>
     </div>
    `;
    // Terminal + stub on leaf nodes (matches n8n trailing + button)
    const leafStubHtml = isLeafNode ? `
     <div class="n8n-leaf-stub" onmousedown="event.stopPropagation()" onclick="event.stopPropagation()">
      <div class="n8n-leaf-line"></div>
      <div style="position:relative;">
       <button type="button" class="n8n-leaf-plus-btn" title="${isReadOnly ? 'End of branch' : 'Add connected node'}" aria-label="Add node after ${escapeHtml(node.name)}"
        onclick="${isReadOnly ? 'return false;' : `toggleAutomationLeafAddMenu(event, decodeURIComponent('${encodedName}'))`}"
        style="${isReadOnly ? 'cursor:default;opacity:0.65;' : ''}">+</button>
       ${!isReadOnly ? `
        <div class="n8n-node-popover ${automationsCanvasOpenLeafAddNode === node.name ? 'is-open' : ''}" style="left:0;right:auto;">
         <button type="button" onclick="addConnectedNodeFromLeaf(event, decodeURIComponent('${encodedName}'), 'httpRequest')"><i class="fas fa-globe text-indigo-400 w-3.5"></i><span>HTTP Request</span></button>
         <button type="button" onclick="addConnectedNodeFromLeaf(event, decodeURIComponent('${encodedName}'), 'code')"><i class="fas fa-code text-amber-400 w-3.5"></i><span>Code (JS)</span></button>
         <button type="button" onclick="addConnectedNodeFromLeaf(event, decodeURIComponent('${encodedName}'), 'if')"><i class="fas fa-code-branch text-emerald-400 w-3.5"></i><span>IF Condition</span></button>
         <button type="button" onclick="addConnectedNodeFromLeaf(event, decodeURIComponent('${encodedName}'), 'wait')"><i class="fas fa-clock text-sky-400 w-3.5"></i><span>Wait Timer</span></button>
         <button type="button" onclick="addConnectedNodeFromLeaf(event, decodeURIComponent('${encodedName}'), 'set')"><i class="fas fa-pen text-violet-400 w-3.5"></i><span>Edit Fields</span></button>
        </div>
       ` : ''}
      </div>
     </div>
    ` : '';
    nodesHtml += `
     <div data-node-name="${encodedName}"
      class="n8n-node-wrap${isSelected ? ' is-selected' : ''}${isDisabled ? ' is-disabled' : ''}${isMenuOpen ? ' is-menu-open' : ''}${traceClass}"
      style="left: ${x}px; top: ${y}px;">
      ${hoverBarHtml}
      ${meta.isTrigger ? `
       <div class="n8n-trigger-bolt" title="Trigger Node">
        <svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor"><path d="M9.6 1.2L3.3 9.1h4.1l-1 5.7 6.3-7.9H8.6l1-5.7z"/></svg>
       </div>
      ` : ''}
      <div class="n8n-node-tile${meta.isTrigger ? ' is-trigger' : ''}"
       onmousedown="onAutomationsNodeMouseDown(event, decodeURIComponent('${encodedName}'))"
       title="${escapeHtml(node.name)} (${escapeHtml(meta.category)})">
       ${!meta.isTrigger ? `<div class="n8n-port-in"></div>` : ''}
       ${meta.isIf ? `
        <div class="n8n-port-out" style="top: 30px; transform: translateY(-50%);"></div>
        <div class="n8n-port-out" style="top: 62px; transform: translateY(-50%);"></div>
       ` : `
        <div class="n8n-port-out" style="top: 50%; transform: translateY(-50%);"></div>
       `}
       ${microBadges ? `<div class="n8n-node-micro-badges">${microBadges}</div>` : ''}
       ${getAutomationsN8nNodeSvgIcon(meta.iconKind)}
       ${traceBadgeHtml}
      </div>
      ${leafStubHtml}
      <div class="n8n-node-caption">
       <div class="n8n-node-title">${escapeHtml(node.name)}</div>
       ${subtitle ? `<div class="n8n-node-sub">${escapeHtml(subtitle)}</div>` : ''}
      </div>
     </div>
    `;
   });
   nodesLayer.innerHTML = nodesHtml;
   if (countBadge) {
    countBadge.textContent = `${nodes.length} node(s) • ${edgeCount} connection(s)`;
   }
  }
  function selectAutomationNodeFromBubble(e, nodeName) {
   if (e) e.stopPropagation();
   automationsCanvasOpenMenuNode = '';
   automationsCanvasOpenLeafAddNode = '';
   automationsCanvasSelectedNodeName = nodeName;
   renderAutomationsCanvasNodesAndEdges();
   renderAutomationsNodeInspector();
   switchAutomationsInspectorTab('node');
   if (automationsCanvasIsFullscreen) {
    automationsCanvasFloatingDrawerOpen = true;
    syncAutomationsCanvasFloatingDrawerUI();
   }
  }
  function toggleAutomationNodeDisabled(e, nodeName) {
   if (e) e.stopPropagation();
   if (guardAutomationsReadOnlyAction()) return;
   if (!automationsCanvasCurrentJson || !Array.isArray(automationsCanvasCurrentJson.nodes)) return;
   const node = automationsCanvasCurrentJson.nodes.find(n => n.name === nodeName);
   if (!node) return;
   node.disabled = !Boolean(node.disabled);
   automationsCanvasSelectedNodeName = nodeName;
   renderAutomationsCanvasAll();
   showToast(node.disabled ? `⏸️ Deactivated node "${nodeName}"` : `✅ Activated node "${nodeName}"`);
  }
  function deleteAutomationNodeByName(e, nodeName) {
   if (e) e.stopPropagation();
   if (guardAutomationsReadOnlyAction()) return;
   automationsCanvasOpenMenuNode = '';
   automationsCanvasOpenLeafAddNode = '';
   automationsCanvasSelectedNodeName = nodeName;
   deleteSelectedAutomationNode();
   showToast(`🗑️ Deleted node "${nodeName}"`);
  }
  function duplicateAutomationNodeByName(e, nodeName) {
   if (e) e.stopPropagation();
   if (guardAutomationsReadOnlyAction()) return;
   if (!automationsCanvasCurrentJson || !Array.isArray(automationsCanvasCurrentJson.nodes)) return;
   const src = automationsCanvasCurrentJson.nodes.find(n => n.name === nodeName);
   if (!src) return;
   const clone = JSON.parse(JSON.stringify(src));
   let copyName = `${src.name} (Copy)`;
   let n = 2;
   while (automationsCanvasCurrentJson.nodes.some(item => item.name === copyName)) {
    copyName = `${src.name} (Copy ${n++})`;
   }
   clone.id = 'node_copy_' + Date.now();
   clone.name = copyName;
   clone.position = [(Number(src.position && src.position[0]) || 120) + 48, (Number(src.position && src.position[1]) || 220) + 120];
   automationsCanvasCurrentJson.nodes.push(clone);
   automationsCanvasOpenMenuNode = '';
   automationsCanvasSelectedNodeName = clone.name;
   renderAutomationsCanvasAll();
   showToast(`📋 Duplicated "${src.name}" as "${clone.name}"`);
  }
  function copyAutomationNodeJsonByName(e, nodeName) {
   if (e) e.stopPropagation();
   if (!automationsCanvasCurrentJson || !Array.isArray(automationsCanvasCurrentJson.nodes)) return;
   const src = automationsCanvasCurrentJson.nodes.find(n => n.name === nodeName);
   if (!src) return;
   navigator.clipboard.writeText(JSON.stringify(src, null, 2));
   automationsCanvasOpenMenuNode = '';
   renderAutomationsCanvasNodesAndEdges();
   showToast(`📋 Copied "${src.name}" node JSON!`);
  }
  function toggleAutomationNodeMoreMenu(e, nodeName) {
   if (e) e.stopPropagation();
   automationsCanvasOpenLeafAddNode = '';
   automationsCanvasOpenMenuNode = automationsCanvasOpenMenuNode === nodeName ? '' : nodeName;
   renderAutomationsCanvasNodesAndEdges();
  }
  function toggleAutomationLeafAddMenu(e, nodeName) {
   if (e) e.stopPropagation();
   automationsCanvasOpenMenuNode = '';
   automationsCanvasOpenLeafAddNode = automationsCanvasOpenLeafAddNode === nodeName ? '' : nodeName;
   renderAutomationsCanvasNodesAndEdges();
  }
  function addConnectedNodeFromLeaf(e, leafNodeName, kind) {
   if (e) e.stopPropagation();
   automationsCanvasOpenLeafAddNode = '';
   automationsCanvasSelectedNodeName = leafNodeName;
   addGenericNodeToAutomationsCanvas(kind);
  }
  function onAutomationsNodeMouseDown(e, nodeName) {
   e.stopPropagation();
   if (automationsCanvasOpenMenuNode || automationsCanvasOpenLeafAddNode) {
    automationsCanvasOpenMenuNode = '';
    automationsCanvasOpenLeafAddNode = '';
   }
   const wasSelected = automationsCanvasSelectedNodeName === nodeName;
   automationsCanvasSelectedNodeName = nodeName;
   renderAutomationsCanvasNodesAndEdges();
   renderAutomationsNodeInspector();
   // In Fullscreen Mode, clicking a node opens the Floating Inspector Drawer on Node Config tab
   if (automationsCanvasIsFullscreen) {
    automationsCanvasFloatingDrawerOpen = true;
    syncAutomationsCanvasFloatingDrawerUI();
    if (!wasSelected) {
     switchAutomationsInspectorTab('node');
    }
   }
   const node = (automationsCanvasCurrentJson && automationsCanvasCurrentJson.nodes || []).find(n => n.name === nodeName);
   if (!node) return;
   automationsCanvasDragState = {
    mode: 'node',
    nodeName: nodeName,
    startMouseX: e.clientX,
    startMouseY: e.clientY,
    origX: Number(node.position[0]) || 0,
    origY: Number(node.position[1]) || 0
   };
  }
  function onAutomationsCanvasViewportMouseDown(e) {
   const execFilterPop = document.getElementById('auto-exec-filter-popover');
   if (execFilterPop) execFilterPop.classList.remove('is-open');
   if (!automationsCanvasCurrentJson) return;
   if (automationsCanvasOpenMenuNode || automationsCanvasOpenLeafAddNode) {
    automationsCanvasOpenMenuNode = '';
    automationsCanvasOpenLeafAddNode = '';
    renderAutomationsCanvasNodesAndEdges();
   }
   automationsCanvasDragState = {
    mode: 'pan',
    startMouseX: e.clientX,
    startMouseY: e.clientY,
    origPanX: automationsCanvasPanX,
    origPanY: automationsCanvasPanY
   };
  }
  function onAutomationsCanvasViewportMouseMove(e) {
   if (!automationsCanvasDragState) return;
   if (automationsCanvasDragState.mode === 'pan') {
    automationsCanvasPanX = automationsCanvasDragState.origPanX + (e.clientX - automationsCanvasDragState.startMouseX);
    automationsCanvasPanY = automationsCanvasDragState.origPanY + (e.clientY - automationsCanvasDragState.startMouseY);
    applyAutomationsCanvasTransform();
   } else if (automationsCanvasDragState.mode === 'node' && automationsCanvasCurrentJson) {
    const node = (automationsCanvasCurrentJson.nodes || []).find(n => n.name === automationsCanvasDragState.nodeName);
    if (!node) return;
    const dx = (e.clientX - automationsCanvasDragState.startMouseX) / automationsCanvasZoom;
    const dy = (e.clientY - automationsCanvasDragState.startMouseY) / automationsCanvasZoom;
    node.position = [
     Math.max(20, Math.round(automationsCanvasDragState.origX + dx)),
     Math.max(20, Math.round(automationsCanvasDragState.origY + dy))
    ];
    renderAutomationsCanvasNodesAndEdges();
   }
  }
  function onAutomationsCanvasViewportMouseUp() {
   if (automationsCanvasDragState && automationsCanvasDragState.mode === 'node') {
    syncRawJsonTextareaFromCanvas();
   }
   automationsCanvasDragState = null;
  }
  function switchAutomationsInspectorTab(tab) {
   const panes = {
    node: document.getElementById('auto-inspector-node-pane'),
    json: document.getElementById('auto-inspector-json-pane'),
    runs: document.getElementById('auto-inspector-runs-pane')
   };
   const btns = {
    node: document.getElementById('auto-insp-tab-node'),
    json: document.getElementById('auto-insp-tab-json'),
    runs: document.getElementById('auto-insp-tab-runs')
   };
   Object.keys(panes).forEach(k => {
    if (panes[k]) panes[k].classList.toggle('hidden', k !== tab);
    if (btns[k]) {
     btns[k].className = k === tab
      ? 'px-2 py-1 rounded-md bg-[#ff6d5a]/18 border border-[#ff6d5a]/55 text-[#ffd4ce] text-[10.5px] font-bold cursor-pointer transition-colors whitespace-nowrap'
      : 'px-2 py-1 rounded-md bg-[#2a2a2f] hover:bg-[#36363d] border border-[#3f3f46] text-zinc-400 hover:text-zinc-200 text-[10.5px] font-semibold cursor-pointer transition-colors whitespace-nowrap';
    }
   });
   if (tab === 'json') syncRawJsonTextareaFromCanvas();
   if (tab === 'runs') renderAutomationsExecutionHistoryPane();
  }
  function syncRawJsonTextareaFromCanvas() {
   const rawJsonArea = document.getElementById('auto-inspector-raw-json-textarea');
   if (rawJsonArea && automationsCanvasCurrentJson) {
    rawJsonArea.value = JSON.stringify(automationsCanvasCurrentJson, null, 2);
   }
  }
  function renderAutomationsNodeInspector() {
   const pane = document.getElementById('auto-inspector-node-pane');
   if (!pane) return;
   if (!automationsCanvasCurrentJson || !Array.isArray(automationsCanvasCurrentJson.nodes)) {
    pane.innerHTML = `
     <div class="text-center py-14 text-slate-500 space-y-2">
      <i class="fas fa-lock text-2xl text-rose-400/70"></i>
      <p class="text-xs font-bold text-slate-300">Canvas Locked</p>
      <p class="text-[11px] text-slate-500 max-w-xs mx-auto">
       Upload a <code class="text-purple-300">.JSON</code> file or generate one via <strong>Ask AI</strong> first to unlock node inspection and editing.
      </p>
     </div>
    `;
    return;
   }
   const nodes = automationsCanvasCurrentJson.nodes;
   const node = nodes.find(n => n.name === automationsCanvasSelectedNodeName) || nodes[0];
   if (!node) return;
   automationsCanvasSelectedNodeName = node.name;
   const meta = getAutomationsNodeVisualMeta(node.type);
   const params = node.parameters || {};
   const tLow = String(node.type || '').toLowerCase();
   // Build outgoing connections editor
   const conns = (automationsCanvasCurrentJson.connections && automationsCanvasCurrentJson.connections[node.name] && automationsCanvasCurrentJson.connections[node.name].main) || [[]];
   const branch0Targets = (conns[0] || []).map(e => e.node);
   const branch1Targets = (conns[1] || []).map(e => e.node);
   const otherNodes = nodes.filter(n => n.name !== node.name);
   let specificConfigHtml = '';
   // 1. SCHEDULE / CRON OR WEBHOOK TRIGGER CONFIG
   if (meta.isTrigger && (tLow.includes('scheduletrigger') || tLow.endsWith('.cron'))) {
    const tzVal = params.timezone || (automationsCanvasCurrentJson.settings && automationsCanvasCurrentJson.settings.timezone) || 'Asia/Manila';
    const firstInt = (params.rule && Array.isArray(params.rule.interval) && params.rule.interval[0]) || null;
    let schedDesc = 'Daily at 03:00 AM';
    if (firstInt) {
     const fLow = String(firstInt.field || 'days').toLowerCase();
     if (fLow === 'cronexpression' && firstInt.expression) {
      schedDesc = `Cron: ${firstInt.expression}`;
     } else if (fLow === 'minutes') {
      schedDesc = `Every ${firstInt.minutesInterval || 15} minute(s)`;
     } else if (fLow === 'hours') {
      schedDesc = `Every ${firstInt.hoursInterval || 1} hour(s) at :${String(firstInt.triggerAtMinute || 0).padStart(2, '0')}`;
     } else {
      const hr = Number.isFinite(Number(firstInt.triggerAtHour)) ? Number(firstInt.triggerAtHour) : 3;
      const mn = Number.isFinite(Number(firstInt.triggerAtMinute)) ? Number(firstInt.triggerAtMinute) : 0;
      const suf = hr < 12 ? 'AM' : 'PM';
      const h12 = (hr % 12) || 12;
      schedDesc = `Daily at ${String(h12).padStart(2, '0')}:${String(mn).padStart(2, '0')} ${suf}`;
     }
    }
    specificConfigHtml = `
     <div class="p-3 rounded-xl bg-emerald-500/10 border border-emerald-500/30 space-y-2">
      <div class="text-[11px] font-extrabold text-emerald-300 flex items-center gap-1.5">
       <i class="fas fa-clock"></i>
       <span>In-Dashboard Native Schedule Trigger</span>
      </div>
      <p class="text-[11px] text-slate-300 leading-relaxed">
       Automatic na tumatakbo ang workflow na ito sa built-in scheduler ng GlennBot server — i-toggle lang ang <strong>ACTIVE / PAUSED</strong> para i-on o i-pause ang schedule anytime, o i-click ang <strong>Test Run</strong> para i-sync agad!
      </p>
      <div class="grid grid-cols-2 gap-2 pt-1">
       <div class="bg-slate-950/90 border border-slate-700 rounded-lg px-2.5 py-1.5">
        <div class="text-[9px] font-bold text-slate-400 uppercase">Schedule</div>
        <div class="text-xs font-mono text-emerald-300 mt-0.5">${escapeHtml(schedDesc)}</div>
       </div>
       <div class="bg-slate-950/90 border border-slate-700 rounded-lg px-2.5 py-1.5">
        <div class="text-[9px] font-bold text-slate-400 uppercase">Timezone</div>
        <div class="text-xs font-mono text-slate-200 mt-0.5">${escapeHtml(tzVal)}</div>
       </div>
      </div>
     </div>
    `;
   } else if (meta.isTrigger) {
    const pathVal = params.path || node.webhookId || 'dashboard-event';
    specificConfigHtml = `
     <div class="p-3 rounded-xl bg-gb-cyan/10 border border-gb-cyan/30 space-y-2">
      <div class="text-[11px] font-extrabold text-gb-cyan flex items-center gap-1.5">
       <i class="fas fa-satellite-dish"></i>
       <span>In-Dashboard Native Event Trigger</span>
      </div>
      <p class="text-[11px] text-slate-300 leading-relaxed">
       Dahil nasa loob ka na mismo ng GlennBot Dashboard, ang <code>n8n-nodes-base.webhook</code> node na ito ay automatic na nagti-trigger kapag may bagong comment, reply, message, email, SMS, o calendar event sa GlennBot — kahit walang external n8n server!
      </p>
      <div>
       <label class="text-[10px] font-bold text-slate-400 uppercase block mb-1">Webhook Slug / Path (n8n Compatible)</label>
       <input type="text" value="${escapeHtml(pathVal)}"
        onchange="updateSelectedAutomationNodeWebhookPath(this.value)"
        class="w-full bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-1.5 text-xs text-gb-cyan font-mono focus:outline-none">
      </div>
     </div>
    `;
   }
   // 2. IF / CONDITION NODE CONFIG
   else if (meta.isIf) {
    const condsObj = params.conditions || {};
    const strConds = Array.isArray(condsObj.string) ? condsObj.string : [];
    const boolConds = Array.isArray(condsObj.boolean) ? condsObj.boolean : [];
    const combineOp = params.combineOperation || 'all';
    let condRowsHtml = '';
    strConds.forEach((c, idx) => {
     condRowsHtml += `
      <div class="p-2.5 rounded-xl bg-slate-950 border border-slate-800 space-y-1.5">
       <div class="flex items-center justify-between">
        <span class="text-[10px] font-bold text-amber-300">String Condition #${idx + 1}</span>
        <button type="button" onclick="removeAutomationIfCondition('string', ${idx})" class="text-[10px] text-rose-400 hover:underline cursor-pointer">Remove</button>
       </div>
       <input type="text" value="${escapeHtml(c.value1 || '')}" placeholder="Value 1 (e.g. ={{ $json.body.account_name }})"
        onchange="updateAutomationIfCondition('string', ${idx}, 'value1', this.value)"
        class="w-full bg-slate-900 border border-slate-700 rounded-lg px-2 py-1 text-[11px] text-white font-mono">
       <select onchange="updateAutomationIfCondition('string', ${idx}, 'operation', this.value)"
        class="w-full bg-slate-900 border border-slate-700 rounded-lg px-2 py-1 text-[11px] text-amber-300 font-bold">
        ${['contains', 'notContains', 'equal', 'notEqual', 'startsWith', 'endsWith', 'isNotEmpty', 'isEmpty'].map(op =>
         `<option value="${op}" ${c.operation === op ? 'selected' : ''}>${op}</option>`
        ).join('')}
       </select>
       <input type="text" value="${escapeHtml(c.value2 || '')}" placeholder="Value 2 (e.g. Savvy Finds)"
        onchange="updateAutomationIfCondition('string', ${idx}, 'value2', this.value)"
        class="w-full bg-slate-900 border border-slate-700 rounded-lg px-2 py-1 text-[11px] text-emerald-300 font-mono">
      </div>
     `;
    });
    boolConds.forEach((c, idx) => {
     condRowsHtml += `
      <div class="p-2.5 rounded-xl bg-slate-950 border border-slate-800 space-y-1.5">
       <div class="flex items-center justify-between">
        <span class="text-[10px] font-bold text-gb-cyan">Boolean Expression #${idx + 1}</span>
        <button type="button" onclick="removeAutomationIfCondition('boolean', ${idx})" class="text-[10px] text-rose-400 hover:underline cursor-pointer">Remove</button>
       </div>
       <input type="text" value="${escapeHtml(String(c.value1 ?? ''))}"
        onchange="updateAutomationIfCondition('boolean', ${idx}, 'value1', this.value)"
        class="w-full bg-slate-900 border border-slate-700 rounded-lg px-2 py-1 text-[11px] text-white font-mono">
      </div>
     `;
    });
    specificConfigHtml = `
     <div class="space-y-2.5">
      <div class="flex items-center justify-between">
       <label class="text-[10px] font-bold text-slate-400 uppercase">Combine Conditions</label>
       <select onchange="updateAutomationNodeParam('combineOperation', this.value)"
        class="bg-slate-950 border border-slate-700 rounded-lg px-2 py-1 text-xs text-amber-300 font-bold">
        <option value="all" ${combineOp === 'all' ? 'selected' : ''}>AND (Match All)</option>
        <option value="any" ${combineOp === 'any' ? 'selected' : ''}>OR (Match Any)</option>
       </select>
      </div>
      <div class="space-y-2">${condRowsHtml || '<p class="text-[11px] text-slate-500">No conditions yet.</p>'}</div>
      <button type="button" onclick="addAutomationIfStringCondition()"
       class="w-full py-1.5 rounded-lg bg-amber-500/15 hover:bg-amber-500/25 border border-amber-400/40 text-amber-300 text-[11px] font-bold cursor-pointer">
       + Add String Condition
      </button>
     </div>
    `;
   }
   // 3. WAIT NODE CONFIG
   else if (tLow.endsWith('.wait') || tLow === 'wait') {
    const amt = params.amount !== undefined ? params.amount : 2;
    const unit = params.unit || 'minutes';
    specificConfigHtml = `
     <div class="grid grid-cols-2 gap-2">
      <div>
       <label class="text-[10px] font-bold text-slate-400 uppercase block mb-1">Wait Amount</label>
       <input type="number" min="1" value="${escapeHtml(String(amt))}"
        onchange="updateAutomationNodeParam('amount', Number(this.value) || 1)"
        class="w-full bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-1.5 text-xs text-sky-300 font-bold">
      </div>
      <div>
       <label class="text-[10px] font-bold text-slate-400 uppercase block mb-1">Time Unit</label>
       <select onchange="updateAutomationNodeParam('unit', this.value)"
        class="w-full bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-1.5 text-xs text-white font-bold">
        <option value="seconds" ${unit === 'seconds' ? 'selected' : ''}>Seconds</option>
        <option value="minutes" ${unit === 'minutes' ? 'selected' : ''}>Minutes</option>
        <option value="hours" ${unit === 'hours' ? 'selected' : ''}>Hours</option>
       </select>
      </div>
     </div>
    `;
   }
   // 4. CODE NODE CONFIG
   else if (tLow.endsWith('.code') || tLow.endsWith('.function') || tLow === 'code') {
    const jsCode = params.jsCode || params.functionCode || '';
    specificConfigHtml = `
     <div class="space-y-1.5">
      <label class="text-[10px] font-bold text-purple-300 uppercase block">JavaScript Transformation Code (jsCode)</label>
      <textarea rows="9" spellcheck="false"
       onchange="updateAutomationNodeParam('jsCode', this.value)"
       class="w-full p-2.5 rounded-xl bg-slate-950 border border-purple-500/40 font-mono text-[11px] text-purple-200 focus:outline-none">${escapeHtml(jsCode)}</textarea>
     </div>
    `;
   }
   // 5. HTTP REQUEST / GLENNBOT API NODE CONFIG
   else if (tLow.includes('httprequest') || tLow === 'http') {
    const method = String(params.method || 'POST').toUpperCase();
    const url = params.url || '';
    const jsonBody = typeof params.jsonBody === 'string' ? params.jsonBody : (params.jsonBody ? JSON.stringify(params.jsonBody, null, 2) : '');
    specificConfigHtml = `
     <div class="space-y-2.5">
      <div class="grid grid-cols-3 gap-2">
       <div>
        <label class="text-[10px] font-bold text-slate-400 uppercase block mb-1">Method</label>
        <select onchange="updateAutomationNodeParam('method', this.value)"
         class="w-full bg-slate-950 border border-slate-700 rounded-lg px-2 py-1.5 text-xs text-emerald-300 font-bold">
         ${['GET', 'POST', 'PUT', 'DELETE'].map(m => `<option value="${m}" ${method === m ? 'selected' : ''}>${m}</option>`).join('')}
        </select>
       </div>
       <div class="col-span-2">
        <label class="text-[10px] font-bold text-slate-400 uppercase block mb-1">Quick GlennBot Endpoint</label>
        <select onchange="if(this.value) updateAutomationNodeParam('url', window.location.origin + this.value)"
         class="w-full bg-slate-950 border border-slate-700 rounded-lg px-2 py-1.5 text-[11px] text-gb-cyan">
         <option value="">-- Select /api/v1/* endpoint --</option>
         <option value="/api/v1/spreadsheets/append-row">POST /api/v1/spreadsheets/append-row</option>
         <option value="/api/v1/spreadsheets/read?workbook_id=file_011d8d793a98&sheet_name=Sheet1">GET /api/v1/spreadsheets/read</option>
         <option value="/api/v1/comments/reply">POST /api/v1/comments/reply</option>
         <option value="/api/v1/comments/like">POST /api/v1/comments/like</option>
         <option value="/api/v1/comments/thread-status">GET /api/v1/comments/thread-status</option>
         <option value="/api/v1/messages/send-dm">POST /api/v1/messages/send-dm</option>
         <option value="/api/v1/emails/send">POST /api/v1/emails/send</option>
         <option value="/api/v1/sms/send">POST /api/v1/sms/send</option>
         <option value="/api/v1/calendar/schedule">POST /api/v1/calendar/schedule</option>
        </select>
       </div>
      </div>
      <div>
       <label class="text-[10px] font-bold text-slate-400 uppercase block mb-1">Endpoint URL</label>
       <input type="text" value="${escapeHtml(url)}"
        onchange="updateAutomationNodeParam('url', this.value)"
        class="w-full bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-1.5 text-[11px] text-emerald-300 font-mono">
      </div>
      <div>
       <label class="text-[10px] font-bold text-slate-400 uppercase block mb-1">JSON Body Expression (jsonBody)</label>
       <textarea rows="6" spellcheck="false"
        onchange="updateAutomationNodeParam('jsonBody', this.value)"
        class="w-full p-2.5 rounded-xl bg-slate-950 border border-slate-700 font-mono text-[11px] text-emerald-200 focus:outline-none">${escapeHtml(jsonBody)}</textarea>
      </div>
     </div>
    `;
   }
   // 6. GENERIC / SET PARAMETERS FALLBACK
   else {
    specificConfigHtml = `
     <div class="space-y-1.5">
      <label class="text-[10px] font-bold text-slate-400 uppercase block">Node Parameters (JSON)</label>
      <textarea rows="6" spellcheck="false"
       onchange="try { automationsCanvasCurrentJson.nodes.find(n=>n.name===automationsCanvasSelectedNodeName).parameters = JSON.parse(this.value); renderAutomationsCanvasAll(); } catch(e){ alert('Invalid JSON parameters'); }"
       class="w-full p-2.5 rounded-xl bg-slate-950 border border-slate-700 font-mono text-[11px] text-slate-200">${escapeHtml(JSON.stringify(params, null, 2))}</textarea>
     </div>
    `;
   }
   const execStep = automationsCanvasLastTraceByNode[node.name];
   let execStepBannerHtml = '';
   if (execStep) {
    const st = String(execStep.status || 'success').toLowerCase();
    const boxCls = st === 'error'
     ? 'bg-rose-950/60 border-rose-500/45 text-rose-200'
     : (st === 'running' ? 'bg-sky-950/60 border-sky-500/45 text-sky-200' : 'bg-emerald-950/55 border-emerald-500/45 text-emerald-200');
    const stLbl = st === 'error' ? '✕ Error' : (st === 'running' ? '⟳ Running...' : `✓ Succeeded (${execStep.duration_ms || 0}ms)`);
    execStepBannerHtml = `
     <div class="p-2.5 rounded-xl border ${boxCls} space-y-1.5 text-[11px]">
      <div class="flex items-center justify-between gap-2 font-extrabold">
       <span>Execution Result</span>
       <span>${stLbl}</span>
      </div>
      ${execStep.detail ? `<div class="text-[11px] opacity-90 break-words">${escapeHtml(execStep.detail)}</div>` : ''}
      ${execStep.output_preview ? `<pre class="text-[10px] font-mono bg-black/40 border border-white/10 rounded-lg p-2 overflow-x-auto max-h-32 whitespace-pre-wrap break-words">${escapeHtml(execStep.output_preview)}</pre>` : ''}
     </div>
    `;
   }
   pane.innerHTML = `
    <div class="space-y-3">
     ${execStepBannerHtml}
     <div class="flex items-center justify-between gap-2 pb-2 border-b border-slate-800">
      <span style="background:${meta.badgeBg}; color:${meta.accentColor};" class="px-2 py-0.5 rounded-md text-[10px] font-extrabold uppercase">
       <i class="fas ${meta.icon} mr-1"></i>${escapeHtml(meta.category)}
      </span>
      <button type="button" onclick="deleteSelectedAutomationNode()"
       class="px-2.5 py-1 rounded-lg bg-rose-500/15 hover:bg-rose-500/30 border border-rose-500/40 text-rose-300 text-[11px] font-bold cursor-pointer">
       <i class="fas fa-trash-alt mr-1"></i>Delete Node
      </button>
     </div>
     <div>
      <label class="text-[10px] font-bold text-slate-400 uppercase block mb-1">Node Name</label>
      <input type="text" value="${escapeHtml(node.name)}"
       onchange="renameSelectedAutomationNode(this.value)"
       class="w-full bg-slate-950 border border-slate-700 focus:border-purple-400 rounded-lg px-2.5 py-1.5 text-xs font-bold text-white">
     </div>
     ${specificConfigHtml}
     <!-- Outgoing Wire Connections Manager -->
     <div class="pt-3 border-t border-slate-800 space-y-2">
      <label class="text-[10px] font-bold text-slate-400 uppercase block">
       <i class="fas fa-project-diagram text-gb-cyan mr-1"></i>Outgoing Connections (Next Step)
      </label>
      <div>
       <span class="text-[10px] text-emerald-300 font-bold block mb-1">${meta.isIf ? 'TRUE Branch (Index 0) Connects To:' : 'Connects To Next Node:'}</span>
       <select onchange="setAutomationNodeConnectionTarget(0, this.value)"
        class="w-full bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-1.5 text-xs text-white">
        <option value="">-- None (End of Branch) --</option>
        ${otherNodes.map(on => `<option value="${escapeHtml(on.name)}" ${branch0Targets.includes(on.name) ? 'selected' : ''}>${escapeHtml(on.name)}</option>`).join('')}
       </select>
      </div>
      ${meta.isIf ? `
       <div>
        <span class="text-[10px] text-rose-300 font-bold block mb-1">FALSE Branch (Index 1) Connects To:</span>
        <select onchange="setAutomationNodeConnectionTarget(1, this.value)"
         class="w-full bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-1.5 text-xs text-white">
         <option value="">-- None (End of Branch) --</option>
         ${otherNodes.map(on => `<option value="${escapeHtml(on.name)}" ${branch1Targets.includes(on.name) ? 'selected' : ''}>${escapeHtml(on.name)}</option>`).join('')}
        </select>
       </div>
      ` : ''}
     </div>
    </div>
   `;
   if (isAutomationsCanvasReadOnly()) {
    pane.querySelectorAll('input, select, textarea').forEach(el => {
     el.disabled = true;
     el.classList.add('opacity-70', 'cursor-not-allowed');
    });
    pane.querySelectorAll('button').forEach(btn => {
     btn.classList.add('hidden');
     btn.disabled = true;
    });
   }
  }
  function updateAutomationNodeParam(key, val) {
   if (guardAutomationsReadOnlyAction()) return;
   if (!automationsCanvasCurrentJson) return;
   const node = (automationsCanvasCurrentJson.nodes || []).find(n => n.name === automationsCanvasSelectedNodeName);
   if (!node) return;
   if (!node.parameters) node.parameters = {};
   node.parameters[key] = val;
   renderAutomationsCanvasAll();
  }
  function updateSelectedAutomationNodeWebhookPath(newPath) {
   if (guardAutomationsReadOnlyAction()) return;
   if (!automationsCanvasCurrentJson) return;
   const node = (automationsCanvasCurrentJson.nodes || []).find(n => n.name === automationsCanvasSelectedNodeName);
   if (!node) return;
   const clean = String(newPath || '').trim().replace(/^\/+/, '') || 'dashboard-event';
   if (!node.parameters) node.parameters = {};
   node.parameters.path = clean;
   node.webhookId = clean;
   renderAutomationsCanvasAll();
  }
  function updateAutomationIfCondition(dtype, idx, field, val) {
   if (guardAutomationsReadOnlyAction()) return;
   if (!automationsCanvasCurrentJson) return;
   const node = (automationsCanvasCurrentJson.nodes || []).find(n => n.name === automationsCanvasSelectedNodeName);
   if (!node || !node.parameters || !node.parameters.conditions) return;
   const arr = node.parameters.conditions[dtype];
   if (Array.isArray(arr) && arr[idx]) {
    arr[idx][field] = val;
    renderAutomationsCanvasAll();
   }
  }
  function addAutomationIfStringCondition() {
   if (guardAutomationsReadOnlyAction()) return;
   if (!automationsCanvasCurrentJson) return;
   const node = (automationsCanvasCurrentJson.nodes || []).find(n => n.name === automationsCanvasSelectedNodeName);
   if (!node) return;
   if (!node.parameters) node.parameters = {};
   if (!node.parameters.conditions) node.parameters.conditions = {};
   if (!Array.isArray(node.parameters.conditions.string)) node.parameters.conditions.string = [];
   node.parameters.conditions.string.push({
    value1: "={{ $json.body.account_name || '' }}",
    operation: "contains",
    value2: "Savvy Finds"
   });
   renderAutomationsCanvasAll();
  }
  function removeAutomationIfCondition(dtype, idx) {
   if (guardAutomationsReadOnlyAction()) return;
   if (!automationsCanvasCurrentJson) return;
   const node = (automationsCanvasCurrentJson.nodes || []).find(n => n.name === automationsCanvasSelectedNodeName);
   if (!node || !node.parameters || !node.parameters.conditions) return;
   const arr = node.parameters.conditions[dtype];
   if (Array.isArray(arr)) {
    arr.splice(idx, 1);
    renderAutomationsCanvasAll();
   }
  }
  function renameSelectedAutomationNode(newNameRaw) {
   if (guardAutomationsReadOnlyAction()) return;
   if (!automationsCanvasCurrentJson) return;
   const newName = String(newNameRaw || '').trim();
   const oldName = automationsCanvasSelectedNodeName;
   if (!newName || newName === oldName) return;
   const nodes = automationsCanvasCurrentJson.nodes || [];
   if (nodes.some(n => n.name === newName)) {
    alert('A node with that name already exists in this workflow.');
    return;
   }
   const node = nodes.find(n => n.name === oldName);
   if (!node) return;
   node.name = newName;
   const conns = automationsCanvasCurrentJson.connections || {};
   if (conns[oldName]) {
    conns[newName] = conns[oldName];
    delete conns[oldName];
   }
   Object.keys(conns).forEach(src => {
    const main = (conns[src] && conns[src].main) || [];
    main.forEach(branch => {
     if (Array.isArray(branch)) {
      branch.forEach(edge => {
       if (edge && edge.node === oldName) edge.node = newName;
      });
     }
    });
   });
   automationsCanvasSelectedNodeName = newName;
   renderAutomationsCanvasAll();
  }
  function setAutomationNodeConnectionTarget(branchIdx, targetNodeName) {
   if (guardAutomationsReadOnlyAction()) return;
   if (!automationsCanvasCurrentJson) return;
   const srcName = automationsCanvasSelectedNodeName;
   if (!srcName) return;
   if (!automationsCanvasCurrentJson.connections) automationsCanvasCurrentJson.connections = {};
   if (!automationsCanvasCurrentJson.connections[srcName]) {
    automationsCanvasCurrentJson.connections[srcName] = { main: [[], []] };
   }
   const main = automationsCanvasCurrentJson.connections[srcName].main;
   while (main.length <= branchIdx) main.push([]);
   main[branchIdx] = targetNodeName ? [{ node: targetNodeName, type: 'main', index: 0 }] : [];
   renderAutomationsCanvasAll();
  }
  function addGenericNodeToAutomationsCanvas(kind) {
   if (guardAutomationsReadOnlyAction()) return;
   if (!automationsCanvasCurrentJson || !Array.isArray(automationsCanvasCurrentJson.nodes)) {
    alert('Mag-upload muna ng .JSON file o mag-generate sa Ask AI para ma-unlock ang Automations Canvas!');
    return;
   }
   const nodes = automationsCanvasCurrentJson.nodes;
   const count = nodes.length + 1;
   const lastNode = nodes.find(n => n.name === automationsCanvasSelectedNodeName) || nodes[nodes.length - 1];
   const posX = lastNode ? (Number(lastNode.position[0]) || 120) + 300 : 160;
   const posY = lastNode ? (Number(lastNode.position[1]) || 220) : 220;
   let newNode = null;
   if (kind === 'if') {
    newNode = {
     id: 'node_if_' + Date.now(),
     name: 'IF Condition ' + count,
     type: 'n8n-nodes-base.if',
     typeVersion: 1,
     position: [posX, posY],
     parameters: {
      conditions: {
       string: [
        { value1: "={{ $json.body.account_name || '' }}", operation: 'contains', value2: 'Savvy Finds' }
       ]
      },
      combineOperation: 'all'
     }
    };
   } else if (kind === 'wait') {
    newNode = {
     id: 'node_wait_' + Date.now(),
     name: 'Wait Timer ' + count,
     type: 'n8n-nodes-base.wait',
     typeVersion: 1.1,
     position: [posX, posY],
     parameters: { resume: 'timeInterval', amount: 2, unit: 'minutes' }
    };
   } else if (kind === 'code') {
    newNode = {
     id: 'node_code_' + Date.now(),
     name: 'Code Transform ' + count,
     type: 'n8n-nodes-base.code',
     typeVersion: 2,
     position: [posX, posY],
     parameters: {
      jsCode: "const item = $input.first().json;\nreturn [{ json: { ...item, processed_at: new Date().toISOString() } }];"
     }
    };
   } else if (kind === 'httpRequest') {
    newNode = {
     id: 'node_http_' + Date.now(),
     name: 'GlennBot API Action ' + count,
     type: 'n8n-nodes-base.httpRequest',
     typeVersion: 4.2,
     position: [posX, posY],
     parameters: {
      method: 'POST',
      url: window.location.origin + '/api/v1/comments/reply',
      sendHeaders: true,
      headerParameters: {
       parameters: [
        { name: 'X-API-Key', value: 'gb_live_99b6d02bdd6093ac7d58fb09c034ee05b04b' },
        { name: 'Content-Type', value: 'application/json' }
       ]
      },
      sendBody: true,
      specifyBody: 'json',
      jsonBody: "={{ JSON.stringify({ record_id: $('Webhook Trigger').item.json.body.record_id, comment_id: $('Webhook Trigger').item.json.body.comment_id, message: 'Thank you for your comment!' }) }}"
     }
    };
   } else if (kind === 'set') {
    newNode = {
     id: 'node_set_' + Date.now(),
     name: 'Set Fields ' + count,
     type: 'n8n-nodes-base.set',
     typeVersion: 3.4,
     position: [posX, posY],
     parameters: {
      assignments: {
       assignments: [
        { id: 'assign_1', name: 'custom_tag', value: 'SavvyFindsLead', type: 'string' }
       ]
      }
     }
    };
   } else {
    newNode = {
     id: 'node_wh_' + Date.now(),
     name: 'Webhook Trigger ' + count,
     type: 'n8n-nodes-base.webhook',
     typeVersion: 2,
     position: [posX, posY],
     webhookId: 'dashboard-event-' + count,
     parameters: { httpMethod: 'POST', path: 'dashboard-event-' + count, responseMode: 'onReceived' }
    };
   }
   nodes.push(newNode);
   // Auto-connect from currently selected node if it has no outgoing connection yet
   if (lastNode && lastNode.name !== newNode.name) {
    if (!automationsCanvasCurrentJson.connections) automationsCanvasCurrentJson.connections = {};
    if (!automationsCanvasCurrentJson.connections[lastNode.name]) {
     automationsCanvasCurrentJson.connections[lastNode.name] = { main: [[{ node: newNode.name, type: 'main', index: 0 }]] };
    }
   }
   automationsCanvasSelectedNodeName = newNode.name;
   renderAutomationsCanvasAll();
   showToast(`➕ Added "${newNode.name}" to Automations Canvas!`);
  }
  function deleteSelectedAutomationNode() {
   if (guardAutomationsReadOnlyAction()) return;
   if (!automationsCanvasCurrentJson || !automationsCanvasSelectedNodeName) return;
   const target = automationsCanvasSelectedNodeName;
   automationsCanvasCurrentJson.nodes = (automationsCanvasCurrentJson.nodes || []).filter(n => n.name !== target);
   const conns = automationsCanvasCurrentJson.connections || {};
   delete conns[target];
   Object.keys(conns).forEach(src => {
    const main = (conns[src] && conns[src].main) || [];
    main.forEach((branch, idx) => {
     if (Array.isArray(branch)) {
      main[idx] = branch.filter(edge => edge && edge.node !== target);
     }
    });
   });
   automationsCanvasSelectedNodeName = automationsCanvasCurrentJson.nodes[0] ? automationsCanvasCurrentJson.nodes[0].name : '';
   renderAutomationsCanvasAll();
  }
  function onAutomationsCanvasWorkflowNameInput(val) {
   if (guardAutomationsReadOnlyAction()) return;
   if (!automationsCanvasCurrentJson) return;
   automationsCanvasCurrentJson.name = String(val || '').trim() || 'Automation Workflow';
   const normalInput = document.getElementById('auto-canvas-wf-name-input');
   const fsInput = document.getElementById('auto-canvas-fs-name-input');
   if (normalInput && document.activeElement !== normalInput) normalInput.value = val;
   if (fsInput && document.activeElement !== fsInput) fsInput.value = val;
   syncRawJsonTextareaFromCanvas();
  }
  async function toggleAutomationsCanvasWorkflowActive() {
   if (guardAutomationsReadOnlyAction()) return;
   if (!automationsCanvasCurrentJson) return;
   automationsCanvasIsActive = !automationsCanvasIsActive;
   automationsCanvasCurrentJson.active = automationsCanvasIsActive;
   renderAutomationsCanvasAll();
   await saveCurrentAutomationsCanvasWorkflow(true);
   showToast(automationsCanvasIsActive ? '🟢 Workflow ACTIVE in Production Mode!' : '⏸️ Workflow PAUSED.');
  }
  async function applyRawJsonEditToAutomationsCanvas() {
   if (guardAutomationsReadOnlyAction()) return;
   const area = document.getElementById('auto-inspector-raw-json-textarea');
   if (!area || !area.value.trim()) return;
   try {
    const parsed = parseFlexibleN8nWorkflowJson(area.value);
    if (unlockAndLoadJsonIntoAutomationsCanvas(parsed, {
     id: automationsCanvasCurrentId,
     name: parsed.name || 'Automation Workflow',
     active: automationsCanvasIsActive
    })) {
     await saveCurrentAutomationsCanvasWorkflow(true);
     showToast('✅ Applied & Saved raw .JSON edits to Automations Canvas!');
    }
   } catch (e) {
    alert('Invalid JSON syntax: ' + (e.message || e));
   }
  }
  function copyCurrentAutomationsCanvasJson() {
   if (!automationsCanvasCurrentJson) return;
   navigator.clipboard.writeText(JSON.stringify(automationsCanvasCurrentJson, null, 2));
   showToast('📋 Copied n8n .JSON to clipboard!');
  }
  function downloadCurrentAutomationsCanvasJson() {
   if (!automationsCanvasCurrentJson) return;
   const raw = JSON.stringify(automationsCanvasCurrentJson, null, 2);
   const slug = String(automationsCanvasCurrentJson.name || 'glennbot-automation')
    .toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'workflow';
   const blob = new Blob([raw], { type: 'application/json' });
   const url = URL.createObjectURL(blob);
   const a = document.createElement('a');
   a.href = url;
   a.download = `${slug}.json`;
   document.body.appendChild(a);
   a.click();
   document.body.removeChild(a);
   URL.revokeObjectURL(url);
   showToast(`⬇️ Downloaded "${slug}.json"!`);
  }
  async function saveCurrentAutomationsCanvasWorkflow(silent = false) {
   if (guardAutomationsReadOnlyAction()) return;
   if (!automationsCanvasCurrentJson) return;
   try {
    const res = await fetch('/api/automations/workflows/save', {
     method: 'POST',
     headers: { 'Content-Type': 'application/json' },
     body: JSON.stringify({
      id: automationsCanvasCurrentId || undefined,
      name: automationsCanvasCurrentJson.name || 'Automation Workflow',
      active: automationsCanvasIsActive,
      workflow_json: automationsCanvasCurrentJson
     })
    });
    const data = await res.json();
    if (data.status === 'success' && data.workflow) {
     automationsCanvasCurrentId = data.workflow.id;
     automationsCanvasCurrentJson = data.workflow.workflow_json;
     automationsCanvasSavedWorkflows = Array.isArray(data.workflows) ? data.workflows : automationsCanvasSavedWorkflows;
     renderAutomationsSavedWorkflowSelect();
     renderAutomationsCanvasAll();
     if (!silent) {
      showToast(`💾 Saved "${data.workflow.name}" to In-Dashboard Automations (Production Mode Active)!`);
     }
    } else if (!silent) {
     alert(data.message || 'Failed to save workflow.');
    }
   } catch (e) {
    if (!silent) {
     alert('Error saving workflow: ' + (e.message || e));
    }
   }
  }
  async function deleteSelectedAutomationsCanvasWorkflow() {
   if (guardAutomationsReadOnlyAction()) return;
   const sel = document.getElementById('auto-canvas-saved-wf-select');
   const targetId = String(automationsCanvasCurrentId || (sel && sel.value) || '').trim();
   if (!targetId) {
    showToast('⚠️ Pumili muna ng saved .JSON workflow sa dropdown para ma-delete.');
    return;
   }
   const found = automationsCanvasSavedWorkflows.find(w => String(w.id) === targetId);
   const wfName = (found && found.name) || (automationsCanvasCurrentJson && automationsCanvasCurrentJson.name) || 'Automation Workflow';
   if (!confirm(`Delete saved .JSON workflow "${wfName}" from Automations?`)) {
    return;
   }
   try {
    const res = await fetch(`/api/automations/workflows/${encodeURIComponent(targetId)}`, {
     method: 'DELETE'
    });
    const data = await res.json();
    if (data.status === 'success') {
     automationsCanvasSavedWorkflows = Array.isArray(data.workflows)
      ? data.workflows
      : automationsCanvasSavedWorkflows.filter(w => String(w.id) !== targetId);
     automationsCanvasCurrentId = '';
     automationsCanvasCurrentJson = null;
     automationsCanvasSelectedNodeName = '';
     automationsCanvasLastTraceByNode = {};
     renderAutomationsSavedWorkflowSelect();
     renderAutomationsCanvasAll();
     showToast(`🗑️ Deleted "${wfName}" (.JSON) from Automations!`);
    } else {
     alert(data.message || 'Failed to delete workflow.');
    }
   } catch (e) {
    alert('Error deleting workflow: ' + (e.message || e));
   }
  }
  async function executeAutomationsCanvasWorkflowTest() {
   if (guardAutomationsReadOnlyAction()) return;
   if (!automationsCanvasCurrentJson) return;
   if (!automationsCanvasIsActive) {
    showToast('⏸️ Workflow is PAUSED. Toggle it to ACTIVE first before running in Automations Modal.');
    return;
   }
   const runBtn = document.getElementById('auto-canvas-run-btn');
   const fsRunBtn = document.getElementById('auto-canvas-fs-run-btn');
   const summaryEl = document.getElementById('auto-canvas-last-trace-summary');
   if (runBtn) {
    runBtn.disabled = true;
    runBtn.innerHTML = `<i class="fas fa-spinner fa-spin"></i><span>Running...</span>`;
   }
   if (fsRunBtn) {
    fsRunBtn.disabled = true;
    fsRunBtn.innerHTML = `<i class="fas fa-spinner fa-spin"></i><span>Running...</span>`;
   }
   try {
    const res = await fetch('/api/automations/workflows/execute', {
     method: 'POST',
     headers: { 'Content-Type': 'application/json' },
     body: JSON.stringify({
      workflow_id: automationsCanvasCurrentId || undefined,
      active: Boolean(automationsCanvasIsActive),
      workflow_json: automationsCanvasCurrentJson
     })
    });
    const data = await res.json();
    if (data.status === 'paused' || data.skipped_canvas_paused) {
     showToast(`⏸️ ${data.message || 'Workflow is PAUSED and will not run in Automations Modal.'}`);
    } else if (data.status === 'success' && data.execution) {
     const exec = data.execution;
     if (Array.isArray(data.execution_history)) {
      automationsCanvasExecutionHistory = data.execution_history;
     } else {
      automationsCanvasExecutionHistory = [exec].concat((automationsCanvasExecutionHistory || []).filter(e => e && e.execution_id !== exec.execution_id));
     }
     automationsSelectedExecId = String(exec.execution_id || '');
     automationsCanvasLastSeenExecId = automationsSelectedExecId;
     automationsCanvasViewMode = 'executions';
     syncAutomationsViewModeUI();
     applyAutomationsExecutionRunToCanvas(exec);
     renderAutomationsExecutionsLeftSidebar();
     renderAutomationsExecutionHistoryPane();
     if (automationsCanvasIsFullscreen) {
      automationsCanvasFloatingDrawerOpen = true;
      syncAutomationsCanvasFloatingDrawerUI();
     }
     showToast(`▶️ Executed ${exec.steps_count} nodes natively in ${exec.duration_ms}ms!`);
    } else {
     alert(data.message || 'Execution failed.');
    }
   } catch (e) {
    alert('Error executing workflow: ' + (e.message || e));
   } finally {
    if (runBtn) {
     runBtn.disabled = false;
     runBtn.innerHTML = `<i class="fas fa-play"></i><span>Test Run</span>`;
    }
    if (fsRunBtn) {
     fsRunBtn.disabled = false;
     fsRunBtn.innerHTML = `<i class="fas fa-play"></i><span>Test Run</span>`;
    }
   }
  }
  function renderAutomationsExecutionHistoryPane() {
   const pane = document.getElementById('auto-inspector-runs-pane');
   if (!pane) return;
   if (!automationsCanvasExecutionHistory || automationsCanvasExecutionHistory.length === 0) {
    pane.innerHTML = `
     <div class="text-center py-12 text-slate-500">
      <i class="fas fa-history text-xl mb-1.5"></i>
      <p>No workflow executions recorded yet. Click <strong>Test Run</strong> to execute the loaded canvas natively.</p>
     </div>
    `;
    return;
   }
   pane.innerHTML = automationsCanvasExecutionHistory.map(run => `
    <div class="p-3 rounded-xl bg-slate-950 border ${run.status === 'success' ? 'border-emerald-500/40' : 'border-rose-500/40'} space-y-2">
     <div class="flex items-center justify-between gap-2">
      <span class="font-extrabold text-white truncate">${escapeHtml(run.workflow_name || 'Workflow')}</span>
      <span class="px-2 py-0.5 rounded text-[10px] font-bold ${run.status === 'success' ? 'bg-emerald-500/20 text-emerald-300' : 'bg-rose-500/20 text-rose-300'}">
       ${run.status === 'success' ? 'SUCCESS' : 'ERROR'} • ${run.duration_ms}ms
      </span>
     </div>
     <div class="text-[10px] text-slate-400 font-mono">${escapeHtml(run.timestamp || '')} • Event: ${escapeHtml(run.event_type || '')}</div>
     <div class="space-y-1 pt-1 border-t border-slate-800/80">
      ${(run.trace || []).map(step => `
       <div class="space-y-0.5">
        <div class="text-[11px] flex items-start justify-between gap-2">
         <span class="${step.status === 'success' ? 'text-emerald-300' : 'text-rose-300'} font-semibold">
          ${step.status === 'success' ? '✓' : '✕'} ${escapeHtml(step.node_name)}
         </span>
         <span class="text-[10px] ${step.status === 'success' ? 'text-slate-400' : 'text-rose-300'} text-right">${escapeHtml(step.detail || '')}</span>
        </div>
        ${step.status === 'error' && step.output_preview ? `<div class="text-[10px] font-mono text-rose-300/90 bg-rose-950/40 border border-rose-500/30 rounded px-2 py-1 break-words">${escapeHtml(step.output_preview)}</div>` : ''}
       </div>
      `).join('')}
     </div>
    </div>
   `).join('');
  }
