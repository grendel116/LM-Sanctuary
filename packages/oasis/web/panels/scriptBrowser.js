export function renderScriptBrowser(
  hostEl,
  {
    scripts = [],
    selectedScriptId = null,
    searchQuery = '',
    scriptEditor = {},
    onSearch,
    onSelectScript,
    onCreateScript,
    onSaveScript,
    onSendScriptToProgram,
  }
) {
  const doc = globalThis.document;
  hostEl.replaceChildren();

  const wrap = doc.createElement('aside');
  wrap.className = 'oasis-shader-dock oasis-script-browser';
  wrap.setAttribute('aria-label', 'Scripts Browser');

  const controls = doc.createElement('div');
  controls.className = 'oasis-obj-filter-bar';

  const searchInput = doc.createElement('input');
  searchInput.type = 'search';
  searchInput.className = 'oasis-shader-search';
  searchInput.placeholder = 'Filter scripts or hooks (on_interact, on_cast)...';
  searchInput.value = searchQuery;
  searchInput.addEventListener('input', (e) => onSearch?.(e.target.value));

  const newNameInput = doc.createElement('input');
  newNameInput.type = 'text';
  newNameInput.className = 'oasis-shader-input oasis-mono';
  newNameInput.placeholder = 'new_script';
  newNameInput.dataset.scriptField = 'new-name';
  newNameInput.hidden = true;

  const newBtn = doc.createElement('button');
  newBtn.type = 'button';
  newBtn.className = 'oasis-btn-xs oasis-btn-accent';
  newBtn.dataset.ckAction = 'new-script';
  newBtn.textContent = '+ New';
  newBtn.addEventListener('click', () => {
    if (newNameInput.hidden) {
      newNameInput.hidden = false;
      newNameInput.focus?.();
      return;
    }
    const name = newNameInput.value.trim();
    if (name) {
      void onCreateScript?.(name);
    }
  });
  newNameInput.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') {
      ev.preventDefault();
      const name = newNameInput.value.trim();
      if (name) void onCreateScript?.(name);
    } else if (ev.key === 'Escape') {
      newNameInput.hidden = true;
    }
  });

  controls.append(searchInput, newNameInput, newBtn);
  wrap.appendChild(controls);

  const q = String(searchQuery || '').trim().toLowerCase();
  const filtered = scripts.filter((sc) => {
    const hdr = sc.header || {};
    if (!q) return true;
    const hay = `${hdr.id || ''} ${hdr.display_name || ''} ${(hdr.events || []).join(' ')} ${sc.rel_path || ''}`.toLowerCase();
    return hay.includes(q);
  });

  const list = doc.createElement('div');
  list.className = 'oasis-script-list';

  for (const sc of filtered) {
    const hdr = sc.header || {};
    const scId = hdr.id || '';
    const row = doc.createElement('button');
    row.type = 'button';
    row.className = selectedScriptId === scId ? 'oasis-object-item oasis-script-item is-selected' : 'oasis-object-item oasis-script-item';
    row.dataset.scriptId = scId;
    row.addEventListener('click', () => onSelectScript?.(sc));

    const idSpan = doc.createElement('span');
    idSpan.className = 'oasis-mono';
    idSpan.textContent = scId;
    if (hdr.display_name) idSpan.title = hdr.display_name;

    const hooksSpan = doc.createElement('span');
    hooksSpan.className = 'oasis-muted oasis-mono';
    hooksSpan.textContent = (hdr.events || []).join(', ') || '—';

    row.append(idSpan, hooksSpan);
    list.appendChild(row);
  }
  wrap.appendChild(list);

  const activeScript =
    filtered.find((s) => s.header?.id === selectedScriptId) ||
    scripts.find((s) => s.header?.id === selectedScriptId) ||
    filtered[0] ||
    null;

  if (!activeScript) {
    const empty = doc.createElement('p');
    empty.className = 'oasis-muted';
    empty.textContent = scripts.length === 0 ? 'No scripts loaded.' : 'No matching scripts.';
    wrap.appendChild(empty);
    hostEl.appendChild(wrap);
    return;
  }

  const h = activeScript.header || {};
  const editorSec = doc.createElement('section');
  editorSec.className = 'oasis-panel-section oasis-modal-stack';

  const header = doc.createElement('div');
  header.className = 'oasis-form-header';
  const titleRow = doc.createElement('div');
  titleRow.className = 'oasis-form-title-row';

  const titleEl = doc.createElement('div');
  titleEl.className = 'oasis-form-editor-id';
  titleEl.textContent = h.display_name || h.id || 'Rhai Script';

  const pluginPill = doc.createElement('span');
  pluginPill.className = 'oasis-form-pill';
  pluginPill.textContent = activeScript.plugin_id || '—';
  titleRow.append(titleEl, pluginPill);

  const srcLine = doc.createElement('div');
  srcLine.className = 'oasis-form-source oasis-mono';
  srcLine.textContent = `${h.id || ''} · ${activeScript.rel_path || '—'}`;
  header.append(titleRow, srcLine);
  editorSec.appendChild(header);

  const editor = doc.createElement('textarea');
  editor.className = 'oasis-code-editor';
  editor.dataset.scriptField = 'source';
  editor.spellcheck = false;
  editor.rows = 18;
  editor.readOnly = Boolean(scriptEditor.busy);
  editor.value = (activeScript.source || '').replace(/\r\n/g, '\n');

  const actions = doc.createElement('div');
  actions.className = 'oasis-panel-toolbar';

  const saveBtn = doc.createElement('button');
  saveBtn.type = 'button';
  saveBtn.className = 'oasis-btn oasis-btn-accent';
  saveBtn.dataset.scriptAction = 'save-script';
  saveBtn.disabled = Boolean(scriptEditor.busy);
  saveBtn.textContent = scriptEditor.busy ? 'Saving & Reloading…' : 'Save & Reload';
  saveBtn.addEventListener('click', () => {
    void onSaveScript?.({ script_id: h.id, source: editor.value });
  });

  const sendBtn = doc.createElement('button');
  sendBtn.type = 'button';
  sendBtn.className = 'oasis-btn';
  sendBtn.dataset.scriptAction = 'send-script-to-program';
  sendBtn.textContent = 'Send to Program';
  sendBtn.addEventListener('click', () => onSendScriptToProgram?.(activeScript));

  actions.append(saveBtn, sendBtn);

  editor.addEventListener('keydown', (ev) => {
    if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 's') {
      ev.preventDefault();
      if (!scriptEditor.busy) void onSaveScript?.({ script_id: h.id, source: editor.value });
    }
  });

  const errEl = doc.createElement('div');
  errEl.className = 'oasis-form-error';
  errEl.hidden = !scriptEditor.error;
  errEl.textContent = scriptEditor.error || '';

  editorSec.append(actions, errEl, editor);
  wrap.appendChild(editorSec);
  hostEl.appendChild(wrap);
}
