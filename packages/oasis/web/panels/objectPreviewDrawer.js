import { stripPluginPrefix } from '#oasis/state/oasisStore.js';

function readFileAsBase64(file) {
  return new Promise((resolve, reject) => {
    if (!file) {
      resolve(null);
      return;
    }
    const Reader = globalThis.FileReader;
    if (!Reader) {
      reject(new Error('FileReader unavailable'));
      return;
    }
    const reader = new Reader();
    reader.onload = () => {
      const res = String(reader.result || '');
      const comma = res.indexOf(',');
      resolve(comma >= 0 ? res.slice(comma + 1) : res);
    };
    reader.onerror = () => reject(reader.error || new Error('Failed to read file'));
    reader.readAsDataURL(file);
  });
}

function renderAnimationPreviewBar(
  doc,
  hostEl,
  {
    state,
    targetRecord,
    onAnimPatch,
    onOpenDcc,
  }
) {
  const ae = state.animEditor || {};
  const f3d = state.forge3d || {};
  const st = f3d.status || {};
  const tracks = (ae.editorId === targetRecord.editor_id ? ae.tracks : targetRecord.data?.tracks) || {};
  const dur = Math.max(0.05, Number(ae.durationS || targetRecord.data?.duration_s || 0.6));
  const curT = Math.max(0, Math.min(dur, Number(ae.timeS || 0)));

  const existingBar = hostEl.querySelector?.('.oasis-anim-playback');
  const activeEl = doc.activeElement;
  if (
    existingBar &&
    existingBar.dataset?.targetEditorId === targetRecord.editor_id &&
    activeEl &&
    existingBar.contains?.(activeEl) &&
    activeEl.dataset?.animLive === '1'
  ) {
    const timeReadout = existingBar.querySelector?.('[data-anim-role="time-readout"]');
    if (timeReadout) {
      timeReadout.textContent = `${curT.toFixed(2)}s / ${dur.toFixed(2)}s`;
    }
    return;
  }

  hostEl.hidden = false;
  hostEl.replaceChildren();

  const drawer = doc.createElement('div');
  drawer.className = 'oasis-object-forge-drawer oasis-anim-playback';
  drawer.dataset.targetEditorId = targetRecord.editor_id;

  const header = doc.createElement('div');
  header.className = 'oasis-forge-header';

  const summary = doc.createElement('span');
  summary.className = 'oasis-forge-summary oasis-mono';
  const trackCount = Object.keys(tracks).length;
  const clipName = ae.clipName || targetRecord.data?.clip_name || 'anim';
  summary.textContent = `${stripPluginPrefix(targetRecord.editor_id)} · Clip: ${clipName} · ${dur.toFixed(2)}s · ${trackCount} bones`;

  const pills = doc.createElement('div');
  pills.className = 'oasis-forge-pills';
  if (st.dcc_ready) {
    const dccPill = doc.createElement('span');
    dccPill.className = 'oasis-forge-pill is-ready';
    dccPill.textContent = 'DCC Ready';
    pills.appendChild(dccPill);
  }
  if (onOpenDcc) {
    const dccBtn = doc.createElement('button');
    dccBtn.type = 'button';
    dccBtn.className = 'oasis-btn-xs oasis-btn-accent';
    dccBtn.dataset.ckAction = 'anim-open-dcc';
    dccBtn.textContent = 'Edit in Blender';
    dccBtn.addEventListener('click', () => onOpenDcc(targetRecord.editor_id));
    pills.appendChild(dccBtn);
  }
  header.append(summary, pills);
  drawer.appendChild(header);

  if (f3d.error) {
    const errEl = doc.createElement('div');
    errEl.className = 'oasis-form-error';
    errEl.textContent = f3d.error;
    drawer.appendChild(errEl);
  } else if (f3d.busy || f3d.info) {
    if (f3d.busy) {
      const prog = doc.createElement('progress');
      prog.className = 'oasis-forge-progress';
      prog.style.width = '100%';
      drawer.appendChild(prog);
    }
    if (f3d.info) {
      const infoEl = doc.createElement('div');
      infoEl.className = 'oasis-muted oasis-forge-info';
      infoEl.textContent = f3d.info;
      drawer.appendChild(infoEl);
    }
  }

  const transportRow = doc.createElement('div');
  transportRow.className = 'oasis-forge-row';

  const playBtn = doc.createElement('button');
  playBtn.type = 'button';
  playBtn.className = `oasis-btn-xs ${ae.playing ? 'oasis-btn-accent' : ''}`;
  playBtn.dataset.ckAction = 'anim-toggle-play';
  playBtn.textContent = ae.playing ? 'Pause' : 'Play';
  playBtn.addEventListener('click', () => onAnimPatch?.({ playing: !ae.playing }));

  const scrubWrap = doc.createElement('label');
  scrubWrap.className = 'oasis-forge-num-field';
  scrubWrap.style.minInlineSize = '210px';
  const scrubLbl = doc.createElement('span');
  scrubLbl.dataset.animRole = 'time-readout';
  scrubLbl.textContent = `${curT.toFixed(2)}s / ${dur.toFixed(2)}s`;
  const scrubInp = doc.createElement('input');
  scrubInp.type = 'range';
  scrubInp.min = '0';
  scrubInp.max = String(dur);
  scrubInp.step = '0.01';
  scrubInp.value = String(curT);
  scrubInp.dataset.animField = 'timeline';
  scrubInp.dataset.animLive = '1';
  scrubInp.addEventListener('input', () => {
    onAnimPatch?.({ playing: false, timeS: Number(scrubInp.value) || 0 });
  });
  scrubWrap.append(scrubLbl, scrubInp);

  const speedLbl = doc.createElement('label');
  speedLbl.className = 'oasis-forge-num-field';
  const speedSpan = doc.createElement('span');
  speedSpan.textContent = 'Speed';
  const speedSel = doc.createElement('select');
  speedSel.className = 'glass-select glass-select--sm oasis-shader-input';
  speedSel.dataset.animField = 'speed';
  for (const sp of [0.25, 0.5, 1.0]) {
    const o = doc.createElement('option');
    o.value = String(sp);
    o.textContent = `${sp}x`;
    o.selected = Math.abs(Number(ae.speed || 1.0) - sp) < 0.05;
    speedSel.appendChild(o);
  }
  speedSel.addEventListener('change', () => onAnimPatch?.({ speed: Number(speedSel.value) || 1.0 }));
  speedLbl.append(speedSpan, speedSel);

  const actorRecords = (state.catalog?.records || []).filter((r) => r.record_type === 'Actor');
  const defaultActorId =
    ae.previewActor ||
    actorRecords.find((r) => r.editor_id === 'sanctuary:actor_sebile')?.editor_id ||
    actorRecords.find((r) => r.data?.sex === 'female')?.editor_id ||
    actorRecords[0]?.editor_id ||
    '';
  const actorLbl = doc.createElement('label');
  actorLbl.className = 'oasis-forge-num-field';
  const actorSpan = doc.createElement('span');
  actorSpan.textContent = 'Actor';
  const actorSel = doc.createElement('select');
  actorSel.className = 'glass-select glass-select--sm oasis-shader-input';
  actorSel.dataset.animField = 'preview-actor';
  for (const ar of actorRecords) {
    const o = doc.createElement('option');
    o.value = ar.editor_id;
    o.textContent = stripPluginPrefix(ar.editor_id);
    o.selected = ar.editor_id === defaultActorId;
    actorSel.appendChild(o);
  }
  if (defaultActorId) actorSel.value = defaultActorId;
  actorSel.addEventListener('change', () => onAnimPatch?.({ previewActor: actorSel.value }));
  actorLbl.append(actorSpan, actorSel);

  const weapLbl = doc.createElement('label');
  weapLbl.className = 'oasis-forge-num-field';
  const weapSpan = doc.createElement('span');
  weapSpan.textContent = 'Weapon';
  const weapSel = doc.createElement('select');
  weapSel.className = 'glass-select glass-select--sm oasis-shader-input';
  weapSel.dataset.animField = 'preview-weapon';
  const weaponChoices = [
    ['', '(Unarmed)'],
    ['core:item_short_sword', 'item_short_sword'],
    ['core:item_runed_warhammer', 'item_runed_warhammer'],
    ['core:item_recurve_bow', 'item_recurve_bow'],
    ['core:item_aegis_shield', 'item_aegis_shield'],
  ];
  const curWeapon = ae.previewWeapon ?? targetRecord.data?.preview_weapon ?? '';
  for (const [val, label] of weaponChoices) {
    const o = doc.createElement('option');
    o.value = val;
    o.textContent = label;
    o.selected = curWeapon === val;
    weapSel.appendChild(o);
  }
  weapSel.value = curWeapon;
  weapSel.addEventListener('change', () => onAnimPatch?.({ previewWeapon: weapSel.value }));
  weapLbl.append(weapSpan, weapSel);

  transportRow.append(playBtn, scrubWrap, speedLbl, actorLbl, weapLbl);
  drawer.appendChild(transportRow);
  hostEl.appendChild(drawer);
}

