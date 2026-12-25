import { computeDropToFloorY, estimateRecordLocalBounds } from '#oasis/renderer/gizmoMath.js';
import { createStore } from '#shell/state/store.js';

const DEFAULT_EXPANDED_GROUPS = ['Actors', 'Items', 'Audio', 'Objects', 'World', 'Effects'];

function createInitialState() {
  return {
    status: 'idle',
    error: null,
    activeModal: null, // null | 'plugins' | 'elements' | 'form_inspector' | 'script_inspector' | 'object_scripts' | 'character_rig' | 'actor_perceive' | 'controls_map' | 'object_create' | 'object_delete'
    inspectedFormId: null,
    inspectedRefId: null,
    inspectedScriptId: null,
    createObjectCategory: 'Object',
    deleteTargetEditorId: null,
    contextMenu: null,
    objectForgeOpen: true,
    liveEmitOffset: null,
    assetRev: 0,
    forge3d: {
      tab: 'import',
      status: null,
      busy: false,
      error: null,
      info: null,
    },
    formEditor: {
      busy: false,
      error: null,
    },
    scriptEditor: {
      busy: false,
      error: null,
    },
    animEditor: {
      editorId: null,
      loading: false,
      playing: true,
      timeS: 0.0,
      speed: 1.0,
      selectedBone: 'UpperArm.R',
      clipName: '',
      category: 'Custom',
      durationS: 0.6,
      looping: false,
      fullBody: false,
      previewActor: '',
      previewWeapon: '',
      tracks: null,
      dirty: false,
    },
    modalData: {
      loading: false,
      error: null,
      rigText: '',
      rulesText: '',
      controlsText: '',
      perceiveData: null,
    },
    openMenuId: null, // null | 'file' | 'edit' | 'view' | 'world' | 'character' | 'gameplay' | 'shaders'
    showObjectWindow: true,
    showCellView: true,
    showViewportHud: true,
    showLightRadii: true,
    expandedTreeGroups: [...DEFAULT_EXPANDED_GROUPS],
    expandedCategories: [],
    previewMode: 'cell', // 'cell' | 'object'
    activeCellId: 'sanctuary:cell_sanctuary_pool',
    selectedObjectId: null,
    selectedScriptId: null,
    selectedRefId: null,
    selectedCategory: 'All',
    objectSearch: '',
    objectActiveOnly: false,
    cellWorldSpace: 'Interiors',
    cellFilter: '',
    refFilter: '',
    refVisibleOnly: false,
    refSelectedOnly: false,
    refActiveOnly: false,
    leftSplitPct: 38,
    renderSplitPct: 54,
    gizmoMode: 'translate', // 'select' | 'translate' | 'rotate' | 'scale'
    snapGrid: true,
    gridStep: 0.25,
    activePlane: 0,
    hideAbovePlane: false,
    snapAngle: true,
    angleStep: 15,
    cameraCommand: null,
    liveRefTransform: null,
    pendingCellRefEdits: {},
    dragObjectEditorId: null,
    popTweens: {},
    shaderDockOpen: false,
    abBypass: false,
    shaderSearch: '',
    scriptBrowserOpen: false,
    scriptSearch: '',
    worldClockPhase: 'day',
    sceneModeOpen: false,
    activeSceneId: null,
    scenePreviewPlaying: false,
    scenePreviewTimeS: 0,
    foliageBrushActive: false,
    serverAssetRev: 0,
    animTracksCache: {},
    actorPreview: {
      editorId: null,
      morphs: null,
      actorScale: 1.0,
      clipId: '',
      playing: true,
      timeS: 0,
    },
    itemPreview: {
      editorId: null,
      showMannequin: true,
      female: false,
      viewMode: 'worn',
    },
    catalog: null,
    validation: null,
    compileProgress: { active: false, pct: 0, label: '' },
    saveNotice: null,
    gameStatus: { running: false, pid: null },
  };
}

let saveNoticeTimer = null;

function clearSaveNoticeTimer() {
  if (saveNoticeTimer) {
    clearTimeout(saveNoticeTimer);
    saveNoticeTimer = null;
  }
}

export function notifyCkFeedback(kind, text, ttlMs = 3800) {
  clearSaveNoticeTimer();
  const nonce = Date.now() + Math.random();
  oasisStore.set({ saveNotice: { kind, text, nonce } });
  if (ttlMs > 0) {
    saveNoticeTimer = setTimeout(() => {
      if (oasisStore.get().saveNotice?.nonce === nonce) {
        oasisStore.set({ saveNotice: null });
      }
    }, ttlMs);
  }
}

export const oasisStore = createStore(createInitialState());

export function resetOasisStoreForTests() {
  clearSaveNoticeTimer();
  oasisStore.set(createInitialState());
}

export function getActiveCellRecord(state = oasisStore.get()) {
  const records = state.catalog?.records || [];
  const cells = records.filter((r) => r.record_type === 'Cell');
  return cells.find((c) => c.editor_id === state.activeCellId) || cells[0] || null;
}

export function getEffectivePlacedRefs(state = oasisStore.get()) {
  const cell = getActiveCellRecord(state);
  const refs = cell?.data?.placed_refs || [];
  const live = state.liveRefTransform;
  const pending = state.pendingCellRefEdits || {};
  if (!live?.ref_id && Object.keys(pending).length === 0) return refs;
  return refs.map((ref) => {
    const staged = pending[ref.ref_id];
    const liveMatch = live?.ref_id === ref.ref_id ? live : null;
    if (!staged && !liveMatch) return ref;
    const merged = { ...staged, ...liveMatch };
    return {
      ...ref,
      position: merged.position ? [...merged.position] : ref.position,
      rotation_deg: merged.rotation_deg ? [...merged.rotation_deg] : ref.rotation_deg,
      scale: merged.scale ?? ref.scale,
      disabled: merged.disabled ?? ref.disabled,
      body_morphs: merged.body_morphs ?? ref.body_morphs,
    };
  });
}

export function stageCellRefPatch(patch) {
  if (!patch?.ref_id) return;
  oasisStore.set((prev) => {
    const prevRefPatch = prev.pendingCellRefEdits?.[patch.ref_id] || {};
    const mergedBodyMorphs = patch.body_morphs
      ? { ...(prevRefPatch.body_morphs || {}), ...patch.body_morphs }
      : prevRefPatch.body_morphs;
    const merged = {
      ...prevRefPatch,
      ...patch,
      ...(mergedBodyMorphs !== undefined ? { body_morphs: mergedBodyMorphs } : {}),
    };
    return {
      pendingCellRefEdits: { ...(prev.pendingCellRefEdits || {}), [patch.ref_id]: merged },
      liveRefTransform: {
        ...(prev.liveRefTransform?.ref_id === patch.ref_id ? prev.liveRefTransform : {}),
        ...merged,
      },
    };
  });
}

export function resolveMatchingRefIdForObject(state, editorId) {
  if (!editorId) return null;
  const refs = getEffectivePlacedRefs(state);
  const currentRef = refs.find((r) => r.ref_id === state.selectedRefId);
  if (currentRef?.base === editorId) return null;
  return refs.find((r) => r.base === editorId)?.ref_id || null;
}

export function getSelectedPlacedRef(state = oasisStore.get()) {
  const refs = getEffectivePlacedRefs(state);
  if (state.selectedRefId) {
    const found = refs.find((r) => r.ref_id === state.selectedRefId);
    if (found) return found;
  }
  return refs[0] || null;
}

export function toggleTreeGroup(groupId) {
  oasisStore.set((prev) => {
    const cur = prev.expandedTreeGroups || [];
    const next = cur.includes(groupId) ? cur.filter((id) => id !== groupId) : [...cur, groupId];
    return { expandedTreeGroups: next };
  });
}

export function toggleTreeCategory(cat) {
  oasisStore.set((prev) => {
    const cur = prev.expandedCategories || [];
    const next = cur.includes(cat) ? cur.filter((c) => c !== cat) : [...cur, cat];
    return { expandedCategories: next, selectedCategory: cat };
  });
}

export function stripPluginPrefix(editorId) {
  const s = String(editorId || '');
  const idx = s.indexOf(':');
  return idx >= 0 ? s.slice(idx + 1) : s;
}

export function formatFormIdHex(formId) {
  if (typeof formId === 'string' && formId.startsWith('0x')) return formId;
  const n = Number(formId);
  if (!Number.isFinite(n)) return String(formId ?? '—');
  return `0x${(n >>> 0).toString(16).toUpperCase().padStart(8, '0')}`;
}

