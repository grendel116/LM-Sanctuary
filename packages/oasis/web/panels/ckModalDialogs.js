import { renderPluginInspector } from '#oasis/panels/pluginInspector.js';
import { CREATE_CATEGORIES, getFormSchema, validateFormData } from '#oasis/state/formSchemaRegistry.js';
import { formatFormIdHex, stripPluginPrefix } from '#oasis/state/oasisStore.js';
import { isPlaceableRecord } from '#oasis/state/recordTraits.js';

const OASIS_CUBE_SVG = `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="var(--primary-accent)" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="12 2 22 8.5 22 15.5 12 22 2 15.5 2 8.5 12 2"></polygon><line x1="12" y1="22" x2="12" y2="15.5"></line><polyline points="22 8.5 12 15.5 2 8.5"></polyline></svg>`;

const MODAL_TITLES = {
  plugins: 'Data — Plugins & OasisVfs Load Order',
  elements: 'Element Table',
  form_inspector: 'Base Form Properties',
  script_inspector: 'Rhai Script',
  object_scripts: 'Attached Scripts',
  character_rig: 'Humanoid Skeleton & Animation Replacer Rules',
  actor_perceive: 'Embodied Actor Telemetry (Sebile)',
  controls_map: 'Control Map (interface/controls.yaml)',
  slm_sidecar: 'Actor SLM Brain Sidecar (127.0.0.1:8082)',
  modeling_pipeline: '3D Modeling Pipeline (MCP & Terrain Studio)',
  object_create: 'New Base Object (Active Plugin)',
  object_delete: 'Delete Base Object',
};

function renderElementsTable(doc, bodyEl, elements = []) {
  const wrap = doc.createElement('section');
  wrap.className = 'oasis-panel-section';
  const info = doc.createElement('p');
  info.className = 'oasis-muted';
  info.textContent = `${elements.length} primitives registered in core.oesm/elements.yaml`;
  wrap.appendChild(info);

  const table = doc.createElement('table');
  table.className = 'oasis-grid-table';
  const thead = doc.createElement('thead');
  const hrow = doc.createElement('tr');
  for (const col of ['Symbol', 'Name', 'Category', 'Density (kg/m³)', 'Melt (°C)', 'Metallic', 'Roughness', 'Subsurface', 'Thin-Film']) {
    const th = doc.createElement('th');
    th.textContent = col;
    hrow.appendChild(th);
  }
  thead.appendChild(hrow);
  table.appendChild(thead);

  const tbody = doc.createElement('tbody');
  for (const el of elements) {
    const tr = doc.createElement('tr');
    for (const val of [
      el.symbol || '—',
      el.name || '—',
      el.category || '—',
      String(el.density_kg_m3 ?? '—'),
      String(el.melt_c ?? '—'),
      String(el.metallic ?? '—'),
      String(el.roughness ?? '—'),
      String(el.subsurface ?? '—'),
      String(el.thin_film_iridescence ?? '—'),
    ]) {
      const td = doc.createElement('td');
      td.textContent = val;
      tr.appendChild(td);
    }
    tbody.appendChild(tr);
  }
  table.appendChild(tbody);
  wrap.appendChild(table);
  bodyEl.appendChild(wrap);
}

function fallbackOasisSourcePath(rec) {
  if (rec?.winning_file) return rec.winning_file;
  if (rec?.defining_file) return rec.defining_file;
  if (rec?.winning_plugin === 'staging' && rec?.staging_file) return rec.staging_file;
  if (rec?.winning_plugin) {
    const folder = rec.winning_plugin === 'core'
      ? 'core.oesm'
      : rec.winning_plugin === 'sanctuary'
        ? 'sanctuary.oesp'
        : `${rec.winning_plugin}.oesl`;
    return `packages/oasis/plugins/${folder}`;
  }
  return '—';
}