export function renderObjectPreviewDrawer(
  hostEl,
  {
    state,
    targetRecord,
    onChangeTab,
    onImportGlb,
    onBakePbrMaps,
    onGenerateModel,
    onPreviewEmitOffset,
    onSaveLightEmitter,
    onAnimPatch,
    onOpenDcc,
  }
) {
  const doc = globalThis.document;
  if (
    state.previewMode !== 'object' ||
    !state.objectForgeOpen ||
    !targetRecord ||
    (targetRecord.record_type !== 'Item' &&
      targetRecord.record_type !== 'Object' &&
      targetRecord.record_type !== 'Light' &&
      targetRecord.record_type !== 'Animation')
  ) {
    hostEl.hidden = true;
    hostEl.replaceChildren();
    return;
  }

  if (targetRecord.record_type === 'Animation') {
    renderAnimationPreviewBar(doc, hostEl, {
      state,
      targetRecord,
      onAnimPatch,
      onOpenDcc,
    });
    return;
  }

  hostEl.hidden = false;
  hostEl.replaceChildren();

function classifyImportFiles(files) {
  let glbFile = null;
  const mapFiles = {};
  const extraPngs = [];
  for (const f of Array.from(files || [])) {
    const name = String(f?.name || '').toLowerCase();
    if (name.endsWith('.glb')) {
      if (!glbFile) glbFile = f;
    } else if (name.endsWith('_n.png') || name.endsWith('_normal.png')) {
      mapFiles.normal = f;
    } else if (
      name.endsWith('_pbr.png') ||
      name.endsWith('_roughness.png') ||
      name.endsWith('_orm.png') ||
      name.endsWith('_sss.png')
    ) {
      mapFiles.pbr = f;
    } else if (name.endsWith('_e.png') || name.endsWith('_emissive.png')) {
      mapFiles.emissive = f;
    } else if (name.endsWith('_d.png') || name.endsWith('_diffuse.png') || name.endsWith('_albedo.png')) {
      mapFiles.diffuse = f;
    } else if (name.endsWith('.png')) {
      extraPngs.push(f);
    }
  }
  if (!mapFiles.diffuse && extraPngs.length > 0) {
    mapFiles.diffuse = extraPngs[0];
  }
  return { glbFile, mapFiles };
}

  const isLight = targetRecord.record_type === 'Light';
  const f3d = state.forge3d || {};

  const drawer = doc.createElement('div');
  drawer.className = 'oasis-object-forge-drawer';
  drawer.dataset.targetEditorId = targetRecord.editor_id;

  const header = doc.createElement('div');
  header.className = 'oasis-forge-header';

  const summary = doc.createElement('span');
  summary.className = 'oasis-forge-summary oasis-mono';
  const dims = targetRecord.data?.dimensions_m;
  const dimTxt = Array.isArray(dims) && dims.length >= 3
    ? `${Number(dims[0]).toFixed(2)}×${Number(dims[1]).toFixed(2)}×${Number(dims[2]).toFixed(2)} m`
    : 'No Bounds';
  const kindTxt = isLight
    ? `Light${targetRecord.data?.heat_temp_k ? ` · ${Math.round(targetRecord.data.heat_temp_k)} K` : ''}`
    : targetRecord.record_type === 'Object'
      ? 'Object'
      : targetRecord.data?.item_class || 'Item';
  summary.textContent = `${stripPluginPrefix(targetRecord.editor_id)} · ${kindTxt} · ${dimTxt}`;

  const actionsWrap = doc.createElement('div');
  actionsWrap.className = 'oasis-forge-pills';

  const importInp = doc.createElement('input');
  importInp.type = 'file';
  importInp.multiple = true;
  importInp.accept = '.glb,model/gltf-binary,image/png,.png';
  importInp.dataset.forgeField = 'import_files';
  importInp.hidden = true;
  importInp.addEventListener('change', async () => {
    const { glbFile, mapFiles } = classifyImportFiles(importInp.files);
    importInp.value = '';
    if (!glbFile && Object.keys(mapFiles).length === 0) return;
    const glb_base64 = glbFile ? await readFileAsBase64(glbFile) : null;
    const maps = {};
    for (const [slot, file] of Object.entries(mapFiles)) {
      maps[slot] = await readFileAsBase64(file);
    }
    onImportGlb?.({
      editor_id: targetRecord.editor_id,
      glb_base64,
      maps,
    });
  });

  const impBtn = doc.createElement('button');
  impBtn.type = 'button';
  impBtn.className = 'oasis-btn-xs oasis-btn-accent';
  impBtn.dataset.ckAction = 'forge-import-glb';
  impBtn.disabled = Boolean(f3d.busy);
  impBtn.title = 'Import .glb (auto-extracts embedded textures) and/or custom _d, _n, _pbr, _e .png maps';
  impBtn.textContent = f3d.busy ? 'Working…' : 'Import .glb + Maps';
  impBtn.addEventListener('click', () => importInp.click());

  actionsWrap.append(importInp, impBtn);

  if (!isLight && onBakePbrMaps) {
    const bakeBtn = doc.createElement('button');
    bakeBtn.type = 'button';
    bakeBtn.className = 'oasis-btn-xs';
    bakeBtn.dataset.ckAction = 'forge-bake-pbr';
    bakeBtn.disabled = Boolean(f3d.busy);
    bakeBtn.title = 'Auto-UV unwrap if missing and bake Diffuse, Normal & PBR (R=SSS, G=Roughness, B=AO) PNGs via Blender Cycles';
    bakeBtn.textContent = f3d.busy ? 'Baking…' : 'Bake PBR Maps';
    bakeBtn.addEventListener('click', () => {
      onBakePbrMaps({ editor_id: targetRecord.editor_id, resolution: 1024 });
    });
    actionsWrap.append(bakeBtn);
  }
  if (!isLight && onGenerateModel) {
    const aiBtn = doc.createElement('button');
    aiBtn.type = 'button';
    aiBtn.className = 'oasis-btn-xs';
    aiBtn.dataset.ckAction = 'forge-generate-model';
    aiBtn.disabled = Boolean(f3d.busy);
    aiBtn.title = 'Generate or revise this 3D model via TRELLIS.2';
    aiBtn.textContent = f3d.busy ? 'Forging…' : 'Run Forge';

    const promptRow = doc.createElement('div');
    promptRow.className = 'oasis-forge-row';
    promptRow.hidden = true;
    const prompt = doc.createElement('input');
    prompt.type = 'text';
    prompt.className = 'oasis-shader-input';
    prompt.dataset.forgeField = 'model_prompt';
    prompt.placeholder = `Describe the ${stripPluginPrefix(targetRecord.editor_id)} model`;
    const submit = doc.createElement('button');
    submit.type = 'button';
    submit.className = 'oasis-btn-xs oasis-btn-accent';
    submit.textContent = 'Generate 3D';
    submit.disabled = Boolean(f3d.busy);
    submit.addEventListener('click', () => {
      const value = prompt.value.trim();
      if (!value) return;
      onGenerateModel({ editor_id: targetRecord.editor_id, prompt: value });
      promptRow.hidden = true;
    });
    promptRow.append(prompt, submit);
    aiBtn.addEventListener('click', () => {
      promptRow.hidden = !promptRow.hidden;
      if (!promptRow.hidden) prompt.focus?.();
    });
    actionsWrap.append(aiBtn);
    header.append(summary, actionsWrap);
    drawer.appendChild(header);
    drawer.appendChild(promptRow);
  } else {
    header.append(summary, actionsWrap);
    drawer.appendChild(header);
  }

  if (f3d.error) {
    const errEl = doc.createElement('div');
    errEl.className = 'oasis-form-error';
    errEl.textContent = f3d.error;
    drawer.appendChild(errEl);
  } else if (f3d.info) {
    const infoEl = doc.createElement('div');
    infoEl.className = 'oasis-muted oasis-forge-info';
    infoEl.textContent = f3d.info;
    drawer.appendChild(infoEl);
  }

  if (isLight) {
    const emit = state.liveEmitOffset || targetRecord.data?.emit_offset || [0, 0, 0];
    const row = doc.createElement('div');
    row.className = 'oasis-forge-row';

    const mkNum = (label, val, step, field) => {
      const lbl = doc.createElement('label');
      lbl.className = 'oasis-forge-num-field';
      const sp = doc.createElement('span');
      sp.textContent = label;
      const inp = doc.createElement('input');
      inp.type = 'number';
      inp.step = String(step);
      inp.className = 'oasis-shader-input';
      inp.value = String(val ?? 0);
      inp.dataset.forgeField = field;
      lbl.append(sp, inp);
      return { lbl, inp };
    };

    const ex = mkNum('Emit X', Number(emit[0] || 0).toFixed(3), 0.02, 'emit-x');
    const ey = mkNum('Emit Y', Number(emit[1] || 0).toFixed(3), 0.02, 'emit-y');
    const ez = mkNum('Emit Z', Number(emit[2] || 0).toFixed(3), 0.02, 'emit-z');
    const heat = mkNum('Heat (K)', targetRecord.data?.heat_temp_k ?? 0, 25, 'heat-k');
    const lum = mkNum('Lumens', targetRecord.data?.lumen_fade ?? 12.0, 0.5, 'lumen-fade');
    const rad = mkNum('Radius (m)', targetRecord.data?.radius_m ?? 7.0, 0.5, 'radius-m');

    const pushLive = () => {
      onPreviewEmitOffset?.([
        Number(ex.inp.value) || 0,
        Number(ey.inp.value) || 0,
        Number(ez.inp.value) || 0,
      ]);
    };
    ex.inp.addEventListener('input', pushLive);
    ey.inp.addEventListener('input', pushLive);
    ez.inp.addEventListener('input', pushLive);

    const saveBtn = doc.createElement('button');
    saveBtn.type = 'button';
    saveBtn.className = 'oasis-btn-xs oasis-btn-accent';
    saveBtn.dataset.ckAction = 'save-light-emitter';
    saveBtn.disabled = Boolean(f3d.busy);
    saveBtn.title = 'Save light emitter to Active Plugin';
    saveBtn.textContent = f3d.busy ? 'Saving…' : 'Save';
    saveBtn.addEventListener('click', () => {
      onSaveLightEmitter?.({
        editor_id: targetRecord.editor_id,
        emit_offset: [
          Number(ex.inp.value) || 0,
          Number(ey.inp.value) || 0,
          Number(ez.inp.value) || 0,
        ],
        heat_temp_k: Number(heat.inp.value) > 0 ? Number(heat.inp.value) : null,
        lumen_fade: Math.max(0.1, Number(lum.inp.value) || 12.0),
        radius_m: Math.max(0.2, Number(rad.inp.value) || 7.0),
      });
    });

    row.append(ex.lbl, ey.lbl, ez.lbl, heat.lbl, lum.lbl, rad.lbl, saveBtn);
    drawer.appendChild(row);
  }

  hostEl.appendChild(drawer);
}
