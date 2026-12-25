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

  const existingBar = hostEl._oasisAnimBar || hostEl.querySelector?.('.oasis-anim-playback');
  const statusSig = `${Boolean(f3d.busy)}|${f3d.error || ''}|${f3d.info || ''}`;
  if (
    existingBar &&
    existingBar.dataset?.targetEditorId === targetRecord.editor_id &&
    existingBar.dataset?.statusSig === statusSig
  ) {
    const refs = existingBar._oasisControls || {};
    const summaryEl = refs.summary || existingBar.querySelector?.('[data-anim-role="summary"]');
    if (summaryEl) {
      const trackCount = Object.keys(tracks).length;
      const clipName = ae.clipName || targetRecord.data?.clip_name || 'anim';
      summaryEl.textContent = `${stripPluginPrefix(targetRecord.editor_id)} · Clip: ${clipName} · ${dur.toFixed(2)}s · ${trackCount} bones`;
    }
    const scrubInp = refs.scrubInp || existingBar.querySelector?.('[data-anim-field="timeline"]');
    const isDragging = Boolean(scrubInp && (doc.activeElement === scrubInp || scrubInp.dataset?.dragging === '1'));
    if (scrubInp && !isDragging) {
      scrubInp.max = String(dur);
      scrubInp.value = String(curT);
    }
    const timeReadout = refs.timeReadout || existingBar.querySelector?.('[data-anim-role="time-readout"]');
    if (timeReadout) {
      const shownT = isDragging && scrubInp ? Math.max(0, Math.min(dur, Number(scrubInp.value) || 0)) : curT;
      timeReadout.textContent = `${shownT.toFixed(2)}s / ${dur.toFixed(2)}s`;
    }
    const playBtn = refs.playBtn || existingBar.querySelector?.('[data-ck-action="anim-toggle-play"]');
    if (playBtn) {
      playBtn.textContent = ae.playing ? 'Pause' : 'Play';
      playBtn.className = `oasis-btn-xs ${ae.playing ? 'oasis-btn-accent' : ''}`;
    }
    const speedSel = refs.speedSel || existingBar.querySelector?.('[data-anim-field="speed"]');
    if (speedSel && doc.activeElement !== speedSel) {
      speedSel.value = String(ae.speed || 1.0);
    }
    const actorSel = refs.actorSel || existingBar.querySelector?.('[data-anim-field="preview-actor"]');
    if (actorSel && doc.activeElement !== actorSel && ae.previewActor) {
      actorSel.value = ae.previewActor;
    }
    const weapSel = refs.weapSel || existingBar.querySelector?.('[data-anim-field="preview-weapon"]');
    if (weapSel && doc.activeElement !== weapSel) {
      weapSel.value = ae.previewWeapon ?? targetRecord.data?.preview_weapon ?? '';
    }
    return;
  }

  hostEl.hidden = false;
  hostEl.replaceChildren();

  const drawer = doc.createElement('div');
  drawer.className = 'oasis-object-forge-drawer oasis-anim-playback';
  drawer.dataset.targetEditorId = targetRecord.editor_id;
  drawer.dataset.statusSig = statusSig;
  hostEl._oasisAnimBar = drawer;

  const header = doc.createElement('div');
  header.className = 'oasis-forge-header';

  const summary = doc.createElement('span');
  summary.className = 'oasis-forge-summary oasis-mono';
  summary.dataset.animRole = 'summary';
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
    dccBtn.textContent = 'Edit in Blender (Oasis Studio)';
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
  playBtn.addEventListener('click', () => onAnimPatch?.({ togglePlaying: true }));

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
  scrubInp.addEventListener('pointerdown', () => {
    scrubInp.dataset.dragging = '1';
  });
  const clearScrubDrag = () => {
    if (scrubInp.dataset) delete scrubInp.dataset.dragging;
  };
  scrubInp.addEventListener('pointerup', clearScrubDrag);
  scrubInp.addEventListener('pointercancel', clearScrubDrag);
  scrubInp.addEventListener('blur', clearScrubDrag);
  const emitScrub = () => {
    const t = Number(scrubInp.value) || 0;
    const maxD = Number(scrubInp.max) || dur;
    scrubLbl.textContent = `${Math.max(0, Math.min(maxD, t)).toFixed(2)}s / ${maxD.toFixed(2)}s`;
    onAnimPatch?.({ playing: false, timeS: t });
  };
  scrubInp.addEventListener('input', emitScrub);
  scrubInp.addEventListener('change', emitScrub);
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
    actorRecords.find((r) => Object.keys(r.data?.body_meshes || {}).length > 0)?.editor_id ||
    actorRecords[0]?.editor_id ||
    '__mannequin__';
  const actorLbl = doc.createElement('label');
  actorLbl.className = 'oasis-forge-num-field';
  const actorSpan = doc.createElement('span');
  actorSpan.textContent = 'Actor';
  const actorSel = doc.createElement('select');
  actorSel.className = 'glass-select glass-select--sm oasis-shader-input';
  actorSel.dataset.animField = 'preview-actor';
  const manOpt = doc.createElement('option');
  manOpt.value = '__mannequin__';
  manOpt.textContent = '(Neutral Mannequin)';
  manOpt.selected = defaultActorId === '__mannequin__';
  actorSel.appendChild(manOpt);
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
    ...(state.catalog?.records || [])
      .filter((r) => r.record_type === 'Item' && r.data?.item_class === 'Weapon')
      .map((r) => [r.editor_id, stripPluginPrefix(r.editor_id)]),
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
  drawer._oasisControls = { summary, playBtn, scrubInp, timeReadout: scrubLbl, speedSel, actorSel, weapSel };
  hostEl.appendChild(drawer);
}

