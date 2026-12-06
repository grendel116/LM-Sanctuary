import { renderPluginInspector } from '#oasis/panels/pluginInspector.js';
import { renderPoolMonitor } from '#oasis/panels/poolMonitor.js';
import { CREATE_CATEGORIES, getFormSchema, validateFormData } from '#oasis/state/formSchemaRegistry.js';
import { formatFormIdHex } from '#oasis/state/oasisStore.js';
import { isPlaceableRecord } from '#oasis/state/recordTraits.js';

const MODAL_TITLES = {
  plugins: 'Data — Plugins & OasisVfs Load Order',
  pools: 'Resource Pools (Exact Milligram Conservation)',
  elements: 'Element Table (Genre-Agnostic Primitives)',
  form_inspector: 'Base Form Properties',
  script_inspector: 'Rhai Script',
  character_rig: 'Humanoid Skeleton & Animation Replacer Rules',
  actor_perceive: 'Embodied Actor Telemetry (Sebile)',
  controls_map: 'Control Map (interface/controls.yaml)',
  slm_sidecar: 'Actor SLM Brain Sidecar (127.0.0.1:8082)',
  modeling_pipeline: '3D Modeling Pipeline (MCP, Terrain Studio & TRELLIS)',
  object_create: 'New Base Object (staging.oesl)',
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
  for (const col of ['Symbol', 'Name', 'Category', 'Density (kg/m³)', 'Melt (K)', 'Metallic', 'Roughness']) {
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
      String(el.melting_point_k ?? '—'),
      String(el.metallic ?? '—'),
      String(el.roughness ?? '—'),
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

function renderFormInspector(
  doc,
  bodyEl,
  state,
  { onIsolateMesh, onPlaceInCell, onSaveForm, onRevertForm, onSendToProgram, onRenameObject, onInspectScript, onClose }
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
  const isEditable = rec.record_type !== 'ResourcePoolDef';
  const canRevert = rec.winning_plugin === 'staging' && rec.defining_plugin !== 'staging';
  const cleanData = { ...(rec.data || {}) };
  delete cleanData.kind;

  const wrap = doc.createElement('section');
  wrap.className = 'oasis-panel-section oasis-modal-stack';
  const hexFormId = formatFormIdHex(rec.form_id);
  const srcPath = rec.winning_file || rec.defining_file || '—';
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
    if (rec.record_type !== 'ResourcePoolDef' && rec.record_type !== 'Cell') {
      const editBtn = doc.createElement('button');
      editBtn.type = 'button';
      editBtn.className = 'oasis-btn oasis-btn-xs';
      editBtn.dataset.formAction = 'edit-editor-id';
      editBtn.disabled = Boolean(fe.busy);
      editBtn.textContent = 'Edit';
      editBtn.addEventListener('click', () => {
        idHost.replaceChildren();
        const inp = doc.createElement('input');
        inp.type = 'text';
        inp.className = 'oasis-shader-input oasis-mono';
        inp.dataset.formField = 'editor-id-edit';
        inp.value = rec.editor_id;
        inp.disabled = Boolean(fe.busy);
        const saveBtn = doc.createElement('button');
        saveBtn.type = 'button';
        saveBtn.className = 'oasis-btn oasis-btn-xs oasis-btn-accent';
        saveBtn.dataset.formAction = 'save-editor-id';
        saveBtn.disabled = Boolean(fe.busy);
        saveBtn.textContent = 'Save';
        const cancelBtn = doc.createElement('button');
        cancelBtn.type = 'button';
        cancelBtn.className = 'oasis-btn oasis-btn-xs';
        cancelBtn.dataset.formAction = 'cancel-editor-id';
        cancelBtn.disabled = Boolean(fe.busy);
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
    isoBtn.className = 'oasis-btn oasis-btn-accent';
    isoBtn.dataset.ckAction = 'isolate-form-3d';
    isoBtn.textContent = rec.record_type === 'Animation' ? 'Edit in 3D Studio' : '3D View';
    isoBtn.addEventListener('click', () => {
      onIsolateMesh?.(rec);
      onClose?.();
    });
    actions.appendChild(isoBtn);

    if (rec.record_type !== 'Animation') {
      const placeBtn = doc.createElement('button');
      placeBtn.type = 'button';
      placeBtn.className = 'oasis-btn';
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
  localErrEl.hidden = !fe.error;
  localErrEl.textContent = fe.error || '';

  const editor = doc.createElement('textarea');
  editor.className = 'oasis-code-editor';
  editor.dataset.formField = 'data-json';
  editor.spellcheck = false;
  editor.readOnly = !isEditable || Boolean(fe.busy);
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
          keywords: rec.keywords || [],
          disabled: Boolean(rec.disabled),
        });
      } catch (err) {
        localErrEl.textContent = err?.message || 'Failed to save form override';
        localErrEl.hidden = false;
      }
    };

    const saveBtn = doc.createElement('button');
    saveBtn.type = 'button';
    saveBtn.className = 'oasis-btn oasis-btn-accent';
    saveBtn.dataset.ckAction = 'save-form-override';
    saveBtn.disabled = Boolean(fe.busy);
    saveBtn.title = 'Save manual Form edits to staging.oesl and recompile world.opak (Ctrl+S)';
    saveBtn.textContent = fe.busy ? 'Saving…' : 'Save Form';
    saveBtn.addEventListener('click', () => void commitSave());
    actions.appendChild(saveBtn);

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
    readOnly: !isEditable || Boolean(fe.busy),
  });

  wrap.append(actions, localErrEl, teachingBar.hintEl, editor, teachingBar.helperEl);

  const scriptCatalog = state.catalog?.scripts || [];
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
      const scAsset = scriptCatalog.find((s) => s.header?.id === att.id);
      const linkBtn = doc.createElement('button');
      linkBtn.type = 'button';
      linkBtn.className = 'oasis-btn oasis-btn-xs oasis-script-link';
      linkBtn.dataset.scriptAction = 'open-script';
      linkBtn.dataset.scriptId = att.id;
      linkBtn.title = att.id;
      linkBtn.textContent = scAsset?.header?.display_name || att.id;
      linkBtn.addEventListener('click', () => onInspectScript?.(att.id));
      scriptsRow.appendChild(linkBtn);
    }
    if (scriptsRow.children.length > 1) wrap.appendChild(scriptsRow);
  }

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

  const h = sc.header || {};
  const se = state.scriptEditor || {};
  const wrap = doc.createElement('section');
  wrap.className = 'oasis-panel-section oasis-modal-stack';

  const header = doc.createElement('div');
  header.className = 'oasis-form-header';
  const titleRow = doc.createElement('div');
  titleRow.className = 'oasis-form-title-row';

  const titleEl = doc.createElement('div');
  titleEl.className = 'oasis-form-editor-id';
  titleEl.textContent = h.display_name || h.id || 'Rhai Script';

  const pills = doc.createElement('div');
  pills.className = 'oasis-form-pills';
  const pluginPill = doc.createElement('span');
  pluginPill.className = 'oasis-form-pill';
  pluginPill.textContent = sc.plugin_id || '—';
  pluginPill.title = 'Plugin';
  pills.appendChild(pluginPill);
  titleRow.append(titleEl, pills);

  const srcLine = doc.createElement('div');
  srcLine.className = 'oasis-form-source oasis-mono';
  srcLine.textContent = sc.rel_path || '—';
  srcLine.title = sc.rel_path || '';
  header.append(titleRow, srcLine);
  wrap.appendChild(header);

  const actions = doc.createElement('div');
  actions.className = 'oasis-panel-toolbar';

  const editor = doc.createElement('textarea');
  editor.className = 'oasis-code-editor';
  editor.dataset.scriptField = 'source';
  editor.spellcheck = false;
  editor.rows = 22;
  editor.readOnly = Boolean(se.busy);
  editor.value = (sc.source || '').replace(/\r\n/g, '\n');

  const saveBtn = doc.createElement('button');
  saveBtn.type = 'button';
  saveBtn.className = 'oasis-btn oasis-btn-accent';
  saveBtn.dataset.scriptAction = 'save-script';
  saveBtn.disabled = Boolean(se.busy);
  saveBtn.textContent = se.busy ? 'Saving & Reloading…' : 'Save & Reload';
  saveBtn.addEventListener('click', () => {
    void onSaveScript?.({ script_id: h.id, source: editor.value });
  });

  const sendBtn = doc.createElement('button');
  sendBtn.type = 'button';
  sendBtn.className = 'oasis-btn';
  sendBtn.dataset.scriptAction = 'send-script-to-program';
  sendBtn.textContent = 'Send to Program';
  sendBtn.addEventListener('click', () => onSendScriptToProgram?.(sc));

  actions.append(saveBtn, sendBtn);

  editor.addEventListener('keydown', (ev) => {
    if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 's') {
      ev.preventDefault();
      if (!se.busy) void onSaveScript?.({ script_id: h.id, source: editor.value });
    }
  });

  const errEl = doc.createElement('div');
  errEl.className = 'oasis-form-error';
  errEl.hidden = !se.error;
  errEl.textContent = se.error || '';

  wrap.append(actions, errEl, editor);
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
    refSel.className = 'oasis-shader-input';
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

  const animAssets = (state.catalog?.vfs_assets || []).filter((a) =>
    String(a.virtual_path || '').includes('.anim.yaml')
  );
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
  rigHdr.textContent = 'meshes/actors/humanoid/skeleton.yaml';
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
  if (cat === 'BuildingPiece') return 'Architecture';
  if (cat === 'Furniture') return 'Object';
  if (CREATE_CATEGORIES.includes(cat)) return cat;
  if (cat === 'Actors') return 'Actor';
  if (cat === 'Magic') return 'Spell';
  if (cat === 'Audio') return 'SoundEffect';
  if (cat === 'WorldData') return 'WeatherProfile';
  if (cat === 'SpecialEffect') return 'ParticleEmitter';
  if (cat === 'WorldSystems') return 'Keyword';
  if (cat === 'Items') return 'Weapon';
  return 'Object';
}