export function buildOasisFormShareCard(rec) {
  if (!rec || typeof rec !== 'object') return null;
  const cleanData = { ...(rec.data || {}) };
  delete cleanData.kind;
  const hexId = formatFormIdHex(rec.form_id);
  const chain = Array.isArray(rec.override_chain) && rec.override_chain.length > 0
    ? rec.override_chain.join(' -> ')
    : (rec.winning_plugin || rec.defining_plugin || 'core');
  const srcFile = rec.winning_file || rec.defining_file || '';
  const stgFile = rec.staging_file || '';
  const summaryParts = [`Chain: ${chain}`];
  if (srcFile) summaryParts.push(`File: ${srcFile}`);
  return {
    authorName: String(rec.editor_id || 'oasis:form'),
    authorHandle: `${rec.record_type || 'Form'} · ${hexId}`,
    authorAvatar: '',
    text: summaryParts.join(' · '),
    mediaUrl: '',
    mediaAlt: '',
    url: '',
    network: 'oasis',
    oasisForm: {
      editor_id: String(rec.editor_id || ''),
      form_id: hexId,
      record_type: String(rec.record_type || ''),
      defining_plugin: String(rec.defining_plugin || ''),
      winning_plugin: String(rec.winning_plugin || ''),
      override_chain: Array.isArray(rec.override_chain) ? rec.override_chain : [],
      defining_file: String(rec.defining_file || ''),
      winning_file: String(rec.winning_file || ''),
      staging_file: stgFile,
      disabled: Boolean(rec.disabled),
      data_json: JSON.stringify(cleanData, null, 2).slice(0, 12000),
    },
  };
}

export function buildOasisScriptShareCard(sc) {
  if (!sc || typeof sc !== 'object') return null;
  const hdr = sc.header || {};
  const id = String(hdr.id || '');
  if (!id) return null;
  const events = (hdr.events || []).join(', ') || 'none';
  const relPath = String(sc.rel_path || '');
    const pluginId = String(sc.plugin_id || oasisStore.get().catalog?.active_plugin_id || 'sanctuary');
    const activeFolder = String(oasisStore.get().catalog?.active_plugin || 'sanctuary.oesp');
    return {
      authorName: id,
      authorHandle: `Script · ${pluginId}`,
      authorAvatar: '',
      text: `Hooks: ${events}${relPath ? ` · File: ${relPath}` : ''}`,
      mediaUrl: '',
      mediaAlt: '',
      url: '',
      network: 'oasis',
      oasisForm: {
        editor_id: id,
        form_id: null,
        record_type: 'Script',
        defining_plugin: pluginId,
        winning_plugin: pluginId,
        override_chain: [pluginId],
        defining_file: relPath,
        winning_file: relPath,
        staging_file: `packages/oasis/plugins/${activeFolder}/scripts/${id.split(':').pop()}.rhai`,
        disabled: false,
        data_json: String(sc.source || '').slice(0, 12000),
      },
    };
}

export function openScriptInspector(scriptId) {
  if (!scriptId) return;
  oasisStore.set({
    selectedScriptId: scriptId,
    inspectedScriptId: scriptId,
    activeModal: 'script_inspector',
    openMenuId: null,
    scriptEditor: { busy: false, error: null },
  });
}

export async function createNewScript(name) {
  const trimmed = String(name || '').trim();
  if (!trimmed) return null;
  const st = oasisStore.get();
  oasisStore.set({ scriptEditor: { busy: true, error: null } });
  try {
    const res = await apiJson('/api/oasis/scripts/create', {
      method: 'POST',
      body: JSON.stringify({ name: trimmed, cell_id: st.activeCellId }),
    });
    const catalog = res.records ? res : (res.catalog || st.catalog);
    oasisStore.set((prev) => ({
      catalog,
      assetRev: (prev.assetRev || 0) + 1,
      scriptBrowserOpen: true,
      selectedScriptId: res.script_id || prev.selectedScriptId,
      inspectedScriptId: res.script_id || prev.inspectedScriptId,
      activeModal: res.script_id ? 'script_inspector' : prev.activeModal,
      scriptEditor: { busy: false, error: null },
      error: null,
    }));
    notifyCkFeedback('ok', `Created script · ${res.script_id}`);
    return res;
  } catch (err) {
    oasisStore.set({ scriptEditor: { busy: false, error: err.message } });
    notifyCkFeedback('error', `Script create failed: ${err.message}`);
    throw err;
  }
}

export async function saveScriptSource({ script_id, source }) {
  if (!script_id) return null;
  const st = oasisStore.get();
  oasisStore.set({ scriptEditor: { busy: true, error: null } });
  try {
    const res = await apiJson('/api/oasis/scripts/save', {
      method: 'POST',
      body: JSON.stringify({
        script_id,
        source,
        cell_id: st.activeCellId,
      }),
    });
    const catalog = res.records ? res : (res.catalog || st.catalog);
    oasisStore.set((prev) => ({
      catalog,
      assetRev: (prev.assetRev || 0) + 1,
      scriptEditor: { busy: false, error: null },
      error: null,
    }));
    notifyCkFeedback('ok', `Saved & reloaded · ${script_id}`);
    return res;
  } catch (err) {
    oasisStore.set({ scriptEditor: { busy: false, error: err.message } });
    notifyCkFeedback('error', `Script save failed: ${err.message}`);
    throw err;
  }
}

export async function saveBaseFormOverride({ editor_id, data, disabled }) {
  if (!editor_id) return null;
  const st = oasisStore.get();
  oasisStore.set({ formEditor: { busy: true, error: null } });
  try {
    const res = await apiJson('/api/oasis/ck/object', {
      method: 'POST',
      body: JSON.stringify({
        action: 'update',
        cell_id: st.activeCellId,
        editor_id,
        data,
        disabled,
      }),
    });
    const catalog = res.records ? res : (res.catalog || st.catalog);
    oasisStore.set((prev) => ({
      catalog,
      assetRev: (prev.assetRev || 0) + 1,
      formEditor: { busy: false, error: null },
      error: null,
    }));
    notifyCkFeedback('ok', `Saved form · ${editor_id}`);
    if (oasisStore.get().animEditor?.editorId === editor_id) {
      await loadAnimationForPreview(editor_id);
    }
    return res;
  } catch (err) {
    oasisStore.set({ formEditor: { busy: false, error: err.message } });
    notifyCkFeedback('error', `Form save failed: ${err.message}`);
    throw err;
  }
}

export function openFormInspector(editorId) {
  if (!editorId) return;
  oasisStore.set({
    selectedObjectId: editorId,
    inspectedFormId: editorId,
    activeModal: 'form_inspector',
    openMenuId: null,
    formEditor: { busy: false, error: null },
  });
}

export function openObjectScriptsModal(refId, editorId) {
  if (!editorId && !refId) return;
  oasisStore.set({
    selectedRefId: refId || oasisStore.get().selectedRefId,
    selectedObjectId: editorId || oasisStore.get().selectedObjectId,
    inspectedRefId: refId || null,
    inspectedFormId: editorId || null,
    activeModal: 'object_scripts',
    openMenuId: null,
  });
}

export function closeModal() {
  oasisStore.set({ activeModal: null });
}

export async function openModal(modalId) {
  oasisStore.set({
    activeModal: modalId,
    openMenuId: null,
    modalData: { ...oasisStore.get().modalData, loading: false, error: null },
  });

  if (modalId === 'character_rig') {
    const skel = oasisStore.get().catalog?.skeleton;
    const rigText = skel
      ? JSON.stringify(skel, null, 2)
      : 'Skeleton metadata not loaded yet (meshes/actors/humanoid/skeleton.glb).';
    oasisStore.set({ modalData: { ...oasisStore.get().modalData, loading: true, error: null, rigText } });
    try {
      const rulesRes = await fetch('/api/oasis/vfs/meshes/actors/humanoid/animations/replacer_rules.yaml');
      const rulesText = rulesRes.ok ? await rulesRes.text() : `HTTP ${rulesRes.status}`;
      oasisStore.set({
        modalData: { ...oasisStore.get().modalData, loading: false, error: null, rigText, rulesText },
      });
    } catch (err) {
      oasisStore.set({
        modalData: { ...oasisStore.get().modalData, loading: false, error: err.message },
      });
    }
  } else if (modalId === 'actor_perceive') {
    oasisStore.set({ modalData: { ...oasisStore.get().modalData, loading: true, error: null } });
    try {
      const res = await fetch('/api/oasis/actor/perceive?actor=sebile_01');
      const data = await res.json();
      oasisStore.set({
        modalData: { ...oasisStore.get().modalData, loading: false, error: null, perceiveData: data },
      });
    } catch (err) {
      oasisStore.set({
        modalData: { ...oasisStore.get().modalData, loading: false, error: err.message },
      });
    }
  } else if (modalId === 'controls_map') {
    oasisStore.set({ modalData: { ...oasisStore.get().modalData, loading: true, error: null } });
    try {
      const res = await fetch('/api/oasis/vfs/interface/controls.yaml');
      const controlsText = res.ok ? await res.text() : `HTTP ${res.status}`;
      oasisStore.set({
        modalData: { ...oasisStore.get().modalData, loading: false, error: null, controlsText },
      });
    } catch (err) {
      oasisStore.set({
        modalData: { ...oasisStore.get().modalData, loading: false, error: err.message },
      });
    }
  } else if (modalId === 'slm_sidecar') {
    await refreshSlmStatus();
  } else if (modalId === 'modeling_pipeline') {
    await refreshModelingStatus();
  }
}