function renderActorPreviewBar(
  doc,
  hostEl,
  {
    state,
    targetRecord,
    onActorPatch,
    onSaveActorPreview,
    onOpenDcc,
  }
) {
  const ap = state.actorPreview?.editorId === targetRecord.editor_id ? state.actorPreview : {};
  const morphs = { ...(targetRecord.data?.body_morphs || {}), ...(ap.morphs || {}) };
  const savedFem =
    targetRecord.data?.body_morphs?.female != null
      ? Math.max(0, Math.min(1, Number(targetRecord.data.body_morphs.female) || 0))
      : targetRecord.data?.sex === 'female'
        ? 1
        : 0;
  const defaultH = 1.803 - 0.101 * savedFem;
  const initialScaleRaw =
    targetRecord.data?.scale != null && Number(targetRecord.data.scale) > 0
      ? Number(targetRecord.data.scale)
      : targetRecord.data?.height_m
        ? Number(targetRecord.data.height_m) / defaultH
        : 1.0;
  const initialScale = Math.max(0.5, Math.min(1.5, initialScaleRaw));
  const actorScale = Math.max(0.5, Math.min(1.5, Number(ap.actorScale ?? initialScale) || 1.0));

  const sliderSpecs = [
    ['female', 'Female', 0, 1, 0.01, Number(morphs.female || 0), (v) => v.toFixed(2)],
    ['actor_scale', 'Scale', 0.5, 1.5, 0.01, actorScale, (v) => `${v.toFixed(2)}x`],
    ['slim', 'Slim', 0, 1, 0.01, Number(morphs.slim || 0), (v) => v.toFixed(2)],
    ['muscular', 'Muscular', 0, 1, 0.01, Number(morphs.muscular || 0), (v) => v.toFixed(2)],
    ['large', 'Large', 0, 1, 0.01, Number(morphs.large || 0), (v) => v.toFixed(2)],
  ];

  const existingBar = hostEl._oasisActorBar || hostEl.querySelector?.('.oasis-actor-preview-bar');
  if (existingBar && existingBar.dataset?.targetEditorId === targetRecord.editor_id) {
    const refs = existingBar._oasisControls || {};
    const summaryEl = refs.summary || existingBar.querySelector?.('[data-actor-role="summary"]');
    if (summaryEl) {
      summaryEl.textContent = `${stripPluginPrefix(targetRecord.editor_id)} · Actor · ${actorScale.toFixed(2)}x`;
    }
    for (const [field, _lbl, _min, _max, _step, val, fmt] of sliderSpecs) {
      const inp = refs.sliders?.[field]?.inp || existingBar.querySelector?.(`[data-actor-field="${field}"]`);
      const readout = refs.sliders?.[field]?.readout || existingBar.querySelector?.(`[data-actor-readout="${field}"]`);
      const isActive = Boolean(inp && (doc.activeElement === inp || inp.dataset?.dragging === '1'));
      if (inp && !isActive) {
        inp.value = String(val);
      }
      if (readout) {
        const shown = isActive && inp ? Number(inp.value) || 0 : val;
        readout.textContent = fmt(shown);
      }
    }
    const clipSel = refs.clipSel || existingBar.querySelector?.('[data-actor-field="preview-clip"]');
    if (clipSel && doc.activeElement !== clipSel) {
      clipSel.value = ap.clipId ?? '';
    }
    const playBtn = refs.playBtn || existingBar.querySelector?.('[data-ck-action="actor-toggle-play"]');
    if (playBtn) {
      const isPlaying = ap.playing !== false;
      playBtn.textContent = isPlaying ? 'Pause' : 'Play';
      playBtn.className = `oasis-btn-xs ${isPlaying ? 'oasis-btn-accent' : ''}`;
    }
    return;
  }

  hostEl.hidden = false;
  hostEl.replaceChildren();

  const drawer = doc.createElement('div');
  drawer.className = 'oasis-object-forge-drawer oasis-actor-preview-bar';
  drawer.dataset.targetEditorId = targetRecord.editor_id;
  hostEl._oasisActorBar = drawer;

  const header = doc.createElement('div');
  header.className = 'oasis-forge-header';
  const summary = doc.createElement('span');
  summary.className = 'oasis-forge-summary oasis-mono';
  summary.dataset.actorRole = 'summary';
  summary.textContent = `${stripPluginPrefix(targetRecord.editor_id)} · Actor · ${actorScale.toFixed(2)}x`;

  const pills = doc.createElement('div');
  pills.className = 'oasis-forge-pills';
  if (onOpenDcc) {
    const dccBtn = doc.createElement('button');
    dccBtn.type = 'button';
    dccBtn.className = 'oasis-btn-xs';
    dccBtn.dataset.ckAction = 'actor-open-dcc';
    dccBtn.textContent = 'Open in Blender (Oasis Studio)';
    dccBtn.addEventListener('click', () => onOpenDcc(targetRecord.editor_id));
    pills.appendChild(dccBtn);
  }
  const resetBtn = doc.createElement('button');
  resetBtn.type = 'button';
  resetBtn.className = 'oasis-btn-xs';
  resetBtn.dataset.ckAction = 'actor-reset-sliders';
  resetBtn.textContent = 'Reset';
  const sliderRefs = {};
  resetBtn.addEventListener('click', () => {
    for (const r of Object.values(sliderRefs)) {
      if (r.inp?.dataset) delete r.inp.dataset.dragging;
    }
    onActorPatch?.({
      editorId: targetRecord.editor_id,
      morphs: { ...(targetRecord.data?.body_morphs || {}) },
      replaceMorphs: true,
      actorScale: initialScale,
    });
  });
  pills.appendChild(resetBtn);

  if (onSaveActorPreview) {
    const saveBtn = doc.createElement('button');
    saveBtn.type = 'button';
    saveBtn.className = 'oasis-btn-xs oasis-btn-accent';
    saveBtn.dataset.ckAction = 'actor-save-form';
    saveBtn.textContent = 'Save to Actor';
    saveBtn.addEventListener('click', () => onSaveActorPreview(targetRecord.editor_id));
    pills.appendChild(saveBtn);
  }
  header.append(summary, pills);
  drawer.appendChild(header);

  const row = doc.createElement('div');
  row.className = 'oasis-forge-row';

  const addSlider = (field, label, min, max, step, val, fmt) => {
    const wrap = doc.createElement('label');
    wrap.className = 'oasis-forge-num-field';
    wrap.style.minInlineSize = '130px';
    const lbl = doc.createElement('span');
    lbl.textContent = `${label} `;
    const valSpan = doc.createElement('span');
    valSpan.className = 'oasis-mono';
    valSpan.dataset.actorReadout = field;
    valSpan.textContent = fmt(val);
    lbl.appendChild(valSpan);
    const inp = doc.createElement('input');
    inp.type = 'range';
    inp.min = String(min);
    inp.max = String(max);
    inp.step = String(step);
    inp.value = String(val);
    inp.dataset.actorField = field;
    inp.dataset.actorLive = '1';
    inp.addEventListener('pointerdown', () => {
      inp.dataset.dragging = '1';
    });
    const clearDrag = () => {
      if (inp.dataset) delete inp.dataset.dragging;
    };
    inp.addEventListener('pointerup', clearDrag);
    inp.addEventListener('pointercancel', clearDrag);
    inp.addEventListener('blur', clearDrag);
    const emitSlider = () => {
      const v = Number(inp.value) || 0;
      valSpan.textContent = fmt(v);
      if (field === 'actor_scale') {
        onActorPatch?.({ editorId: targetRecord.editor_id, actorScale: v });
      } else {
        onActorPatch?.({ editorId: targetRecord.editor_id, morphs: { [field]: v } });
      }
    };
    inp.addEventListener('input', emitSlider);
    inp.addEventListener('change', emitSlider);
    wrap.append(lbl, inp);
    row.appendChild(wrap);
    sliderRefs[field] = { inp, readout: valSpan };
  };

  for (const [field, label, min, max, step, val, fmt] of sliderSpecs) {
    addSlider(field, label, min, max, step, val, fmt);
  }

  const clipLbl = doc.createElement('label');
  clipLbl.className = 'oasis-forge-num-field';
  const clipSpan = doc.createElement('span');
  clipSpan.textContent = 'Pose / Clip';
  const clipSel = doc.createElement('select');
  clipSel.className = 'glass-select glass-select--sm oasis-shader-input';
  clipSel.dataset.actorField = 'preview-clip';
  const animRecs = (state.catalog?.records || []).filter((r) => r.record_type === 'Animation');
  const curClipId = ap.clipId ?? '';
  for (const [val, txt] of [
    ['', '(Default Idle)'],
    ['__tpose__', '(Rest T-Pose)'],
    ...animRecs.map((r) => [r.editor_id, r.data?.clip_name || stripPluginPrefix(r.editor_id)]),
  ]) {
    const o = doc.createElement('option');
    o.value = val;
    o.textContent = txt;
    o.selected = curClipId === val;
    clipSel.appendChild(o);
  }
  clipSel.value = curClipId;
  clipSel.addEventListener('change', () => onActorPatch?.({ editorId: targetRecord.editor_id, clipId: clipSel.value }));
  clipLbl.append(clipSpan, clipSel);

  const playBtn = doc.createElement('button');
  playBtn.type = 'button';
  playBtn.className = `oasis-btn-xs ${ap.playing !== false ? 'oasis-btn-accent' : ''}`;
  playBtn.dataset.ckAction = 'actor-toggle-play';
  playBtn.textContent = ap.playing !== false ? 'Pause' : 'Play';
  playBtn.addEventListener('click', () =>
    onActorPatch?.({ editorId: targetRecord.editor_id, togglePlaying: true })
  );

  row.append(clipLbl, playBtn);
  drawer.appendChild(row);
  drawer._oasisControls = { summary, sliders: sliderRefs, clipSel, playBtn };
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
    onPreviewEmitOffset,
    onSaveLightEmitter,
    onAnimPatch,
    onActorPatch,
    onSaveActorPreview,
    onItemPreviewPatch,
    onOpenDcc,
  }
) {
  const doc = globalThis.document;
  if (
    state.previewMode !== 'object' ||
    !state.objectForgeOpen ||
    !targetRecord ||
    (targetRecord.record_type !== 'Actor' &&
      targetRecord.record_type !== 'Item' &&
      targetRecord.record_type !== 'Object' &&
      targetRecord.record_type !== 'Prefab' &&
      targetRecord.record_type !== 'Light' &&
      targetRecord.record_type !== 'Animation')
  ) {
    hostEl._oasisActorBar = null;
    hostEl._oasisAnimBar = null;
    hostEl.hidden = true;
    hostEl.replaceChildren();
    return;
  }

  if (targetRecord.record_type === 'Animation') {
    hostEl._oasisActorBar = null;
    renderAnimationPreviewBar(doc, hostEl, {
      state,
      targetRecord,
      onAnimPatch,
      onOpenDcc,
    });
    return;
  }

  if (targetRecord.record_type === 'Actor') {
    hostEl._oasisAnimBar = null;
    renderActorPreviewBar(doc, hostEl, {
      state,
      targetRecord,
      onActorPatch,
      onSaveActorPreview,
      onOpenDcc,
    });
    return;
  }

  hostEl._oasisActorBar = null;
  hostEl._oasisAnimBar = null;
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
  if (!isLight && onOpenDcc && (targetRecord.data?.mesh_path || targetRecord.data?.worn_mesh_path)) {
    const dccBtn = doc.createElement('button');
    dccBtn.type = 'button';
    dccBtn.className = 'oasis-btn-xs';
    dccBtn.dataset.ckAction = 'forge-open-dcc';
    dccBtn.textContent = 'Open in Blender (Oasis Studio)';
    dccBtn.addEventListener('click', () => onOpenDcc(targetRecord.editor_id));
    actionsWrap.append(dccBtn);
  }
  header.append(summary, actionsWrap);
  drawer.appendChild(header);

  const isApparelItem =
    targetRecord.record_type === 'Item' &&
    Boolean(targetRecord.data?.worn_mesh_path || targetRecord.data?.apparel_slot);
  if (isApparelItem && onItemPreviewPatch) {
    const ip =
      state.itemPreview?.editorId === targetRecord.editor_id
        ? state.itemPreview
        : {
            showMannequin: true,
            female: false,
            viewMode: targetRecord.data?.worn_mesh_path ? 'worn' : 'world',
          };
    const appRow = doc.createElement('div');
    appRow.className = 'oasis-forge-row';

    const manLbl = doc.createElement('label');
    manLbl.className = 'oasis-forge-num-field';
    const manChk = doc.createElement('input');
    manChk.type = 'checkbox';
    manChk.checked = ip.showMannequin !== false;
    manChk.dataset.itemPreviewField = 'show-mannequin';
    manChk.addEventListener('change', () =>
      onItemPreviewPatch({ editorId: targetRecord.editor_id, showMannequin: manChk.checked })
    );
    const manTxt = doc.createElement('span');
    manTxt.textContent = 'Show Mannequin';
    manLbl.append(manChk, manTxt);
    appRow.appendChild(manLbl);

    const sexBtn = doc.createElement('button');
    sexBtn.type = 'button';
    sexBtn.className = 'oasis-btn-xs';
    sexBtn.dataset.itemPreviewField = 'toggle-female';
    sexBtn.textContent = ip.female ? 'Mannequin: Female' : 'Mannequin: Male';
    sexBtn.addEventListener('click', () =>
      onItemPreviewPatch({ editorId: targetRecord.editor_id, female: !ip.female })
    );
    appRow.appendChild(sexBtn);

    if (targetRecord.data?.worn_mesh_path && targetRecord.data?.mesh_path) {
      const modeBtn = doc.createElement('button');
      modeBtn.type = 'button';
      modeBtn.className = 'oasis-btn-xs oasis-btn-accent';
      modeBtn.dataset.itemPreviewField = 'toggle-view-mode';
      modeBtn.textContent = ip.viewMode === 'world' ? 'View: World Pickup' : 'View: Worn Outfit';
      modeBtn.addEventListener('click', () =>
        onItemPreviewPatch({
          editorId: targetRecord.editor_id,
          viewMode: ip.viewMode === 'world' ? 'worn' : 'world',
        })
      );
      appRow.appendChild(modeBtn);
    }
    drawer.appendChild(appRow);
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