export function renderOasisFormSurface(
  doc,
  bodyEl,
  {
    record,
    records = [],
    scripts = [],
    busy = false,
    error = '',
    onIsolateMesh,
    onPlaceInCell,
    onSaveForm,
    onRevertForm,
    onSendToProgram,
    onRenameObject,
    onInspectScript,
    onClose,
  } = {}
) {
  const rec = record || null;
  if (!rec) {
    const empty = doc.createElement('p');
    empty.className = 'oasis-muted';
    empty.textContent = 'Form not found in loaded catalog.';
    bodyEl.appendChild(empty);
    return;
  }

  const isEditable = true;
  const activePluginId = record?.active_plugin_id || 'sanctuary';
  const canRevert = rec.winning_plugin !== rec.defining_plugin && (rec.winning_plugin === activePluginId || (rec.override_chain || []).length > 1);
  const cleanData = { ...(rec.data || {}) };
  delete cleanData.kind;

  const wrap = doc.createElement('section');
  wrap.className = 'oasis-panel-section oasis-modal-stack';
  const hexFormId = formatFormIdHex(rec.form_id);
  const srcPath = fallbackOasisSourcePath(rec);
  const chainText = (rec.override_chain || []).join(' -> ') || '—';

  const header = doc.createElement('div');
  header.className = 'oasis-form-header';

  const titleRow = doc.createElement('div');
  titleRow.className = 'oasis-form-title-row';

  const idHost = doc.createElement('div');
  idHost.className = 'oasis-form-editor-id oasis-mono';
  const renderEditorId = () => {
    idHost.replaceChildren();
    const valSpan = doc.createElement('span');
    valSpan.textContent = rec.editor_id;
    idHost.appendChild(valSpan);
    if (rec.record_type !== 'Cell') {
      const editBtn = doc.createElement('button');
      editBtn.type = 'button';
      editBtn.className = 'oasis-btn oasis-btn-xs';
      editBtn.dataset.formAction = 'edit-editor-id';
      editBtn.disabled = Boolean(busy);
      editBtn.textContent = 'Edit';
      editBtn.addEventListener('click', () => {
        idHost.replaceChildren();
        const inp = doc.createElement('input');
        inp.type = 'text';
        inp.className = 'oasis-shader-input oasis-mono';
        inp.dataset.formField = 'editor-id-edit';
        inp.value = rec.editor_id;
        inp.disabled = Boolean(busy);
        const saveBtn = doc.createElement('button');
        saveBtn.type = 'button';
        saveBtn.className = 'oasis-btn oasis-btn-xs oasis-btn-accent';
        saveBtn.dataset.formAction = 'save-editor-id';
        saveBtn.disabled = Boolean(busy);
        saveBtn.textContent = 'Save';
        const cancelBtn = doc.createElement('button');
        cancelBtn.type = 'button';
        cancelBtn.className = 'oasis-btn oasis-btn-xs';
        cancelBtn.dataset.formAction = 'cancel-editor-id';
        cancelBtn.disabled = Boolean(busy);
        cancelBtn.textContent = 'Cancel';
        const submit = () => {
          const next = inp.value.trim();
          if (!next || next === rec.editor_id) {
            renderEditorId();
            return;
          }
          void onRenameObject?.(rec.editor_id, next);
        };
        saveBtn.addEventListener('click', submit);
        cancelBtn.addEventListener('click', renderEditorId);
        inp.addEventListener('keydown', (ev) => {
          if (ev.key === 'Enter') {
            ev.preventDefault();
            submit();
          } else if (ev.key === 'Escape') {
            ev.preventDefault();
            renderEditorId();
          }
        });
        idHost.append(inp, saveBtn, cancelBtn);
        inp.focus();
        inp.select?.();
      });
      idHost.appendChild(editBtn);
    }
  };
  renderEditorId();

  const pills = doc.createElement('div');
  pills.className = 'oasis-form-pills';
  for (const [text, title] of [
    [rec.record_type, 'Record Type'],
    [hexFormId, typeof rec.form_id === 'number' ? `${hexFormId} (${rec.form_id})` : hexFormId],
    [chainText, 'Override Chain'],
  ]) {
    const pill = doc.createElement('span');
    pill.className = 'oasis-form-pill';
    pill.textContent = text;
    if (title) pill.title = title;
    pills.appendChild(pill);
  }

  titleRow.append(idHost, pills);
  const srcLine = doc.createElement('div');
  srcLine.className = 'oasis-form-source oasis-mono';
  srcLine.textContent = srcPath;
  srcLine.title = srcPath;
  header.append(titleRow, srcLine);
  wrap.appendChild(header);

  const actions = doc.createElement('div');
  actions.className = 'oasis-panel-toolbar';

  if (isPlaceableRecord(rec) || rec.record_type === 'Animation') {
    const isoBtn = doc.createElement('button');
    isoBtn.type = 'button';
    isoBtn.className = 'oasis-btn oasis-btn-accent edit-btn edit-save-btn';
    isoBtn.dataset.ckAction = 'isolate-form-3d';
    isoBtn.textContent = rec.record_type === 'Animation' ? 'Edit in 3D Studio' : 'Open in 3D Preview';
    isoBtn.addEventListener('click', () => {
      onIsolateMesh?.(rec);
      onClose?.();
    });
    actions.appendChild(isoBtn);

    if (rec.record_type !== 'Animation') {
      const placeBtn = doc.createElement('button');
      placeBtn.type = 'button';
      placeBtn.className = 'oasis-btn edit-btn edit-cancel-btn';
      placeBtn.dataset.ckAction = 'place-form-cell';
      placeBtn.textContent = '+ Place in Cell';
      placeBtn.addEventListener('click', () => {
        onPlaceInCell?.(rec);
        onClose?.();
      });
      actions.appendChild(placeBtn);
    }
  }

  const localErrEl = doc.createElement('div');
  localErrEl.className = 'oasis-form-error';
  localErrEl.hidden = !error;
  localErrEl.textContent = error || '';

  const editor = doc.createElement('textarea');
  editor.className = 'oasis-code-editor';
  editor.dataset.formField = 'data-json';
  editor.spellcheck = false;
  editor.readOnly = !isEditable || Boolean(busy);
  editor.rows = 14;
  editor.value = JSON.stringify(cleanData, null, 2);

  if (isEditable) {
    const commitSave = async () => {
      let parsedData;
      try {
        parsedData = JSON.parse(editor.value);
      } catch (err) {
        localErrEl.textContent = `JSON syntax error: ${err.message}`;
        localErrEl.hidden = false;
        return;
      }
      if (!parsedData || typeof parsedData !== 'object' || Array.isArray(parsedData)) {
        localErrEl.textContent = 'Form data root must be a JSON object {...}';
        localErrEl.hidden = false;
        return;
      }
      localErrEl.hidden = true;
      try {
        await onSaveForm?.({
          editor_id: rec.editor_id,
          data: parsedData,
          disabled: Boolean(rec.disabled),
        });
      } catch (err) {
        localErrEl.textContent = err?.message || 'Failed to save form override';
        localErrEl.hidden = false;
      }
    };

    const saveBtn = doc.createElement('button');
    saveBtn.type = 'button';
    saveBtn.className = 'oasis-btn oasis-btn-accent edit-btn edit-save-btn';
    saveBtn.dataset.ckAction = 'save-form-override';
    saveBtn.disabled = Boolean(busy);
    saveBtn.title = 'Save Form edits to Active Plugin and recompile world.opak (Ctrl+S)';
    saveBtn.textContent = busy ? 'Saving…' : 'Save Form';
    saveBtn.addEventListener('click', () => void commitSave());
    actions.appendChild(saveBtn);

    if (canRevert) {
      const revBtn = doc.createElement('button');
      revBtn.type = 'button';
      revBtn.className = 'oasis-btn edit-btn edit-cancel-btn';
      revBtn.dataset.ckAction = 'revert-form-override';
      revBtn.disabled = Boolean(busy);
      revBtn.textContent = 'Revert Override';
      revBtn.addEventListener('click', () => onRevertForm?.(rec.editor_id));
      actions.appendChild(revBtn);
    }

    const progBtn = doc.createElement('button');
    progBtn.type = 'button';
    progBtn.className = 'oasis-btn edit-btn edit-cancel-btn';
    progBtn.dataset.ckAction = 'send-form-to-program';
    progBtn.textContent = 'Send to Program';
    progBtn.addEventListener('click', () => onSendToProgram?.(rec));
    actions.appendChild(progBtn);

    editor.addEventListener('keydown', (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
        e.preventDefault();
        e.stopPropagation();
        void commitSave();
      }
    });
  }

  const teachingBar = attachCodeTeachingBar(doc, {
    recordType: rec.record_type,
    textarea: editor,
    records,
    readOnly: !isEditable || Boolean(busy),
  });

  wrap.append(actions, localErrEl, teachingBar.hintEl, editor, teachingBar.helperEl);

  const attachedScripts = Array.isArray(cleanData.scripts) ? cleanData.scripts : [];
  if (attachedScripts.length > 0) {
    const scriptsRow = doc.createElement('div');
    scriptsRow.className = 'oasis-form-script-links';
    const scriptsLbl = doc.createElement('span');
    scriptsLbl.className = 'oasis-muted';
    scriptsLbl.textContent = 'Scripts';
    scriptsRow.appendChild(scriptsLbl);
    for (const att of attachedScripts) {
      if (!att?.id) continue;
      const scAsset = scripts.find((s) => s.header?.id === att.id);
      const linkBtn = doc.createElement('button');
      linkBtn.type = 'button';
      linkBtn.className = 'oasis-btn oasis-btn-xs oasis-script-link';
      linkBtn.dataset.scriptAction = 'open-script';
      linkBtn.dataset.scriptId = att.id;
      linkBtn.title = att.id;
      linkBtn.textContent = stripPluginPrefix(att.id);
      linkBtn.addEventListener('click', () => onInspectScript?.(att.id));
      scriptsRow.appendChild(linkBtn);
    }
    if (scriptsRow.children.length > 1) wrap.appendChild(scriptsRow);
  }

  bodyEl.appendChild(wrap);
}

function renderFormInspector(
  doc,
  bodyEl,
  state,
  handlers
) {
  const records = state.catalog?.records || [];
  const rec = records.find((r) => r.editor_id === state.inspectedFormId) || null;
  if (!rec) {
    const empty = doc.createElement('p');
    empty.className = 'oasis-muted';
    empty.textContent = `Form '${state.inspectedFormId || 'None'}' not found in loaded catalog.`;
    bodyEl.appendChild(empty);
    return;
  }
  const fe = state.formEditor || {};
  renderOasisFormSurface(doc, bodyEl, {
    record: rec,
    records,
    scripts: state.catalog?.scripts || [],
    busy: Boolean(fe.busy),
    error: fe.error || '',
    ...handlers,
  });
}