export async function refreshModelingStatus() {
  oasisStore.set({ modalData: { ...oasisStore.get().modalData, loading: true, error: null } });
  try {
    const modelingStatus = await apiJson('/api/oasis/modeling/status');
    oasisStore.set({
      modalData: { ...oasisStore.get().modalData, loading: false, error: null, modelingStatus },
    });
    return modelingStatus;
  } catch (err) {
    oasisStore.set({
      modalData: { ...oasisStore.get().modalData, loading: false, error: err.message },
    });
    return null;
  }
}

export async function startModelingService(service, withBlender = false, headless = false) {
  oasisStore.set({ modalData: { ...oasisStore.get().modalData, loading: true, error: null } });
  try {
    await apiJson('/api/oasis/modeling/start', {
      method: 'POST',
      body: JSON.stringify({
        service,
        with_blender: Boolean(withBlender),
        headless: Boolean(headless),
      }),
    });
    return await refreshModelingStatus();
  } catch (err) {
    oasisStore.set({
      modalData: { ...oasisStore.get().modalData, loading: false, error: err.message },
    });
    return null;
  }
}

export async function stopModelingService(service) {
  oasisStore.set({ modalData: { ...oasisStore.get().modalData, loading: true, error: null } });
  try {
    await apiJson('/api/oasis/modeling/stop', {
      method: 'POST',
      body: JSON.stringify({ service }),
    });
    return await refreshModelingStatus();
  } catch (err) {
    oasisStore.set({
      modalData: { ...oasisStore.get().modalData, loading: false, error: err.message },
    });
    return null;
  }
}

export async function importCellGlb({ cellEditorId, displayName, interior, glbBase64 }) {
  oasisStore.set({ modalData: { ...oasisStore.get().modalData, loading: true, error: null } });
  try {
    const res = await apiJson('/api/oasis/ck/forge3d/import_cell_glb', {
      method: 'POST',
      body: JSON.stringify({
        cell_editor_id: cellEditorId,
        display_name: displayName,
        interior: Boolean(interior),
        glb_base64: glbBase64,
      }),
    });
    const catalog = res.records ? res : oasisStore.get().catalog;
    oasisStore.set((prev) => ({
      catalog,
      activeCellId: res.cell_editor_id || prev.activeCellId,
      modalData: { ...prev.modalData, loading: false, error: null, lastCellImport: res },
    }));
    notifyCkFeedback('ok', `Imported Cell · ${res.cell_editor_id}`);
    return res;
  } catch (err) {
    oasisStore.set({
      modalData: { ...oasisStore.get().modalData, loading: false, error: err.message },
    });
    notifyCkFeedback('error', `Cell import failed: ${err.message}`);
    throw err;
  }
}

export async function refreshSlmStatus() {
  oasisStore.set({ modalData: { ...oasisStore.get().modalData, loading: true, error: null } });
  try {
    const slmStatus = await apiJson('/api/oasis/slm/status');
    oasisStore.set({
      modalData: { ...oasisStore.get().modalData, loading: false, error: null, slmStatus },
    });
    return slmStatus;
  } catch (err) {
    oasisStore.set({
      modalData: { ...oasisStore.get().modalData, loading: false, error: err.message },
    });
    return null;
  }
}

export async function startSlmSidecar({ modelName = null, cpuOnly = false } = {}) {
  oasisStore.set({ modalData: { ...oasisStore.get().modalData, loading: true, error: null } });
  try {
    const slmStatus = await apiJson('/api/oasis/slm/start', {
      method: 'POST',
      body: JSON.stringify({ model_name: modelName, cpu_only: Boolean(cpuOnly) }),
    });
    oasisStore.set({
      modalData: { ...oasisStore.get().modalData, loading: false, error: null, slmStatus },
    });
    return slmStatus;
  } catch (err) {
    oasisStore.set({
      modalData: { ...oasisStore.get().modalData, loading: false, error: err.message },
    });
    return null;
  }
}

export async function stopSlmSidecar() {
  oasisStore.set({ modalData: { ...oasisStore.get().modalData, loading: true, error: null } });
  try {
    const slmStatus = await apiJson('/api/oasis/slm/stop', { method: 'POST', body: '{}' });
    oasisStore.set({
      modalData: { ...oasisStore.get().modalData, loading: false, error: null, slmStatus },
    });
    return slmStatus;
  } catch (err) {
    oasisStore.set({
      modalData: { ...oasisStore.get().modalData, loading: false, error: err.message },
    });
    return null;
  }
}

export async function downloadSlmModel(modelId) {
  try {
    await apiJson('/api/oasis/slm/download', {
      method: 'POST',
      body: JSON.stringify({ model_id: modelId }),
    });
    return refreshSlmStatus();
  } catch (err) {
    oasisStore.set({
      modalData: { ...oasisStore.get().modalData, error: err.message },
    });
    return null;
  }
}

export async function apiJson(url, opts = {}) {
  const { timeoutMs = 25000, ...fetchOpts } = opts;
  const isFormData = typeof FormData === 'function' && fetchOpts.body instanceof FormData;
  const canAbort = typeof AbortController === 'function' && !fetchOpts.signal && timeoutMs > 0;
  const controller = canAbort ? new AbortController() : null;
  const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : null;
  let res;
  try {
    res = await fetch(url, {
      cache: fetchOpts.cache ?? 'no-store',
      headers: {
        ...(!isFormData ? { 'content-type': 'application/json' } : {}),
        ...(fetchOpts.headers || {}),
      },
      ...(controller ? { signal: controller.signal } : {}),
      ...fetchOpts,
    });
  } catch (err) {
    if (err?.name === 'AbortError') {
      throw new Error(`Request timed out after ${Math.round(timeoutMs / 1000)}s (${url})`);
    }
    throw err;
  } finally {
    if (timer) clearTimeout(timer);
  }
  const raw = await res.text();
  let data = null;
  if (raw) {
    try {
      data = JSON.parse(raw);
    } catch {
      if (!res.ok) {
        throw new Error(`HTTP ${res.status} from ${url}`);
      }
      throw new Error(`Invalid JSON response from ${url}`);
    }
  }
  if (!res.ok) {
    throw new Error(data?.error || `HTTP ${res.status} from ${url}`);
  }
  return data || {};
}

export async function refreshCkCatalog(cellId = oasisStore.get().activeCellId) {
  try {
    const catalog = await apiJson(`/api/oasis/ck/catalog?cell=${encodeURIComponent(cellId)}`);
    const nextCellId = getActiveCellRecord({ ...oasisStore.get(), catalog, activeCellId: cellId })?.editor_id || cellId;
    const prevServerRev = Number(oasisStore.get().serverAssetRev || 0);
    const nextServerRev = Number(catalog.server_asset_rev || prevServerRev || 0);
    const serverChanged = nextServerRev > prevServerRev;
    if (serverChanged) {
      inFlightAnimTrackFetches.clear();
    }
    oasisStore.set((prev) => ({
      status: 'ready',
      error: null,
      catalog,
      activeCellId: nextCellId,
      serverAssetRev: nextServerRev,
      gameStatus: catalog.game || { running: false, pid: null },
      ...(serverChanged
        ? {
            animTracksCache: {},
            assetRev: (prev.assetRev || 0) + 1,
          }
        : {}),
    }));
    return catalog;
  } catch (err) {
    oasisStore.set({ status: 'error', error: err.message });
    throw err;
  }
}


