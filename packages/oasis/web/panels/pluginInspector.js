export function renderPluginInspector(
  hostEl,
  {
    catalog,
    validation,
    compileProgress,
    saveNotice,
    onValidateCompile,
    onMutatePlugin,
  }
) {
  const doc = globalThis.document;
  hostEl.replaceChildren();

  const wrap = doc.createElement('section');
  wrap.className = 'oasis-panel-section';

  const bar = doc.createElement('div');
  bar.className = 'oasis-panel-toolbar';
  const btn = doc.createElement('button');
  btn.type = 'button';
  btn.className = 'oasis-btn oasis-btn-primary';
  const isCompiling = Boolean(compileProgress?.active);
  btn.disabled = isCompiling;
  btn.textContent = isCompiling
    ? `${compileProgress.label || 'Compiling…'} (${compileProgress.pct || 0}%)`
    : 'Validate & Compile (.opak)';
  btn.addEventListener('click', () => onValidateCompile?.());
  bar.appendChild(btn);

  if (isCompiling) {
    const pBar = doc.createElement('div');
    pBar.className = 'oasis-compile-progress';
    pBar.setAttribute('role', 'progressbar');
    pBar.setAttribute('aria-valuemin', '0');
    pBar.setAttribute('aria-valuemax', '100');
    pBar.setAttribute('aria-valuenow', String(compileProgress.pct || 0));
    const pTrack = doc.createElement('div');
    pTrack.className = 'oasis-compile-progress-track';
    const pFill = doc.createElement('div');
    pFill.className = 'oasis-compile-progress-fill';
    pFill.style.width = `${Math.max(0, Math.min(100, compileProgress.pct || 0))}%`;
    pTrack.appendChild(pFill);
    const pLbl = doc.createElement('span');
    pLbl.className = 'oasis-compile-progress-label';
    pLbl.textContent = `${compileProgress.label || 'Compiling…'} ${compileProgress.pct || 0}%`;
    pBar.append(pTrack, pLbl);
    bar.appendChild(pBar);
  } else if (saveNotice) {
    const pill = doc.createElement('span');
    pill.className = saveNotice.kind === 'error' ? 'oasis-save-pill is-error' : 'oasis-save-pill is-ok';
    pill.textContent = saveNotice.text;
    bar.appendChild(pill);
  } else if (validation) {
    const status = doc.createElement('span');
    status.className = validation.ok ? 'oasis-status-pill is-ok' : 'oasis-status-pill is-err';
    status.textContent = validation.ok
      ? `Valid (${validation.record_count} records, ${validation.warnings?.length || 0} warnings)`
      : `Errors: ${validation.errors?.length || 0}`;
    bar.appendChild(status);
  }
  wrap.appendChild(bar);

  const plugins = catalog?.plugins || [];
  const activePluginName = catalog?.active_plugin || 'sanctuary.oesp';
  const pTitle = doc.createElement('h3');
  pTitle.className = 'oasis-section-title';
  pTitle.textContent = `Plugin Load Order (${plugins.length} packages · Active: ${activePluginName})`;
  wrap.appendChild(pTitle);

  const newRow = doc.createElement('div');
  newRow.className = 'oasis-panel-toolbar';
  const newIdInput = doc.createElement('input');
  newIdInput.type = 'text';
  newIdInput.className = 'oasis-shader-input oasis-mono';
  newIdInput.dataset.pluginField = 'new-plugin-id';
  newIdInput.placeholder = 'my_mod (new plugin id)';
  const createPluginBtn = doc.createElement('button');
  createPluginBtn.type = 'button';
  createPluginBtn.className = 'oasis-btn oasis-btn-xs oasis-btn-accent';
  createPluginBtn.dataset.pluginAction = 'create-plugin';
  createPluginBtn.disabled = isCompiling;
  createPluginBtn.title = 'Creates an adaptive .oesp plugin (compact 0xFE slot up to 4,095 records; auto-promotes to full 24-bit slot when larger)';
  createPluginBtn.textContent = '+ New Plugin (Set Active)';
  createPluginBtn.addEventListener('click', () => {
    const clean = newIdInput.value.trim();
    if (!clean) return;
    onMutatePlugin?.({ action: 'create', id: clean, set_active: true });
    newIdInput.value = '';
  });
  newRow.append(newIdInput, createPluginBtn);
  wrap.appendChild(newRow);

  const pTable = doc.createElement('table');
  pTable.className = 'oasis-table oasis-plugin-table';
  const pHead = doc.createElement('thead');
  const pHRow = doc.createElement('tr');
  for (const col of ['Enabled', 'Slot', 'Plugin', 'Kind', 'Records', 'Status', 'Order / Active']) {
    const th = doc.createElement('th');
    th.textContent = col;
    pHRow.appendChild(th);
  }
  pHead.appendChild(pHRow);
  pTable.appendChild(pHead);

  const pBody = doc.createElement('tbody');
  plugins.forEach((p, idx) => {
    const tr = doc.createElement('tr');
    const folder = p.path || (p.kind === 'master' ? `${p.id}.oesm` : p.kind === 'plugin' ? `${p.id}.oesp` : `${p.id}.oesl`);
    const isMasterCore = folder === 'core.oesm' || p.id === 'core';
    const isEnabled = p.enabled !== false;
    const isActive = Boolean(p.active) || folder === activePluginName;

    const tdChk = doc.createElement('td');
    const chk = doc.createElement('input');
    chk.type = 'checkbox';
    chk.checked = isEnabled;
    chk.disabled = isCompiling || isMasterCore;
    chk.dataset.pluginToggle = folder;
    chk.setAttribute('aria-label', `Enable ${folder}`);
    chk.addEventListener('change', () => {
      onMutatePlugin?.({ action: chk.checked ? 'enable' : 'disable', plugin: folder });
    });
    tdChk.appendChild(chk);

    const tdSlot = doc.createElement('td');
    tdSlot.className = 'oasis-mono';
    tdSlot.textContent = p.slot_display || (isEnabled ? '—' : 'OFF');

    const tdName = doc.createElement('td');
    tdName.className = 'oasis-mono';
    tdName.textContent = folder;

    const tdKind = doc.createElement('td');
    const slotLabel = p.kind === 'master' ? 'Master' : (String(p.slot_display || '').startsWith('0xFE') ? 'Adaptive (Compact)' : 'Adaptive (Full)');
    tdKind.textContent = `${slotLabel} · v${p.version || '0.1.0'}`;

    const tdCount = doc.createElement('td');
    tdCount.textContent = String(p.record_count ?? 0);

    const tdStatus = doc.createElement('td');
    tdStatus.textContent = isActive ? 'ACTIVE' : (isEnabled ? 'Loaded' : 'Disabled');

    const tdAct = doc.createElement('td');
    const actBar = doc.createElement('div');
    actBar.className = 'oasis-row-gap';

    const setActBtn = doc.createElement('button');
    setActBtn.type = 'button';
    setActBtn.className = `oasis-btn-xs ${isActive ? 'oasis-btn-accent' : ''}`;
    setActBtn.dataset.pluginSetActive = folder;
    setActBtn.disabled = isCompiling || isActive;
    setActBtn.textContent = isActive ? 'Active File' : 'Set Active';
    setActBtn.addEventListener('click', () => onMutatePlugin?.({ action: 'set_active', plugin: folder }));

    const upBtn = doc.createElement('button');
    upBtn.type = 'button';
    upBtn.className = 'oasis-btn-xs';
    upBtn.dataset.pluginMoveUp = folder;
    upBtn.disabled = isCompiling || isMasterCore || idx <= 1;
    upBtn.textContent = '↑';
    upBtn.title = 'Move earlier in load order';
    upBtn.addEventListener('click', () => onMutatePlugin?.({ action: 'move_up', plugin: folder }));

    const dnBtn = doc.createElement('button');
    dnBtn.type = 'button';
    dnBtn.className = 'oasis-btn-xs';
    dnBtn.dataset.pluginMoveDown = folder;
    dnBtn.disabled = isCompiling || isMasterCore || idx >= plugins.length - 1;
    dnBtn.textContent = '↓';
    dnBtn.title = 'Move later in load order';
    dnBtn.addEventListener('click', () => onMutatePlugin?.({ action: 'move_down', plugin: folder }));

    actBar.append(setActBtn, upBtn, dnBtn);
    if (!isMasterCore && folder !== 'sanctuary.oesp' && p.id !== 'sanctuary') {
      const delBtn = doc.createElement('button');
      delBtn.type = 'button';
      delBtn.className = 'oasis-btn-xs oasis-btn-danger';
      delBtn.dataset.pluginDelete = folder;
      delBtn.disabled = isCompiling;
      delBtn.textContent = 'Delete';
      delBtn.title = `Delete ${folder} from load order and disk`;
      delBtn.addEventListener('click', () => onMutatePlugin?.({ action: 'delete', plugin: folder }));
      actBar.appendChild(delBtn);
    }
    tdAct.appendChild(actBar);

    tr.append(tdChk, tdSlot, tdName, tdKind, tdCount, tdStatus, tdAct);
    pBody.appendChild(tr);
  });
  pTable.appendChild(pBody);
  wrap.appendChild(pTable);

  const vfsAssets = catalog?.vfs_assets || [];
  const vTitle = doc.createElement('h3');
  vTitle.className = 'oasis-section-title';
  vTitle.textContent = `OasisVfs Virtual Assets (${vfsAssets.length} files)`;
  wrap.appendChild(vTitle);

  const vTable = doc.createElement('table');
  vTable.className = 'oasis-table';
  const vHead = doc.createElement('thead');
  const vRow = doc.createElement('tr');
  for (const col of ['Virtual Path', 'Winning Plugin', 'Overridden', 'Bytes']) {
    const th = doc.createElement('th');
    th.textContent = col;
    vRow.appendChild(th);
  }
  vHead.appendChild(vRow);
  vTable.appendChild(vHead);

  const vBody = doc.createElement('tbody');
  for (const a of vfsAssets) {
    const tr = doc.createElement('tr');
    for (const val of [
      a.virtual_path,
      a.winning_plugin,
      (a.overridden_plugins || []).join(', ') || '—',
      String(a.byte_len ?? 0),
    ]) {
      const td = doc.createElement('td');
      td.textContent = val;
      tr.appendChild(td);
    }
    vBody.appendChild(tr);
  }
  vTable.appendChild(vBody);
  wrap.appendChild(vTable);

  const records = catalog?.records || [];
  const rTitle = doc.createElement('h3');
  rTitle.className = 'oasis-section-title';
  rTitle.textContent = `Resolved FormIDs (${records.length})`;
  wrap.appendChild(rTitle);

  const table = doc.createElement('table');
  table.className = 'oasis-table';
  const thead = doc.createElement('thead');
  const hrow = doc.createElement('tr');
  for (const col of ['FormID', 'EditorID', 'Type', 'Override Chain']) {
    const th = doc.createElement('th');
    th.textContent = col;
    hrow.appendChild(th);
  }
  thead.appendChild(hrow);
  table.appendChild(thead);

  const tbody = doc.createElement('tbody');
  for (const rec of records) {
    const tr = doc.createElement('tr');
    for (const val of [
      rec.form_id,
      rec.editor_id,
      rec.record_type,
      (rec.override_chain || []).join(' -> '),
    ]) {
      const td = doc.createElement('td');
      td.textContent = val;
      tr.appendChild(td);
    }
    tbody.appendChild(tr);
  }
  table.appendChild(tbody);
  wrap.appendChild(table);

  hostEl.appendChild(wrap);
}