export function renderOasisScriptSurface(
  doc,
  bodyEl,
  { script, busy = false, error = '', onSaveScript, onSendScriptToProgram } = {}
) {
  const sc = script || null;
  if (!sc) {
    const empty = doc.createElement('p');
    empty.className = 'oasis-muted';
    empty.textContent = 'Script not found in loaded catalog.';
    bodyEl.appendChild(empty);
    return;
  }

  const h = sc.header || {};
  const wrap = doc.createElement('section');
  wrap.className = 'oasis-panel-section oasis-modal-stack';

  const header = doc.createElement('div');
  header.className = 'oasis-form-header';
  const titleRow = doc.createElement('div');
  titleRow.className = 'oasis-form-title-row';

  const titleEl = doc.createElement('div');
  titleEl.className = 'oasis-form-editor-id oasis-mono';
  titleEl.textContent = stripPluginPrefix(h.id) || 'rhai_script';

  const pills = doc.createElement('div');
  pills.className = 'oasis-form-pills';
  for (const [text, title] of [
    [sc.plugin_id || '—', 'Plugin'],
    [(h.events || []).join(', ') || 'no hooks', 'Inferred Hooks'],
  ]) {
    const pill = doc.createElement('span');
    pill.className = 'oasis-form-pill';
    pill.textContent = text;
    pill.title = title;
    pills.appendChild(pill);
  }
  titleRow.append(titleEl, pills);

  const srcLine = doc.createElement('div');
  srcLine.className = 'oasis-form-source oasis-mono';
  srcLine.textContent = `${h.id || ''} · ${sc.rel_path || '—'}`;
  header.append(titleRow, srcLine);

  const actions = doc.createElement('div');
  actions.className = 'oasis-panel-toolbar';

  const editor = doc.createElement('textarea');
  editor.className = 'oasis-code-editor';
  editor.dataset.scriptField = 'source';
  editor.spellcheck = false;
  editor.rows = 18;
  editor.readOnly = Boolean(busy);
  editor.value = (sc.source || '').replace(/\r\n/g, '\n');

  const saveBtn = doc.createElement('button');
  saveBtn.type = 'button';
  saveBtn.className = 'oasis-btn oasis-btn-accent edit-btn edit-save-btn';
  saveBtn.dataset.scriptAction = 'save-script';
  saveBtn.disabled = Boolean(busy);
  saveBtn.textContent = busy ? 'Saving & Reloading…' : 'Save & Reload';
  saveBtn.addEventListener('click', () => {
    void onSaveScript?.({ script_id: h.id, source: editor.value });
  });

  const sendBtn = doc.createElement('button');
  sendBtn.type = 'button';
  sendBtn.className = 'oasis-btn edit-btn edit-cancel-btn';
  sendBtn.dataset.scriptAction = 'send-script-to-program';
  sendBtn.textContent = 'Send to Program';
  sendBtn.addEventListener('click', () => onSendScriptToProgram?.(sc));

  actions.append(saveBtn, sendBtn);

  editor.addEventListener('keydown', (ev) => {
    if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 's') {
      ev.preventDefault();
      ev.stopPropagation();
      if (!busy) void onSaveScript?.({ script_id: h.id, source: editor.value });
    }
  });

  const errEl = doc.createElement('div');
  errEl.className = 'oasis-form-error';
  errEl.hidden = !error;
  errEl.textContent = error || '';

  wrap.append(header, actions, errEl, editor);
  bodyEl.appendChild(wrap);
}

function renderScriptInspector(doc, bodyEl, state, { onSaveScript, onSendScriptToProgram }) {
  const scripts = state.catalog?.scripts || [];
  const sc = scripts.find((s) => s.header?.id === state.inspectedScriptId) || null;
  if (!sc) {
    const empty = doc.createElement('p');
    empty.className = 'oasis-muted';
    empty.textContent = `Script '${state.inspectedScriptId || 'None'}' not found in loaded catalog.`;
    bodyEl.appendChild(empty);
    return;
  }
  const se = state.scriptEditor || {};
  renderOasisScriptSurface(doc, bodyEl, {
    script: sc,
    busy: Boolean(se.busy),
    error: se.error || '',
    onSaveScript,
    onSendScriptToProgram,
  });
}

function mergeObjectScriptsForModal(formScripts, refScripts) {
  const baseList = Array.isArray(formScripts) ? formScripts : [];
  const refList = Array.isArray(refScripts) ? refScripts : [];
  const merged = baseList.map((att, idx) => {
    const refMatch =
      (refList[idx]?.id === att?.id ? refList[idx] : null) ||
      refList.find((r) => r?.id === att?.id) ||
      null;
    return {
      id: att?.id || '',
      params: { ...(att?.params || {}), ...(refMatch?.params || {}) },
    };
  });
  for (const r of refList) {
    if (r?.id && !merged.some((m) => m.id === r.id)) {
      merged.push({ id: r.id, params: { ...(r.params || {}) } });
    }
  }
  return merged.filter((m) => Boolean(m.id));
}

function renderObjectScriptsModal(
  doc,
  bodyEl,
  state,
  { onInspectForm, onInspectScript, onSaveScript, onSendScriptToProgram }
) {
  const records = state.catalog?.records || [];
  const scripts = state.catalog?.scripts || [];
  const activeCell = records.find((r) => r.record_type === 'Cell' && r.editor_id === state.activeCellId) || null;
  const refId = state.inspectedRefId || state.selectedRefId || null;
  const placedRef = refId
    ? (activeCell?.data?.placed_refs || []).find((pr) => pr.ref_id === refId) || null
    : null;
  const formId = state.inspectedFormId || placedRef?.base || state.selectedObjectId || null;
  const rec = formId ? records.find((r) => r.editor_id === formId) || null : null;

  const wrap = doc.createElement('section');
  wrap.className = 'oasis-panel-section oasis-modal-stack';

  const header = doc.createElement('div');
  header.className = 'oasis-form-header';
  const titleRow = doc.createElement('div');
  titleRow.className = 'oasis-form-title-row';

  const idEl = doc.createElement('div');
  idEl.className = 'oasis-form-editor-id oasis-mono';
  idEl.textContent = refId ? `${refId} -> ${formId || 'Unknown'}` : (formId || 'Selected Object');

  const pills = doc.createElement('div');
  pills.className = 'oasis-form-pills';
  if (rec?.record_type) {
    const pill = doc.createElement('span');
    pill.className = 'oasis-form-pill';
    pill.textContent = rec.record_type;
    pills.appendChild(pill);
  }
  if (formId && onInspectForm) {
    const formBtn = doc.createElement('button');
    formBtn.type = 'button';
    formBtn.className = 'oasis-btn oasis-btn-xs';
    formBtn.dataset.ckAction = 'inspect-base-form';
    formBtn.textContent = 'Inspect Base Form';
    formBtn.addEventListener('click', () => onInspectForm(formId));
    pills.appendChild(formBtn);
  }
  titleRow.append(idEl, pills);
  header.appendChild(titleRow);
  wrap.appendChild(header);

  const attached = mergeObjectScriptsForModal(rec?.data?.scripts, placedRef?.scripts);
  if (attached.length === 0) {
    const empty = doc.createElement('p');
    empty.className = 'oasis-muted';
    empty.textContent = 'No scripts attached to this object.';
    wrap.appendChild(empty);
    bodyEl.appendChild(wrap);
    return;
  }

  const se = state.scriptEditor || {};
  for (const att of attached) {
    const card = doc.createElement('div');
    card.className = 'oasis-panel-section oasis-modal-stack';
    const cardHdr = doc.createElement('div');
    cardHdr.className = 'oasis-row-gap';

    const sid = doc.createElement('strong');
    sid.className = 'oasis-mono';
    sid.textContent = att.id;
    cardHdr.appendChild(sid);

    if (onInspectScript) {
      const openBtn = doc.createElement('button');
      openBtn.type = 'button';
      openBtn.className = 'oasis-btn oasis-btn-xs';
      openBtn.dataset.scriptAction = 'open-script';
      openBtn.dataset.scriptId = att.id;
      openBtn.textContent = 'Open in Script Editor';
      openBtn.addEventListener('click', () => onInspectScript(att.id));
      cardHdr.appendChild(openBtn);
    }
    card.appendChild(cardHdr);

    if (att.params && Object.keys(att.params).length > 0) {
      const paramsPre = doc.createElement('pre');
      paramsPre.className = 'oasis-code-block';
      paramsPre.textContent = JSON.stringify(att.params, null, 2);
      card.appendChild(paramsPre);
    }

    const sc = scripts.find((s) => s.header?.id === att.id) || null;
    if (sc) {
      renderOasisScriptSurface(doc, card, {
        script: sc,
        busy: Boolean(se.busy),
        error: se.error || '',
        onSaveScript,
        onSendScriptToProgram,
      });
    } else {
      const miss = doc.createElement('p');
      miss.className = 'oasis-muted';
      miss.textContent = `Script source '${att.id}' not loaded in catalog.`;
      card.appendChild(miss);
    }
    wrap.appendChild(card);
  }

  bodyEl.appendChild(wrap);
}