export async function validateAndCompileOasis({ reloadAssets = false } = {}) {
  if (oasisStore.get().compileProgress?.active) {
    return oasisStore.get().validation;
  }
  clearSaveNoticeTimer();
  oasisStore.set({
    compileProgress: {
      active: true,
      pct: 24,
      label: reloadAssets ? 'Validating Oasis…' : 'Validating plugins…',
    },
    saveNotice: null,
  });
  try {
    const validation = await apiJson('/api/oasis/validate', { method: 'POST', body: '{}' });
    if (!validation.ok) {
      oasisStore.set({
        validation,
        compileProgress: { active: false, pct: 0, label: '' },
      });
      notifyCkFeedback(
        'error',
        `${reloadAssets ? 'Oasis reload blocked' : 'Validation failed'} (${validation.errors?.length || 1} issue)`
      );
      return validation;
    }
    oasisStore.set({
      validation,
      compileProgress: { active: true, pct: 65, label: reloadAssets ? 'Exporting .blend edits & packing world.opak…' : 'Packing world.opak…' },
    });
    const compiled = await apiJson('/api/oasis/compile', {
      method: 'POST',
      body: JSON.stringify({ export_blends: Boolean(reloadAssets) }),
    });
    oasisStore.set({
      compileProgress: {
        active: true,
        pct: 90,
        label: reloadAssets ? 'Reloading Oasis assets…' : 'Reloading catalog…',
      },
    });
    await refreshCkCatalog();
    inFlightAnimTrackFetches.clear();
    oasisStore.set((prev) => ({
      compileProgress: { active: false, pct: 100, label: '' },
      animTracksCache: {},
      assetRev: (prev.assetRev || 0) + 1,
      ...(reloadAssets ? { liveRefTransform: null } : {}),
    }));
    const afterSt = oasisStore.get();
    if (afterSt.animEditor?.editorId) {
      void loadAnimationForPreview(afterSt.animEditor.editorId);
    } else if (afterSt.actorPreview?.editorId) {
      const idleId =
        afterSt.actorPreview.clipId && afterSt.actorPreview.clipId !== '__tpose__'
          ? afterSt.actorPreview.clipId
          : (afterSt.catalog?.records || []).find((r) => r.record_type === 'Animation' && r.data?.clip_name === 'idle_breathe')?.editor_id;
      if (idleId) void ensureAnimationTracksLoaded(idleId);
    }
    const recCount = oasisStore.get().catalog?.records?.length ?? 0;
    const recordLabel = recCount === 1 ? 'record' : 'records';
    const msTag = compiled?.compile_ms != null ? ` (${compiled.compile_ms} ms)` : '';
    notifyCkFeedback(
      'ok',
      `${reloadAssets ? 'Oasis reloaded' : 'Compiled world.opak'} · ${recCount} ${recordLabel}${msTag}`
    );
    return validation;
  } catch (err) {
    oasisStore.set({
      compileProgress: { active: false, pct: 0, label: '' },
    });
    notifyCkFeedback('error', `${reloadAssets ? 'Oasis reload' : 'Compile'} failed: ${err.message}`);
    throw err;
  }
}


export async function saveCellRefEdit(payload) {
  try {
    const st = oasisStore.get();
    const staged = payload?.ref_id ? st.pendingCellRefEdits?.[payload.ref_id] : null;
    const finalPayload =
      staged?.body_morphs && payload.body_morphs === undefined
        ? { ...payload, body_morphs: staged.body_morphs }
        : payload;
    const catalog = await apiJson('/api/oasis/ck/cell_ref', {
      method: 'POST',
      body: JSON.stringify({ cell_id: st.activeCellId, ...finalPayload }),
    });
    oasisStore.set((prev) => {
      const nextPending = { ...(prev.pendingCellRefEdits || {}) };
      if (finalPayload?.ref_id) delete nextPending[finalPayload.ref_id];
      return { catalog, error: null, liveRefTransform: null, pendingCellRefEdits: nextPending };
    });
    const activePlugin = oasisStore.get().catalog?.active_plugin || 'active plugin';
    notifyCkFeedback('ok', `Saved ${finalPayload.ref_id || 'cell ref'} to ${activePlugin}`);
    return catalog;
  } catch (err) {
    notifyCkFeedback('error', `Save failed: ${err.message}`);
    throw err;
  }
}

export async function mutateLoadOrderPlugin(payload) {
  try {
    const st = oasisStore.get();
    const catalog = await apiJson('/api/oasis/ck/plugins', {
      method: 'POST',
      body: JSON.stringify({ cell_id: st.activeCellId, ...payload }),
    });
    oasisStore.set((prev) => ({
      catalog,
      assetRev: (prev.assetRev || 0) + 1,
      error: null,
    }));
    notifyCkFeedback('ok', `Updated load order · Active: ${catalog.active_plugin || 'plugin'}`);
    return catalog;
  } catch (err) {
    notifyCkFeedback('error', `Plugin update failed: ${err.message}`);
    throw err;
  }
}


export async function saveSelectedRefCurrentTransform() {
  const st = oasisStore.get();
  const effectiveRefs = getEffectivePlacedRefs(st);
  const pendingIds = Object.keys(st.pendingCellRefEdits || {});
  const targets =
    pendingIds.length > 0
      ? effectiveRefs.filter((r) => pendingIds.includes(r.ref_id))
      : [getSelectedPlacedRef(st)].filter(Boolean);
  if (targets.length === 0) return null;
  let lastCatalog = null;
  for (const ref of targets) {
    const payload = {
      ref_id: ref.ref_id,
      position: [...(ref.position || [0, 0, 0])],
      rotation_deg: [...(ref.rotation_deg || [0, 0, 0])],
      scale: ref.scale ?? 1.0,
      disabled: Boolean(ref.disabled),
    };
    if (ref.body_morphs && typeof ref.body_morphs === 'object') {
      payload.body_morphs = { ...ref.body_morphs };
    }
    lastCatalog = await saveCellRefEdit(payload);
  }
  return lastCatalog;
}

export async function placeObjectInActiveCell(editorId, position = [0.0, 0.0, 2.0], rotationDeg = [0, 0, 0]) {
  if (!editorId) return null;
  const short = String(editorId).split(':').pop() || 'ref';
  const refId = `placed_${short}_${Date.now().toString(36).slice(-4)}`;
  const catalog = await saveCellRefEdit({
    ref_id: refId,
    base: editorId,
    position,
    rotation_deg: rotationDeg,
    scale: 1.0,
    disabled: false,
  });
  const now = typeof performance !== 'undefined' ? performance.now() : Date.now();
  oasisStore.set((prev) => {
    const nextTweens = {};
    for (const [k, t0] of Object.entries(prev.popTweens || {})) {
      if (now - t0 < 500) nextTweens[k] = t0;
    }
    nextTweens[refId] = now;
    return { selectedRefId: refId, previewMode: 'cell', popTweens: nextTweens };
  });
  return { refId, catalog };
}

export async function duplicateSelectedRef() {
  const st = oasisStore.get();
  const ref = getSelectedPlacedRef(st);
  if (!ref) return null;
  const step = st.gridStep || 0.5;
  const refId = `${ref.ref_id}_copy_${Date.now().toString(36).slice(-3)}`;
  const pos = ref.position || [0, 0, 0];
  const catalog = await saveCellRefEdit({
    ref_id: refId,
    base: ref.base,
    position: [Number((pos[0] + step).toFixed(3)), pos[1], pos[2]],
    rotation_deg: [...(ref.rotation_deg || [0, 0, 0])],
    scale: ref.scale ?? 1.0,
    disabled: Boolean(ref.disabled),
  });
  oasisStore.set({ selectedRefId: refId, previewMode: 'cell' });
  return { refId, catalog };
}

export async function toggleDisableSelectedRef() {
  const ref = getSelectedPlacedRef(oasisStore.get());
  if (!ref) return null;
  return saveCellRefEdit({
    ref_id: ref.ref_id,
    disabled: !ref.disabled,
  });
}

export function dropSelectedRefToFloor() {
  const st = oasisStore.get();
  const cell = getActiveCellRecord(st);
  const ref = getSelectedPlacedRef(st);
  if (!ref) return null;
  const pos = ref.position || [0, 0, 0];
  const baseRec = (st.catalog?.records || []).find((r) => r.editor_id === ref.base) || null;
  const localBounds = baseRec ? estimateRecordLocalBounds(baseRec) : null;
  const floorY = computeDropToFloorY(pos, cell?.data, localBounds, ref.scale ?? 1.0);
  stageCellRefPatch({
    ref_id: ref.ref_id,
    position: [pos[0], floorY, pos[2]],
  });
  return { ref_id: ref.ref_id, position: [pos[0], floorY, pos[2]] };
}

export function toggleLightRadii() {
  oasisStore.set((prev) => ({ showLightRadii: prev.showLightRadii === false }));
}

export function issueCameraCommand(type) {
  oasisStore.set({ cameraCommand: { type, nonce: Date.now() + Math.random() } });
}

export async function launchOasisGame() {
  if (oasisStore.get().gameStatus?.launching) {
    return oasisStore.get().gameStatus;
  }
  oasisStore.set((prev) => ({
    gameStatus: { ...prev.gameStatus, launching: true },
  }));
  notifyCkFeedback('ok', 'Launching Oasis…', 15000);
  try {
    const cellId = getActiveCellRecord()?.editor_id || oasisStore.get().activeCellId;
    const res = await apiJson('/api/oasis/game/launch', {
      method: 'POST',
      timeoutMs: 30000,
      body: JSON.stringify({ cell_id: cellId }),
    });
    oasisStore.set({ gameStatus: { running: Boolean(res.running), pid: res.pid ?? null, launching: false } });
    notifyCkFeedback('ok', `Oasis running${res.pid ? ` (PID ${res.pid})` : ''}`);
    return res;
  } catch (err) {
    oasisStore.set((prev) => ({
      gameStatus: { ...prev.gameStatus, running: false, launching: false },
    }));
    notifyCkFeedback('error', `Launch failed: ${err.message}`, 6000);
    throw err;
  }
}