function suggestEditorId(cat, existingRecords = []) {
  const used = new Set(existingRecords.map((r) => r.editor_id));
  const slug = String(cat || 'item')
    .replace(/([a-z0-9])([A-Z])/g, '$1_$2')
    .toLowerCase();
  for (let i = 1; i < 1000; i += 1) {
    const candidate = `staging:${slug}_${String(i).padStart(2, '0')}`;
    if (!used.has(candidate)) return candidate;
  }
  return `staging:${slug}_${Date.now().toString(36)}`;
}

function renderObjectCreate(doc, bodyEl, state, { onCreateObject, onClose }) {
  const records = state.catalog?.records || [];
  const elements = state.catalog?.elements || [];
  const glbAssets = (state.catalog?.vfs_assets || []).filter((a) =>
    String(a.virtual_path || '').toLowerCase().endsWith('.glb')
  );

  const wrap = doc.createElement('section');
  wrap.className = 'oasis-panel-section';

  let currentCat = normalizeCreateCategory(state.createObjectCategory);

  const catRow = doc.createElement('label');
  catRow.className = 'oasis-ref-field';
  const catSpan = doc.createElement('span');
  catSpan.textContent = 'Type / Category';
  const catSel = doc.createElement('select');
  catSel.className = 'oasis-shader-input';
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
  idRow.className = 'oasis-ref-field';
  const idSpan = doc.createElement('span');
  idSpan.textContent = 'Editor ID';
  const idInp = doc.createElement('input');
  idInp.type = 'text';
  idInp.className = 'oasis-shader-input oasis-mono';
  idInp.dataset.field = 'create-editor-id';
  idInp.value = suggestEditorId(currentCat, records);
  idRow.append(idSpan, idInp);

  const fieldsHost = doc.createElement('div');
  fieldsHost.className = 'oasis-ref-grid';
  fieldsHost.style.marginBlock = '10px';

  let activeCollector = () => ({ record_type: 'Item', data: {} });

  const renderCategoryFields = (cat) => {
    fieldsHost.replaceChildren();
    const mkField = (labelText, el) => {
      const lbl = doc.createElement('label');
      lbl.className = 'oasis-ref-field';
      const sp = doc.createElement('span');
      sp.textContent = labelText;
      lbl.append(sp, el);
      fieldsHost.appendChild(lbl);
      return el;
    };

    if (cat === 'Light') {
      const nameInp = doc.createElement('input');
      nameInp.type = 'text';
      nameInp.className = 'oasis-shader-input';
      nameInp.value = 'Staged Light';
      mkField('Display Name', nameInp);

      const kindSel = doc.createElement('select');
      kindSel.className = 'oasis-shader-input';
      for (const k of ['omni', 'spot']) {
        const o = doc.createElement('option');
        o.value = k;
        o.textContent = k;
        kindSel.appendChild(o);
      }
      mkField('Light Kind', kindSel);

      const colInp = doc.createElement('input');
      colInp.type = 'text';
      colInp.className = 'oasis-shader-input';
      colInp.value = '255, 190, 120';
      mkField('Color RGB (0-255)', colInp);

      const lumInp = doc.createElement('input');
      lumInp.type = 'number';
      lumInp.step = '0.5';
      lumInp.className = 'oasis-shader-input';
      lumInp.value = '12.0';
      mkField('Lumen Fade', lumInp);

      const radInp = doc.createElement('input');
      radInp.type = 'number';
      radInp.step = '0.5';
      radInp.className = 'oasis-shader-input';
      radInp.value = '7.0';
      mkField('Radius (m)', radInp);

      const shadChk = doc.createElement('input');
      shadChk.type = 'checkbox';
      shadChk.checked = true;
      mkField('Shadow Caster', shadChk);

      activeCollector = () => {
        const rgb = colInp.value
          .split(',')
          .map((s) => Math.max(0, Math.min(255, Math.round(Number(s.trim()) || 0))));
        const flags = ['inverse_square'];
        if (shadChk.checked) flags.push('shadow_caster');
        return {
          record_type: 'Light',
          data: {
            display_name: nameInp.value.trim() || 'Staged Light',
            light_kind:
              kindSel.value === 'spot'
                ? { type: 'spot', inner_deg: 24.0, outer_deg: 48.0 }
                : { type: 'omni' },
            color_rgb: [rgb[0] ?? 255, rgb[1] ?? 190, rgb[2] ?? 120],
            lumen_fade: Math.max(0.1, Number(lumInp.value) || 12.0),
            radius_m: Math.max(0.5, Number(radInp.value) || 7.0),
            flags,
          },
        };
      };
      return;
    }

    if (cat === 'Architecture') {
      const defaults = {
        display_name: 'Custom Building Piece',
        building_role: 'wall',
        collision_flags: 135,
        tile_span: [1, 1],
        mesh_archetype: 'box',
        dimensions_m: [2.0, 3.0, 0.28],
        parts: {
          primary: {
            material_mg: { AlSi: 120000000, Ca: 40000000 },
            pigment_rgb: [0.38, 0.36, 0.34],
          },
        },
      };
      const ta = doc.createElement('textarea');
      ta.className = 'oasis-code-block';
      ta.style.minBlockSize = '140px';
      ta.style.inlineSize = '100%';
      ta.value = JSON.stringify(defaults, null, 2);
      fieldsHost.appendChild(ta);
      activeCollector = () => ({
        record_type: 'BuildingPiece',
        data: JSON.parse(ta.value || '{}'),
      });
      return;
    }

    if (cat === 'Object' || cat === 'Activator') {
      const defaults =
        cat === 'Object'
          ? {
              display_name: 'Custom Object',
              mesh_archetype: 'box',
              dimensions_m: [1.0, 1.0, 1.0],
              collision_flags: 3,
              parts: {},
              activators: [],
            }
          : {
              activator_kind: 'sit',
              posture: 'sitting_lounge',
              prompt: 'Sit',
            };
      const ta = doc.createElement('textarea');
      ta.className = 'oasis-code-block';
      ta.style.minBlockSize = '140px';
      ta.style.inlineSize = '100%';
      ta.value = JSON.stringify(defaults, null, 2);
      fieldsHost.appendChild(ta);
      activeCollector = () => ({
        record_type: cat,
        data: JSON.parse(ta.value || '{}'),
      });
      return;
    }

    if (cat === 'BehaviorAction') {
      const defaults = {
        display_name: 'Custom behavior',
        curious: false,
        special: false,
        procedure: {
          type: 'set_posture',
          posture: 'standing',
        },
      };
      const ta = doc.createElement('textarea');
      ta.className = 'oasis-code-block';
      ta.style.minBlockSize = '140px';
      ta.style.inlineSize = '100%';
      ta.value = JSON.stringify(defaults, null, 2);
      fieldsHost.appendChild(ta);
      activeCollector = () => ({
        record_type: 'BehaviorAction',
        data: JSON.parse(ta.value || '{}'),
      });
      return;
    }

    if (cat === 'BehaviorPackage') {
      const defaults = {
        display_name: 'Custom behavior package',
        steps: [
          {
            conditions: [],
            procedure: {
              type: 'sandbox',
              radius_m: 6.0,
              dwell_s: 16.0,
              preferred_refs: [],
            },
          },
        ],
      };
      const ta = doc.createElement('textarea');
      ta.className = 'oasis-code-block';
      ta.style.minBlockSize = '140px';
      ta.style.inlineSize = '100%';
      ta.value = JSON.stringify(defaults, null, 2);
      fieldsHost.appendChild(ta);
      activeCollector = () => ({
        record_type: 'BehaviorPackage',
        data: JSON.parse(ta.value || '{}'),
      });
      return;
    }

    if (cat === 'Animation') {
      const clipInp = doc.createElement('input');
      clipInp.type = 'text';
      clipInp.className = 'oasis-shader-input oasis-mono';
      clipInp.value = 'custom_slash_01';
      mkField('Clip Name', clipInp);

      const groupInp = doc.createElement('input');
      groupInp.type = 'text';
      groupInp.className = 'oasis-shader-input';
      groupInp.value = 'Combat 1H (Right Hand)';
      mkField('Category', groupInp);

      const durInp = doc.createElement('input');
      durInp.type = 'number';
      durInp.step = '0.02';
      durInp.className = 'oasis-shader-input';
      durInp.value = '0.54';
      mkField('Duration (s)', durInp);

      const loopChk = doc.createElement('input');
      loopChk.type = 'checkbox';
      loopChk.checked = false;
      mkField('Looping', loopChk);

      activeCollector = () => {
        const dur = Math.max(0.08, Number(durInp.value) || 0.54);
        return {
          record_type: 'Animation',
          data: {
            clip_name: clipInp.value.trim() || 'custom_slash_01',
            category: groupInp.value.trim() || 'Custom',
            duration_s: dur,
            looping: Boolean(loopChk.checked),
            full_body: false,
            preview_weapon: 'sanctuary:item_short_sword',
            tracks: {
              'UpperArm.R': [
                { time_s: 0.0, rot_deg: [-28.0, 8.0, -12.0] },
                { time_s: Number((dur * 0.5).toFixed(3)), rot_deg: [-88.0, 6.0, -80.0] },
                { time_s: dur, rot_deg: [-28.0, 8.0, -12.0] },
              ],
            },
          },
        };
      };
      return;
    }

    if (cat === 'Actor') {
      const nameInp = doc.createElement('input');
      nameInp.type = 'text';
      nameInp.className = 'oasis-shader-input';
      nameInp.value = 'Staged Actor';
      mkField('Display Name', nameInp);

      const sexSel = doc.createElement('select');
      sexSel.className = 'oasis-shader-input';
      for (const sx of ['female', 'male']) {
        const o = doc.createElement('option');
        o.value = sx;
        o.textContent = sx;
        sexSel.appendChild(o);
      }
      mkField('Sex', sexSel);

      const hInp = doc.createElement('input');
      hInp.type = 'number';
      hInp.step = '0.02';
      hInp.className = 'oasis-shader-input';
      hInp.value = '1.72';
      mkField('Height (m)', hInp);

      activeCollector = () => {
        const sx = sexSel.value === 'male' ? 'male' : 'female';
        return {
          record_type: 'Actor',
          data: {
            display_name: nameInp.value.trim() || 'Staged Actor',
            archetype: 'humanoid',
            height_m: Math.max(0.5, Number(hInp.value) || 1.72),
            sex: sx,
            mind: {
              controller: 'reflex',
              default_posture: 'standing',
            },
            body_parts: {
              body: { material_mg: { Bio: 44000000, Ca: 3200000, H2O: 11000000 } },
            },
            skin_albedo_path: `textures/actors/humanoid/${sx}_skin_albedo.png`,
            skin_normal_path: 'textures/actors/humanoid/skin_detail_normal.png',
            skin_sss_path: 'textures/actors/humanoid/skin_sss_roughness.png',
            skeleton_path: 'meshes/actors/humanoid/skeleton.yaml',
            anim_rules_path: 'meshes/actors/humanoid/animations/replacer_rules.yaml',
            body_meshes: {
              body: `meshes/actors/humanoid/${sx}_body.glb`,
              head: `meshes/actors/humanoid/${sx}_head.glb`,
              eyes: `meshes/actors/humanoid/${sx}_eyes.glb`,
              brows: `meshes/actors/humanoid/${sx}_brows.glb`,
              mouth: `meshes/actors/humanoid/${sx}_mouth.glb`,
            },
          },
        };
      };
      return;
    }

    const schema = getFormSchema(cat);
    if (schema) {
      const ta = doc.createElement('textarea');
      ta.className = 'oasis-code-editor';
      ta.style.minBlockSize = '180px';
      ta.style.inlineSize = '100%';
      ta.spellcheck = false;
      ta.value = JSON.stringify(schema.template, null, 2);
      const teachingBar = attachCodeTeachingBar(doc, {
        recordType: cat,
        textarea: ta,
        records,
        readOnly: false,
      });
      fieldsHost.append(teachingBar.hintEl, ta, teachingBar.helperEl);

      activeCollector = () => ({
        record_type: cat,
        data: JSON.parse(ta.value || '{}'),
      });
      return;
    }

    // Item categories: Furniture, Architecture, Weapon, Armor
    const meshSel = doc.createElement('select');
    meshSel.className = 'oasis-shader-input';
    meshSel.dataset.field = 'create-mesh';
    const noneOpt = doc.createElement('option');
    noneOpt.value = '';
    noneOpt.textContent = '(None / Procedural Box)';
    meshSel.appendChild(noneOpt);
    for (const a of glbAssets) {
      const o = doc.createElement('option');
      o.value = a.virtual_path;
      o.textContent = a.virtual_path;
      if (a.virtual_path.includes('plush_cushion')) o.selected = true;
      meshSel.appendChild(o);
    }
    mkField('Mesh (.glb)', meshSel);

    const elemSel = doc.createElement('select');
    elemSel.className = 'oasis-shader-input';
    elemSel.dataset.field = 'create-element';
    const elemSymbols = elements.length > 0 ? elements.map((e) => e.symbol) : ['AlSi', 'Fe', 'Bio', 'Ca'];
    for (const sym of elemSymbols) {
      const o = doc.createElement('option');
      o.value = sym;
      o.textContent = sym;
      if (sym === 'AlSi') o.selected = true;
      elemSel.appendChild(o);
    }
    mkField('Primary Element', elemSel);

    const massInp = doc.createElement('input');
    massInp.type = 'number';
    massInp.step = '100000';
    massInp.className = 'oasis-shader-input';
    massInp.value = '2500000';
    mkField('Mass (mg)', massInp);

    const dimX = doc.createElement('input');
    dimX.type = 'number';
    dimX.step = '0.1';
    dimX.className = 'oasis-shader-input';
    dimX.value = '0.8';
    mkField('Dim X (m)', dimX);

    const dimY = doc.createElement('input');
    dimY.type = 'number';
    dimY.step = '0.1';
    dimY.className = 'oasis-shader-input';
    dimY.value = '0.8';
    mkField('Dim Y (m)', dimY);

    const dimZ = doc.createElement('input');
    dimZ.type = 'number';
    dimZ.step = '0.1';
    dimZ.className = 'oasis-shader-input';
    dimZ.value = '0.8';
    mkField('Dim Z (m)', dimZ);

    const pigInp = doc.createElement('input');
    pigInp.type = 'text';
    pigInp.className = 'oasis-shader-input';
    pigInp.placeholder = 'e.g. 0.42, 0.20, 0.58 (optional)';
    mkField('Pigment RGB (0-1)', pigInp);

    activeCollector = () => {
      const part = {
        material_mg: {
          [elemSel.value || 'AlSi']: Math.max(1000, Math.round(Number(massInp.value) || 2500000)),
        },
      };
      const pigTxt = pigInp.value.trim();
      if (pigTxt) {
        const parts = pigTxt.split(',').map((s) => Math.max(0, Math.min(1, Number(s.trim()) || 0)));
        if (parts.length >= 3) {
          part.pigment_rgb = [parts[0], parts[1], parts[2]];
        }
      }
      const data = {
        item_class: cat,
        mesh_archetype: String(idInp.value || cat).split(':').pop() || 'custom_prop',
        dimensions_m: [
          Math.max(0.05, Number(dimX.value) || 0.8),
          Math.max(0.05, Number(dimY.value) || 0.8),
          Math.max(0.05, Number(dimZ.value) || 0.8),
        ],
        parts: { primary: part },
      };
      if (meshSel.value) data.mesh_path = meshSel.value;
      return { record_type: 'Item', data };
    };
  };

  catSel.addEventListener('change', () => {
    currentCat = catSel.value;
    idInp.value = suggestEditorId(currentCat, records);
    renderCategoryFields(currentCat);
  });
  renderCategoryFields(currentCat);

  const errDiv = doc.createElement('div');
  errDiv.className = 'oasis-form-error';
  if (state.modalData?.error) {
    errDiv.textContent = state.modalData.error;
  } else {
    errDiv.hidden = true;
  }

  const actions = doc.createElement('div');
  actions.className = 'oasis-panel-toolbar';
  const createBtn = doc.createElement('button');
  createBtn.type = 'button';
  createBtn.className = 'oasis-btn oasis-btn-accent';
  createBtn.dataset.ckAction = 'confirm-create-object';
  createBtn.textContent = 'Create Object';
  createBtn.addEventListener('click', () => {
    try {
      const collected = activeCollector();
      void onCreateObject?.({
        editor_id: idInp.value.trim(),
        record_type: collected.record_type,
        data: collected.data,
      });
    } catch (err) {
      errDiv.hidden = false;
      errDiv.textContent = err.message;
    }
  });

  const cancelBtn = doc.createElement('button');
  cancelBtn.type = 'button';
  cancelBtn.className = 'oasis-btn';
  cancelBtn.textContent = 'Cancel';
  cancelBtn.addEventListener('click', () => onClose?.());
  actions.append(createBtn, cancelBtn);

  wrap.append(catRow, idRow, fieldsHost, errDiv, actions);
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

  const isStaged = rec.defining_plugin === 'staging';
  const msg = doc.createElement('p');
  msg.textContent = isStaged
    ? `Delete staged object '${editorId}' (${rec.record_type})? This removes its YAML file from staging.oesl.`
    : `Delete master/plugin object '${editorId}' (${rec.record_type})? This writes a non-destructive deleted override into staging.oesl (original plugin untouched).`;
  wrap.appendChild(msg);

  if (refCount > 0) {
    const warn = doc.createElement('p');
    warn.className = 'oasis-muted';
    warn.textContent = `This will also remove ${refCount} placed reference(s) using '${editorId}' from cell(s) in staging.oesl.`;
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
  modelSel.className = 'oasis-shader-input';
  modelSel.dataset.field = 'slm-model-select';
  if (models.length === 0) {
    const opt = doc.createElement('option');
    opt.value = '';
    opt.textContent = 'No GGUF models in data/sanctuary/models/slm/ yet';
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
  dlHdr.textContent = 'Recommended Small Actor Models (data/sanctuary/models/slm/)';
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
  dccInfo.textContent = status.dcc_ready ? `Blender: ${status.dcc_exe_path}` : 'Blender/Mixar not detected';
  const refreshBtn = doc.createElement('button');
  refreshBtn.type = 'button';
  refreshBtn.className = 'oasis-btn-xs';
  refreshBtn.textContent = md.loading ? 'Refreshing...' : 'Refresh';
  refreshBtn.addEventListener('click', () => onRefreshModeling?.());
  hdr.append(dccInfo, refreshBtn);
  wrap.appendChild(hdr);

  const labels = {
    blender_mcp: 'Blender Lab MCP (:9191)',
    newera_3d: '3D New Era AI Rooms (:7878)',
    terrain_studio: 'Terrain Studio Offline (:5179)',
    trellis: 'TRELLIS AI-to-3D (:8090)',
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

  const importTitle = doc.createElement('h4');
  importTitle.textContent = 'Import Room / Outdoor Cell (.glb -> staging.oesl)';
  wrap.appendChild(importTitle);

  const form = doc.createElement('div');
  form.className = 'oasis-form-stack';

  const idInput = doc.createElement('input');
  idInput.type = 'text';
  idInput.placeholder = 'staging:cell_study_room';
  idInput.value = 'staging:cell_custom_room';

  const nameInput = doc.createElement('input');
  nameInput.type = 'text';
  nameInput.placeholder = 'Display Name (e.g. Study Room)';

  const kindSel = doc.createElement('select');
  for (const [val, txt] of [
    ['true', 'Interior Room (3D New Era AI)'],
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
    onIsolateMesh,
    onPlaceInCell,
    onSaveForm,
    onRevertForm,
    onSendToProgram,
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

  const titlebar = doc.createElement('div');
  titlebar.className = 'oasis-window-titlebar';
  const titleSpan = doc.createElement('span');
  titleSpan.textContent = MODAL_TITLES[active] || 'Inspector';
  const closeBtn = doc.createElement('button');
  closeBtn.type = 'button';
  closeBtn.className = 'oasis-btn-xs';
  closeBtn.dataset.ckAction = 'close-modal';
  closeBtn.textContent = 'Close';
  closeBtn.addEventListener('click', () => onClose?.());
  titlebar.append(titleSpan, closeBtn);

  const body = doc.createElement('div');
  body.className = 'oasis-modal-body';

  if (active === 'plugins') {
    renderPluginInspector(body, {
      catalog: state.catalog,
      validation: state.validation,
      compileProgress: state.compileProgress,
      saveNotice: state.saveNotice,
      onValidateCompile,
    });
  } else if (active === 'pools') {
    renderPoolMonitor(body, state.catalog?.pools);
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

  dialogEl.append(titlebar, body);
  if (!dialogEl.open) {
    dialogEl.showModal();
  }
}