function attachCodeTeachingBar(doc, { recordType, textarea, records = [], readOnly = false }) {
  const schema = getFormSchema(recordType);
  const hintEl = doc.createElement('div');
  hintEl.className = 'oasis-muted';
  hintEl.dataset.schemaHint = recordType;
  hintEl.style.fontSize = '11px';
  hintEl.style.marginBlock = '4px';

  const refreshHint = () => {
    try {
      const parsed = JSON.parse(textarea.value || '{}');
      const res = validateFormData(recordType, parsed, records);
      if (!res.ok) {
        hintEl.style.color = '#f87171';
        hintEl.textContent = res.errors[0];
      } else if (res.warnings.length > 0) {
        hintEl.style.color = '#fbbf24';
        hintEl.textContent = res.warnings[0];
      } else {
        hintEl.style.color = '#86efac';
        hintEl.textContent = schema ? `Valid ${recordType} schema — ${schema.summary}` : `Valid JSON (${recordType})`;
      }
    } catch (err) {
      hintEl.style.color = '#f87171';
      hintEl.textContent = `JSON syntax: ${err.message}`;
    }
  };
  textarea.addEventListener('input', refreshHint);
  refreshHint();

  const helperEl = doc.createElement('div');
  helperEl.style.marginTop = '8px';
  if (!schema) return { hintEl, helperEl, refreshHint };

  const insertAtCursor = (snippet) => {
    const start = textarea.selectionStart ?? textarea.value.length;
    const end = textarea.selectionEnd ?? start;
    textarea.value = textarea.value.slice(0, start) + snippet + textarea.value.slice(end);
    textarea.selectionStart = textarea.selectionEnd = start + snippet.length;
    textarea.focus?.();
    refreshHint();
  };

  const refTypes = [...new Set(schema.fields.map((f) => f.refType).filter(Boolean))];
  if (!readOnly && refTypes.length > 0) {
    const refBar = doc.createElement('div');
    refBar.className = 'oasis-panel-toolbar';
    refBar.style.marginBottom = '6px';
    const refSel = doc.createElement('select');
    refSel.className = 'onboarding-input glass-select glass-select--sm oasis-shader-input';
    refSel.dataset.schemaRefPicker = recordType;
    const matching = records.filter((r) => !r.deleted && refTypes.includes(r.record_type));
    for (const r of matching) {
      const opt = doc.createElement('option');
      opt.value = r.editor_id;
      opt.textContent = `${r.editor_id} (${r.record_type})`;
      refSel.appendChild(opt);
    }
    if (matching.length === 0) {
      const opt = doc.createElement('option');
      opt.value = '';
      opt.textContent = `(No ${refTypes.join('/')} forms loaded)`;
      refSel.appendChild(opt);
    }
    const insBtn = doc.createElement('button');
    insBtn.type = 'button';
    insBtn.className = 'oasis-btn-xs';
    insBtn.textContent = 'Insert Form ID';
    insBtn.disabled = matching.length === 0;
    insBtn.addEventListener('click', () => {
      if (refSel.value) insertAtCursor(`"${refSel.value}"`);
    });
    refBar.append(refSel, insBtn);
    helperEl.appendChild(refBar);
  }

  const details = doc.createElement('details');
  const summary = doc.createElement('summary');
  summary.className = 'oasis-muted';
  summary.style.cursor = 'pointer';
  summary.textContent = `Schema Reference (${recordType} — ${schema.fields.length} fields)`;
  details.appendChild(summary);

  const list = doc.createElement('div');
  list.style.display = 'grid';
  list.style.gap = '4px';
  list.style.marginTop = '6px';
  for (const field of schema.fields) {
    const row = doc.createElement('div');
    row.style.display = 'flex';
    row.style.alignItems = 'center';
    row.style.gap = '8px';
    row.style.fontSize = '11px';
    const chip = doc.createElement('button');
    chip.type = 'button';
    chip.className = 'oasis-btn-xs oasis-mono';
    chip.textContent = field.key;
    chip.title = readOnly ? field.doc : `Insert "${field.key}" into JSON`;
    chip.disabled = readOnly;
    chip.addEventListener('click', () => {
      try {
        const parsed = JSON.parse(textarea.value || '{}');
        const leaf = field.key.split('.').pop();
        if (parsed && typeof parsed === 'object' && !(leaf in parsed) && !field.key.includes('.')) {
          const val = field.enumValues?.[0] ?? field.defaultVal ?? (field.type === 'array' ? [] : field.type === 'object' ? {} : field.type === 'boolean' ? false : field.type === 'number' ? 1.0 : '');
          parsed[leaf] = val;
          textarea.value = JSON.stringify(parsed, null, 2);
          refreshHint();
          return;
        }
      } catch {}
      insertAtCursor(`"${field.key.split('.').pop()}": `);
    });
    const meta = doc.createElement('span');
    meta.className = 'oasis-muted';
    const extra = field.enumValues ? ` [${field.enumValues.join(' | ')}]` : field.refType ? ` -> ${field.refType}` : '';
    meta.textContent = `${field.type}${extra}: ${field.doc}`;
    row.append(chip, meta);
    list.appendChild(row);
  }
  details.appendChild(list);
  helperEl.appendChild(details);
  return { hintEl, helperEl, refreshHint };
}

function renderCharacterRig(doc, bodyEl, state) {
  const wrap = doc.createElement('section');
  wrap.className = 'oasis-panel-section';
  const md = state.modalData || {};
  if (md.loading) {
    const p = doc.createElement('p');
    p.className = 'oasis-muted';
    p.textContent = 'Loading humanoid skeleton & animation rules from OasisVfs...';
    wrap.appendChild(p);
    bodyEl.appendChild(wrap);
    return;
  }
  if (md.error) {
    const p = doc.createElement('p');
    p.className = 'oasis-muted';
    p.textContent = `Error: ${md.error}`;
    wrap.appendChild(p);
  }

  const animAssets = (state.catalog?.vfs_assets || []).filter((a) => {
    const vp = String(a.virtual_path || '');
    return vp.startsWith('animations/') && vp.endsWith('.glb');
  });
  const clipHdr = doc.createElement('h4');
  clipHdr.textContent = `Animation Clips (${animAssets.length})`;
  wrap.appendChild(clipHdr);

  const ul = doc.createElement('ul');
  ul.className = 'oasis-plugin-list';
  for (const a of animAssets) {
    const li = doc.createElement('li');
    li.textContent = `${a.virtual_path} [${a.winning_plugin}]`;
    ul.appendChild(li);
  }
  wrap.appendChild(ul);

  const rigHdr = doc.createElement('h4');
  rigHdr.textContent = 'meshes/actors/humanoid/skeleton.glb';
  const rigPre = doc.createElement('pre');
  rigPre.className = 'oasis-code-block';
  rigPre.textContent = md.rigText || 'No skeleton data loaded.';

  const rulesHdr = doc.createElement('h4');
  rulesHdr.textContent = 'meshes/actors/humanoid/animations/replacer_rules.yaml';
  const rulesPre = doc.createElement('pre');
  rulesPre.className = 'oasis-code-block';
  rulesPre.textContent = md.rulesText || 'No replacer rules loaded.';

  wrap.append(rigHdr, rigPre, rulesHdr, rulesPre);
  bodyEl.appendChild(wrap);
}

function renderActorPerceive(doc, bodyEl, state) {
  const wrap = doc.createElement('section');
  wrap.className = 'oasis-panel-section';
  const md = state.modalData || {};
  if (md.loading) {
    const p = doc.createElement('p');
    p.className = 'oasis-muted';
    p.textContent = 'Querying /api/oasis/actor/perceive?actor=sebile_01...';
    wrap.appendChild(p);
  } else if (md.error) {
    const p = doc.createElement('p');
    p.className = 'oasis-muted';
    p.textContent = `Error: ${md.error}`;
    wrap.appendChild(p);
  } else {
    const pre = doc.createElement('pre');
    pre.className = 'oasis-code-block';
    pre.textContent = JSON.stringify(md.perceiveData || {}, null, 2);
    wrap.appendChild(pre);
  }
  bodyEl.appendChild(wrap);
}

function renderControlsMap(doc, bodyEl, state) {
  const wrap = doc.createElement('section');
  wrap.className = 'oasis-panel-section';
  const md = state.modalData || {};
  if (md.loading) {
    const p = doc.createElement('p');
    p.className = 'oasis-muted';
    p.textContent = 'Loading interface/controls.yaml from OasisVfs...';
    wrap.appendChild(p);
  } else if (md.error) {
    const p = doc.createElement('p');
    p.className = 'oasis-muted';
    p.textContent = `Error: ${md.error}`;
    wrap.appendChild(p);
  } else {
    const pre = doc.createElement('pre');
    pre.className = 'oasis-code-block';
    pre.textContent = md.controlsText || 'No control map loaded.';
    wrap.appendChild(pre);
  }
  bodyEl.appendChild(wrap);
}