export async function stopOasisGame() {
  try {
    const res = await apiJson('/api/oasis/game/stop', { method: 'POST', body: '{}', timeoutMs: 10000 });
    oasisStore.set({ gameStatus: { running: Boolean(res.running), pid: null, launching: false } });
    notifyCkFeedback('ok', 'Stopped Oasis');
    return res;
  } catch (err) {
    notifyCkFeedback('error', `Stop failed: ${err.message}`);
    throw err;
  }
}

export async function pollExternalAssetRev() {
  try {
    const res = await apiJson('/api/oasis/ck/asset_rev');
    const nextRev = Number(res?.server_asset_rev || 0);
    const st = oasisStore.get();
    if (!nextRev) return false;
    if (!st.serverAssetRev) {
      oasisStore.set({ serverAssetRev: nextRev });
      return false;
    }
    if (nextRev > st.serverAssetRev) {
      const catalog = await apiJson(`/api/oasis/ck/catalog?cell=${encodeURIComponent(st.activeCellId || '')}`);
      inFlightAnimTrackFetches.clear();
      oasisStore.set((prev) => ({
        catalog,
        serverAssetRev: nextRev,
        animTracksCache: {},
        assetRev: (prev.assetRev || 0) + 1,
      }));
      const curSt = oasisStore.get();
      if (curSt.animEditor?.editorId) {
        void loadAnimationForPreview(curSt.animEditor.editorId);
      } else if (curSt.actorPreview?.editorId) {
        const idleId =
          curSt.actorPreview.clipId && curSt.actorPreview.clipId !== '__tpose__'
            ? curSt.actorPreview.clipId
            : (curSt.catalog?.records || []).find((r) => r.record_type === 'Animation' && r.data?.clip_name === 'idle_breathe')?.editor_id;
        if (idleId) void ensureAnimationTracksLoaded(idleId);
      }
      notifyCkFeedback('ok', 'Synced live changes from Blender (Oasis Studio)');
      return true;
    }
    return false;
  } catch {
    return false;
  }
}

export async function refreshGameStatus() {
  const res = await apiJson('/api/oasis/game/status', { timeoutMs: 3500 });
  oasisStore.set((prev) => ({
    gameStatus: { ...prev.gameStatus, running: Boolean(res.running), pid: res.pid ?? null },
  }));
  return res;
}

export async function saveSparseShaderOverride(feature, enabled, settings) {
  try {
    const res = await apiJson('/api/oasis/shaders/override', {
      method: 'POST',
      body: JSON.stringify({ feature, enabled, settings }),
    });
    await refreshCkCatalog();
    notifyCkFeedback('ok', `Saved shader override · ${feature}`);
    return res;
  } catch (err) {
    notifyCkFeedback('error', `Shader save failed: ${err.message}`);
    throw err;
  }
}


export function openObjectContextMenu(menu) {
  oasisStore.set({ contextMenu: menu, openMenuId: null });
}

export function closeObjectContextMenu() {
  if (oasisStore.get().contextMenu) {
    oasisStore.set({ contextMenu: null });
  }
}

export function openCreateObjectModal(category = 'Object') {
  const st = oasisStore.get();
  oasisStore.set({
    activeModal: 'object_create',
    createObjectCategory: category || 'Object',
    contextMenu: null,
    openMenuId: null,
    modalData: { ...st.modalData, loading: false, error: null },
  });
}

export function openDeleteObjectModal(editorId) {
  if (!editorId) return;
  const st = oasisStore.get();
  oasisStore.set({
    activeModal: 'object_delete',
    deleteTargetEditorId: editorId,
    contextMenu: null,
    openMenuId: null,
    modalData: { ...st.modalData, loading: false, error: null },
  });
}

export async function renameBaseObject(editorId, newEditorId) {
  if (!editorId || !newEditorId) return null;
  const st = oasisStore.get();
  oasisStore.set({
    formEditor: { ...st.formEditor, busy: true, error: null },
  });
  try {
    const res = await apiJson('/api/oasis/ck/object', {
      method: 'POST',
      body: JSON.stringify({
        action: 'rename',
        cell_id: st.activeCellId,
        editor_id: editorId,
        new_editor_id: newEditorId,
      }),
    });
    const nextId = res.renamed_editor_id || newEditorId;
    oasisStore.set({
      catalog: res,
      inspectedFormId: st.inspectedFormId === editorId ? nextId : st.inspectedFormId,
      selectedObjectId: st.selectedObjectId === editorId ? nextId : st.selectedObjectId,
      error: null,
      formEditor: { ...oasisStore.get().formEditor, busy: false, error: null },
    });
    notifyCkFeedback('ok', `Renamed ${editorId} → ${nextId}`);
    return res;
  } catch (err) {
    oasisStore.set({
      formEditor: { ...oasisStore.get().formEditor, busy: false, error: err.message },
    });
    notifyCkFeedback('error', `Rename failed: ${err.message}`);
    throw err;
  }
}

export async function createBaseObject(payload) {
  const st = oasisStore.get();
  try {
    const res = await apiJson('/api/oasis/ck/object', {
      method: 'POST',
      body: JSON.stringify({ action: 'create', cell_id: st.activeCellId, ...payload }),
    });
    oasisStore.set({
      catalog: res,
      selectedObjectId: res.created_editor_id || payload.editor_id || st.selectedObjectId,
      activeModal: null,
      error: null,
      modalData: { ...st.modalData, loading: false, error: null },
    });
    notifyCkFeedback('ok', `Created ${res.created_editor_id || payload.editor_id}`);
    return res;
  } catch (err) {
    oasisStore.set({
      modalData: { ...oasisStore.get().modalData, loading: false, error: err.message },
    });
    notifyCkFeedback('error', `Create failed: ${err.message}`);
    throw err;
  }
}


export async function copyBaseObject(sourceEditorId, newEditorId = null) {
  if (!sourceEditorId) return null;
  const st = oasisStore.get();
  try {
    const res = await apiJson('/api/oasis/ck/object', {
      method: 'POST',
      body: JSON.stringify({
        action: 'copy',
        cell_id: st.activeCellId,
        source_editor_id: sourceEditorId,
        ...(newEditorId ? { new_editor_id: newEditorId } : {}),
      }),
    });
    oasisStore.set({
      catalog: res,
      selectedObjectId: res.created_editor_id || st.selectedObjectId,
      contextMenu: null,
      error: null,
    });
    notifyCkFeedback('ok', `Copied to ${res.created_editor_id || 'active plugin'}`);
    return res;
  } catch (err) {
    notifyCkFeedback('error', `Copy failed: ${err.message}`);
    throw err;
  }
}


export async function deleteBaseObject(editorId, removePlacedRefs = true) {
  if (!editorId) return null;
  const st = oasisStore.get();
  try {
    const res = await apiJson('/api/oasis/ck/object', {
      method: 'POST',
      body: JSON.stringify({
        action: 'delete',
        cell_id: st.activeCellId,
        editor_id: editorId,
        remove_placed_refs: removePlacedRefs,
      }),
    });
    const curSelRef = getSelectedPlacedRef({ ...st, catalog: res });
    const nextRefId = curSelRef && curSelRef.base !== editorId ? curSelRef.ref_id : null;
    oasisStore.set({
      catalog: res,
      selectedObjectId: st.selectedObjectId === editorId ? null : st.selectedObjectId,
      selectedRefId: st.selectedRefId && nextRefId ? st.selectedRefId : null,
      activeModal: null,
      deleteTargetEditorId: null,
      error: null,
      modalData: { ...st.modalData, loading: false, error: null },
    });
    notifyCkFeedback('ok', `Deleted ${editorId}`);
    return res;
  } catch (err) {
    oasisStore.set({
      modalData: { ...oasisStore.get().modalData, loading: false, error: err.message },
    });
    notifyCkFeedback('error', `Delete failed: ${err.message}`);
    throw err;
  }
}


export async function refreshForge3dStatus() {
  const st = oasisStore.get();
  try {
    const status = await apiJson('/api/oasis/ck/forge3d/status');
    oasisStore.set({
      forge3d: { ...st.forge3d, status, error: null },
    });
    return status;
  } catch (err) {
    oasisStore.set({
      forge3d: { ...oasisStore.get().forge3d, error: err.message },
    });
    return null;
  }
}

