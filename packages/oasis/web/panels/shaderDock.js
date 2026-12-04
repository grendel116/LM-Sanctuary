export function renderShaderDock(
  hostEl,
  { shaderFeatures = [], searchQuery = '', abBypass = false, onSearch, onToggleBypass, onSaveSparse }
) {
  const doc = globalThis.document;
  hostEl.replaceChildren();

  const dock = doc.createElement('aside');
  dock.className = 'oasis-shader-dock';
  dock.setAttribute('aria-label', 'Shaders Dock');

  const header = doc.createElement('div');
  header.className = 'oasis-shader-dock-header';
  const title = doc.createElement('strong');
  title.textContent = 'Shaders Dock';

  const bypassBtn = doc.createElement('button');
  bypassBtn.type = 'button';
  bypassBtn.className = abBypass ? 'oasis-btn is-active' : 'oasis-btn';
  bypassBtn.textContent = abBypass ? 'A/B Bypass: ON (Num *)' : 'A/B Bypass: OFF (Num *)';
  bypassBtn.addEventListener('click', () => onToggleBypass?.());
  header.append(title, bypassBtn);
  dock.appendChild(header);

  const searchInput = doc.createElement('input');
  searchInput.type = 'search';
  searchInput.className = 'oasis-shader-search';
  searchInput.placeholder = 'Search settings (Ctrl+F): e.g. droop, bloom, fog...';
  searchInput.value = searchQuery;
  searchInput.addEventListener('input', (e) => onSearch?.(e.target.value));
  dock.appendChild(searchInput);

  const q = String(searchQuery || '').trim().toLowerCase();
  const list = doc.createElement('div');
  list.className = 'oasis-shader-feature-list';

  for (const feat of shaderFeatures) {
    const entries = Object.entries(feat.settings || {});
    const matchesFeat = !q || feat.feature.toLowerCase().includes(q);
    const matchingEntries = q
      ? entries.filter(([k]) => k.toLowerCase().includes(q) || matchesFeat)
      : entries;

    if (q && !matchesFeat && matchingEntries.length === 0) {
      continue;
    }

    const details = doc.createElement('details');
    details.className = 'oasis-shader-feature';
    details.open = true;

    const summary = doc.createElement('summary');
    summary.className = 'oasis-shader-summary';
    summary.textContent = `${feat.feature} (${feat.enabled ? 'ON' : 'OFF'})`;
    details.appendChild(summary);

    const body = doc.createElement('div');
    body.className = 'oasis-shader-body';

    const toggleLabel = doc.createElement('label');
    toggleLabel.className = 'oasis-shader-row';
    const chk = doc.createElement('input');
    chk.type = 'checkbox';
    chk.checked = Boolean(feat.enabled);
    const span = doc.createElement('span');
    span.textContent = 'Enabled';
    toggleLabel.append(chk, span);
    body.appendChild(toggleLabel);

    const draftSettings = { ...(feat.settings || {}) };
    for (const [key, val] of matchingEntries) {
      const row = doc.createElement('label');
      row.className = 'oasis-shader-row';
      const keySpan = doc.createElement('span');
      keySpan.textContent = key;

      if (typeof val === 'number') {
        const numInput = doc.createElement('input');
        numInput.type = 'number';
        numInput.step = '0.05';
        numInput.value = String(val);
        numInput.className = 'oasis-shader-input';
        numInput.addEventListener('change', () => {
          const parsed = Number(numInput.value);
          if (Number.isFinite(parsed)) draftSettings[key] = parsed;
        });
        row.append(keySpan, numInput);
      } else {
        const txt = doc.createElement('span');
        txt.className = 'oasis-muted';
        txt.textContent = String(val);
        row.append(keySpan, txt);
      }
      body.appendChild(row);
    }

    const saveBtn = doc.createElement('button');
    saveBtn.type = 'button';
    saveBtn.className = 'oasis-btn';
    saveBtn.textContent = 'Save Sparse Override (Ctrl+S)';
    saveBtn.addEventListener('click', () => onSaveSparse?.(feat.feature, chk.checked, draftSettings));
    body.appendChild(saveBtn);

    details.appendChild(body);
    list.appendChild(details);
  }

  dock.appendChild(list);
  hostEl.appendChild(dock);
}