function normalizeCreateCategory(cat) {
  if (cat === 'Furniture') return 'Object';
  if (CREATE_CATEGORIES.includes(cat)) return cat;
  if (cat === 'Actors') return 'Actor';
  if (cat === 'Audio') return 'Sound';
  if (cat === 'World') return 'Weather';
  if (cat === 'Effects') return 'Particle';
  if (cat === 'Objects') return 'Object';
  if (cat === 'Items') return 'Weapon';
  return 'Object';
}

function suggestEditorId(cat, existingRecords = [], activePluginId = 'sanctuary') {
  const used = new Set(existingRecords.map((r) => r.editor_id));
  const ns = String(activePluginId || 'sanctuary').trim() || 'sanctuary';
  const slug = String(cat || 'item')
    .replace(/([a-z0-9])([A-Z])/g, '$1_$2')
    .toLowerCase();
  for (let i = 1; i < 1000; i += 1) {
    const candidate = `${ns}:${slug}_${String(i).padStart(2, '0')}`;
    if (!used.has(candidate)) return candidate;
  }
  return `${ns}:${slug}_${Date.now().toString(36)}`;
}

const ITEM_CLASSES = new Set(['Weapon', 'Armor', 'Potion', 'Book', 'Ammo']);

const CORE_HUMANOID_ASSETS = Object.freeze({
  skeleton_path: 'meshes/actors/humanoid/skeleton.glb',
  anim_rules_path: 'meshes/actors/humanoid/animations/replacer_rules.yaml',
  body_meshes: Object.freeze({
    body: 'meshes/actors/humanoid/body_base.glb',
    head: 'meshes/actors/humanoid/heads/head_default.glb',
    eyes: 'meshes/actors/humanoid/eyes/eyes_default.glb',
  }),
  eye_part: Object.freeze({
    material_mg: { Bio: 18000, H2O: 12000 },
    surface_coat_mg: {},
    pigment_rgb: [0.42, 0.28, 0.16],
    finish_roughness: 0.05,
    diffuse_map: 'textures/actors/humanoid/eye_brown_d.png',
  }),
});

const CORE_BODY_PRESETS = Object.freeze({
  female: Object.freeze({
    height_m: 1.702,
    body_morphs: { female: 1.0 },
    body: {
      material_mg: { Bio: 44000000, Ca: 3200000, H2O: 11000000 },
      surface_coat_mg: {},
      pigment_rgb: [0.92, 0.77, 0.69],
      finish_roughness: 0.5,
    },
  }),
  male: Object.freeze({
    height_m: 1.803,
    body_morphs: {},
    body: {
      material_mg: { Bio: 52000000, Ca: 3800000, H2O: 14000000 },
      surface_coat_mg: {},
      pigment_rgb: [0.87, 0.7, 0.6],
      finish_roughness: 0.5,
    },
  }),
});

function cloneJson(val) {
  return JSON.parse(JSON.stringify(val));
}

function buildCoreActorTemplate({ sex = 'female', controller = 'reflex', defaultPosture = 'standing' } = {}) {
  const normSex = sex === 'male' ? 'male' : 'female';
  const preset = CORE_BODY_PRESETS[normSex];
  return {
    archetype: 'humanoid',
    sex: normSex,
    scale: 1.0,
    height_m: preset.height_m,
    skeleton_path: CORE_HUMANOID_ASSETS.skeleton_path,
    anim_rules_path: CORE_HUMANOID_ASSETS.anim_rules_path,
    body_morphs: cloneJson(preset.body_morphs),
    body_meshes: cloneJson(CORE_HUMANOID_ASSETS.body_meshes),
    body_parts: {
      body: cloneJson(preset.body),
      eyes: cloneJson(CORE_HUMANOID_ASSETS.eye_part),
    },
    mind: { controller, default_posture: defaultPosture, packages: [] },
    starting_outfit: [],
  };
}

export function starterTemplateFor(cat, editorId, opts = {}) {
  if (cat === 'Object') {
    return {
      mesh_archetype: 'box',
      dimensions_m: [1.0, 1.0, 1.0],
      collision_flags: 3,
      parts: {},
      scripts: [],
    };
  }
  if (cat === 'Prefab') {
    return {
      building_role: 'wall',
      collision_flags: 135,
      tile_span: [1, 1],
      mesh_archetype: 'box',
      dimensions_m: [2.0, 3.0, 0.28],
      parts: { primary: { material_mg: { AlSi: 120000000, Ca: 40000000 }, pigment_rgb: [0.38, 0.36, 0.34] } },
    };
  }
  if (cat === 'Light') {
    return {
      light_kind: { type: 'omni' },
      color_rgb: [255, 190, 120],
      lumen_fade: 12.0,
      radius_m: 7.0,
      flags: ['inverse_square', 'shadow_caster'],
    };
  }
  if (cat === 'Actor') {
    return buildCoreActorTemplate(opts);
  }
  if (cat === 'Animation') {
    return {
      clip_name: 'custom_clip_01',
      category: 'Custom',
      duration_s: 0.54,
      looping: false,
      full_body: false,
      tracks: {},
    };
  }
  if (ITEM_CLASSES.has(cat)) {
    return {
      item_class: cat,
      mesh_archetype: String(editorId || cat).split(':').pop() || 'custom_item',
      dimensions_m: [0.4, 0.4, 0.4],
      parts: { primary: { material_mg: { AlSi: 2500000 } } },
    };
  }
  return getFormSchema(cat)?.template || {};
}

