import { renderCellView } from '#oasis/panels/cellView.js';
import { syncCkModalDialog } from '#oasis/panels/ckModalDialogs.js';
import { isPlaceableRecord } from '#oasis/state/recordTraits.js';
import { renderMenuBar } from '#oasis/panels/menuBar.js';
import { renderObjectPreviewDrawer } from '#oasis/panels/objectPreviewDrawer.js';
import { renderObjectWindow } from '#oasis/panels/objectWindow.js';
import { renderScriptBrowser } from '#oasis/panels/scriptBrowser.js';
import { mountWebGpuViewport } from '#oasis/renderer/webgpuViewport.js';
import {
  apiJson,
  buildOasisFormShareCard,
  buildOasisScriptShareCard,
  closeModal,
  closeObjectContextMenu,
  copyBaseObject,
  createBaseObject,
  createNewScript,
  deleteBaseObject,
  downloadSlmModel,
  dropSelectedRefToFloor,
  duplicateSelectedRef,
  getActiveCellRecord,
  getEffectivePlacedRefs,
  importActorMeshSlot,
  importCellGlb,
  importExternalGlbObject,
  isolateObjectForForge,
  issueCameraCommand,
  launchOasisGame,
  loadAnimationForPreview,
  mutateLoadOrderPlugin,
  notifyCkFeedback,
  oasisStore,
  bakePbrMapsForObject,
  openCreateObjectModal,
  openDeleteObjectModal,
  openFormInspector,
  openObjectScriptsModal,
  openScriptInspector,
  openModal,
  openObjectContextMenu,
  openObjectInDcc,
  ensureAnimationTracksLoaded,
  pollExternalAssetRev,
  placeObjectInActiveCell,
  refreshCkCatalog,
  refreshForge3dStatus,
  refreshGameStatus,
  refreshModelingStatus,
  refreshSlmStatus,
  renameBaseObject,
  resolveMatchingRefIdForObject,
  revertObjectOverride,
  saveBaseFormOverride,
  saveActorPreviewToForm,
  saveScriptSource,
  saveCellRefEdit,
  saveLightEmitterOverride,
  saveSelectedRefCurrentTransform,
  saveSparseShaderOverride,
  setActorPreviewPatch,
  setAnimEditorPatch,
  setItemPreviewPatch,
  stageCellRefPatch,
  startModelingService,
  stopModelingService,
  startSlmSidecar,
  stopOasisGame,
  stopSlmSidecar,
  stripPluginPrefix,
  toggleDisableSelectedRef,
  toggleTreeCategory,
  toggleTreeGroup,
  validateAndCompileOasis,
} from '#oasis/state/oasisStore.js';

const SVG_NS = 'http://www.w3.org/2000/svg';

function makeSvgIcon(doc, pathD) {
  const create = (tag) => (doc.createElementNS ? doc.createElementNS(SVG_NS, tag) : doc.createElement(tag));
  const svg = create('svg');
  svg.setAttribute('viewBox', '0 0 16 16');
  svg.setAttribute('width', '14');
  svg.setAttribute('height', '14');
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '1.5');
  svg.setAttribute('aria-hidden', 'true');
  const p = create('path');
  p.setAttribute('d', pathD);
  p.setAttribute('stroke-linecap', 'round');
  p.setAttribute('stroke-linejoin', 'round');
  svg.appendChild(p);
  return svg;
}

/** Select a cell reference on plain click; open attached scripts only on Shift+Click. */
export function createPreviewSelectRefHandler({ onSelect, onOpenScripts }) {
  return (refId, editorId, opts = {}) => {
    onSelect?.(refId, editorId);
    if (opts?.shiftKey && (refId || editorId)) {
      onOpenScripts?.(refId, editorId);
    }
  };
}