const inFlightAnimTrackFetches = new Map();

export function clearAnimationTracksCache() {
  inFlightAnimTrackFetches.clear();
  oasisStore.set({ animTracksCache: {} });
}

export async function ensureAnimationTracksLoaded(editorId) {
  if (!editorId) return null;
  const st = oasisStore.get();
  if (st.animTracksCache?.[editorId]) return st.animTracksCache[editorId];
  const rec = (st.catalog?.records || []).find((r) => r.editor_id === editorId);
  if (rec?.data?.tracks && Object.keys(rec.data.tracks).length > 0) {
    oasisStore.set((prev) => ({
      animTracksCache: { ...(prev.animTracksCache || {}), [editorId]: rec.data.tracks },
    }));
    return rec.data.tracks;
  }
  if (inFlightAnimTrackFetches.has(editorId)) {
    return inFlightAnimTrackFetches.get(editorId);
  }
  const rev = Number(st.assetRev || st.serverAssetRev || 0);
  const p = apiJson(`/api/oasis/ck/animation/tracks?editor_id=${encodeURIComponent(editorId)}&rev=${encodeURIComponent(rev)}`)
    .then((res) => {
      const tracks = res?.tracks || {};
      oasisStore.set((prev) => ({
        animTracksCache: { ...(prev.animTracksCache || {}), [editorId]: tracks },
      }));
      return tracks;
    })
    .catch(() => null)
    .finally(() => {
      inFlightAnimTrackFetches.delete(editorId);
    });
  inFlightAnimTrackFetches.set(editorId, p);
  return p;
}

export function setActorPreviewPatch(patch) {
  if (!patch || typeof patch !== 'object') return;
  oasisStore.set((prev) => {
    const prevAp = prev.actorPreview || {};
    const targetId = patch.editorId ?? prevAp.editorId ?? null;
    const sameActor = Boolean(targetId && prevAp.editorId === targetId);
    let baseMorphs;
    if (sameActor) {
      baseMorphs = prevAp.morphs || {};
    } else {
      const rec = (prev.catalog?.records || []).find(
        (r) => r.editor_id === targetId && r.record_type === 'Actor'
      );
      baseMorphs = rec?.data?.body_morphs || {};
    }
    const { replaceMorphs, togglePlaying, morphs: patchMorphs, ...rest } = patch;
    const nextMorphs = replaceMorphs
      ? { ...(patchMorphs || {}) }
      : { ...baseMorphs, ...(patchMorphs || {}) };
    const prevPlaying = sameActor ? prevAp.playing : true;
    const nextPlaying =
      togglePlaying === true ? prevPlaying === false : rest.playing ?? prevPlaying;
    return {
      actorPreview: {
        ...(sameActor ? prevAp : {}),
        ...rest,
        ...(nextPlaying !== undefined ? { playing: nextPlaying } : {}),
        editorId: targetId,
        morphs: nextMorphs,
      },
    };
  });
}

export function setItemPreviewPatch(patch) {
  oasisStore.set((prev) => ({
    itemPreview: {
      ...(prev.itemPreview || {}),
      ...patch,
    },
  }));
}

export async function saveActorPreviewToForm(editorId) {
  const st = oasisStore.get();
  const targetId = editorId || st.actorPreview?.editorId || st.selectedObjectId;
  if (!targetId) return null;
  const rec = (st.catalog?.records || []).find((r) => r.editor_id === targetId && r.record_type === 'Actor');
  if (!rec) return null;
  const ap = st.actorPreview?.editorId === targetId ? st.actorPreview : {};
  const rawMorphs = { ...(rec.data?.body_morphs || {}), ...(ap.morphs || {}) };
  const cleanMorphs = {};
  for (const [k, v] of Object.entries(rawMorphs)) {
    const n = Math.max(0, Math.min(1, Number(v) || 0));
    if (n > 0.001) cleanMorphs[k] = Number(n.toFixed(3));
  }
  const fem = Math.max(0, Math.min(1, Number(cleanMorphs.female || 0)));
  const defaultH = 1.803 - 0.101 * fem;
  const fallbackScale = rec.data?.height_m ? Number(rec.data.height_m) / defaultH : 1.0;
  const actorScale = Math.max(
    0.5,
    Math.min(1.5, Number(ap.actorScale ?? rec.data?.scale ?? fallbackScale) || 1.0)
  );
  const nextData = {
    ...(rec.data || {}),
    sex: fem >= 0.5 ? 'female' : 'male',
    scale: Number(actorScale.toFixed(3)),
    height_m: Number((defaultH * actorScale).toFixed(3)),
    body_morphs: cleanMorphs,
  };
  const res = await saveBaseFormOverride({ editor_id: targetId, data: nextData, disabled: Boolean(rec.disabled) });
  notifyCkFeedback('ok', `Saved Actor · ${stripPluginPrefix(targetId)}`);
  return res;
}

export async function isolateObjectForForge(editorId, tab = null) {
  if (!editorId) return;
  const st = oasisStore.get();
  const rec = (st.catalog?.records || []).find((r) => r.editor_id === editorId);
  if (rec?.record_type === 'Animation') {
    oasisStore.set({ openMenuId: null, contextMenu: null });
    await loadAnimationForPreview(editorId);
    return;
  }
  const forgeable = Boolean(
    rec &&
      (rec.record_type === 'Actor' ||
        rec.record_type === 'Item' ||
        rec.record_type === 'Object' ||
        rec.record_type === 'Prefab' ||
        rec.record_type === 'Light')
  );
  const defaultTab = rec?.record_type === 'Light' ? 'emitter' : 'import';
  const matchRefId = resolveMatchingRefIdForObject(st, editorId);
  const nextActorPreview =
    rec?.record_type === 'Actor'
      ? (() => {
          const fem =
            rec.data?.body_morphs?.female != null
              ? Math.max(0, Math.min(1, Number(rec.data.body_morphs.female) || 0))
              : rec.data?.sex === 'female'
                ? 1
                : 0;
          const defaultH = 1.803 - 0.101 * fem;
          const rawSc =
            rec.data?.scale != null && Number(rec.data.scale) > 0
              ? Number(rec.data.scale)
              : rec.data?.height_m
                ? Number(rec.data.height_m) / defaultH
                : 1.0;
          return {
            editorId,
            morphs: { ...(rec.data?.body_morphs || {}) },
            actorScale: Number(Math.max(0.5, Math.min(1.5, rawSc)).toFixed(3)),
            clipId: '',
            playing: true,
            timeS: 0,
          };
        })()
      : st.actorPreview;
  const nextItemPreview =
    rec?.record_type === 'Item'
      ? {
          editorId,
          showMannequin: st.itemPreview?.showMannequin ?? true,
          female: Boolean(st.itemPreview?.female),
          viewMode: rec.data?.worn_mesh_path ? 'worn' : 'world',
        }
      : st.itemPreview;

  oasisStore.set({
    selectedObjectId: editorId,
    ...(matchRefId ? { selectedRefId: matchRefId } : {}),
    previewMode: 'object',
    objectForgeOpen: forgeable,
    actorPreview: nextActorPreview,
    itemPreview: nextItemPreview,
    liveEmitOffset: null,
    openMenuId: null,
    contextMenu: null,
    forge3d: {
      ...st.forge3d,
      tab: tab || defaultTab,
      error: null,
      info: null,
    },
  });
  if (rec?.record_type === 'Actor' || (rec?.record_type === 'Item' && rec.data?.worn_mesh_path)) {
    const idleAnim = (st.catalog?.records || []).find(
      (r) => r.record_type === 'Animation' && r.data?.clip_name === 'idle_breathe'
    );
    if (idleAnim) void ensureAnimationTracksLoaded(idleAnim.editor_id);
  }
  if (forgeable) {
    await refreshForge3dStatus();
  }
}

export async function importExternalGlbObject(payload) {
  const st = oasisStore.get();
  const targetId = payload?.editor_id || st.selectedObjectId;
  oasisStore.set({
    forge3d: { ...st.forge3d, busy: true, error: null, info: null },
  });
  try {
    const res = await apiJson('/api/oasis/ck/forge3d/import_glb', {
      method: 'POST',
      body: JSON.stringify({ ...payload, editor_id: targetId, cell_id: st.activeCellId }),
    });
    const catalog = res.records ? res : (res.catalog || st.catalog);
    oasisStore.set({
      catalog,
      selectedObjectId: res.editor_id || res.created_editor_id || targetId,
      previewMode: 'object',
      assetRev: (st.assetRev || 0) + 1,
      forge3d: {
        ...oasisStore.get().forge3d,
        busy: false,
        info: `Applied .glb/maps to ${res.editor_id || targetId}`,
        error: null,
      },
      error: null,
    });
    notifyCkFeedback('ok', `Saved 3D asset · ${res.editor_id || targetId}`);
    return res;
  } catch (err) {
    oasisStore.set({
      forge3d: { ...oasisStore.get().forge3d, busy: false, error: err.message },
    });
    notifyCkFeedback('error', `3D save failed: ${err.message}`);
    throw err;
  }
}