function renderObjectCreate(doc, bodyEl, state, { onCreateObject, onClose }) {
  const records = state.catalog?.records || [];
  const wrap = doc.createElement('section');
  wrap.className = 'oasis-panel-section oasis-modal-stack oasis-create-modal';

  let currentCat = normalizeCreateCategory(state.createObjectCategory);

  const metaCard = doc.createElement('div');
  metaCard.className = 'oasis-form-header oasis-create-meta';

  const pluginBar = doc.createElement('div');
  pluginBar.className = 'oasis-create-meta-top';
  const pluginLabel = doc.createElement('span');
  pluginLabel.className = 'oasis-field-muted';
  pluginLabel.textContent = 'Target Plugin';
  const pluginPill = doc.createElement('span');
  pluginPill.className = 'oasis-form-pill oasis-mono';
  pluginPill.textContent = state.catalog?.active_plugin || 'sanctuary.oesp';
  pluginBar.append(pluginLabel, pluginPill);

  const metaGrid = doc.createElement('div');
  metaGrid.className = 'oasis-create-meta-grid';

  const catRow = doc.createElement('label');
  catRow.className = 'oasis-modal-field';
  const catSpan = doc.createElement('span');
  catSpan.textContent = 'Type';
  const catSel = doc.createElement('select');
  catSel.className = 'onboarding-input glass-select oasis-shader-input';
  catSel.dataset.field = 'create-category';
  for (const c of CREATE_CATEGORIES) {
    const opt = doc.createElement('option');
    opt.value = c;
    opt.textContent = c;
    opt.selected = c === currentCat;
    catSel.appendChild(opt);
  }
  catRow.append(catSpan, catSel);

  const idRow = doc.createElement('label');
  idRow.className = 'oasis-modal-field';
  const idSpan = doc.createElement('span');
  idSpan.textContent = 'Editor ID';
  const idInp = doc.createElement('input');
  idInp.type = 'text';
  idInp.className = 'oasis-shader-input oasis-mono';
  idInp.dataset.field = 'create-editor-id';
  idInp.placeholder = 'sanctuary:actor_custom';
  idInp.value = suggestEditorId(currentCat, records, state.catalog?.active_plugin_id || 'sanctuary');
  idRow.append(idSpan, idInp);

  metaGrid.append(catRow, idRow);
  metaCard.append(pluginBar, metaGrid);

  const fieldsHost = doc.createElement('div');
  fieldsHost.className = 'oasis-modal-stack';

  const errDiv = doc.createElement('div');
  errDiv.className = 'oasis-form-error';
  if (state.modalData?.error) {
    errDiv.textContent = state.modalData.error;
  } else {
    errDiv.hidden = true;
  }

  let activeCollector = () => ({ record_type: 'Item', data: {} });
  const submitCreate = () => {
    try {
      const collected = activeCollector();
      errDiv.hidden = true;
      void onCreateObject?.({
        editor_id: idInp.value.trim(),
        record_type: collected.record_type,
        data: collected.data,
      });
    } catch (err) {
      errDiv.hidden = false;
      errDiv.textContent = err.message;
    }
  };

  const renderCategoryFields = (cat) => {
    fieldsHost.replaceChildren();
    const recordType = ITEM_CLASSES.has(cat) ? 'Item' : cat;
    let actorSex = 'female';
    let actorController = 'reflex';

    const ta = doc.createElement('textarea');
    ta.className = 'oasis-code-editor';
    ta.spellcheck = false;
    const writeJson = (obj) => {
      ta.value = JSON.stringify(obj, null, 2);
      teachingBar.refreshHint();
    };
    const buildInitial = () =>
      starterTemplateFor(cat, idInp.value, { sex: actorSex, controller: actorController });
    ta.value = JSON.stringify(buildInitial(), null, 2);

    const teachingBar = attachCodeTeachingBar(doc, {
      recordType,
      textarea: ta,
      records,
      readOnly: false,
    });

    if (cat === 'Actor') {
      const actorBar = doc.createElement('div');
      actorBar.className = 'oasis-create-actor-bar';

      const segGroup = doc.createElement('div');
      segGroup.className = 'oasis-seg-group';
      segGroup.setAttribute('role', 'group');
      segGroup.setAttribute('aria-label', 'Actor Body Preset');

      const presetButtons = [];
      const syncActorPresets = () => {
        for (const btn of presetButtons) {
          const active = btn.dataset.actorPreset === actorSex;
          btn.classList.toggle('is-active', active);
          btn.setAttribute('aria-pressed', active ? 'true' : 'false');
        }
      };

      const applyActorPatch = () => {
        let cur;
        try {
          cur = JSON.parse(ta.value || '{}');
        } catch {
          cur = null;
        }
        if (!cur || typeof cur !== 'object' || Array.isArray(cur)) {
          writeJson(buildInitial());
          return;
        }
        const preset = CORE_BODY_PRESETS[actorSex];
        cur.archetype = cur.archetype || 'humanoid';
        cur.sex = actorSex;
        cur.scale = cur.scale ?? 1.0;
        cur.height_m = preset.height_m;
        cur.skeleton_path = cur.skeleton_path || CORE_HUMANOID_ASSETS.skeleton_path;
        cur.anim_rules_path = cur.anim_rules_path || CORE_HUMANOID_ASSETS.anim_rules_path;
        cur.body_morphs = cloneJson(preset.body_morphs);
        cur.body_meshes = { ...cloneJson(CORE_HUMANOID_ASSETS.body_meshes), ...(cur.body_meshes || {}) };
        cur.body_parts = {
          ...(cur.body_parts || {}),
          body: cloneJson(preset.body),
          eyes: cur.body_parts?.eyes || cloneJson(CORE_HUMANOID_ASSETS.eye_part),
        };
        cur.mind = { default_posture: 'standing', packages: [], ...(cur.mind || {}), controller: actorController };
        if (!Array.isArray(cur.starting_outfit)) cur.starting_outfit = [];
        writeJson(cur);
      };

      for (const [sexKey, label] of [
        ['female', 'Female'],
        ['male', 'Male'],
      ]) {
        const btn = doc.createElement('button');
        btn.type = 'button';
        btn.className = 'oasis-seg-btn';
        btn.dataset.actorPreset = sexKey;
        btn.textContent = label;
        btn.addEventListener('click', () => {
          actorSex = sexKey;
          syncActorPresets();
          applyActorPatch();
        });
        presetButtons.push(btn);
        segGroup.appendChild(btn);
      }
      syncActorPresets();

      const ctrlRow = doc.createElement('label');
      ctrlRow.className = 'oasis-modal-field oasis-create-inline-field';
      const ctrlSpan = doc.createElement('span');
      ctrlSpan.textContent = 'Controller';
      const ctrlSel = doc.createElement('select');
      ctrlSel.className = 'onboarding-input glass-select oasis-shader-input';
      ctrlSel.dataset.actorPreset = 'controller';
      for (const mode of ['reflex', 'program', 'player']) {
        const opt = doc.createElement('option');
        opt.value = mode;
        opt.textContent = mode;
        opt.selected = mode === actorController;
        ctrlSel.appendChild(opt);
      }
      ctrlSel.addEventListener('change', () => {
        actorController = ctrlSel.value;
        applyActorPatch();
      });
      ctrlRow.append(ctrlSpan, ctrlSel);

      actorBar.append(segGroup, ctrlRow);
      fieldsHost.appendChild(actorBar);
    }

    const jsonBar = doc.createElement('div');
    jsonBar.className = 'oasis-create-json-bar';
    const jsonLeft = doc.createElement('div');
    jsonLeft.className = 'oasis-create-json-status';
    const jsonTitle = doc.createElement('span');
    jsonTitle.className = 'oasis-field-muted';
    jsonTitle.textContent = 'Record Data (JSON)';
    jsonLeft.append(jsonTitle, teachingBar.hintEl);

    const jsonActions = doc.createElement('div');
    jsonActions.className = 'oasis-create-json-actions';
    const fmtBtn = doc.createElement('button');
    fmtBtn.type = 'button';
    fmtBtn.className = 'oasis-btn oasis-btn-xs';
    fmtBtn.textContent = 'Format';
    fmtBtn.addEventListener('click', () => {
      try {
        writeJson(JSON.parse(ta.value || '{}'));
        errDiv.hidden = true;
      } catch (err) {
        errDiv.hidden = false;
        errDiv.textContent = err.message;
      }
    });
    const resetBtn = doc.createElement('button');
    resetBtn.type = 'button';
    resetBtn.className = 'oasis-btn oasis-btn-xs';
    resetBtn.textContent = 'Reset';
    resetBtn.addEventListener('click', () => {
      errDiv.hidden = true;
      writeJson(buildInitial());
    });
    jsonActions.append(fmtBtn, resetBtn);
    jsonBar.append(jsonLeft, jsonActions);

    ta.addEventListener('keydown', (e) => {
      if ((e.ctrlKey || e.metaKey) && (e.key === 'Enter' || e.key?.toLowerCase() === 's')) {
        e.preventDefault();
        submitCreate();
      }
    });

    fieldsHost.append(jsonBar, ta, teachingBar.helperEl);
    activeCollector = () => ({
      record_type: recordType,
      data: JSON.parse(ta.value || '{}'),
    });
  };

  catSel.addEventListener('change', () => {
    currentCat = catSel.value;
    idInp.value = suggestEditorId(currentCat, records, state.catalog?.active_plugin_id || 'sanctuary');
    renderCategoryFields(currentCat);
  });
  renderCategoryFields(currentCat);

  const actions = doc.createElement('div');
  actions.className = 'oasis-modal-footer';
  const createBtn = doc.createElement('button');
  createBtn.type = 'button';
  createBtn.className = 'oasis-btn oasis-btn-accent';
  createBtn.dataset.ckAction = 'confirm-create-object';
  createBtn.textContent = 'Create Object';
  createBtn.addEventListener('click', submitCreate);

  const cancelBtn = doc.createElement('button');
  cancelBtn.type = 'button';
  cancelBtn.className = 'oasis-btn';
  cancelBtn.textContent = 'Cancel';
  cancelBtn.addEventListener('click', () => onClose?.());
  actions.append(cancelBtn, createBtn);

  wrap.append(metaCard, fieldsHost, errDiv, actions);
  bodyEl.appendChild(wrap);
}