export function mountOasisScreen(hostEl, { skipInitialFetch = false, onSendToProgram = null } = {}) {
  const doc = globalThis.document;
  hostEl.replaceChildren();

  const sendCardToProgram = (card) => {
    if (!card) return;
    if (typeof onSendToProgram === 'function') {
      onSendToProgram(card);
    } else if (typeof globalThis.CustomEvent === 'function') {
      globalThis.dispatchEvent?.(new globalThis.CustomEvent('sanctuary:share-to-program', { detail: card }));
    }
    notifyCkFeedback('ok', `Sent ${card.authorName || 'item'} to Program`);
  };

  const sendRecordToProgram = (rec) => {
    sendCardToProgram(buildOasisFormShareCard(rec));
  };

  const sendScriptToProgram = (sc) => {
    const card = buildOasisScriptShareCard(sc);
    if (!card) return;
    if (typeof onSendToProgram === 'function') {
      onSendToProgram(card);
    } else if (typeof globalThis.CustomEvent === 'function') {
      globalThis.dispatchEvent?.(new globalThis.CustomEvent('sanctuary:share-to-program', { detail: card }));
    }
    notifyCkFeedback('ok', `Sent ${sc.header?.id || 'script'} to Program`);
  };

  const root = doc.createElement('div');
  root.className = 'oasis-screen';

  // Top 2-Row Oasis Builder Chrome (Menu Strip + Icon/Gizmo Toolbar)
  const chrome = doc.createElement('header');
  chrome.className = 'oasis-builder-chrome';

  const menubarHost = doc.createElement('div');
  menubarHost.className = 'oasis-menubar-host';

  const toolbar = doc.createElement('div');
  toolbar.className = 'oasis-icon-toolbar';

  const makeToolBtn = ({ label, title, iconPath, iconOnly = false, dataset = {}, onClick }) => {
    const b = doc.createElement('button');
    b.type = 'button';
    b.className = iconOnly ? 'oasis-tool-btn is-icon-only' : 'oasis-tool-btn';
    b.title = title || label;
    b.setAttribute('aria-label', title || label);
    for (const [k, v] of Object.entries(dataset)) {
      b.dataset[k] = v;
    }
    if (iconPath) b.appendChild(makeSvgIcon(doc, iconPath));
    if (!iconOnly && label) {
      const span = doc.createElement('span');
      span.textContent = label;
      b.appendChild(span);
    }
    b.addEventListener('click', onClick);
    return b;
  };

  const makeGroup = () => {
    const g = doc.createElement('div');
    g.className = 'oasis-toolbar-group';
    toolbar.appendChild(g);
    return g;
  };

  // Data & Compile Group (Icon-Only)
  const dataGrp = makeGroup();
  const pluginsBtn = makeToolBtn({
    label: 'Data (Plugins & VFS)',
    title: 'Data — Plugins & OasisVfs Load Order',
    iconPath: 'M2 4h5l1.5 2H14v7H2V4z',
    iconOnly: true,
    dataset: { oasisTab: 'plugins' },
    onClick: () => void openModal('plugins'),
  });
  const compileBtn = makeToolBtn({
    label: 'Compile (.opak)',
    title: 'Validate & Compile .opak Archive (Ctrl+Shift+B)',
    iconPath: 'M3 2h8l2 2v10H3V2zm2 0v4h5V2M5 10h6',
    iconOnly: true,
    dataset: { ckAction: 'compile' },
    onClick: () => void validateAndCompileOasis(),
  });
  const elementsBtn = makeToolBtn({
    label: 'Element Table',
    title: 'Element Table (Material & Shader Primitives)',
    iconPath: 'M8 2v12M3 6h10M4 6l-1.5 4h3L4 6zm8 0l-1.5 4h3L12 6z',
    iconOnly: true,
    dataset: { oasisTab: 'elements' },
    onClick: () => void openModal('elements'),
  });
  dataGrp.append(pluginsBtn, compileBtn, elementsBtn);

  // Gizmo Group (Short Text Labels + Icons)
  const gizmoGrp = makeGroup();
  const gizmoBtns = new Map();
  for (const [mode, label, tip, iconPath] of [
    ['select', 'R', 'Select Mode (R)', 'M3 2l4.5 11 1.6-4.1L13 7.5 3 2z'],
    ['translate', 'Move (E)', 'Move Gizmo (E)', 'M8 1v14M8 1L6 3m2-2l2 2M1 8h14M1 8l2-2M1 8l2 2'],
    ['rotate', 'Rotate (W)', 'Rotate Gizmo (W)', 'M13 8a5 5 0 11-1.5-3.5M13 2v3h-3'],
    ['scale', 'Scale (2)', 'Scale Gizmo (2)', 'M3 13L13 3m0 0H8m5 0v5M3 13h4v-4H3v4z'],
  ]) {
    const btn = makeToolBtn({
      label,
      title: tip,
      iconPath,
      iconOnly: true,
      dataset: { gizmoMode: mode },
      onClick: () => oasisStore.set({ gizmoMode: mode }),
    });
    gizmoBtns.set(mode, btn);
    gizmoGrp.appendChild(btn);
  }

  // Snap & Floor Group
  const snapGrp = makeGroup();
  const snapGridBtn = makeToolBtn({
    label: 'Snap (Q)',
    title: 'Toggle Grid Snapping (Q)',
    iconPath: 'M2 5h12M2 11h12M5 2v12M11 2v12',
    iconOnly: true,
    dataset: { ckAction: 'toggle-snap-grid' },
    onClick: () => oasisStore.set((p) => ({ snapGrid: !p.snapGrid })),
  });
  const gridStepSel = doc.createElement('select');
  gridStepSel.className = 'glass-select glass-select--sm oasis-toolbar-select';
  gridStepSel.setAttribute('aria-label', 'Grid Snap Step');
  for (const step of [2.0, 1.0, 0.5, 0.25]) {
    const o = doc.createElement('option');
    o.value = String(step);
    o.textContent = `${step}m`;
    gridStepSel.appendChild(o);
  }
  gridStepSel.addEventListener('change', () => oasisStore.set({ gridStep: Number(gridStepSel.value) || 0.25 }));

  const planeSel = doc.createElement('select');
  planeSel.className = 'glass-select glass-select--sm oasis-toolbar-select';
  planeSel.setAttribute('aria-label', 'Active Plane');
  for (let plane = 0; plane <= 3; plane += 1) {
    const o = doc.createElement('option');
    o.value = String(plane);
    o.textContent = `Plane ${plane}`;
    planeSel.appendChild(o);
  }
  planeSel.addEventListener('change', () => oasisStore.set({ activePlane: Number(planeSel.value) || 0 }));

  const dropFloorBtn = makeToolBtn({
    label: 'Floor (F)',
    title: 'Drop Selected Reference to Floor (F)',
    iconPath: 'M8 2v9m0 0l-3-3m3 3l3-3M2 14h12',
    iconOnly: true,
    dataset: { ckAction: 'drop-floor' },
    onClick: () => void dropSelectedRefToFloor(),
  });
  const lightRadiiBtn = makeToolBtn({
    label: 'Lights (L)',
    title: 'Toggle Light Radius / Cone Gizmos (L)',
    iconPath: 'M8 2a4 4 0 00-2 7.5V12h4V9.5A4 4 0 008 2zM6 14h4',
    iconOnly: true,
    dataset: { ckAction: 'toggle-light-radii' },
    onClick: () => oasisStore.set((p) => ({ showLightRadii: p.showLightRadii === false })),
  });
  snapGrp.append(snapGridBtn, gridStepSel, planeSel, lightRadiiBtn, dropFloorBtn);

  // Ref Actions Group (Icon-Only)
  const refGrp = makeGroup();
  const dupBtn = makeToolBtn({
    label: 'Duplicate Ref (Ctrl+D)',
    title: 'Duplicate Selected Reference (Ctrl+D)',
    iconPath: 'M5 5h8v8H5V5zM3 3h8v2',
    iconOnly: true,
    dataset: { ckAction: 'duplicate-ref' },
    onClick: () => void duplicateSelectedRef(),
  });
  const disableBtn = makeToolBtn({
    label: 'Toggle Disable (Del)',
    title: 'Toggle Disabled State (Delete)',
    iconPath: 'M3 3l10 10M13 3L3 13',
    iconOnly: true,
    dataset: { ckAction: 'toggle-disable-ref' },
    onClick: () => void toggleDisableSelectedRef(),
  });
  refGrp.append(dupBtn, disableBtn);

  // Scripts & Shader Bypass Group (Icon-Only)
  const fxGrp = makeGroup();
  const scriptsBtn = makeToolBtn({
    label: 'Scripts',
    title: 'Toggle Scripts Browser',
    iconPath: 'M5 4L1 8l4 4M11 4l4 4-4 4M9.5 2l-3 12',
    iconOnly: true,
    dataset: { ckAction: 'toggle-script-browser' },
    onClick: () => oasisStore.set((p) => ({ scriptBrowserOpen: !p.scriptBrowserOpen })),
  });
  const bypassBtn = makeToolBtn({
    label: 'A/B Bypass',
    title: 'Toggle Shader A/B Bypass (Numpad *)',
    iconPath: 'M8 2v12M3 5l3 3-3 3M13 5l-3 3 3 3',
    iconOnly: true,
    dataset: { ckAction: 'toggle-bypass' },
    onClick: () => oasisStore.set((p) => ({ abBypass: !p.abBypass })),
  });
  const clockSel = doc.createElement('select');
  clockSel.className = 'glass-select glass-select--sm oasis-toolbar-select';
  clockSel.setAttribute('aria-label', 'Time of Day');
  clockSel.dataset.ckAction = 'world-clock-phase';
  for (const [val, lbl] of [['morning', 'Morning'], ['day', 'Day'], ['night', 'Night']]) {
    const o = doc.createElement('option');
    o.value = val;
    o.textContent = lbl;
    clockSel.appendChild(o);
  }
  clockSel.addEventListener('change', () => oasisStore.set({ worldClockPhase: clockSel.value || 'day' }));

  const sceneModeBtn = makeToolBtn({
    label: 'SCENE',
    title: 'Toggle Scene Choreography Mode',
    iconPath: 'M2 3h12v10H2V3zm4 3v4l4-2-4-2z',
    dataset: { ckAction: 'toggle-scene-mode' },
    onClick: () => oasisStore.set((p) => ({ sceneModeOpen: !p.sceneModeOpen })),
  });
  const foliageBtn = makeToolBtn({
    label: 'Foliage',
    title: 'Toggle Open-World Foliage Brush',
    iconPath: 'M8 14V6M8 6c-3 0-5-2-5-4 3 0 5 2 5 4zm0 2c3 0 5-2 5-4-3 0-5 2-5 4z',
    dataset: { ckAction: 'toggle-foliage-brush' },
    onClick: () => oasisStore.set((p) => ({ foliageBrushActive: !p.foliageBrushActive })),
  });
  fxGrp.append(clockSel, sceneModeBtn, foliageBtn, scriptsBtn, bypassBtn);

  const feedbackBox = doc.createElement('div');
  feedbackBox.className = 'oasis-toolbar-feedback';

  const compileProgressEl = doc.createElement('div');
  compileProgressEl.className = 'oasis-compile-progress';
  compileProgressEl.setAttribute('role', 'progressbar');
  compileProgressEl.setAttribute('aria-valuemin', '0');
  compileProgressEl.setAttribute('aria-valuemax', '100');
  compileProgressEl.hidden = true;
  const compileProgressTrack = doc.createElement('div');
  compileProgressTrack.className = 'oasis-compile-progress-track';
  const compileProgressFill = doc.createElement('div');
  compileProgressFill.className = 'oasis-compile-progress-fill';
  compileProgressTrack.appendChild(compileProgressFill);
  const compileProgressLabel = doc.createElement('span');
  compileProgressLabel.className = 'oasis-compile-progress-label';
  compileProgressEl.append(compileProgressTrack, compileProgressLabel);

  const saveNoticeEl = doc.createElement('span');
  saveNoticeEl.className = 'oasis-save-pill';
  saveNoticeEl.setAttribute('role', 'status');
  saveNoticeEl.setAttribute('aria-live', 'polite');
  saveNoticeEl.hidden = true;

  feedbackBox.append(compileProgressEl, saveNoticeEl);
  toolbar.appendChild(feedbackBox);

  const chromeProgressLine = doc.createElement('div');
  chromeProgressLine.className = 'oasis-chrome-progress-line';
  chromeProgressLine.hidden = true;
  const chromeProgressFill = doc.createElement('div');
  chromeProgressFill.className = 'oasis-chrome-progress-fill';
  chromeProgressLine.appendChild(chromeProgressFill);

  chrome.append(menubarHost, toolbar, chromeProgressLine);

  // Full-width 3D Preview on top, Object Window & Cell View side-by-side underneath, optional ShaderDock on right
  const workspace = doc.createElement('div');
  workspace.className = 'oasis-ck-workspace';

  const mainStack = doc.createElement('div');
  mainStack.className = 'oasis-main-stack';

  const bottomRow = doc.createElement('div');
  bottomRow.className = 'oasis-bottom-row';

  const objectWindowHost = doc.createElement('div');
  objectWindowHost.className = 'oasis-window-frame oasis-object-dock';

  const colSplitter = doc.createElement('div');
  colSplitter.className = 'oasis-col-splitter';
  colSplitter.setAttribute('role', 'separator');
  colSplitter.setAttribute('aria-orientation', 'vertical');

  // Top-Right Window: Render Window (3D Preview — always visible)
  const renderPane = doc.createElement('section');
  renderPane.className = 'oasis-window-frame oasis-render-pane';
  renderPane.setAttribute('aria-label', '3D Preview');

  const renderTitlebar = doc.createElement('div');
  renderTitlebar.className = 'oasis-window-titlebar';
  const renderTitle = doc.createElement('span');
  renderTitle.textContent = '3D Preview — Render Window';
  const renderBadgeWrap = doc.createElement('div');
  renderBadgeWrap.className = 'oasis-render-title-right';
  const renderModeLbl = doc.createElement('span');
  renderModeLbl.className = 'oasis-muted';
  const toggleForgeBtn = doc.createElement('button');
  toggleForgeBtn.type = 'button';
  toggleForgeBtn.className = 'oasis-btn-xs';
  toggleForgeBtn.dataset.ckAction = 'toggle-object-forge';
  toggleForgeBtn.textContent = 'Forge';
  toggleForgeBtn.title = 'Toggle 3D Forge / Animation Studio';
  toggleForgeBtn.hidden = true;
  toggleForgeBtn.addEventListener('click', () => {
    const nextOpen = !oasisStore.get().objectForgeOpen;
    oasisStore.set({ objectForgeOpen: nextOpen });
    if (nextOpen && !oasisStore.get().forge3d?.status) {
      void refreshForge3dStatus();
    }
  });
  const openDccBtn = doc.createElement('button');
  openDccBtn.type = 'button';
  openDccBtn.className = 'oasis-btn-xs';
  openDccBtn.dataset.ckAction = 'open-object-dcc';
  openDccBtn.textContent = 'Blender';
  openDccBtn.title = 'Open in Blender (Oasis Studio)';
  openDccBtn.hidden = true;
  openDccBtn.addEventListener('click', () => {
    const id = oasisStore.get().selectedObjectId;
    if (id) void openObjectInDcc(id).catch(() => {});
  });
  const revertObjBtn = doc.createElement('button');
  revertObjBtn.type = 'button';
  revertObjBtn.className = 'oasis-btn-xs';
  revertObjBtn.dataset.ckAction = 'revert-object-override';
  revertObjBtn.textContent = 'Revert';
  revertObjBtn.title = 'Revert Staged Override';
  revertObjBtn.hidden = true;
  revertObjBtn.addEventListener('click', () => {
    const id = oasisStore.get().selectedObjectId;
    if (id) void revertObjectOverride(id).catch(() => {});
  });
  const sendRenderBtn = doc.createElement('button');
  sendRenderBtn.type = 'button';
  sendRenderBtn.className = 'oasis-btn-xs';
  sendRenderBtn.dataset.ckAction = 'send-render-to-program';
  sendRenderBtn.textContent = '→ Program';
  sendRenderBtn.title = 'Send Active Form to Sanctuary Program';
  sendRenderBtn.addEventListener('click', () => {
    const stNow = oasisStore.get();
    const recs = stNow.catalog?.records || [];
    const target =
      stNow.previewMode === 'object' && stNow.selectedObjectId
        ? recs.find((r) => r.editor_id === stNow.selectedObjectId) || null
        : getActiveCellRecord(stNow);
    if (target) sendRecordToProgram(target);
  });
  const returnCellBtn = doc.createElement('button');
  returnCellBtn.type = 'button';
  returnCellBtn.className = 'oasis-btn-xs oasis-btn-accent';
  returnCellBtn.dataset.ckAction = 'return-cell';
  returnCellBtn.textContent = 'Cell';
  returnCellBtn.title = 'Return to Active Cell (Esc)';
  returnCellBtn.hidden = true;
  returnCellBtn.addEventListener('click', () => oasisStore.set({ previewMode: 'cell', liveEmitOffset: null }));
  const zoomOutBtn = doc.createElement('button');
  zoomOutBtn.type = 'button';
  zoomOutBtn.className = 'oasis-btn-xs';
  zoomOutBtn.dataset.ckAction = 'viewport-zoom-out';
  zoomOutBtn.textContent = '−';
  zoomOutBtn.title = 'Zoom Out';
  zoomOutBtn.addEventListener('click', () => issueCameraCommand('zoom-out'));

  const zoomInBtn = doc.createElement('button');
  zoomInBtn.type = 'button';
  zoomInBtn.className = 'oasis-btn-xs';
  zoomInBtn.dataset.ckAction = 'viewport-zoom-in';
  zoomInBtn.textContent = '+';
  zoomInBtn.title = 'Zoom In';
  zoomInBtn.addEventListener('click', () => issueCameraCommand('zoom-in'));

  const fitBtn = doc.createElement('button');
  fitBtn.type = 'button';
  fitBtn.className = 'oasis-btn-xs';
  fitBtn.dataset.ckAction = 'viewport-fit';
  fitBtn.textContent = 'Fit';
  fitBtn.title = 'Fit Full Mesh in View';
  fitBtn.addEventListener('click', () => issueCameraCommand('fit'));

  renderBadgeWrap.append(
    renderModeLbl,
    zoomOutBtn,
    zoomInBtn,
    fitBtn,
    toggleForgeBtn,
    openDccBtn,
    revertObjBtn,
    sendRenderBtn,
    returnCellBtn
  );
  renderTitlebar.append(renderTitle, renderBadgeWrap);

  const objectForgeHost = doc.createElement('div');
  objectForgeHost.className = 'oasis-object-forge-host';
  objectForgeHost.hidden = true;

  const previewHost = doc.createElement('div');
  previewHost.className = 'oasis-render-viewport-host';
  renderPane.append(renderTitlebar, objectForgeHost, previewHost);

  const stackSplitter = doc.createElement('div');
  stackSplitter.className = 'oasis-stack-splitter';
  stackSplitter.setAttribute('role', 'separator');
  stackSplitter.setAttribute('aria-orientation', 'horizontal');

  // Bottom-Right Window: Cell View (side-by-side with Object Window underneath 3D Preview)
  const cellPane = doc.createElement('section');
  cellPane.className = 'oasis-window-frame oasis-cell-pane';
  const cellViewHost = doc.createElement('div');
  cellViewHost.className = 'oasis-cell-host';
  cellPane.appendChild(cellViewHost);

  // Top Row: 3D Preview + optional Scripts Browser alongside it (above Cell View & Object Window)
  const topRow = doc.createElement('div');
  topRow.className = 'oasis-top-row';

  const scriptBrowserPane = doc.createElement('aside');
  scriptBrowserPane.className = 'oasis-window-frame oasis-script-browser-pane';
  scriptBrowserPane.setAttribute('aria-label', 'Scripts Browser');
  scriptBrowserPane.hidden = true;
  const scriptTitlebar = doc.createElement('div');
  scriptTitlebar.className = 'oasis-window-titlebar';
  const scriptTitle = doc.createElement('span');
  scriptTitle.textContent = 'Scripts';
  const scriptClose = doc.createElement('button');
  scriptClose.type = 'button';
  scriptClose.className = 'oasis-btn-xs';
  scriptClose.textContent = 'Close';
  scriptClose.addEventListener('click', () => oasisStore.set({ scriptBrowserOpen: false }));
  scriptTitlebar.append(scriptTitle, scriptClose);
  const scriptBrowserHost = doc.createElement('div');
  scriptBrowserHost.className = 'oasis-script-browser-body';
  scriptBrowserPane.append(scriptTitlebar, scriptBrowserHost);

  topRow.append(renderPane, scriptBrowserPane);
  bottomRow.append(objectWindowHost, colSplitter, cellPane);
  mainStack.append(topRow, stackSplitter, bottomRow);

  // Centered Oasis Builder Modal Dialog for Data/Plugins, Resource Pools, Elements, Base Form Inspector, Character & Controls
  const modalDialog = doc.createElement('dialog');
  modalDialog.className = 'classic-modal-dialog oasis-ck-modal';
  modalDialog.addEventListener('cancel', (e) => {
    e.preventDefault();
    closeModal();
  });
  modalDialog.addEventListener('click', (e) => {
    if (e.target === modalDialog) closeModal();
  });

  const contextMenuEl = doc.createElement('div');
  contextMenuEl.className = 'oasis-context-menu';
  contextMenuEl.setAttribute('role', 'menu');
  contextMenuEl.hidden = true;

  workspace.append(mainStack);
  root.append(chrome, workspace, modalDialog, contextMenuEl);
  hostEl.appendChild(root);

  // Draggable splitters
  let resizing = null; // null | 'col' | 'row'
  colSplitter.addEventListener('pointerdown', (e) => {
    e.preventDefault();
    resizing = 'col';
  });
  stackSplitter.addEventListener('pointerdown', (e) => {
    e.preventDefault();
    resizing = 'row';
  });
  const onSplitMove = (e) => {
    if (!resizing) return;
    if (resizing === 'col') {
      const rect = bottomRow.getBoundingClientRect();
      if (rect.width > 0) {
        const pct = Math.max(22, Math.min(72, ((e.clientX - rect.left) / rect.width) * 100));
        oasisStore.set({ leftSplitPct: Number(pct.toFixed(1)) });
      }
    } else if (resizing === 'row') {
      const rect = mainStack.getBoundingClientRect();
      if (rect.height > 0) {
        const pct = Math.max(26, Math.min(76, ((e.clientY - rect.top) / rect.height) * 100));
        oasisStore.set({ renderSplitPct: Number(pct.toFixed(1)) });
      }
    }
  };
  const onSplitUp = () => {
    resizing = null;
  };
  globalThis.addEventListener?.('pointermove', onSplitMove);
  globalThis.addEventListener?.('pointerup', onSplitUp);

  const onOutsideClick = (e) => {
    const st = oasisStore.get();
    if (st.openMenuId && !menubarHost.contains?.(e.target)) {
      oasisStore.set({ openMenuId: null });
    }
    if (st.contextMenu && !contextMenuEl.contains?.(e.target)) {
      closeObjectContextMenu();
    }
  };
  doc.addEventListener('click', onOutsideClick);

  const selectCellReference = (refId, editorId = null) => {
    if (!refId) {
      oasisStore.set({ selectedRefId: null });
      return;
    }
    const st = oasisStore.get();
    const ref = getEffectivePlacedRefs(st).find((r) => r.ref_id === refId) || null;
    const baseEditorId = editorId || ref?.base || null;
    const patch = {
      selectedRefId: refId,
      showCellView: true,
    };
    if (baseEditorId) {
      patch.selectedObjectId = baseEditorId;
    }
    if (st.refVisibleOnly && ref?.disabled) {
      patch.refVisibleOnly = false;
    }
    if (st.refActiveOnly && String(baseEditorId || '').startsWith('core:')) {
      patch.refActiveOnly = false;
    }
    const rq = String(st.refFilter || '').trim().toLowerCase();
    if (rq && !`${refId} ${baseEditorId || ''}`.toLowerCase().includes(rq)) {
      patch.refFilter = '';
    }
    oasisStore.set(patch);
  };

  const viewportHandle = mountWebGpuViewport(previewHost, {
    getState: () => oasisStore.get(),
    onSelectRef: createPreviewSelectRefHandler({
      onSelect: selectCellReference,
      onOpenScripts: openObjectScriptsModal,
    }),
    onPreviewTransform: (patch) => oasisStore.set({ liveRefTransform: patch }),
    onCommitTransform: (patch) => void saveCellRefEdit(patch),
    onDropCreateRef: (editorId, pos, rotDeg = [0, 0, 0]) => void placeObjectInActiveCell(editorId, pos, rotDeg),
    onPreviewEmitOffset: (offset) => oasisStore.set({ liveEmitOffset: offset }),
    onCommitEmitOffset: (offset) => {
      const id = oasisStore.get().selectedObjectId;
      if (id) void saveLightEmitterOverride({ editor_id: id, emit_offset: offset }).catch(() => {});
    },
    onNeedAnimTracks: (editorId) => void ensureAnimationTracksLoaded(editorId),
  });

  const menuActions = {
    setOpenMenu: (id) => oasisStore.set({ openMenuId: id }),
    newObject: () => openCreateObjectModal(oasisStore.get().selectedCategory || 'Object'),
    openPlugins: () => void openModal('plugins'),
    saveStagedCell: () => void saveSelectedRefCurrentTransform(),
    exportPack: async () => {
      try {
        const packId = `oasis_pack_${Date.now()}`;
        const resp = await fetch('/api/oasis/ck/pack/export', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ pack_id: packId }),
        });
        if (!resp.ok) {
          const err = await resp.json().catch(() => ({}));
          throw new Error(err.error || `Export failed (${resp.status})`);
        }
        const blob = await resp.blob();
        const url = URL.createObjectURL(blob);
        const a = doc.createElement('a');
        a.href = url;
        a.download = `${packId}.oesl.zip`;
        doc.body.appendChild(a);
        a.click();
        a.remove();
        URL.revokeObjectURL(url);
        notifyCkFeedback('ok', `Exported ${packId}.oesl.zip`);
      } catch (err) {
        notifyCkFeedback('error', err.message || 'Pack export failed');
      }
    },
    importPack: () => {
      const inp = doc.createElement('input');
      inp.type = 'file';
      inp.accept = '.zip,.oesl.zip';
      inp.addEventListener('change', async () => {
        const file = inp.files?.[0];
        if (!file) return;
        try {
          const fd = new FormData();
          fd.append('file', file);
          const resp = await fetch('/api/oasis/ck/pack/import', { method: 'POST', body: fd });
          const data = await resp.json().catch(() => ({}));
          if (!resp.ok || !data.ok) {
            throw new Error(data.error || `Import failed (${resp.status})`);
          }
          notifyCkFeedback('ok', `Imported ${data.plugin_dir} (${data.file_count} files)`);
          await refreshCkCatalog().catch(() => {});
        } catch (err) {
          notifyCkFeedback('error', err.message || 'Pack import failed');
        }
      });
      inp.click();
    },
    compileArchive: () => void validateAndCompileOasis(),
    reloadOasis: () => void validateAndCompileOasis({ reloadAssets: true }).catch(() => {}),
    setGizmoMode: (mode) => oasisStore.set({ gizmoMode: mode }),
    toggleSnapGrid: () => oasisStore.set((p) => ({ snapGrid: !p.snapGrid })),
    toggleSnapAngle: () => oasisStore.set((p) => ({ snapAngle: !p.snapAngle })),
    duplicateRef: () => void duplicateSelectedRef(),
    dropFloor: () => void dropSelectedRefToFloor(),
    toggleDisableRef: () => void toggleDisableSelectedRef(),
    findForm: () => {
      oasisStore.set({ showObjectWindow: true });
      objectWindowHost.querySelector('.oasis-obj-search')?.focus();
    },
    toggleObjectWindow: () => oasisStore.set((p) => ({ showObjectWindow: !p.showObjectWindow })),
    toggleCellView: () => oasisStore.set((p) => ({ showCellView: !p.showCellView })),
    toggleViewportHud: () => oasisStore.set((p) => ({ showViewportHud: !p.showViewportHud })),
    centerCamera: () => issueCameraCommand('center'),
    topCamera: () => issueCameraCommand('top'),
    resetCamera: () => issueCameraCommand('reset'),
    toggleIsolateMesh: () =>
      oasisStore.set((p) => ({
        previewMode: p.previewMode === 'object' ? 'cell' : p.selectedObjectId ? 'object' : 'cell',
      })),
    openElements: () => void openModal('elements'),
    openModelingPipeline: () => void openModal('modeling_pipeline'),
    inspectActiveCell: () => openFormInspector(oasisStore.get().activeCellId),
    filterCategory: (cat) =>
      oasisStore.set((prev) => ({
        showObjectWindow: true,
        selectedCategory: cat,
        expandedCategories: (prev.expandedCategories || []).includes(cat)
          ? prev.expandedCategories
          : [...(prev.expandedCategories || []), cat],
      })),
    openCharacterRig: () => void openModal('character_rig'),
    openActorPerceive: () => void openModal('actor_perceive'),
    openSlmSidecar: () => void openModal('slm_sidecar'),
    toggleGame: () => {
      const gs = oasisStore.get().gameStatus;
      if (gs?.launching) return;
      if (gs?.running) void stopOasisGame().catch(() => {});
      else void launchOasisGame().catch(() => {});
    },
    openControlsMap: () => void openModal('controls_map'),
    validateLoadOrder: () => {
      void validateAndCompileOasis();
      void openModal('plugins');
    },
    toggleScriptBrowser: () => oasisStore.set((p) => ({ scriptBrowserOpen: !p.scriptBrowserOpen })),
    openSpells: () => oasisStore.set({ scriptBrowserOpen: true, scriptSearch: 'on_cast' }),
    toggleBypass: () => oasisStore.set((p) => ({ abBypass: !p.abBypass })),
  };

  let lastCellViewKey = null;
  function syncUi() {
    const st = oasisStore.get();
    const records = st.catalog?.records || [];
    const elementsCount = (st.catalog?.elements || []).length;
    const statusText = st.catalog
      ? `${records.length} forms · ${elementsCount} elements`
      : st.error || 'Loading...';

    renderMenuBar(menubarHost, {
      state: st,
      actions: menuActions,
      statusText,
      onLaunchOrStopGame: menuActions.toggleGame,
    });

    const showObj = st.showObjectWindow !== false;
    const showCell = st.showCellView !== false;
    const showBottom = showObj || showCell;
    objectWindowHost.hidden = !showObj;
    colSplitter.hidden = !(showObj && showCell);
    cellPane.hidden = !showCell;
    bottomRow.hidden = !showBottom;
    stackSplitter.hidden = !showBottom;

    objectWindowHost.style.flexBasis = showCell ? `${st.leftSplitPct}%` : '100%';
    objectWindowHost.style.flexGrow = showCell ? '0' : '1';
    topRow.style.flexBasis = showBottom ? `${st.renderSplitPct}%` : '100%';
    topRow.style.flexGrow = showBottom ? '0' : '1';

    for (const [mode, btn] of gizmoBtns.entries()) {
      btn.classList.toggle('is-active', st.gizmoMode === mode);
    }
    snapGridBtn.classList.toggle('is-active', Boolean(st.snapGrid));
    snapGridBtn.setAttribute('aria-pressed', String(Boolean(st.snapGrid)));
    lightRadiiBtn.classList.toggle('is-active', st.showLightRadii !== false);
    lightRadiiBtn.setAttribute('aria-pressed', String(st.showLightRadii !== false));
    gridStepSel.value = String(st.gridStep);
    planeSel.value = String(st.activePlane ?? 0);
    elementsBtn.classList.toggle('is-active', st.activeModal === 'elements');
    pluginsBtn.classList.toggle('is-active', st.activeModal === 'plugins');
    scriptsBtn.classList.toggle('is-active', Boolean(st.scriptBrowserOpen));
    bypassBtn.classList.toggle('is-active', st.abBypass);
    clockSel.value = st.worldClockPhase || 'day';
    sceneModeBtn.classList.toggle('is-active', Boolean(st.sceneModeOpen));
    sceneModeBtn.setAttribute('aria-pressed', String(Boolean(st.sceneModeOpen)));
    foliageBtn.classList.toggle('is-active', Boolean(st.foliageBrushActive));
    foliageBtn.setAttribute('aria-pressed', String(Boolean(st.foliageBrushActive)));

    const cp = st.compileProgress;
    const isCompiling = Boolean(cp?.active);
    const pct = Math.max(0, Math.min(100, Number(cp?.pct || 0)));
    compileBtn.disabled = isCompiling;
    compileBtn.classList.toggle('is-busy', isCompiling);
    compileProgressEl.hidden = !isCompiling;
    chromeProgressLine.hidden = !isCompiling;
    if (isCompiling) {
      compileProgressEl.setAttribute('aria-valuenow', String(pct));
      compileProgressFill.style.width = `${pct}%`;
      chromeProgressFill.style.width = `${pct}%`;
      compileProgressLabel.textContent = `${cp.label || 'Compiling…'} ${pct}%`;
    }
    const notice = !isCompiling ? st.saveNotice : null;
    saveNoticeEl.hidden = !notice;
    if (notice) {
      saveNoticeEl.className = notice.kind === 'error' ? 'oasis-save-pill is-error' : 'oasis-save-pill is-ok';
      saveNoticeEl.textContent = notice.text;
    }

    renderModeLbl.textContent =
      st.previewMode === 'object'
        ? `Isolated: ${st.selectedObjectId ? stripPluginPrefix(st.selectedObjectId) : 'None'}`
        : `Cell: ${stripPluginPrefix(st.activeCellId)}`;
    const isoRec = st.previewMode === 'object' && st.selectedObjectId
      ? records.find((r) => r.editor_id === st.selectedObjectId) || null
      : null;
    const isIsoForgeable = Boolean(
      isoRec &&
        (isoRec.record_type === 'Actor' ||
          isoRec.record_type === 'Item' ||
          isoRec.record_type === 'Object' ||
          isoRec.record_type === 'Prefab' ||
          isoRec.record_type === 'Light' ||
          isoRec.record_type === 'Animation')
    );
    toggleForgeBtn.textContent =
      isoRec?.record_type === 'Animation'
        ? 'Playback'
        : isoRec?.record_type === 'Actor'
          ? 'Character'
          : 'Forge';
    toggleForgeBtn.title =
      isoRec?.record_type === 'Animation'
        ? 'Toggle Animation Playback Bar'
        : isoRec?.record_type === 'Actor'
          ? 'Toggle Character Body Sliders'
          : 'Toggle 3D Forge & Properties';
    toggleForgeBtn.hidden = !isIsoForgeable;
    toggleForgeBtn.classList.toggle('is-active', Boolean(st.objectForgeOpen && isIsoForgeable));
    openDccBtn.hidden = !(
      (isIsoForgeable &&
        (isoRec?.data?.mesh_path || isoRec?.data?.worn_mesh_path || isoRec?.record_type === 'Animation')) ||
      (isoRec?.record_type === 'Actor' && Object.keys(isoRec.data?.body_meshes || {}).length > 0)
    );
    openDccBtn.title =
      isoRec?.record_type === 'Actor'
        ? 'Open Actor in Blender (Oasis Studio)'
        : isoRec?.record_type === 'Animation'
          ? 'Edit Animation in Blender (Oasis Studio)'
          : isoRec?.data?.worn_mesh_path
            ? 'Edit Outfit in Blender (Oasis Studio)'
            : 'Open in Blender (Oasis Studio)';
    revertObjBtn.hidden = !(isIsoForgeable && isoRec?.winning_plugin === 'staging' && isoRec?.defining_plugin !== 'staging');
    sendRenderBtn.hidden = !(isoRec || getActiveCellRecord(st));
    returnCellBtn.hidden = st.previewMode !== 'object';

    if (isIsoForgeable && st.objectForgeOpen && !st.forge3d?.status) {
      void refreshForge3dStatus();
    }
    renderObjectPreviewDrawer(objectForgeHost, {
      state: st,
      targetRecord: isoRec,
      onChangeTab: (tab) => oasisStore.set((p) => ({ forge3d: { ...p.forge3d, tab, error: null } })),
      onImportGlb: (payload) => void importExternalGlbObject(payload).catch(() => {}),
      onBakePbrMaps: (payload) => void bakePbrMapsForObject(payload).catch(() => {}),
      onPreviewEmitOffset: (offset) => oasisStore.set({ liveEmitOffset: offset }),
      onSaveLightEmitter: (payload) => void saveLightEmitterOverride(payload).catch(() => {}),
      onAnimPatch: (patch) => setAnimEditorPatch(patch),
      onActorPatch: (patch) => {
        setActorPreviewPatch(patch);
        if (patch?.clipId && patch.clipId !== '__tpose__') {
          void ensureAnimationTracksLoaded(patch.clipId);
        }
      },
      onSaveActorPreview: (edId) => void saveActorPreviewToForm(edId).catch(() => {}),
      onItemPreviewPatch: (patch) => setItemPreviewPatch(patch),
      onOpenDcc: (edId) => void openObjectInDcc(edId).catch(() => {}),
    });

    if (showObj) {
      renderObjectWindow(objectWindowHost, {
        records,
        selectedCategory: st.selectedCategory,
        expandedTreeGroups: st.expandedTreeGroups,
        expandedCategories: st.expandedCategories,
        searchQuery: st.objectSearch,
        selectedObjectId: st.selectedObjectId,
        onSelectCategory: (cat) => toggleTreeGroup(cat),
        onToggleTreeGroup: (grpId) => toggleTreeGroup(grpId),
        onToggleCategory: (cat) => toggleTreeCategory(cat),
        onSearch: (val) => oasisStore.set({ objectSearch: val }),
        onSelectObject: (rec) => {
          if (rec.record_type === 'Cell') {
            oasisStore.set({
              selectedObjectId: rec.editor_id,
              activeCellId: rec.editor_id,
              previewMode: 'cell',
            });
          } else if (rec.record_type === 'Animation') {
            void loadAnimationForPreview(rec.editor_id);
          } else if (
            rec.record_type === 'Actor' ||
            (oasisStore.get().previewMode === 'object' &&
              (rec.record_type === 'Item' ||
                rec.record_type === 'Object' ||
                rec.record_type === 'Prefab' ||
                rec.record_type === 'Monster' ||
                rec.record_type === 'Light'))
          ) {
            void isolateObjectForForge(rec.editor_id);
          } else {
            const matchRefId = resolveMatchingRefIdForObject(oasisStore.get(), rec.editor_id);
            oasisStore.set({
              selectedObjectId: rec.editor_id,
              ...(matchRefId ? { selectedRefId: matchRefId } : {}),
            });
          }
        },
        onInspectObject: (rec) => openFormInspector(rec.editor_id),
        onIsolateObject: (rec) => void isolateObjectForForge(rec.editor_id),
        onEditAnimation: (rec) => void loadAnimationForPreview(rec.editor_id),
        onPlaceInCell: (rec) => void placeObjectInActiveCell(rec.editor_id, [0.0, 0.0, 2.2]),
        onSendToProgram: (rec) => sendRecordToProgram(rec),
        onNewObject: (cat) => openCreateObjectModal(cat),
        onContextMenu: (menu) => openObjectContextMenu(menu),
        onBeginDragObject: (rec) =>
          oasisStore.set({
            dragObjectEditorId: rec?.editor_id || null,
            previewMode: 'cell',
          }),
        onEndDragObject: () => oasisStore.set({ dragObjectEditorId: null }),
      });
    }

    // Morph-slider drags only change liveRefTransform.body_morphs (plus ref_id);
    // rebuilding the panel mid-drag would destroy the slider being dragged.
    const { ref_id: _rid, body_morphs: _live, ...liveRest } = st.liveRefTransform || {};
    const editingInCellView =
      Boolean(
        doc.activeElement &&
          cellViewHost.contains?.(doc.activeElement) &&
          (doc.activeElement.tagName === 'INPUT' || doc.activeElement.tagName === 'SELECT')
      ) &&
      lastCellViewKey?.[4] === st.selectedRefId &&
      lastCellViewKey?.[3] === st.activeCellId;
    const cellViewKey = [
      records, showCell, st.activeCellId, st.selectedRefId, st.cellWorldSpace,
      st.cellFilter, st.refFilter, st.refVisibleOnly, st.refSelectedOnly, st.refActiveOnly,
      JSON.stringify(liveRest),
    ];
    const cellViewStale = !lastCellViewKey || cellViewKey.some((v, i) => v !== lastCellViewKey[i]);
    if (showCell && cellViewStale && !editingInCellView) {
      lastCellViewKey = cellViewKey;
      renderCellView(cellViewHost, {
        records,
        activeCellId: st.activeCellId,
        selectedRefId: st.selectedRefId,
        liveRefTransform: st.liveRefTransform,
        pendingCellRefEdits: st.pendingCellRefEdits,
        cellWorldSpace: st.cellWorldSpace,
        cellFilter: st.cellFilter,
        refFilter: st.refFilter,
        refVisibleOnly: st.refVisibleOnly,
        refSelectedOnly: st.refSelectedOnly,
        refActiveOnly: st.refActiveOnly,
        onSelectCell: (cid) => oasisStore.set({ activeCellId: cid, previewMode: 'cell', pendingCellRefEdits: {}, liveRefTransform: null }),
        onSelectRef: createPreviewSelectRefHandler({
          onSelect: selectCellReference,
          onOpenScripts: openObjectScriptsModal,
        }),
        onInspectBase: (edId) => openFormInspector(edId),
        onSendRefToProgram: (_ref, baseRec) => {
          if (baseRec) sendRecordToProgram(baseRec);
        },
        onCenterRef: () => issueCameraCommand('center'),
        onPreviewMorphs: (patch) => stageCellRefPatch(patch),
        onSetCellWorldSpace: (ws) => oasisStore.set({ cellWorldSpace: ws }),
        onSetCellFilter: (val) => oasisStore.set({ cellFilter: val }),
        onSetRefFilter: (val) => oasisStore.set({ refFilter: val }),
        onToggleRefFilterFlag: (key, val) => oasisStore.set({ [key]: val }),
      });
    }

    scriptBrowserPane.hidden = !st.scriptBrowserOpen;
    if (st.scriptBrowserOpen) {
      renderScriptBrowser(scriptBrowserHost, {
        scripts: st.catalog?.scripts || [],
        selectedScriptId: st.selectedScriptId,
        searchQuery: st.scriptSearch,
        onSearch: (val) => oasisStore.set({ scriptSearch: val }),
        onSelectScript: (sc) =>
          oasisStore.set({
            selectedScriptId: sc.header?.id || null,
          }),
        onOpenScript: (sc) => openScriptInspector(sc.header?.id),
        onCreateScript: (name) => void createNewScript(name).catch(() => {}),
        onSendScriptToProgram: (sc) => sendScriptToProgram(sc),
      });
    }

    syncCkModalDialog(modalDialog, {
      state: st,
      onClose: () => closeModal(),
      onValidateCompile: () => void validateAndCompileOasis(),
      onMutatePlugin: (payload) => void mutateLoadOrderPlugin(payload).catch(() => {}),
      onIsolateMesh: (rec) => void isolateObjectForForge(rec.editor_id),
      onPlaceInCell: (rec) => void placeObjectInActiveCell(rec.editor_id, [0.0, 0.0, 2.2]),
      onSaveForm: (payload) => saveBaseFormOverride(payload),
      onRevertForm: (edId) => revertObjectOverride(edId),
      onSendToProgram: (rec) => sendRecordToProgram(rec),
      onInspectForm: (edId) => openFormInspector(edId),
      onInspectScript: (scriptId) => openScriptInspector(scriptId),
      onSaveScript: (payload) => saveScriptSource(payload),
      onSendScriptToProgram: (sc) => sendScriptToProgram(sc),
      onCreateObject: (payload) => createBaseObject(payload).catch(() => {}),
      onConfirmDeleteObject: (edId) => deleteBaseObject(edId, true).catch(() => {}),
      onRenameObject: (oldId, nextId) => renameBaseObject(oldId, nextId).catch(() => {}),
      onRefreshSlm: () => refreshSlmStatus(),
      onStartSlm: (opts) => startSlmSidecar(opts),
      onStopSlm: () => stopSlmSidecar(),
      onDownloadSlm: (modelId) => downloadSlmModel(modelId),
      onRefreshModeling: () => refreshModelingStatus(),
      onStartModeling: (svc, withBlender) => startModelingService(svc, withBlender),
      onStopModeling: (svc) => stopModelingService(svc),
      onImportCellGlb: (payload) => importCellGlb(payload).catch(() => {}),
    });

    const cm = st.contextMenu;
    contextMenuEl.replaceChildren();
    if (!cm) {
      contextMenuEl.hidden = true;
    } else {
      contextMenuEl.hidden = false;
      contextMenuEl.style.left = `${Math.max(8, cm.x || 120)}px`;
      contextMenuEl.style.top = `${Math.max(8, cm.y || 120)}px`;
      const targetRec = cm.editorId ? records.find((r) => r.editor_id === cm.editorId) || null : null;
      const mutable = Boolean(targetRec && targetRec.record_type !== 'Cell');
      const placeable = isPlaceableRecord(targetRec);
      const addCtxItem = (label, actionId, disabled, onClick) => {
        const b = doc.createElement('button');
        b.type = 'button';
        b.className = 'oasis-menu-item';
        b.setAttribute('role', 'menuitem');
        b.dataset.ctxAction = actionId;
        b.disabled = Boolean(disabled);
        b.textContent = label;
        b.addEventListener('click', (e) => {
          e.stopPropagation();
          closeObjectContextMenu();
          onClick?.();
        });
        contextMenuEl.appendChild(b);
      };
      addCtxItem('New...', 'new', false, () => openCreateObjectModal(cm.category || st.selectedCategory || 'Object'));
      addCtxItem('Copy', 'copy', !mutable, () => void copyBaseObject(targetRec.editor_id));
      addCtxItem('Delete...', 'delete', !mutable, () => openDeleteObjectModal(targetRec.editor_id));
      const canOpen3d = Boolean(targetRec && (placeable || targetRec.record_type === 'Animation'));
      addCtxItem(
        'Open in 3D Preview',
        'open-3d',
        !canOpen3d,
        () => void isolateObjectForForge(targetRec.editor_id)
      );
      addCtxItem(
        targetRec?.record_type === 'Animation'
          ? 'Edit Animation in Blender (Oasis Studio)'
          : targetRec?.record_type === 'Actor'
            ? 'Open Actor in Blender (Oasis Studio)'
            : targetRec?.data?.worn_mesh_path
              ? 'Edit Outfit in Blender (Oasis Studio)'
              : 'Open in Blender (Oasis Studio)',
        'open-dcc',
        !(
          targetRec?.data?.mesh_path ||
          targetRec?.data?.worn_mesh_path ||
          targetRec?.record_type === 'Animation' ||
          (targetRec?.record_type === 'Actor' && Object.keys(targetRec.data?.body_meshes || {}).length > 0)
        ),
        () => void openObjectInDcc(targetRec.editor_id).catch(() => {})
      );
      if (targetRec) {
        const sep = doc.createElement('div');
        sep.className = 'oasis-menu-sep';
        contextMenuEl.appendChild(sep);
        addCtxItem('Inspect / Edit Base Form...', 'inspect', false, () => openFormInspector(targetRec.editor_id));
        addCtxItem('Send to Program', 'send-program', false, () => sendRecordToProgram(targetRec));
        if (placeable) {
          addCtxItem('+ Place in Active Cell', 'place', false, () =>
            void placeObjectInActiveCell(targetRec.editor_id, [0.0, 0.0, 2.2])
          );
        }
      }
    }
  }

  const unsub = oasisStore.subscribe(syncUi);
  syncUi();

  const onKeyDown = (e) => {
    if (hostEl.hidden || hostEl.hasAttribute?.('inert')) return;

    const tag = e.target?.tagName;
    const isTextField =
      tag === 'INPUT' ||
      tag === 'TEXTAREA' ||
      tag === 'SELECT' ||
      Boolean(e.target?.isContentEditable);
    const inOasis = Boolean(e.target && root.contains?.(e.target));
    if (isTextField && !inOasis) return;

    const consume = () => {
      e.preventDefault?.();
      e.stopPropagation?.();
      e.stopImmediatePropagation?.();
    };
    const mod = Boolean(e.ctrlKey || e.metaKey);
    const lower = String(e.key || '').toLowerCase();

    if (e.key === '*' && e.location === 3) {
      consume();
      oasisStore.set((prev) => ({ abBypass: !prev.abBypass }));
      return;
    }
    if (mod && lower === 's') {
      if (isTextField && e.target?.closest?.('dialog.oasis-ck-modal')) return;
      consume();
      void saveSelectedRefCurrentTransform();
      return;
    }
    if (mod && e.shiftKey && lower === 'b') {
      consume();
      void validateAndCompileOasis();
      return;
    }
    if (mod && lower === 'n') {
      consume();
      menuActions.newObject();
      return;
    }
    if (mod && lower === 'o') {
      consume();
      menuActions.openPlugins();
      return;
    }
    if (mod && lower === 'f') {
      consume();
      if (oasisStore.get().scriptBrowserOpen && scriptBrowserPane.contains?.(e.target)) {
        scriptBrowserHost.querySelector('.oasis-shader-search')?.focus();
      } else {
        menuActions.findForm();
      }
      return;
    }
    if (e.key === 'Escape') {
      const st = oasisStore.get();
      if (st.contextMenu) {
        consume();
        closeObjectContextMenu();
      } else if (st.openMenuId) {
        consume();
        oasisStore.set({ openMenuId: null });
      } else if (st.activeModal) {
        consume();
        closeModal();
      } else if (st.previewMode === 'object') {
        consume();
        oasisStore.set({ previewMode: 'cell' });
      }
      return;
    }

    if (isTextField) return;

    if (mod && lower === 'd') {
      consume();
      void duplicateSelectedRef();
      return;
    }
    if (mod || e.altKey) return;

    if (lower === 'r') {
      consume();
      oasisStore.set({ gizmoMode: 'select' });
    } else if (lower === 'e') {
      consume();
      oasisStore.set({ gizmoMode: 'translate' });
    } else if (lower === 'w') {
      consume();
      oasisStore.set({ gizmoMode: 'rotate' });
    } else if (e.key === '2') {
      consume();
      oasisStore.set({ gizmoMode: 'scale' });
    } else if (lower === 'q') {
      consume();
      oasisStore.set((p) => ({ snapGrid: !p.snapGrid }));
    } else if (lower === 'l') {
      consume();
      oasisStore.set((p) => ({ showLightRadii: p.showLightRadii === false }));
    } else if (lower === 'f') {
      consume();
      void dropSelectedRefToFloor();
    } else if (lower === 'c') {
      consume();
      issueCameraCommand('center');
    } else if (lower === 't') {
      consume();
      issueCameraCommand('top');
    } else if (e.key === '0') {
      consume();
      issueCameraCommand('reset');
    } else if (e.key === 'Delete') {
      consume();
      void toggleDisableSelectedRef();
    }
  };
  doc.addEventListener('keydown', onKeyDown, true);

  let statusTimer = null;
  let statusPollInFlight = false;
  if (!skipInitialFetch) {
    void refreshCkCatalog().catch(() => {});
    statusTimer = setInterval(() => {
      if (!hostEl.hidden && !statusPollInFlight) {
        statusPollInFlight = true;
        const tasks = [pollExternalAssetRev().catch(() => {})];
        if (oasisStore.get().gameStatus?.running) {
          tasks.push(refreshGameStatus().catch(() => {}));
        }
        void Promise.all(tasks).finally(() => {
          statusPollInFlight = false;
        });
      }
    }, 2500);
  }

  return {
    refreshCatalog: () => refreshCkCatalog().catch(() => {}),
    async selectFormById(editorId) {
      const target = String(editorId || '').trim();
      if (!target) return false;
      const st = oasisStore.get();
      if (!Array.isArray(st.catalog) || st.catalog.length === 0) {
        await refreshCkCatalog().catch(() => {});
      }
      openFormInspector(target);
      return true;
    },
    destroy() {
      if (statusTimer) clearInterval(statusTimer);
      doc.removeEventListener('keydown', onKeyDown, true);
      doc.removeEventListener('click', onOutsideClick);
      globalThis.removeEventListener?.('pointermove', onSplitMove);
      globalThis.removeEventListener?.('pointerup', onSplitUp);
      unsub();
      viewportHandle.destroy();
      hostEl.replaceChildren();
    },
  };
}
