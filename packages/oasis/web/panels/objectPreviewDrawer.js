import { sampleAnimBoneTrack } from '#oasis/renderer/webgpuViewport.js';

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

const CORE_EDITABLE_BONES = [
  'Pelvis',
  'Spine0',
  'Spine1',
  'Chest',
  'Neck',
  'Head',
  'Clavicle.R',
  'UpperArm.R',
  'Forearm.R',
  'Hand.R',
  'WeaponHand.R',
  'Clavicle.L',
  'UpperArm.L',
  'Forearm.L',
  'Hand.L',
  'Thigh.R',
  'Calf.R',
  'Foot.R',
  'Thigh.L',
  'Calf.L',
  'Foot.L',
];

function renderAnimationStudioDrawer(
  doc,
  hostEl,
  {
    state,
    targetRecord,
    onAnimPatch,
    onAnimUpsertKey,
    onAnimDeleteKey,
    onAnimMirrorLR,
    onAnimSave,
    onAnimImportGlb,
  }
) {
  const ae = state.animEditor || {};
  const f3d = state.forge3d || {};
  const st = f3d.status || {};
  const tracks = (ae.editorId === targetRecord.editor_id ? ae.tracks : targetRecord.data?.tracks) || {};
  const dur = Math.max(0.05, Number(ae.durationS || targetRecord.data?.duration_s || 0.6));
  const curT = Math.max(0, Math.min(dur, Number(ae.timeS || 0)));
  const bone = ae.selectedBone || 'UpperArm.R';
  const sampled = sampleAnimBoneTrack(tracks, bone, curT);
  const boneKeys = Array.isArray(tracks[bone]) ? tracks[bone] : [];

  // Preserve active pointer/keyboard focus when dragging live sliders
  const existingStudio = hostEl.querySelector?.('.oasis-anim-studio');
  const activeEl = doc.activeElement;
  if (
    existingStudio &&
    existingStudio.dataset?.targetEditorId === targetRecord.editor_id &&
    activeEl &&
    existingStudio.contains?.(activeEl) &&
    activeEl.dataset?.animLive === '1'
  ) {
    const timeReadout = existingStudio.querySelector?.('[data-anim-role="time-readout"]');
    if (timeReadout) {
      timeReadout.textContent = `${curT.toFixed(2)}s / ${dur.toFixed(2)}s`;
    }
    for (const [idx, axis] of ['rx', 'ry', 'rz'].entries()) {
      const inp = existingStudio.querySelector?.(`[data-anim-field="${axis}"]`);
      if (inp && inp !== activeEl) {
        inp.value = String(Math.round(sampled.rotDeg[idx] || 0));
      }
      const badge = existingStudio.querySelector?.(`[data-anim-role="${axis}-val"]`);
      if (badge) {
        badge.textContent = `${Math.round(sampled.rotDeg[idx] || 0)}°`;
      }
    }
    return;
  }

  hostEl.hidden = false;
  hostEl.replaceChildren();

  const drawer = doc.createElement('div');
  drawer.className = 'oasis-object-forge-drawer oasis-anim-studio';
  drawer.dataset.targetEditorId = targetRecord.editor_id;

  const header = doc.createElement('div');
  header.className = 'oasis-forge-header';

  const summary = doc.createElement('span');
  summary.className = 'oasis-forge-summary oasis-mono';
  const trackCount = Object.keys(tracks).length;
  const clipName = ae.clipName || targetRecord.data?.clip_name || 'anim';
  summary.textContent = `${targetRecord.editor_id} · Clip: ${clipName} · ${dur.toFixed(2)}s · ${trackCount} bones${ae.dirty ? ' *' : ''}`;

  const pills = doc.createElement('div');
  pills.className = 'oasis-forge-pills';

  const exportLink = doc.createElement('a');
  exportLink.className = 'oasis-btn-xs';
  exportLink.dataset.ckAction = 'export-anim-glb';
  exportLink.href = `/api/oasis/ck/animation/export_glb?editor_id=${encodeURIComponent(targetRecord.editor_id)}`;
  exportLink.download = `${targetRecord.editor_id.split(':').pop() || 'animation'}.glb`;
  exportLink.title = 'Export rigged humanoid .glb animation for Blender / Mixar';
  exportLink.textContent = 'Export .glb';

  pills.appendChild(exportLink);
  if (st.dcc_ready) {
    const dccPill = doc.createElement('span');
    dccPill.className = 'oasis-forge-pill is-ready';
    dccPill.textContent = 'DCC Ready';
    pills.appendChild(dccPill);
  }
  header.append(summary, pills);
  drawer.appendChild(header);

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

  // Row 1: Playback, Timeline Scrubber, Speed, Duration, Loop, Preview Weapon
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
  scrubWrap.style.minInlineSize = '190px';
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

  const durLbl = doc.createElement('label');
  durLbl.className = 'oasis-forge-num-field';
  const durSpan = doc.createElement('span');
  durSpan.textContent = 'Dur (s)';
  const durInp = doc.createElement('input');
  durInp.type = 'number';
  durInp.step = '0.02';
  durInp.min = '0.05';
  durInp.className = 'oasis-shader-input';
  durInp.style.inlineSize = '68px';
  durInp.dataset.animField = 'duration';
  durInp.value = dur.toFixed(2);
  durInp.addEventListener('change', () => {
    onAnimPatch?.({ durationS: Math.max(0.05, Number(durInp.value) || 0.6), dirty: true });
  });
  durLbl.append(durSpan, durInp);

  const loopLbl = doc.createElement('label');
  loopLbl.className = 'oasis-check-field';
  const loopChk = doc.createElement('input');
  loopChk.type = 'checkbox';
  loopChk.dataset.animField = 'looping';
  loopChk.checked = Boolean(ae.looping);
  loopChk.addEventListener('change', () => onAnimPatch?.({ looping: loopChk.checked, dirty: true }));
  const loopTxt = doc.createElement('span');
  loopTxt.textContent = 'Loop';
  loopLbl.append(loopChk, loopTxt);

  const weapLbl = doc.createElement('label');
  weapLbl.className = 'oasis-forge-num-field';
  const weapSpan = doc.createElement('span');
  weapSpan.textContent = 'Weapon';
  const weapSel = doc.createElement('select');
  weapSel.className = 'glass-select glass-select--sm oasis-shader-input';
  weapSel.dataset.animField = 'preview-weapon';
  const weaponChoices = [
    ['', '(Unarmed)'],
    ['sanctuary:item_short_sword', 'Short Sword (1H)'],
    ['core:item_runed_warhammer', 'Runed Warhammer (2H)'],
    ['sanctuary:item_recurve_bow', 'Recurve Bow'],
    ['sanctuary:item_aegis_shield', 'Aegis Shield (LH)'],
  ];
  for (const [val, label] of weaponChoices) {
    const o = doc.createElement('option');
    o.value = val;
    o.textContent = label;
    o.selected = (ae.previewWeapon || '') === val;
    weapSel.appendChild(o);
  }
  weapSel.addEventListener('change', () => onAnimPatch?.({ previewWeapon: weapSel.value, dirty: true }));
  weapLbl.append(weapSpan, weapSel);

  transportRow.append(playBtn, scrubWrap, speedLbl, durLbl, loopLbl, weapLbl);
  drawer.appendChild(transportRow);

  // Row 2: Bone Selector, Live Euler XYZ Pose Sliders, Keyframe Picker, Mirror L<->R, Save & .GLB Import
  const poseRow = doc.createElement('div');
  poseRow.className = 'oasis-forge-row';

  const skelBones = (state.catalog?.skeleton?.bones || []).map((b) => b.name);
  const bonePool = Array.from(new Set([...CORE_EDITABLE_BONES, ...Object.keys(tracks), ...skelBones]));
  const boneLbl = doc.createElement('label');
  boneLbl.className = 'oasis-forge-num-field';
  const boneSpan = doc.createElement('span');
  boneSpan.textContent = 'Bone';
  const boneSel = doc.createElement('select');
  boneSel.className = 'glass-select glass-select--sm oasis-shader-input oasis-mono';
  boneSel.dataset.animField = 'bone';
  for (const bName of bonePool) {
    const o = doc.createElement('option');
    o.value = bName;
    const hasKeys = Array.isArray(tracks[bName]) && tracks[bName].length > 0;
    o.textContent = hasKeys ? `${bName} (${tracks[bName].length})` : bName;
    o.selected = bName === bone;
    boneSel.appendChild(o);
  }
  boneSel.addEventListener('change', () => onAnimPatch?.({ selectedBone: boneSel.value }));
  boneLbl.append(boneSpan, boneSel);
  poseRow.appendChild(boneLbl);

  const axisInputs = {};
  const emitPoseEdit = () => {
    onAnimUpsertKey?.(bone, curT, [
      Number(axisInputs.rx.value) || 0,
      Number(axisInputs.ry.value) || 0,
      Number(axisInputs.rz.value) || 0,
    ]);
  };

  for (const [idx, key, title] of [
    [0, 'rx', 'Rot X'],
    [1, 'ry', 'Rot Y'],
    [2, 'rz', 'Rot Z'],
  ]) {
    const wrap = doc.createElement('label');
    wrap.className = 'oasis-forge-num-field';
    const top = doc.createElement('span');
    top.dataset.animRole = `${key}-val`;
    top.textContent = `${title}: ${Math.round(sampled.rotDeg[idx] || 0)}°`;
    const rng = doc.createElement('input');
    rng.type = 'range';
    rng.min = '-180';
    rng.max = '180';
    rng.step = '1';
    rng.style.inlineSize = '88px';
    rng.value = String(Math.round(sampled.rotDeg[idx] || 0));
    rng.dataset.animField = key;
    rng.dataset.animLive = '1';
    rng.addEventListener('input', emitPoseEdit);
    axisInputs[key] = rng;
    wrap.append(top, rng);
    poseRow.appendChild(wrap);
  }

  // A native picker keeps dense clips compact and supports keyboard navigation.
  const keysWrap = doc.createElement('div');
  keysWrap.className = 'oasis-forge-tabs';
  const nearIdx = boneKeys.findIndex((k) => Math.abs(Number(k.time_s || 0) - curT) <= 0.02);
  const keyframeLbl = doc.createElement('label');
  keyframeLbl.className = 'oasis-forge-num-field oasis-anim-keyframe-picker';
  const keyframeSpan = doc.createElement('span');
  keyframeSpan.textContent = `Keyframe (${boneKeys.length})`;
  const keyframeSel = doc.createElement('select');
  keyframeSel.className = 'glass-select glass-select--sm oasis-shader-input oasis-mono';
  keyframeSel.dataset.animField = 'keyframe';
  const placeholder = doc.createElement('option');
  placeholder.value = '';
  placeholder.textContent = boneKeys.length ? 'Select keyframe…' : 'No keyframes';
  placeholder.selected = nearIdx < 0;
  keyframeSel.appendChild(placeholder);

  boneKeys.forEach((kf, kIdx) => {
    const kt = Number(kf.time_s || 0);
    const option = doc.createElement('option');
    option.value = String(kIdx);
    option.textContent = `#${kIdx + 1} · ${kt.toFixed(3)}s`;
    option.selected = kIdx === nearIdx;
    keyframeSel.appendChild(option);
  });
  keyframeSel.disabled = boneKeys.length === 0;
  keyframeSel.addEventListener('change', () => {
    const kf = keyframeSel.value === '' ? null : boneKeys[Number(keyframeSel.value)];
    if (kf) onAnimPatch?.({ playing: false, timeS: Number(kf.time_s) || 0 });
  });
  keyframeLbl.append(keyframeSpan, keyframeSel);
  keysWrap.appendChild(keyframeLbl);

  const addKeyBtn = doc.createElement('button');
  addKeyBtn.type = 'button';
  addKeyBtn.className = 'oasis-btn-xs';
  addKeyBtn.dataset.ckAction = 'anim-add-key';
  addKeyBtn.textContent = '+ Key';
  addKeyBtn.title = 'Insert or update keyframe at current timeline position';
  addKeyBtn.addEventListener('click', () => emitPoseEdit());
  keysWrap.appendChild(addKeyBtn);

  if (nearIdx >= 0 && boneKeys.length > 0) {
    const delKeyBtn = doc.createElement('button');
    delKeyBtn.type = 'button';
    delKeyBtn.className = 'oasis-btn-xs';
    delKeyBtn.dataset.ckAction = 'anim-del-key';
    delKeyBtn.textContent = 'Del Key';
    delKeyBtn.addEventListener('click', () => onAnimDeleteKey?.(bone, nearIdx));
    keysWrap.appendChild(delKeyBtn);
  }

  const mirrorBtn = doc.createElement('button');
  mirrorBtn.type = 'button';
  mirrorBtn.className = 'oasis-btn-xs';
  mirrorBtn.dataset.ckAction = 'anim-mirror-lr';
  mirrorBtn.textContent = 'Mirror L↔R';
  mirrorBtn.title = 'Mirror all bone tracks across Left and Right hands/arms';
  mirrorBtn.addEventListener('click', () => onAnimMirrorLR?.());

  const saveBtn = doc.createElement('button');
  saveBtn.type = 'button';
  saveBtn.className = 'oasis-btn-xs oasis-btn-accent';
  saveBtn.dataset.ckAction = 'save-animation';
  saveBtn.disabled = Boolean(f3d.busy);
  saveBtn.title = 'Save animation override to staging.oesl';
  saveBtn.textContent = f3d.busy ? 'Saving…' : 'Save';
  saveBtn.addEventListener('click', () => onAnimSave?.());

  const glbSlot = doc.createElement('label');
  glbSlot.className = 'oasis-forge-file-slot';
  const glbSpan = doc.createElement('span');
  glbSpan.textContent = 'Import (.glb)';
  const glbInp = doc.createElement('input');
  glbInp.type = 'file';
  glbInp.accept = '.glb,model/gltf-binary';
  glbInp.dataset.animField = 'import-glb-file';
  glbInp.addEventListener('change', async () => {
    const f = glbInp.files?.[0] || null;
    if (!f) return;
    const glb_base64 = await readFileAsBase64(f);
    if (glb_base64) {
      onAnimImportGlb?.({ editor_id: targetRecord.editor_id, glb_base64 });
    }
  });
  glbSlot.append(glbSpan, glbInp);

  poseRow.append(keysWrap, mirrorBtn, saveBtn, glbSlot);
  drawer.appendChild(poseRow);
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
    onAnimUpsertKey,
    onAnimDeleteKey,
    onAnimMirrorLR,
    onAnimSave,
    onAnimImportGlb,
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
    renderAnimationStudioDrawer(doc, hostEl, {
      state,
      targetRecord,
      onAnimPatch,
      onAnimUpsertKey,
      onAnimDeleteKey,
      onAnimMirrorLR,
      onAnimSave,
      onAnimImportGlb,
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
  summary.textContent = `${targetRecord.editor_id} · ${kindTxt} · ${dimTxt}`;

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
    aiBtn.title = 'Ask the connected Program to create or revise this model through headless Blender MCP';
    aiBtn.textContent = f3d.busy ? 'Forging…' : 'Run Forge';

    const promptRow = doc.createElement('div');
    promptRow.className = 'oasis-forge-row';
    promptRow.hidden = true;
    const prompt = doc.createElement('input');
    prompt.type = 'text';
    prompt.className = 'oasis-shader-input';
    prompt.dataset.forgeField = 'model_prompt';
    prompt.placeholder = `Describe the ${targetRecord.data?.display_name || targetRecord.editor_id} model`;
    const submit = doc.createElement('button');
    submit.type = 'button';
    submit.className = 'oasis-btn-xs oasis-btn-accent';
    submit.textContent = 'Send to Program';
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
    saveBtn.title = 'Save light emitter override to staging.oesl';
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