function renderObjectDelete(doc, bodyEl, state, { onConfirmDeleteObject, onClose }) {
  const editorId = state.deleteTargetEditorId;
  const records = state.catalog?.records || [];
  const rec = records.find((r) => r.editor_id === editorId) || null;
  const wrap = doc.createElement('section');
  wrap.className = 'oasis-panel-section';

  if (!rec) {
    const p = doc.createElement('p');
    p.className = 'oasis-muted';
    p.textContent = `Object '${editorId || 'None'}' not found.`;
    wrap.appendChild(p);
    bodyEl.appendChild(wrap);
    return;
  }

  let refCount = 0;
  for (const r of records) {
    if (r.record_type !== 'Cell') continue;
    for (const pr of r.data?.placed_refs || []) {
      if (pr.base === editorId) refCount += 1;
    }
  }

  const activePluginFolder = state.catalog?.active_plugin || 'active plugin';
  const activePluginId = state.catalog?.active_plugin_id || 'sanctuary';
  const isOwnedByActive = rec.defining_plugin === activePluginId;
  const msg = doc.createElement('p');
  msg.textContent = isOwnedByActive
    ? `Delete object '${editorId}' (${rec.record_type})? This removes its YAML file from ${activePluginFolder}.`
    : `Delete master/plugin object '${editorId}' (${rec.record_type})? This writes a non-destructive deleted override into ${activePluginFolder} (original plugin untouched).`;
  wrap.appendChild(msg);

  if (refCount > 0) {
    const warn = doc.createElement('p');
    warn.className = 'oasis-muted';
    warn.textContent = `This will also remove ${refCount} placed reference(s) using '${editorId}' from cell(s) in ${activePluginFolder}.`;
    wrap.appendChild(warn);
  }

  if (state.modalData?.error) {
    const errDiv = doc.createElement('div');
    errDiv.className = 'oasis-form-error';
    errDiv.textContent = state.modalData.error;
    wrap.appendChild(errDiv);
  }

  const actions = doc.createElement('div');
  actions.className = 'oasis-panel-toolbar';
  const delBtn = doc.createElement('button');
  delBtn.type = 'button';
  delBtn.className = 'oasis-btn oasis-btn-accent';
  delBtn.dataset.ckAction = 'confirm-delete-object';
  delBtn.textContent = 'Delete Object';
  delBtn.addEventListener('click', () => void onConfirmDeleteObject?.(editorId));

  const cancelBtn = doc.createElement('button');
  cancelBtn.type = 'button';
  cancelBtn.className = 'oasis-btn';
  cancelBtn.textContent = 'Cancel';
  cancelBtn.addEventListener('click', () => onClose?.());
  actions.append(delBtn, cancelBtn);

  wrap.appendChild(actions);
  bodyEl.appendChild(wrap);
}

function renderSlmSidecar(
  doc,
  bodyEl,
  state,
  { onRefreshSlm, onStartSlm, onStopSlm, onDownloadSlm }
) {
  const wrap = doc.createElement('section');
  wrap.className = 'oasis-panel-section';
  const md = state.modalData || {};
  const st = md.slmStatus || {};

  if (md.error) {
    const errDiv = doc.createElement('div');
    errDiv.className = 'oasis-form-error';
    errDiv.textContent = md.error;
    wrap.appendChild(errDiv);
  }

  const pillRow = doc.createElement('div');
  pillRow.className = 'oasis-panel-toolbar';
  const statusPill = doc.createElement('span');
  statusPill.className = `oasis-status-pill ${st.online ? 'is-ok' : 'is-err'}`;
  statusPill.textContent = st.online
    ? `Online :${st.port || 8082} · ${st.active_model || 'SLM'} (${st.cpu_only ? 'CPU 0 MB VRAM' : 'GPU'})`
    : `Offline (:${st.port || 8082})`;
  const refreshBtn = doc.createElement('button');
  refreshBtn.type = 'button';
  refreshBtn.className = 'oasis-btn-xs';
  refreshBtn.textContent = md.loading ? 'Refreshing...' : 'Refresh';
  refreshBtn.addEventListener('click', () => void onRefreshSlm?.());
  pillRow.append(statusPill, refreshBtn);
  wrap.appendChild(pillRow);

  const models = st.available_models || [];
  const modelSel = doc.createElement('select');
  modelSel.className = 'onboarding-input glass-select oasis-shader-input';
  modelSel.dataset.field = 'slm-model-select';
  if (models.length === 0) {
    const opt = doc.createElement('option');
    opt.value = '';
    opt.textContent = 'No GGUF models in data/oasis/models/slm/ yet';
    modelSel.appendChild(opt);
  } else {
    for (const m of models) {
      const opt = doc.createElement('option');
      opt.value = m.name;
      opt.textContent = `${m.name} (${m.size_mb} MB)`;
      if (m.name === st.active_model) opt.selected = true;
      modelSel.appendChild(opt);
    }
  }

  const cpuLbl = doc.createElement('label');
  cpuLbl.className = 'oasis-check-field';
  const cpuChk = doc.createElement('input');
  cpuChk.type = 'checkbox';
  cpuChk.checked = Boolean(st.cpu_only);
  const cpuTxt = doc.createElement('span');
  cpuTxt.textContent = 'CPU-only mode (0 MB GPU VRAM)';
  cpuLbl.append(cpuChk, cpuTxt);

  const ctrlRow = doc.createElement('div');
  ctrlRow.className = 'oasis-panel-toolbar';
  ctrlRow.style.marginBlock = '10px';
  const startBtn = doc.createElement('button');
  startBtn.type = 'button';
  startBtn.className = 'oasis-btn oasis-btn-accent';
  startBtn.dataset.ckAction = 'slm-start';
  startBtn.disabled = models.length === 0 || Boolean(md.loading);
  startBtn.textContent = st.online ? 'Restart SLM Sidecar' : 'Start SLM Sidecar';
  startBtn.addEventListener('click', () =>
    void onStartSlm?.({ modelName: modelSel.value || null, cpuOnly: cpuChk.checked })
  );
  const stopBtn = doc.createElement('button');
  stopBtn.type = 'button';
  stopBtn.className = 'oasis-btn';
  stopBtn.dataset.ckAction = 'slm-stop';
  stopBtn.disabled = !st.online || Boolean(md.loading);
  stopBtn.textContent = 'Stop Sidecar';
  stopBtn.addEventListener('click', () => void onStopSlm?.());
  ctrlRow.append(modelSel, cpuLbl, startBtn, stopBtn);
  wrap.appendChild(ctrlRow);

  const dlHdr = doc.createElement('h4');
  dlHdr.textContent = 'Recommended Small Actor Models (data/oasis/models/slm/)';
  wrap.appendChild(dlHdr);

  const dlState = st.download || {};
  if (dlState.downloading) {
    const pct = dlState.bytes_total
      ? `${Math.round((dlState.bytes_done / dlState.bytes_total) * 100)}%`
      : `${Math.round((dlState.bytes_done || 0) / (1024 * 1024))} MB`;
    const p = doc.createElement('p');
    p.className = 'oasis-muted';
    p.textContent = `Downloading ${dlState.model_id}: ${pct}`;
    wrap.appendChild(p);
  } else if (dlState.error) {
    const p = doc.createElement('p');
    p.className = 'oasis-form-error';
    p.textContent = `Download error: ${dlState.error}`;
    wrap.appendChild(p);
  }

  const dlList = doc.createElement('div');
  dlList.className = 'oasis-panel-toolbar';
  for (const item of st.curated_downloads || []) {
    const already = models.some((m) => m.name === item.filename);
    const btn = doc.createElement('button');
    btn.type = 'button';
    btn.className = 'oasis-btn-xs';
    btn.disabled = already || Boolean(dlState.downloading);
    btn.textContent = already ? `${item.id} (Installed)` : `Download ${item.label}`;
    btn.addEventListener('click', () => void onDownloadSlm?.(item.id));
    dlList.appendChild(btn);
  }
  wrap.appendChild(dlList);
  bodyEl.appendChild(wrap);
}

