export function renderPluginInspector(hostEl, { catalog, validation, compileProgress, saveNotice, onValidateCompile }) {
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
    pill.textContent = `${saveNotice.kind === 'error' ? '⚠' : '✓'} ${saveNotice.text}`;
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
  const pTitle = doc.createElement('h3');
  pTitle.className = 'oasis-section-title';
  pTitle.textContent = `Plugin Load Order (${plugins.length} packages)`;
  wrap.appendChild(pTitle);

  const pList = doc.createElement('ul');
  pList.className = 'oasis-plugin-list';
  for (const p of plugins) {
    const li = doc.createElement('li');
    li.className = 'oasis-plugin-item';
    li.textContent = `[${p.slot_display}] ${p.id} (${p.kind}, v${p.version}) — ${p.record_count} records`;
    pList.appendChild(li);
  }
  wrap.appendChild(pList);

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