export async function bakePbrMapsForObject(payload) {
  const st = oasisStore.get();
  const targetId = payload?.editor_id || st.selectedObjectId;
  oasisStore.set({
    forge3d: { ...st.forge3d, busy: true, error: null, info: 'Baking PBR maps via Blender Cycles…' },
  });
  try {
    const res = await apiJson('/api/oasis/ck/forge3d/bake_pbr', {
      method: 'POST',
      body: JSON.stringify({ ...payload, editor_id: targetId, cell_id: st.activeCellId }),
    });
    const catalog = res.records ? res : (res.catalog || st.catalog);
    oasisStore.set({
      catalog,
      selectedObjectId: res.editor_id || targetId,
      previewMode: 'object',
      assetRev: (st.assetRev || 0) + 1,
      forge3d: {
        ...oasisStore.get().forge3d,
        busy: false,
        info: `Baked ${res.resolution || 1024}px PBR maps (${res.backend || 'Cycles'})`,
        error: null,
      },
      error: null,
    });
    notifyCkFeedback('ok', `Baked PBR maps · ${res.editor_id || targetId}`);
    return res;
  } catch (err) {
    oasisStore.set({
      forge3d: { ...oasisStore.get().forge3d, busy: false, error: err.message },
    });
    notifyCkFeedback('error', `PBR bake failed: ${err.message}`);
    throw err;
  }
}

export async function importActorMeshSlot({ editor_id, slot, file }) {
  const st = oasisStore.get();
  oasisStore.set({
    forge3d: { ...st.forge3d, busy: true, error: null, info: null },
  });
  try {
    if (!editor_id || !slot || !file) {
      throw new Error('Choose an Actor mesh slot and a GLB file');
    }
    const formData = new FormData();
    formData.set('editor_id', editor_id);
    formData.set('slot', slot);
    formData.set('cell_id', st.activeCellId || '');
    formData.set('file', file, file.name || `${slot}.glb`);
    const res = await apiJson('/api/oasis/ck/forge3d/import_actor_slot', {
      method: 'POST',
      body: formData,
    });
    const catalog = res.records ? res : (res.catalog || oasisStore.get().catalog);
    oasisStore.set((prev) => ({
      catalog,
      selectedObjectId: editor_id,
      previewMode: 'object',
      assetRev: (prev.assetRev || 0) + 1,
      forge3d: {
        ...prev.forge3d,
        busy: false,
        info: `Imported ${slot} mesh to ${catalog?.active_plugin || 'active plugin'}`,
        error: null,
      },
      error: null,
    }));
    notifyCkFeedback('ok', `Imported Actor slot · ${editor_id}:${slot}`);
    return res;
  } catch (err) {
    oasisStore.set({
      forge3d: { ...oasisStore.get().forge3d, busy: false, error: err.message },
    });
    notifyCkFeedback('error', `Actor mesh import failed: ${err.message}`);
    throw err;
  }
}


export async function saveLightEmitterOverride(payload) {
  const st = oasisStore.get();
  const targetId = payload?.editor_id || st.selectedObjectId;
  oasisStore.set({
    forge3d: { ...st.forge3d, busy: true, error: null, info: null },
  });
  try {
    const res = await apiJson('/api/oasis/ck/forge3d/update_light', {
      method: 'POST',
      body: JSON.stringify({ ...payload, editor_id: targetId, cell_id: st.activeCellId }),
    });
    const catalog = res.records ? res : (res.catalog || st.catalog);
    oasisStore.set({
      catalog,
      liveEmitOffset: null,
      forge3d: {
        ...oasisStore.get().forge3d,
        busy: false,
        info: `Saved Light emitter for ${targetId}`,
        error: null,
      },
      error: null,
    });
    notifyCkFeedback('ok', `Saved light emitter · ${targetId}`);
    return res;
  } catch (err) {
    oasisStore.set({
      forge3d: { ...oasisStore.get().forge3d, busy: false, error: err.message },
    });
    notifyCkFeedback('error', `Light save failed: ${err.message}`);
    throw err;
  }
}


export async function revertObjectOverride(editorId) {
  if (!editorId) return null;
  const st = oasisStore.get();
  oasisStore.set({
    forge3d: { ...st.forge3d, busy: true, error: null, info: null },
  });
  try {
    const res = await apiJson('/api/oasis/ck/forge3d/revert', {
      method: 'POST',
      body: JSON.stringify({ editor_id: editorId, cell_id: st.activeCellId }),
    });
    const catalog = res.records ? res : (res.catalog || st.catalog);
    oasisStore.set({
      catalog,
      liveEmitOffset: null,
      assetRev: (st.assetRev || 0) + 1,
      forge3d: {
        ...oasisStore.get().forge3d,
        busy: false,
        info: `Reverted staged override for ${editorId}`,
        error: null,
      },
      error: null,
    });
    notifyCkFeedback('ok', `Reverted override · ${editorId}`);
    if (oasisStore.get().animEditor?.editorId === editorId) {
      await loadAnimationForPreview(editorId);
    }
    return res;
  } catch (err) {
    oasisStore.set({
      forge3d: { ...oasisStore.get().forge3d, busy: false, error: err.message },
    });
    notifyCkFeedback('error', `Revert failed: ${err.message}`);
    throw err;
  }
}


export async function openObjectInDcc(editorId) {
  if (!editorId) return null;
  const st = oasisStore.get();
  try {
    const res = await apiJson('/api/oasis/ck/forge3d/open_dcc', {
      method: 'POST',
      body: JSON.stringify({ editor_id: editorId }),
    });
    oasisStore.set({
      contextMenu: null,
      error: null,
      forge3d: {
        ...st.forge3d,
        info: `Opened ${res.blend_path || res.glb_path || editorId} in ${res.dcc_exe || 'DCC'}`,
        error: null,
      },
    });
    notifyCkFeedback('ok', `Opened ${res.mesh_parts ? 'Actor assembly' : 'asset'} in ${res.dcc_exe || 'DCC'}`);
    return res;
  } catch (err) {
    oasisStore.set({
      contextMenu: null,
      forge3d: { ...oasisStore.get().forge3d, error: err.message },
      error: err.message,
    });
    notifyCkFeedback('error', `DCC open failed: ${err.message}`, 6000);
    throw err;
  }
}

function pickInitialAnimBone(tracks) {
  const keys = Object.keys(tracks || {});
  for (const pref of ['upperarm_r', 'upperarm_l', 'spine_03', 'pelvis', 'UpperArm.R', 'UpperArm.L', 'Chest', 'Pelvis', 'Spine0']) {
    if (keys.includes(pref)) return pref;
  }
  return keys[0] || 'upperarm_r';
}

export async function loadAnimationForPreview(editorId) {
  if (!editorId) return null;
  const st = oasisStore.get();
  const rec = (st.catalog?.records || []).find((r) => r.editor_id === editorId) || null;
  const cachedTracks = st.animTracksCache?.[editorId];
  const inlineTracks =
    rec?.data?.tracks && Object.keys(rec.data.tracks).length > 0
      ? structuredClone(rec.data.tracks)
      : cachedTracks && Object.keys(cachedTracks).length > 0
        ? structuredClone(cachedTracks)
        : null;

  oasisStore.set({
    selectedObjectId: editorId,
    previewMode: 'object',
    objectForgeOpen: true,
    openMenuId: null,
    contextMenu: null,
    forge3d: { ...st.forge3d, error: null, info: null },
    animEditor: {
      editorId,
      loading: !inlineTracks,
      playing: true,
      timeS: 0.0,
      speed: st.animEditor?.speed || 1.0,
      selectedBone: inlineTracks ? pickInitialAnimBone(inlineTracks) : 'UpperArm.R',
      clipName: rec?.data?.clip_name || '',
      category: rec?.data?.category || 'Custom',
      durationS: Number(rec?.data?.duration_s) || 0.6,
      looping: Boolean(rec?.data?.looping),
      fullBody: Boolean(rec?.data?.full_body),
      previewActor: st.animEditor?.previewActor || '',
      previewWeapon: rec?.data?.preview_weapon || '',
      tracks: inlineTracks || {},
      dirty: false,
    },
  });

  void refreshForge3dStatus();

  try {
    const rev = Number(st.assetRev || st.serverAssetRev || 0);
    const res = await apiJson(`/api/oasis/ck/animation/tracks?editor_id=${encodeURIComponent(editorId)}&rev=${encodeURIComponent(rev)}`);
    const tracks = res.tracks || inlineTracks || {};
    oasisStore.set((prev) => ({
      animTracksCache: { ...(prev.animTracksCache || {}), [editorId]: tracks },
      ...(prev.animEditor?.editorId === editorId
        ? {
            animEditor: {
              ...prev.animEditor,
              loading: false,
              selectedBone: pickInitialAnimBone(tracks),
              clipName: res.clip_name || prev.animEditor.clipName,
              category: res.category || prev.animEditor.category,
              durationS: Number(res.duration_s) || prev.animEditor.durationS,
              looping: Boolean(res.looping),
              fullBody: Boolean(res.full_body),
              previewWeapon: res.preview_weapon || prev.animEditor.previewWeapon || '',
              tracks,
              dirty: false,
            },
          }
        : {}),
    }));
    return res;
  } catch (err) {
    oasisStore.set((prev) => ({
      animEditor: { ...prev.animEditor, loading: false },
      forge3d: { ...prev.forge3d, error: inlineTracks ? null : err.message },
    }));
    return null;
  }
}