function renderModelingPipelineModal(
  doc,
  bodyEl,
  state,
  { onRefreshModeling, onStartModeling, onStopModeling, onImportCellGlb }
) {
  const md = state.modalData || {};
  const status = md.modelingStatus || {};
  const services = status.services || {};
  const wrap = doc.createElement('section');
  wrap.className = 'oasis-panel-section';

  if (md.error) {
    const errEl = doc.createElement('div');
    errEl.className = 'oasis-form-error';
    errEl.textContent = md.error;
    wrap.appendChild(errEl);
  }

  const hdr = doc.createElement('div');
  hdr.className = 'oasis-row-gap';
  const dccInfo = doc.createElement('span');
  dccInfo.className = 'oasis-muted oasis-mono';
  dccInfo.textContent = status.dcc_ready ? `Blender: ${status.dcc_exe_path}` : 'Blender not detected';
  const refreshBtn = doc.createElement('button');
  refreshBtn.type = 'button';
  refreshBtn.className = 'oasis-btn-xs';
  refreshBtn.textContent = md.loading ? 'Refreshing...' : 'Refresh';
  refreshBtn.addEventListener('click', () => onRefreshModeling?.());
  hdr.append(dccInfo, refreshBtn);
  wrap.appendChild(hdr);

  const labels = {
    blender_mcp: 'Blender Lab MCP (:9191)',
    terrain_studio: 'Terrain Studio Offline (:5179)',
  };

  const list = doc.createElement('div');
  list.className = 'oasis-form-stack';
  for (const [key, title] of Object.entries(labels)) {
    const svc = services[key] || {};
    const row = doc.createElement('div');
    row.className = 'oasis-row-gap';
    const nameEl = doc.createElement('span');
    nameEl.textContent = `${title} — ${svc.reachable ? 'ONLINE' : svc.installed ? 'Ready (Stopped)' : 'Not Installed'}`;
    row.appendChild(nameEl);

    const startBtn = doc.createElement('button');
    startBtn.type = 'button';
    startBtn.className = 'oasis-btn-xs';
    startBtn.textContent = key === 'blender_mcp' ? 'Start + Blender' : 'Start';
    startBtn.addEventListener('click', () => onStartModeling?.(key, key === 'blender_mcp'));

    const stopBtn = doc.createElement('button');
    stopBtn.type = 'button';
    stopBtn.className = 'oasis-btn-xs';
    stopBtn.textContent = 'Stop';
    stopBtn.addEventListener('click', () => onStopModeling?.(key));

    row.append(startBtn, stopBtn);
    list.appendChild(row);
  }
  wrap.appendChild(list);

  const sep = doc.createElement('hr');
  wrap.appendChild(sep);

  const activeNs = state.catalog?.active_plugin_id || 'sanctuary';
  const activeFolder = state.catalog?.active_plugin || 'sanctuary.oesp';
  const importTitle = doc.createElement('h4');
  importTitle.textContent = `Import Room / Outdoor Cell (.glb -> ${activeFolder})`;
  wrap.appendChild(importTitle);

  const form = doc.createElement('div');
  form.className = 'oasis-form-stack';

  const idInput = doc.createElement('input');
  idInput.type = 'text';
  idInput.placeholder = `${activeNs}:cell_study_room`;
  idInput.value = `${activeNs}:cell_custom_room`;

  const nameInput = doc.createElement('input');
  nameInput.type = 'text';
  nameInput.placeholder = 'Display Name (e.g. Study Room)';

  const kindSel = doc.createElement('select');
  kindSel.className = 'onboarding-input glass-select';
  for (const [val, txt] of [
    ['true', 'Interior Room (Blender MCP)'],
    ['false', 'Outdoor Landscape (Terrain Studio)'],
  ]) {
    const opt = doc.createElement('option');
    opt.value = val;
    opt.textContent = txt;
    kindSel.appendChild(opt);
  }

  const fileInput = doc.createElement('input');
  fileInput.type = 'file';
  fileInput.accept = '.glb';

  const submitBtn = doc.createElement('button');
  submitBtn.type = 'button';
  submitBtn.className = 'oasis-btn-xs';
  submitBtn.textContent = 'Import & Compile Cell GLB';
  submitBtn.addEventListener('click', async () => {
    const file = fileInput.files?.[0];
    if (!file) return;
    const buf = await file.arrayBuffer();
    const bytes = new Uint8Array(buf);
    let bin = '';
    for (let i = 0; i < bytes.length; i += 1) bin += String.fromCharCode(bytes[i]);
    const glbBase64 = globalThis.btoa(bin);
    onImportCellGlb?.({
      cellEditorId: idInput.value.trim(),
      displayName: nameInput.value.trim(),
      interior: kindSel.value === 'true',
      glbBase64,
    });
  });

  form.append(idInput, nameInput, kindSel, fileInput, submitBtn);
  wrap.appendChild(form);
  bodyEl.appendChild(wrap);
}

export function syncCkModalDialog(
  dialogEl,
  {
    state,
    onClose,
    onValidateCompile,
    onMutatePlugin,
    onIsolateMesh,
    onPlaceInCell,
    onSaveForm,
    onRevertForm,
    onSendToProgram,
    onInspectForm,
    onInspectScript,
    onSaveScript,
    onSendScriptToProgram,
    onCreateObject,
    onConfirmDeleteObject,
    onRenameObject,
    onRefreshSlm,
    onStartSlm,
    onStopSlm,
    onDownloadSlm,
    onRefreshModeling,
    onStartModeling,
    onStopModeling,
    onImportCellGlb,
  }
) {
  const doc = globalThis.document;
  const active = state.activeModal;

  if (!active) {
    dialogEl.replaceChildren();
    if (dialogEl.open) dialogEl.close();
    return;
  }

  dialogEl.replaceChildren();

  const card = doc.createElement('div');
  card.className = 'modal-card oasis-modal-card';

  const closeBtn = doc.createElement('button');
  closeBtn.type = 'button';
  closeBtn.className = 'close-modal-btn';
  closeBtn.dataset.ckAction = 'close-modal';
  closeBtn.setAttribute('aria-label', 'Close');
  closeBtn.textContent = '×';
  closeBtn.addEventListener('click', () => onClose?.());
  card.appendChild(closeBtn);

  const heading = doc.createElement('h3');
  heading.className = 'classic-modal-title';
  const iconWrap = doc.createElement('span');
  iconWrap.className = 'archive-svg-icon';
  iconWrap.setAttribute('aria-hidden', 'true');
  iconWrap.innerHTML = OASIS_CUBE_SVG;
  const titleText = doc.createElement('span');
  titleText.textContent = MODAL_TITLES[active] || 'Inspector';
  heading.append(iconWrap, titleText);
  card.appendChild(heading);

  const body = doc.createElement('div');
  body.className = 'classic-modal-scroll-body oasis-modal-body';

  if (active === 'plugins') {
    renderPluginInspector(body, {
      catalog: state.catalog,
      validation: state.validation,
      compileProgress: state.compileProgress,
      saveNotice: state.saveNotice,
      onValidateCompile,
      onMutatePlugin,
    });
  } else if (active === 'elements') {
    renderElementsTable(doc, body, state.catalog?.elements || []);
  } else if (active === 'form_inspector') {
    renderFormInspector(doc, body, state, {
      onIsolateMesh,
      onPlaceInCell,
      onSaveForm,
      onRevertForm,
      onSendToProgram,
      onRenameObject,
      onInspectScript,
      onClose,
    });
  } else if (active === 'script_inspector') {
    renderScriptInspector(doc, body, state, {
      onSaveScript,
      onSendScriptToProgram,
    });
  } else if (active === 'object_scripts') {
    renderObjectScriptsModal(doc, body, state, {
      onInspectForm,
      onInspectScript,
      onSaveScript,
      onSendScriptToProgram,
    });
  } else if (active === 'character_rig') {
    renderCharacterRig(doc, body, state);
  } else if (active === 'actor_perceive') {
    renderActorPerceive(doc, body, state);
  } else if (active === 'controls_map') {
    renderControlsMap(doc, body, state);
  } else if (active === 'slm_sidecar') {
    renderSlmSidecar(doc, body, state, { onRefreshSlm, onStartSlm, onStopSlm, onDownloadSlm });
  } else if (active === 'modeling_pipeline') {
    renderModelingPipelineModal(doc, body, state, {
      onRefreshModeling,
      onStartModeling,
      onStopModeling,
      onImportCellGlb,
    });
  } else if (active === 'object_create') {
    renderObjectCreate(doc, body, state, { onCreateObject, onClose });
  } else if (active === 'object_delete') {
    renderObjectDelete(doc, body, state, { onConfirmDeleteObject, onClose });
  }

  card.appendChild(body);
  dialogEl.appendChild(card);
  if (!dialogEl.open) {
    dialogEl.showModal();
  }
}
