export function renderCellView(
  hostEl,
  {
    records = [],
    bodyPresets = {},
    activeCellId = 'sanctuary:cell_sanctuary_pool',
    selectedRefId = null,
    liveRefTransform = null,
    cellWorldSpace = 'Interiors',
    cellFilter = '',
    refFilter = '',
    refVisibleOnly = false,
    refSelectedOnly = false,
    refActiveOnly = false,
    onSelectCell,
    onSelectRef,
    onInspectBase,
    onCenterRef,
    onSaveRef,
    onSetCellWorldSpace,
    onSetCellFilter,
    onSetRefFilter,
    onToggleRefFilterFlag,
  }
) {
  const doc = globalThis.document;
  const prevCellScroll = hostEl.querySelector?.('.oasis-cell-list-col')?.scrollTop ?? 0;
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
    ? `${activeCell.data?.display_name || activeCell.editor_id} (${activeCell.editor_id})`
    : 'No Cell Selected';
  titlebar.append(titleLeft, titleRight);
  wrap.appendChild(titlebar);

  // Oasis Builder Cell View Controls Bar
  const ctrlBar = doc.createElement('div');
  ctrlBar.className = 'oasis-cell-controls-bar';

  const leftCtrls = doc.createElement('div');
  leftCtrls.className = 'oasis-cell-ctrl-col';

  const wsLbl = doc.createElement('label');
  wsLbl.className = 'oasis-inline-field';
  const wsSpan = doc.createElement('span');
  wsSpan.textContent = 'World Space';
  const wsSel = doc.createElement('select');
  wsSel.className = 'oasis-toolbar-select';
  for (const optVal of ['Interiors', 'All Spaces']) {
    const opt = doc.createElement('option');
    opt.value = optVal;
    opt.textContent = optVal;
    opt.selected = cellWorldSpace === optVal;
    wsSel.appendChild(opt);
  }
  wsSel.addEventListener('change', () => onSetCellWorldSpace?.(wsSel.value));
  wsLbl.append(wsSpan, wsSel);

  const cfLbl = doc.createElement('label');
  cfLbl.className = 'oasis-inline-field';
  const cfSpan = doc.createElement('span');
  cfSpan.textContent = 'Cell Filter';
  const cfInput = doc.createElement('input');
  cfInput.type = 'search';
  cfInput.className = 'oasis-shader-search';
  cfInput.value = cellFilter;
  cfInput.placeholder = 'Filter cells...';
  cfInput.addEventListener('input', (e) => onSetCellFilter?.(e.target.value));
  cfLbl.append(cfSpan, cfInput);

  leftCtrls.append(wsLbl, cfLbl);

  const rightCtrls = doc.createElement('div');
  rightCtrls.className = 'oasis-cell-ctrl-col';

  const rfInput = doc.createElement('input');
  rfInput.type = 'search';
  rfInput.className = 'oasis-shader-search';
  rfInput.value = refFilter;
  rfInput.placeholder = 'Filter placed Editor ID / Ref ID...';
  rfInput.addEventListener('input', (e) => onSetRefFilter?.(e.target.value));

  const flagsRow = doc.createElement('div');
  flagsRow.className = 'oasis-cell-flags';
  const makeFlag = (key, labelText, checked) => {
    const lbl = doc.createElement('label');
    lbl.className = 'oasis-check-field';
    const chk = doc.createElement('input');
    chk.type = 'checkbox';
    chk.checked = Boolean(checked);
    chk.addEventListener('change', () => onToggleRefFilterFlag?.(key, chk.checked));
    const sp = doc.createElement('span');
    sp.textContent = labelText;
    lbl.append(chk, sp);
    flagsRow.appendChild(lbl);
  };
  makeFlag('refVisibleOnly', 'Visible Only', refVisibleOnly);
  makeFlag('refSelectedOnly', 'Selected Only', refSelectedOnly);
  makeFlag('refActiveOnly', 'Show only active (*)', refActiveOnly);

  rightCtrls.append(rfInput, flagsRow);
  ctrlBar.append(leftCtrls, rightCtrls);
  wrap.appendChild(ctrlBar);

  // Resolve effective refs (with live 3D gizmo drag values merged)
  const rawRefs = activeCell?.data?.placed_refs || [];
  const effectiveRefs = rawRefs.map((r) =>
    liveRefTransform?.ref_id === r.ref_id
      ? {
          ...r,
          position: liveRefTransform.position ? [...liveRefTransform.position] : r.position,
          rotation_deg: liveRefTransform.rotation_deg ? [...liveRefTransform.rotation_deg] : r.rotation_deg,
          scale: liveRefTransform.scale ?? r.scale,
        }
      : r
  );
  const selectedRef = effectiveRefs.find((r) => r.ref_id === selectedRefId) || effectiveRefs[0] || null;
  if (hostEl.dataset) {
    hostEl.dataset.selectedRefId = selectedRef?.ref_id || '';
  }

  if (selectedRef) {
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

    const selBase = byId.get(selectedRef.base);
    let presetSel = null;
    let weightInp = null;
    if (selBase?.record_type === 'Actor') {
      const bodyMesh = selBase.data?.body_meshes?.body;
      const presets = bodyPresets[bodyMesh] || [];
      const pLbl = doc.createElement('label');
      pLbl.className = 'oasis-ref-field';
      const pSpan = doc.createElement('span');
      pSpan.textContent = 'Physique';
      presetSel = doc.createElement('select');
      presetSel.className = 'oasis-shader-input';
      presetSel.setAttribute('aria-label', 'Actor Body Preset');
      for (const p of presets) {
        const opt = doc.createElement('option');
        opt.value = p;
        opt.textContent = p;
        presetSel.appendChild(opt);
      }
      presetSel.disabled = presets.length === 0;
      presetSel.title = presets.length === 0 ? `No presets in ${bodyMesh || '(no body mesh)'}` : bodyMesh;
      presetSel.value = selectedRef.body_preset ?? selBase.data?.body_preset ?? presets[0] ?? '';
      pLbl.append(pSpan, presetSel);
      grid.appendChild(pLbl);

      weightInp = makeNum('Weight', selectedRef.body_weight ?? selBase.data?.body_weight ?? 0.5, '0.05');
      weightInp.min = '0';
      weightInp.max = '1';
      weightInp.setAttribute('aria-label', 'Actor Body Weight');
    }

    const saveBtn = doc.createElement('button');
    saveBtn.type = 'button';
    saveBtn.className = 'oasis-btn oasis-btn-accent';
    saveBtn.textContent = 'Save to staging.oesl';
    saveBtn.addEventListener('click', () => {
      const payload = {
        ref_id: selectedRef.ref_id,
        position: [Number(px.value) || 0, Number(py.value) || 0, Number(pz.value) || 0],
        rotation_deg: [Number(rx.value) || 0, Number(ry.value) || 0, Number(rz.value) || 0],
        scale: Number(scale.value) || 1.0,
        disabled: disChk.checked,
      };
      if (presetSel) payload.body_preset = presetSel.value;
      if (weightInp) payload.body_weight = Math.max(0, Math.min(1, Number(weightInp.value) || 0));
      onSaveRef?.(payload);
    });

    editor.append(grid, saveBtn);
    wrap.appendChild(editor);
  }

  // Oasis Builder 2-Column Split Tables: Cells (Left) + Placed References (Right)
  const tablesSplit = doc.createElement('div');
  tablesSplit.className = 'oasis-cell-tables-split';

  const cellCol = doc.createElement('div');
  cellCol.className = 'oasis-cell-list-col';
  const cellTable = doc.createElement('table');
  cellTable.className = 'oasis-grid-table';
  const cHead = doc.createElement('thead');
  const cHrow = doc.createElement('tr');
  for (const col of ['EditorID', 'Name']) {
    const th = doc.createElement('th');
    th.textContent = col;
    cHrow.appendChild(th);
  }
  cHead.appendChild(cHrow);
  cellTable.appendChild(cHead);

  const cBody = doc.createElement('tbody');
  const cq = String(cellFilter || '').trim().toLowerCase();
  for (const c of allCells) {
    const name = c.data?.display_name || c.editor_id;
    if (cq && !`${c.editor_id} ${name}`.toLowerCase().includes(cq)) continue;
    const tr = doc.createElement('tr');
    if (c.editor_id === activeCell?.editor_id) tr.className = 'is-selected-row';
    tr.addEventListener('click', () => onSelectCell?.(c.editor_id));
    for (const val of [c.editor_id, name]) {
      const td = doc.createElement('td');
      td.textContent = val;
      tr.appendChild(td);
    }
    cBody.appendChild(tr);
  }
  cellTable.appendChild(cBody);
  cellCol.appendChild(cellTable);

  const refsCol = doc.createElement('div');
  refsCol.className = 'oasis-cell-refs-col';
  const refTable = doc.createElement('table');
  refTable.className = 'oasis-grid-table';
  const rHead = doc.createElement('thead');
  const rHrow = doc.createElement('tr');
  for (const col of ['Editor ID', 'Ref ID', 'Type', 'Pos (X, Y, Z)', 'Rot', 'Scale', 'State']) {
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
    if (refVisibleOnly && ref.disabled) continue;
    if (refSelectedOnly && ref.ref_id !== selectedRef?.ref_id) continue;
    if (refActiveOnly && String(ref.base || '').startsWith('core:')) continue;
    if (rq && !`${ref.ref_id} ${ref.base}`.toLowerCase().includes(rq)) continue;

    const baseRec = byId.get(ref.base);
    const typeLabel = baseRec?.data?.item_class || baseRec?.record_type || 'Ref';

    const tr = doc.createElement('tr');
    tr.dataset.refId = ref.ref_id;
    tr.dataset.editorId = ref.base || '';
    if (ref.ref_id === selectedRef?.ref_id) {
      tr.className = 'is-selected-row';
      selectedRowEl = tr;
    }
    tr.addEventListener('click', () => onSelectRef?.(ref.ref_id, ref.base));
    tr.addEventListener('dblclick', () => {
      onSelectRef?.(ref.ref_id, ref.base);
      onCenterRef?.(ref.ref_id);
    });

    const posStr = (ref.position || [0, 0, 0]).map((n) => Number(n).toFixed(2)).join(', ');
    const rotStr = (ref.rotation_deg || [0, 0, 0]).map((n) => `${Number(n).toFixed(0)}°`).join(', ');
    for (const val of [
      ref.base,
      ref.ref_id,
      typeLabel,
      posStr,
      rotStr,
      Number(ref.scale ?? 1.0).toFixed(2),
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

  tablesSplit.append(cellCol, refsCol);
  wrap.appendChild(tablesSplit);
  hostEl.appendChild(wrap);
  cellCol.scrollTop = prevCellScroll;
  refsCol.scrollTop = prevRefScroll;
  if (selectedRowEl && selectedRef?.ref_id && selectedRef.ref_id !== prevSelectedRefId) {
    selectedRowEl.scrollIntoView?.({ block: 'nearest' });
  }
}
