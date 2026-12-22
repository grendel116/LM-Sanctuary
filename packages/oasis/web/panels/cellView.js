import { stripPluginPrefix } from '#oasis/state/oasisStore.js';

export function renderCellView(
  hostEl,
  {
    records = [],
    activeCellId = 'sanctuary:cell_sanctuary_pool',
    selectedRefId = null,
    liveRefTransform = null,
    pendingCellRefEdits = {},
    cellWorldSpace = 'Interiors',
    cellFilter = '',
    refFilter = '',
    refVisibleOnly = false,
    refSelectedOnly = false,
    refActiveOnly = false,
    onSelectCell,
    onSelectRef,
    onInspectBase,
    onSendRefToProgram,
    onCenterRef,
    onPreviewMorphs,
    onSetRefFilter,
  }
) {
  const doc = globalThis.document;
  const prevRefScroll = hostEl.querySelector?.('.oasis-cell-refs-col')?.scrollTop ?? 0;
  const prevSelectedRefId = hostEl.dataset?.selectedRefId || '';
  hostEl.replaceChildren();

  const wrap = doc.createElement('section');
  wrap.className = 'oasis-cell-window';
  wrap.setAttribute('aria-label', 'Cell View');

  const byId = new Map(records.map((r) => [r.editor_id, r]));
  const allCells = records.filter((r) => r.record_type === 'Cell');
  const activeCell = allCells.find((c) => c.editor_id === activeCellId) || allCells[0] || null;

  const titlebar = doc.createElement('div');
  titlebar.className = 'oasis-window-titlebar';
  const titleLeft = doc.createElement('span');
  titleLeft.textContent = 'Cell View';
  const titleRight = doc.createElement('span');
  titleRight.className = 'oasis-muted';
  titleRight.textContent = activeCell
    ? stripPluginPrefix(activeCell.editor_id)
    : 'No Cell Selected';
  titlebar.append(titleLeft, titleRight);
  wrap.appendChild(titlebar);

  const ctrlBar = doc.createElement('div');
  ctrlBar.className = 'oasis-obj-filter-bar';

  const cellSel = doc.createElement('select');
  cellSel.className = 'glass-select glass-select--sm oasis-toolbar-select';
  cellSel.setAttribute('aria-label', 'Active Cell');
  for (const c of allCells) {
    const opt = doc.createElement('option');
    opt.value = c.editor_id;
    opt.textContent = stripPluginPrefix(c.editor_id);
    opt.selected = c.editor_id === activeCell?.editor_id;
    cellSel.appendChild(opt);
  }
  cellSel.addEventListener('change', () => onSelectCell?.(cellSel.value));

  const rfInput = doc.createElement('input');
  rfInput.type = 'search';
  rfInput.className = 'oasis-shader-search';
  rfInput.value = refFilter;
  rfInput.placeholder = 'Filter placed refs...';
  rfInput.addEventListener('input', (e) => onSetRefFilter?.(e.target.value));

  ctrlBar.append(cellSel, rfInput);
  wrap.appendChild(ctrlBar);

  // Resolve effective refs (with staged Cell View edits & live 3D gizmo drag values merged)
  const rawRefs = activeCell?.data?.placed_refs || [];
  const effectiveRefs = rawRefs.map((r) => {
    const staged = pendingCellRefEdits?.[r.ref_id];
    const live = liveRefTransform?.ref_id === r.ref_id ? liveRefTransform : null;
    if (!staged && !live) return r;
    const merged = { ...staged, ...live };
    return {
      ...r,
      position: merged.position ? [...merged.position] : r.position,
      rotation_deg: merged.rotation_deg ? [...merged.rotation_deg] : r.rotation_deg,
      scale: merged.scale ?? r.scale,
      disabled: merged.disabled ?? r.disabled,
      body_morphs: merged.body_morphs ?? r.body_morphs,
    };
  });
  const selectedRef = effectiveRefs.find((r) => r.ref_id === selectedRefId) || effectiveRefs[0] || null;
  if (hostEl.dataset) {
    hostEl.dataset.selectedRefId = selectedRef?.ref_id || '';
  }

  if (selectedRef) {
    const selBase = byId.get(selectedRef.base);
    const editor = doc.createElement('div');
    editor.className = 'oasis-ref-inspector';

    const headRow = doc.createElement('div');
    headRow.className = 'oasis-ref-inspector-head';
    const edLbl = doc.createElement('span');
    edLbl.textContent = 'Editor ID: ';
    const edVal = doc.createElement('strong');
    edVal.className = 'oasis-mono';
    edVal.dataset.selectedEditorId = selectedRef.base || '';
    edVal.textContent = selectedRef.base || '';
    edLbl.appendChild(edVal);
    const refLbl = doc.createElement('span');
    refLbl.className = 'oasis-muted';
    refLbl.textContent = `Ref ID: ${selectedRef.ref_id}`;
    headRow.append(edLbl, refLbl);
    if (selectedRef.base || selBase) {
      const progBtn = doc.createElement('button');
      progBtn.type = 'button';
      progBtn.className = 'oasis-btn-xs';
      progBtn.dataset.ckAction = 'send-ref-to-program';
      progBtn.textContent = '→ Program';
      progBtn.addEventListener('click', () => onSendRefToProgram?.(selectedRef, selBase));
      headRow.appendChild(progBtn);
    }
    if (selectedRef.base) {
      const inspBtn = doc.createElement('button');
      inspBtn.type = 'button';
      inspBtn.className = 'oasis-btn-xs';
      inspBtn.textContent = 'Inspect Base';
      inspBtn.addEventListener('click', () => onInspectBase?.(selectedRef.base));
      headRow.appendChild(inspBtn);
    }
    editor.appendChild(headRow);

    const grid = doc.createElement('div');
    grid.className = 'oasis-ref-grid';

    const makeNum = (labelText, val, step = '0.05') => {
      const wrapLbl = doc.createElement('label');
      wrapLbl.className = 'oasis-ref-field';
      const s = doc.createElement('span');
      s.textContent = labelText;
      const inp = doc.createElement('input');
      inp.type = 'number';
      inp.step = step;
      inp.value = String(Number(val ?? 0).toFixed(2));
      inp.className = 'oasis-shader-input';
      wrapLbl.append(s, inp);
      grid.appendChild(wrapLbl);
      return inp;
    };

    const px = makeNum('Pos X', selectedRef.position?.[0] ?? 0);
    const py = makeNum('Pos Y', selectedRef.position?.[1] ?? 0);
    const pz = makeNum('Pos Z', selectedRef.position?.[2] ?? 0);
    const rx = makeNum('Rot X°', selectedRef.rotation_deg?.[0] ?? 0, '1');
    const ry = makeNum('Rot Y°', selectedRef.rotation_deg?.[1] ?? 0, '1');
    const rz = makeNum('Rot Z°', selectedRef.rotation_deg?.[2] ?? 0, '1');
    const scale = makeNum('Scale', selectedRef.scale ?? 1.0, '0.05');

    const disLbl = doc.createElement('label');
    disLbl.className = 'oasis-check-field';
    const disChk = doc.createElement('input');
    disChk.type = 'checkbox';
    disChk.checked = Boolean(selectedRef.disabled);
    const disSpan = doc.createElement('span');
    disSpan.textContent = 'Disabled';
    disLbl.append(disChk, disSpan);
    grid.appendChild(disLbl);

    const buildCurrentPatch = () => ({
      ref_id: selectedRef.ref_id,
      position: [Number(px.value) || 0, Number(py.value) || 0, Number(pz.value) || 0],
      rotation_deg: [Number(rx.value) || 0, Number(ry.value) || 0, Number(rz.value) || 0],
      scale: Number(scale.value) || 1.0,
      disabled: disChk.checked,
    });
    const emitStagePatch = () => {
      onPreviewMorphs?.(buildCurrentPatch());
    };
    for (const numInput of [px, py, pz, rx, ry, rz, scale]) {
      numInput.addEventListener('input', emitStagePatch);
      numInput.addEventListener('change', emitStagePatch);
    }
    disChk.addEventListener('change', emitStagePatch);

    editor.append(grid);
    wrap.appendChild(editor);
  }

  const refsCol = doc.createElement('div');
  refsCol.className = 'oasis-cell-refs-col';
  const refTable = doc.createElement('table');
  refTable.className = 'oasis-grid-table';
  const rHead = doc.createElement('thead');
  const rHrow = doc.createElement('tr');
  for (const col of ['Ref ID', 'Editor ID', 'Pos (X, Y, Z)', 'State']) {
    const th = doc.createElement('th');
    th.textContent = col;
    rHrow.appendChild(th);
  }
  rHead.appendChild(rHrow);
  refTable.appendChild(rHead);

  const rBody = doc.createElement('tbody');
  const rq = String(refFilter || '').trim().toLowerCase();
  let selectedRowEl = null;
  for (const ref of effectiveRefs) {
    if (rq && !`${ref.ref_id} ${ref.base}`.toLowerCase().includes(rq)) continue;

    const tr = doc.createElement('tr');
    tr.dataset.refId = ref.ref_id;
    tr.dataset.editorId = ref.base || '';
    if (ref.ref_id === selectedRef?.ref_id) {
      tr.className = 'is-selected-row';
      selectedRowEl = tr;
    }
    tr.addEventListener('click', (e) => onSelectRef?.(ref.ref_id, ref.base, { shiftKey: Boolean(e?.shiftKey) }));
    tr.addEventListener('dblclick', () => {
      onSelectRef?.(ref.ref_id, ref.base);
      onCenterRef?.(ref.ref_id);
    });

    const posStr = (ref.position || [0, 0, 0]).map((n) => Number(n).toFixed(2)).join(', ');
    for (const val of [
      ref.ref_id,
      ref.base,
      posStr,
      ref.disabled ? 'Disabled' : 'Active',
    ]) {
      const td = doc.createElement('td');
      td.textContent = val;
      tr.appendChild(td);
    }
    rBody.appendChild(tr);
  }
  refTable.appendChild(rBody);
  refsCol.appendChild(refTable);

  wrap.appendChild(refsCol);
  hostEl.appendChild(wrap);
  refsCol.scrollTop = prevRefScroll;
  if (selectedRowEl && selectedRef?.ref_id && selectedRef.ref_id !== prevSelectedRefId) {
    selectedRowEl.scrollIntoView?.({ block: 'nearest' });
  }
}