export function setAnimEditorPatch(patch) {
  if (!patch || typeof patch !== 'object') return;
  oasisStore.set((prev) => {
    const { togglePlaying, ...rest } = patch;
    const nextPlaying =
      togglePlaying === true ? !prev.animEditor?.playing : rest.playing ?? prev.animEditor?.playing;
    return {
      animEditor: {
        ...prev.animEditor,
        ...rest,
        playing: nextPlaying,
      },
    };
  });
}

export function upsertAnimKeyframe(bone, timeS, rotDeg, posOffset = null) {
  if (!bone) return;
  const clampedT = Math.max(0, Number(Number(timeS || 0).toFixed(3)));
  const cleanRot = [
    Number(Number(rotDeg?.[0] || 0).toFixed(2)),
    Number(Number(rotDeg?.[1] || 0).toFixed(2)),
    Number(Number(rotDeg?.[2] || 0).toFixed(2)),
  ];

  oasisStore.set((prev) => {
    const ae = prev.animEditor;
    const nextTracks = structuredClone(ae.tracks || {});
    const list = Array.isArray(nextTracks[bone]) ? nextTracks[bone] : [];
    const existingIdx = list.findIndex((k) => Math.abs(Number(k.time_s) - clampedT) <= 0.015);
    const entry = {
      time_s: clampedT,
      rot_deg: cleanRot,
    };
    if (posOffset && posOffset.some((v) => Math.abs(Number(v || 0)) > 1e-4)) {
      entry.pos_offset = [
        Number(Number(posOffset[0] || 0).toFixed(4)),
        Number(Number(posOffset[1] || 0).toFixed(4)),
        Number(Number(posOffset[2] || 0).toFixed(4)),
      ];
    } else if (existingIdx >= 0 && list[existingIdx].pos_offset) {
      entry.pos_offset = [...list[existingIdx].pos_offset];
    }

    if (existingIdx >= 0) {
      list[existingIdx] = entry;
    } else {
      list.push(entry);
      list.sort((a, b) => Number(a.time_s) - Number(b.time_s));
    }
    nextTracks[bone] = list;
    return {
      animEditor: {
        ...ae,
        playing: false,
        timeS: clampedT,
        selectedBone: bone,
        durationS: Math.max(ae.durationS || 0.1, clampedT),
        tracks: nextTracks,
        dirty: true,
      },
    };
  });
}

export function deleteAnimKeyframe(bone, keyIndex) {
  oasisStore.set((prev) => {
    const ae = prev.animEditor;
    const nextTracks = structuredClone(ae.tracks || {});
    const list = Array.isArray(nextTracks[bone]) ? nextTracks[bone] : [];
    if (keyIndex >= 0 && keyIndex < list.length) {
      list.splice(keyIndex, 1);
      if (list.length === 0) {
        delete nextTracks[bone];
      } else {
        nextTracks[bone] = list;
      }
    }
    return {
      animEditor: {
        ...ae,
        tracks: nextTracks,
        dirty: true,
      },
    };
  });
}

export function mirrorAnimationLR() {
  const mirrorBoneName = (name) => {
    if (name.includes('.L')) return name.replace('.L', '.R');
    if (name.includes('.R')) return name.replace('.R', '.L');
    if (name.endsWith('_l')) return `${name.slice(0, -2)}_r`;
    if (name.endsWith('_r')) return `${name.slice(0, -2)}_l`;
    return name;
  };
  oasisStore.set((prev) => {
    const ae = prev.animEditor;
    const srcTracks = ae.tracks || {};
    const mirrored = {};
    for (const [bone, keys] of Object.entries(srcTracks)) {
      const dstBone = mirrorBoneName(bone);
      mirrored[dstBone] = (keys || []).map((k) => {
        const rd = k.rot_deg || [0, 0, 0];
        const out = {
          time_s: Number(k.time_s || 0),
          rot_deg: [Number(rd[0] || 0), -Number(rd[1] || 0), -Number(rd[2] || 0)],
        };
        if (Array.isArray(k.rot_quat) && k.rot_quat.length === 4) {
          out.rot_quat = [
            Number(k.rot_quat[0] || 0),
            -Number(k.rot_quat[1] || 0),
            -Number(k.rot_quat[2] || 0),
            Number(k.rot_quat[3] ?? 1),
          ];
        }
        if (Array.isArray(k.pos_offset)) {
          out.pos_offset = [-Number(k.pos_offset[0] || 0), Number(k.pos_offset[1] || 0), Number(k.pos_offset[2] || 0)];
        }
        return out;
      });
    }
    return {
      animEditor: {
        ...ae,
        selectedBone: mirrorBoneName(ae.selectedBone || 'UpperArm.R'),
        tracks: mirrored,
        dirty: true,
      },
    };
  });
}

export async function saveAnimationFormOverride() {
  const st = oasisStore.get();
  const ae = st.animEditor;
  const targetId = ae?.editorId || st.selectedObjectId;
  if (!targetId) return null;
  oasisStore.set({
    forge3d: { ...st.forge3d, busy: true, error: null, info: null },
  });
  try {
    const res = await apiJson('/api/oasis/ck/animation/save', {
      method: 'POST',
      body: JSON.stringify({
        editor_id: targetId,
        cell_id: st.activeCellId,
        clip_name: ae.clipName,
        category: ae.category,
        duration_s: ae.durationS,
        looping: ae.looping,
        full_body: ae.fullBody,
        preview_weapon: ae.previewWeapon || null,
        tracks: ae.tracks || {},
      }),
    });
    const catalog = res.records ? res : (res.catalog || st.catalog);
    oasisStore.set((prev) => ({
      catalog,
      animEditor: {
        ...prev.animEditor,
        tracks: res.tracks || prev.animEditor.tracks,
        dirty: false,
      },
      forge3d: {
        ...prev.forge3d,
        busy: false,
        info: `Saved Animation Form ${targetId} to ${catalog?.active_plugin || 'active plugin'}`,
        error: null,
      },
      error: null,
    }));
    notifyCkFeedback('ok', `Saved animation · ${targetId}`);
    return res;
  } catch (err) {
    oasisStore.set((prev) => ({
      forge3d: { ...prev.forge3d, busy: false, error: err.message },
    }));
    notifyCkFeedback('error', `Animation save failed: ${err.message}`);
    throw err;
  }
}

export async function importAnimationGlbFile(payload) {
  const st = oasisStore.get();
  const targetId = payload?.editor_id || st.animEditor?.editorId || st.selectedObjectId;
  if (!targetId) return null;
  oasisStore.set({
    forge3d: { ...st.forge3d, busy: true, error: null, info: null },
  });
  try {
    const res = await apiJson('/api/oasis/ck/animation/import_glb', {
      method: 'POST',
      body: JSON.stringify({
        ...payload,
        editor_id: targetId,
        cell_id: st.activeCellId,
      }),
    });
    const catalog = res.records ? res : (res.catalog || st.catalog);
    const tracks = res.tracks || {};
    oasisStore.set((prev) => ({
      catalog,
      animEditor: {
        ...prev.animEditor,
        durationS: Number(res.duration_s) || prev.animEditor.durationS,
        selectedBone: pickInitialAnimBone(tracks),
        tracks,
        dirty: false,
      },
      forge3d: {
        ...prev.forge3d,
        busy: false,
        info: `Imported .glb animation into ${targetId}`,
        error: null,
      },
      error: null,
    }));
    notifyCkFeedback('ok', `Imported .glb animation · ${targetId}`);
    return res;
  } catch (err) {
    oasisStore.set((prev) => ({
      forge3d: { ...prev.forge3d, busy: false, error: err.message },
    }));
    notifyCkFeedback('error', `Animation import failed: ${err.message}`);
    throw err;
  }
}

