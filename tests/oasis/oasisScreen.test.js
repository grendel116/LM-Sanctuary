import test from 'node:test';
import assert from 'node:assert/strict';

import { installMockDom } from '#mocks/mockDom.js';
import { createPreviewSelectRefHandler, mountOasisScreen } from '#oasis/app/oasis.js';
import { renderCellView } from '#oasis/panels/cellView.js';
import { renderObjectPreviewDrawer } from '#oasis/panels/objectPreviewDrawer.js';
import { pickPlacedRef, pickRenderedDraw } from '#oasis/renderer/gizmoMath.js';
import {
  clearAssetCaches,
  evaluateMorphedGlb,
  fetchGlbMesh,
  getCachedParsedGlb,
  loadRgbaTextureFromUrl,
  parseGlb,
} from '#oasis/renderer/glbLoader.js';
import {
  ELEMENTAL_PBR_WGSL,
  POST_TONEMAP_WGSL,
} from '#oasis/renderer/shaders/elementalPbrWgsl.js';
import { collectPreviewDraws, mountWebGpuViewport } from '#oasis/renderer/webgpuViewport.js';
import {
  importActorMeshSlot,
  isolateObjectForForge,
  oasisStore,
  resetOasisStoreForTests,
  saveSelectedRefCurrentTransform,
  stageCellRefPatch,
} from '#oasis/state/oasisStore.js';

test('GLB morph weight maps compose named targets independently', () => {
  const parsed = {
    vertexCount: 1,
    positions: new Float32Array([0, 0, 0]),
    indices: [],
    morphTargets: [
      { name: 'ShoulderWidth', posDeltas: new Float32Array([0.2, 0, 0]) },
      { name: 'TorsoLength', posDeltas: new Float32Array([0, 0.4, 0]) },
    ],
  };
  const result = evaluateMorphedGlb(parsed, { ShoulderWidth: 0.5, TorsoLength: 1 });
  assert.ok(Math.abs(result.positions[0] - 0.1) < 1e-6);
  assert.ok(Math.abs(result.positions[1] - 0.4) < 1e-6);
  assert.equal(result.positions[2], 0);
});

test('Reload asset revisions fetch fresh textures and release cached GPU textures', async () => {
  const prevFetch = globalThis.fetch;
  const prevCreateImageBitmap = globalThis.createImageBitmap;
  const prevTextureUsage = globalThis.GPUTextureUsage;
  const requests = [];
  const textures = [];
  let closedBitmaps = 0;
  globalThis.fetch = async (url) => {
    requests.push(String(url));
    return new Response('image', { status: 200 });
  };
  globalThis.createImageBitmap = async () => ({
    width: 1,
    height: 1,
    close() {
      closedBitmaps += 1;
    },
  });
  globalThis.GPUTextureUsage = { TEXTURE_BINDING: 1, COPY_DST: 2, RENDER_ATTACHMENT: 4 };

  const device = {
    createTexture() {
      const texture = {
        destroyed: false,
        createView: () => ({}),
        destroy() {
          this.destroyed = true;
        },
      };
      textures.push(texture);
      return texture;
    },
    queue: { copyExternalImageToTexture() {} },
  };

  try {
    clearAssetCaches();
    const initial = await loadRgbaTextureFromUrl(device, 'textures/test.png', 0);
    const cached = await loadRgbaTextureFromUrl(device, 'textures/test.png', 0);
    const refreshed = await loadRgbaTextureFromUrl(device, 'textures/test.png', 1);

    assert.equal(cached, initial);
    assert.notEqual(refreshed, initial);
    assert.deepEqual(requests, [
      '/api/oasis/vfs/textures/test.png',
      '/api/oasis/vfs/textures/test.png?rev=1',
    ]);

    clearAssetCaches();
    assert.ok(textures.every((texture) => texture.destroyed));
    assert.equal(closedBitmaps, 2);
  } finally {
    clearAssetCaches();
    globalThis.fetch = prevFetch;
    if (prevCreateImageBitmap === undefined) delete globalThis.createImageBitmap;
    else globalThis.createImageBitmap = prevCreateImageBitmap;
    if (prevTextureUsage === undefined) delete globalThis.GPUTextureUsage;
    else globalThis.GPUTextureUsage = prevTextureUsage;
  }
});

test('Cell View sliders preview and save flat body_morphs', async () => {
  const dom = installMockDom();
  const host = dom.document.createElement('div');
  const actor = {
    editor_id: 'core:actor_test',
    record_type: 'Actor',
    data: {
      body_morphs: { Regular: 0.3, Athletic: 0.7 },
      body_meshes: { body: 'meshes/test_body.glb' },
    },
  };
  const cell = {
    editor_id: 'core:cell_test',
    record_type: 'Cell',
    data: {
      placed_refs: [{ ref_id: 'actor_01', base: actor.editor_id, position: [0, 0, 0] }],
    },
  };
  let preview;
  let saved;
  renderCellView(host, {
    records: [actor, cell],
    bodyMorphs: { 'meshes/test_body.glb': ['Regular', 'Athletic', 'Chubby'] },
    activeCellId: cell.editor_id,
    selectedRefId: 'actor_01',
    onPreviewMorphs: (patch) => { preview = patch; },
    onSaveRef: (payload) => { saved = payload; },
  });

  assert.ok(host.querySelector('[data-ck-action="import-actor-mesh"]'));
  const chubby = host.querySelector('[aria-label="Morph Chubby"]');
  assert.ok(chubby);
  chubby.value = '0.5';
  chubby.dispatchEvent(new Event('input', { bubbles: true }));
  assert.equal(preview.ref_id, 'actor_01');
  assert.deepEqual(preview.body_morphs, { Regular: 0.3, Athletic: 0.7, Chubby: 0.5 });
  assert.equal(
    Array.from(host.querySelectorAll('button')).find((b) => b.textContent === 'Save to staging.oesl'),
    undefined
  );

  resetOasisStoreForTests();
  const prevFetch = globalThis.fetch;
  let savedPayload = null;
  globalThis.fetch = async (url, options) => {
    if (String(url).includes('/api/oasis/ck/cell_ref')) {
      savedPayload = JSON.parse(options.body);
      return new Response(JSON.stringify({ ok: true, records: [cell, actor] }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    return new Response(JSON.stringify({ ok: true, records: [cell, actor] }), { status: 200 });
  };
  try {
    oasisStore.set({
      catalog: { records: [cell, actor], body_morphs: { 'meshes/test_body.glb': ['Regular', 'Athletic', 'Chubby'] } },
      activeCellId: cell.editor_id,
      selectedRefId: 'actor_01',
    });
    stageCellRefPatch(preview);
    await saveSelectedRefCurrentTransform();
    assert.deepEqual(savedPayload.body_morphs, { Regular: 0.3, Athletic: 0.7, Chubby: 0.5 });
  } finally {
    globalThis.fetch = prevFetch;
  }
});

test('getCachedParsedGlb returns cached GLB synchronously after fetchGlbMesh', async () => {
  clearAssetCaches();
  const prevFetch = globalThis.fetch;
  const gltfJson = JSON.stringify({
    asset: { version: '2.0' },
    buffers: [{ byteLength: 44 }],
    bufferViews: [
      { buffer: 0, byteOffset: 0, byteLength: 36 },
      { buffer: 0, byteOffset: 36, byteLength: 6 },
    ],
    accessors: [
      { bufferView: 0, componentType: 5126, count: 3, type: 'VEC3' },
      { bufferView: 1, componentType: 5123, count: 3, type: 'SCALAR' },
    ],
    meshes: [{ primitives: [{ attributes: { POSITION: 0, NORMAL: 0 }, indices: 1 }] }],
  });
  const jsonBytes = new TextEncoder().encode(gltfJson + ' '.repeat((4 - (gltfJson.length % 4)) % 4));
  const binBytes = new Uint8Array(44);
  new Uint16Array(binBytes.buffer, 36, 3).set([0, 1, 2]);
  const totalLen = 12 + 8 + jsonBytes.length + 8 + binBytes.length;
  const glb = new Uint8Array(totalLen);
  const dv = new DataView(glb.buffer);
  dv.setUint32(0, 0x46546c67, true);
  dv.setUint32(4, 2, true);
  dv.setUint32(8, totalLen, true);
  dv.setUint32(12, jsonBytes.length, true);
  dv.setUint32(16, 0x4e4f534a, true);
  glb.set(jsonBytes, 20);
  dv.setUint32(20 + jsonBytes.length, binBytes.length, true);
  dv.setUint32(24 + jsonBytes.length, 0x004e4942, true);
  glb.set(binBytes, 28 + jsonBytes.length);

  globalThis.fetch = async () => new Response(glb, { status: 200 });
  try {
    assert.equal(getCachedParsedGlb('meshes/test_sync.glb?rev=1'), null);
    const parsed = await fetchGlbMesh('meshes/test_sync.glb?rev=1');
    assert.equal(parsed.vertexCount, 3);
    assert.equal(getCachedParsedGlb('meshes/test_sync.glb?rev=1'), parsed);
  } finally {
    globalThis.fetch = prevFetch;
    clearAssetCaches();
  }
});

test('Actor mesh slot imports upload multipart data without overriding the browser boundary', async () => {
  resetOasisStoreForTests();
  const prevFetch = globalThis.fetch;
  let request;
  globalThis.fetch = async (url, options) => {
    request = { url, options };
    return new Response(JSON.stringify({ ok: true, records: [] }), {
      status: 200,
      headers: { 'content-type': 'application/json' },
    });
  };
  try {
    await importActorMeshSlot({
      editor_id: 'core:actor_test',
      slot: 'arm_l',
      file: new Blob(['glb']),
    });
    assert.equal(request.url, '/api/oasis/ck/forge3d/import_actor_slot');
    assert.equal(request.options.body.get('editor_id'), 'core:actor_test');
    assert.equal(request.options.body.get('slot'), 'arm_l');
    assert.equal('content-type' in request.options.headers, false);
  } finally {
    globalThis.fetch = prevFetch;
    resetOasisStoreForTests();
  }
});

test('Oasis Builder 3-window layout fixes tree collapse, adds dropdown menus, icon toolbar, and centered modals', async () => {
  const dom = installMockDom();
  resetOasisStoreForTests();
  const prevFetch = globalThis.fetch;

  const calls = [];
  globalThis.fetch = async (url, opts = {}) => {
    const u = String(url);
    calls.push({ url: u, method: opts.method || 'GET', body: opts.body ? JSON.parse(opts.body) : null });
    if (u.includes('/api/oasis/game/launch')) {
      return new Response(JSON.stringify({ ok: true, running: true, pid: 4242 }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    return new Response(
      JSON.stringify({
        ok: true,
        elements: [{ symbol: 'Fe', name: 'Iron', category: 'Metal', density_kg_m3: 7874, melting_point_k: 1811, metallic: 0.95, roughness: 0.35 }],
        records: [
          {
            form_id: '0x01000100',
            editor_id: 'sanctuary:actor_sebile',
            record_type: 'Actor',
            override_chain: ['sanctuary'],
            data: { display_name: 'Sebile', sex: 'female',             body_morphs: { Regular: 0.35, Athletic: 0.65 }, body_meshes: { body: 'meshes/actors/humanoid/female_body.glb' } },
          },
          {
            form_id: '0x01000300',
            editor_id: 'sanctuary:cell_sanctuary_pool',
            record_type: 'Cell',
            override_chain: ['sanctuary'],
            data: {
              display_name: 'The Sanctuary',
              water_pool: { center: [0, -0.25, 0], size: [4.2, 0.6, 4.2], temp_k: 310.15 },
              placed_refs: [
                { ref_id: 'cushion_north', base: 'sanctuary:item_plush_cushion', position: [-1.3, 0.45, -3.55], rotation_deg: [0, 18, 0], scale: 1.0, disabled: false },
              ],
            },
          },
        ],
        plugins: [],
        vfs_assets: [],
      }),
      { status: 200, headers: { 'content-type': 'application/json' } }
    );
  };

  const doc = dom.document;
  const host = doc.createElement('div');
  doc.body.appendChild(host);

  const handle = mountOasisScreen(host, { skipInitialFetch: true });

  try {
    // WebGPU fail-loud diagnostic when navigator.gpu is absent
    assert.ok(host.querySelector('.oasis-webgpu-diagnostic'));
    assert.equal(host.querySelector('[data-oasis-tab="preview"]'), null);
    assert.equal(host.querySelector('.oasis-render-pane').hidden, false);
    assert.equal(host.querySelector('.oasis-cell-pane').hidden, false);

    assert.ok(host.querySelector('.oasis-builder-chrome'));
    assert.ok(host.textContent.includes('Loading...'));
    assert.ok(host.textContent.includes('Object Window'));
    assert.ok(host.textContent.includes('3D Preview — Render Window'));
    assert.ok(host.textContent.includes('Cell View'));
    assert.ok(host.querySelector('select[aria-label="Grid Snap Step"]'));
    assert.ok(host.querySelector('select[aria-label="Active Plane"]'));
    assert.ok(host.textContent.includes('Particle'));
    assert.ok(host.textContent.includes('Monster'));
    oasisStore.set({
      status: 'ready',
      catalog: {
        plugins: [
          { id: 'core', kind: 'master', version: '0.1.0', slot_display: '0x00', record_count: 14 },
          { id: 'shader_preset', kind: 'light', version: '0.1.0', slot_display: '0xFE000', record_count: 9 },
        ],
        elements: [
          { symbol: 'Fe', name: 'Iron', category: 'Metal', density_kg_m3: 7874, melting_point_k: 1811, metallic: 0.95, roughness: 0.35 },
        ],
        vfs_assets: [
          { virtual_path: 'meshes/furniture/plush_cushion.glb', winning_plugin: 'core', overridden_plugins: [], byte_len: 4096 },
        ],
        records: [
          {
            form_id: '0x01000100',
            editor_id: 'sanctuary:actor_sebile',
            record_type: 'Actor',
            override_chain: ['sanctuary'],
            data: { display_name: 'Sebile', sex: 'female',             body_morphs: { Regular: 0.35, Athletic: 0.65 }, body_meshes: { body: 'meshes/actors/humanoid/female_body.glb' } },
          },
          {
            form_id: '0x00000101',
            editor_id: 'sanctuary:item_plush_cushion',
            record_type: 'Item',
            override_chain: ['core'],
            data: { item_class: 'Furniture', mesh_path: 'meshes/furniture/plush_cushion.obj' },
          },
          {
            form_id: '0x00000102',
            editor_id: 'core:particle_pool_water',
            record_type: 'Particle',
            override_chain: ['core'],
            data: {
              emission_rate_hz: 120,
              lifetime_s: 2.0,
              initial_velocity_mps: [0, 0, 0],
              acceleration_mps2: [0, 0, 0],
              size_start_m: 0.08,
              size_end_m: 0.08,
              color_start_rgba: [0.1, 0.4, 0.9, 0.8],
              color_end_rgba: [0.2, 0.6, 1.0, 0.0],
              max_particles: 256,
            },
          },
          {
            form_id: '0x00000103',
            editor_id: 'core:building_piece_window',
            record_type: 'Prefab',
            override_chain: ['core'],
            data: {
              building_role: 'Wall',
              collision_flags: 2,
              tile_span: [1, 1],
              mesh_archetype: 'window',
            },
          },
          {
            form_id: '0x01000300',
            editor_id: 'sanctuary:cell_sanctuary_pool',
            record_type: 'Cell',
            override_chain: ['sanctuary'],
            data: {
              display_name: 'The Sanctuary',
              water_pool: { center: [0, -0.25, 0], size: [4.2, 0.6, 4.2], temp_k: 310.15 },
              placed_refs: [
                { ref_id: 'cushion_north', base: 'sanctuary:item_plush_cushion', position: [-1.3, 0.45, -3.55], rotation_deg: [0, 18, 0], scale: 1.0, disabled: false },
              ],
            },
          },
        ],
      },
    });

    // 1. Object Window pure expandable tree: collapse/expand works for both groups and categories;
    //    Furniture/BuildingPiece leaves are consolidated into Object and Prefab.
    assert.equal(host.querySelector('.oasis-obj-split'), null);
    assert.equal(host.querySelector('.oasis-object-window table'), null);
    assert.ok(host.querySelector('[data-oasis-category="Object"]'));
    assert.ok(host.querySelector('[data-oasis-category="Prefab"]'));
    assert.equal(host.querySelector('[data-oasis-category="Furniture"]'), null);
    assert.equal(host.querySelector('[data-oasis-category="BuildingPiece"]'), null);
    host.querySelector('[data-oasis-category="Prefab"]').click();
    assert.ok(host.textContent.includes('building_piece_window'));
    host.querySelector('[data-oasis-category="Object"]').click();
    assert.ok(host.textContent.includes('item_plush_cushion'));
    host.querySelector('[data-tree-toggle="Objects"]').click();
    assert.equal(host.querySelector('[data-oasis-category="Object"]'), null);
    assert.equal(host.querySelector('[data-tree-toggle="Objects"]').textContent, '[+]');
    host.querySelector('[data-tree-toggle="Objects"]').click();
    assert.ok(host.querySelector('[data-oasis-category="Object"]'));
    assert.equal(host.querySelector('[data-tree-toggle="Objects"]').textContent, '[-]');
    host.querySelector('[data-oasis-category="Actor"]').click();

    // 2. Traditional Dropdown Menu Bar: clicking Edit opens dropdown without duplicating any ref
    const prevCallCount = calls.length;
    host.querySelector('[data-oasis-menu="edit"]').click();
    assert.ok(host.querySelector('[data-menu-panel="edit"]'));
    assert.equal(calls.length, prevCallCount);

    // Clicking File -> Data (Plugins & VFS)... opens centered modal <dialog>
    host.querySelector('[data-oasis-menu="file"]').click();
    const dataMenuItem = Array.from(host.querySelectorAll('.oasis-menu-item')).find((b) =>
      b.textContent.includes('Data (Plugins & VFS)...')
    );
    dataMenuItem.click();
    const modal = host.querySelector('dialog.oasis-ck-modal');
    assert.equal(modal.open, true);
    assert.ok(modal.textContent.includes('OasisVfs Virtual Assets'));
    modal.querySelector('[data-ck-action="close-modal"]').click();
    assert.equal(modal.open, false);

    // World -> Element Table opens Elements modal
    host.querySelector('[data-oasis-menu="world"]').click();
    const elemMenuItem = Array.from(host.querySelectorAll('.oasis-menu-item')).find((b) =>
      b.textContent.includes('Element Table')
    );
    elemMenuItem.click();
    assert.equal(modal.open, true);
    assert.ok(modal.textContent.includes('Iron'));
    modal.querySelector('[data-ck-action="close-modal"]').click();

    // 3. Double-clicking Object Window row opens Base Form Inspector modal
    const sebileRow = host.querySelector('[data-editor-id="sanctuary:actor_sebile"]');
    sebileRow.dispatchEvent(new Event('dblclick', { bubbles: true }));
    assert.equal(modal.open, true);
    assert.ok(modal.textContent.includes('Base Form Properties'));
    assert.ok(modal.textContent.includes('Open in 3D Preview'));
    assert.ok(modal.querySelector('[data-ck-action="send-form-to-program"]'));
    modal.querySelector('[data-ck-action="close-modal"]').click();

    // 4. Double-clicking Cell View placed ref row centers 3D camera
    const cushionRow = host.querySelector('tr[data-ref-id="cushion_north"]');
    cushionRow.dispatchEvent(new Event('dblclick', { bubbles: true }));
    assert.equal(oasisStore.get().cameraCommand?.type, 'center');

    // 5. Element Table icon-only button opens centered modal without hiding 3D Preview or Cell View
    assert.equal(host.querySelector('[data-oasis-tab="pools"]'), null);
    host.querySelector('[data-oasis-tab="elements"]').click();
    assert.equal(modal.open, true);
    assert.ok(modal.textContent.includes('1 primitives registered in core.oesm/elements.yaml'));
    assert.equal(host.querySelector('.oasis-render-pane').hidden, false);
    assert.equal(host.querySelector('.oasis-cell-pane').hidden, false);
    modal.querySelector('[data-ck-action="close-modal"]').click();

    // 6. Gizmo Toolbar buttons & keyboard shortcuts
    host.querySelector('[data-gizmo-mode="rotate"]').click();
    assert.equal(oasisStore.get().gizmoMode, 'rotate');
    host.querySelector('[data-gizmo-mode="scale"]').click();
    assert.equal(oasisStore.get().gizmoMode, 'scale');
    host.querySelector('[data-ck-action="toggle-snap-grid"]').click();
    assert.equal(oasisStore.get().snapGrid, false);

    const screenRoot = host.querySelector('.oasis-screen');
    screenRoot.dispatchEvent(Object.assign(new Event('keydown', { bubbles: true }), { key: 'e' }));
    assert.equal(oasisStore.get().gizmoMode, 'translate');
    screenRoot.dispatchEvent(Object.assign(new Event('keydown', { bubbles: true }), { key: 'q' }));
    assert.equal(oasisStore.get().snapGrid, true);

    // Drop Floor (F) stages y = 0.0 immediately in pendingCellRefEdits (persisted on Ctrl+S)
    screenRoot.dispatchEvent(Object.assign(new Event('keydown', { bubbles: true }), { key: 'f' }));
    assert.equal(oasisStore.get().pendingCellRefEdits?.cushion_north?.position?.[1], 0.14);

    // Drag-and-drop from Object Window into 3D Preview places new ref
    const viewportWrap = host.querySelector('.oasis-viewport-wrap');
    const dropEvt = Object.assign(new Event('drop', { bubbles: true, cancelable: true }), {
      dataTransfer: { getData: (k) => (k === 'text/oasis-editor-id' ? 'sanctuary:item_plush_cushion' : '') },
    });
    viewportWrap.dispatchEvent(dropEvt);
    await new Promise((r) => setTimeout(r, 10));
    assert.ok(calls.some((c) => c.url.includes('/api/oasis/ck/cell_ref') && c.body?.base === 'sanctuary:item_plush_cushion'));

    // Global staging save (Ctrl+S) persists Cell View edits without per-panel Save button
    assert.equal(
      Array.from(host.querySelectorAll('button')).find((b) => b.textContent === 'Save to staging.oesl'),
      undefined
    );
    const prevCallsLen = calls.length;
    document.body.dispatchEvent(
      Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 's', ctrlKey: true })
    );
    await new Promise((r) => setTimeout(r, 10));
    assert.ok(
      calls.slice(prevCallsLen).some((c) => c.url.includes('/api/oasis/ck/cell_ref') && c.body?.ref_id === 'cushion_north')
    );

    // Launch Oasis button
    const launchBtn = Array.from(host.querySelectorAll('button')).find((b) => b.textContent === 'Launch Oasis');
    launchBtn.click();
    await new Promise((r) => setTimeout(r, 10));
    assert.ok(calls.some((c) => c.url.includes('/api/oasis/game/launch')));
    assert.ok(host.textContent.includes('Stop Oasis (PID 4242)'));

    // [L] Light Radii toggle button & KeyL shortcut
    const lightsBtn = host.querySelector('[data-ck-action="toggle-light-radii"]');
    assert.ok(lightsBtn, 'Light Radii toolbar button should exist');
    assert.equal(oasisStore.get().showLightRadii, true);
    lightsBtn.click();
    assert.equal(oasisStore.get().showLightRadii, false);
    screenRoot.dispatchEvent(Object.assign(new Event('keydown', { bubbles: true }), { key: 'l' }));
    assert.equal(oasisStore.get().showLightRadii, true);

    // 7. Capture-phase hotkey priority over global Sanctuary/browser listeners when Oasis is open
    const globalSeen = [];
    const onGlobalKeyDown = (ev) => globalSeen.push(ev.key);
    document.addEventListener('keydown', onGlobalKeyDown);
    try {
      const ctrlO = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'o', ctrlKey: true });
      document.body.dispatchEvent(ctrlO);
      assert.equal(ctrlO.defaultPrevented, true);
      assert.equal(oasisStore.get().activeModal, 'plugins');
      assert.deepEqual(globalSeen, []);
      document.body.dispatchEvent(Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Escape' }));
      assert.equal(oasisStore.get().activeModal, null);

      const ctrlN = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'n', ctrlKey: true });
      document.body.dispatchEvent(ctrlN);
      assert.equal(ctrlN.defaultPrevented, true);
      assert.equal(oasisStore.get().activeModal, 'object_create');
      assert.deepEqual(globalSeen, []);
      document.body.dispatchEvent(Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Escape' }));
      assert.equal(oasisStore.get().activeModal, null);

      const prevCellCalls = calls.filter((c) => c.url.includes('/api/oasis/ck/cell_ref')).length;
      const ctrlS = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 's', ctrlKey: true });
      document.body.dispatchEvent(ctrlS);
      await new Promise((r) => setTimeout(r, 10));
      assert.equal(ctrlS.defaultPrevented, true);
      assert.equal(calls.filter((c) => c.url.includes('/api/oasis/ck/cell_ref')).length, prevCellCalls + 1);
      assert.deepEqual(globalSeen, []);

      // Outside text input (e.g. Program chat composer) is not intercepted while Oasis is visible
      const outerInput = document.createElement('textarea');
      document.body.appendChild(outerInput);
      const outerCtrlS = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 's', ctrlKey: true });
      outerInput.dispatchEvent(outerCtrlS);
      assert.equal(outerCtrlS.defaultPrevented, false);
      assert.deepEqual(globalSeen, ['s']);
      outerInput.remove();

      // When Oasis is hidden/inactive, global listeners receive keys normally
      globalSeen.length = 0;
      host.hidden = true;
      const hiddenCtrlO = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'o', ctrlKey: true });
      document.body.dispatchEvent(hiddenCtrlO);
      assert.equal(hiddenCtrlO.defaultPrevented, false);
      assert.deepEqual(globalSeen, ['o']);
      host.hidden = false;
    } finally {
      document.removeEventListener('keydown', onGlobalKeyDown);
    }
  } finally {
    globalThis.fetch = prevFetch;
    handle.destroy();
  }
});

test('object and item inline lights render at transformed world positions in Cell and Object Preview', () => {
  const records = [
    { editor_id: 'core:light', record_type: 'Light', data: { color_rgb: [255, 255, 255] } },
    {
      editor_id: 'core:brazier',
      record_type: 'Object',
      data: {
        mesh_path: 'brazier.glb',
        lights: [
          { ref_id: 'off', light: 'core:light', offset_m: [0, 1, 0], enabled: false },
          { ref_id: 'on', light: 'core:light', offset_m: [1, 2, 0] },
        ],
      },
    },
    {
      editor_id: 'core:cell',
      record_type: 'Cell',
      data: {
        placed_refs: [
          { ref_id: 'first', base: 'core:brazier', position: [10, 0, 5], rotation_deg: [0, 90, 0], scale: 2 },
          { ref_id: 'disabled', base: 'core:brazier', disabled: true },
        ],
      },
    },
  ];
  const state = {
    catalog: { records },
    previewMode: 'cell',
    activeCellId: 'core:cell',
    selectedRefId: 'first',
    hideAbovePlane: true,
    activePlane: 0,
  };
  const cellResult = collectPreviewDraws(state);
  const near = (a, b) => assert.ok(Math.abs(a - b) < 1e-5, `${a} != ${b}`);
  assert.equal(cellResult.draws.filter((draw) => draw.meshPath === 'brazier.glb').length, 1);
  assert.equal(cellResult.lights.length, 1);
  // yaw 90 deg rotates offset [1, 2, 0] * scale 2 -> [0, 4, -2] + pos [10, 0, 5] = [10, 4, 3]
  cellResult.lights[0].position.forEach((v, i) => near(v, [10, 4, 3][i]));

  const isolated = collectPreviewDraws({ ...state, previewMode: 'object', selectedObjectId: 'core:brazier' });
  assert.equal(isolated.draws.filter((draw) => draw.meshPath === 'brazier.glb').length, 1);
  assert.equal(isolated.lights.length, 1);
  isolated.lights[0].position.forEach((v, i) => near(v, [1, 2, 0][i]));
});

test('collectPreviewDraws resolves separate Object geometry and Light+Heat emitters', () => {
  const state = {
    previewMode: 'cell',
    activeCellId: 'sanctuary:cell_sanctuary_pool',
    selectedObjectId: null,
    selectedRefId: 'sebile_01',
    liveRefTransform: null,
    catalog: {
      light_placer_rules: [],
      records: [
        {
          editor_id: 'sanctuary:object_ember_brazier',
          record_type: 'Object',
          data: {
            mesh_path: 'meshes/furniture/ember_brazier.glb',
            light: 'sanctuary:light_ember_brazier',
            parts: {
              bowl: { material_mg: { Fe: 1200000 }, pigment_rgb: [0.24, 0.21, 0.2], diffuse_map: 'textures/forged/brazier_d.png' },
            },
          },
        },
        {
          editor_id: 'sanctuary:light_ember_brazier',
          record_type: 'Light',
          data: {
            light_kind: { type: 'omni' },
            color_rgb: [255, 143, 56],
            lumen_fade: 28,
            radius_m: 8.5,
            emit_offset: [0, 0.54, 0],
            heat_temp_k: 950,
          },
        },
        {
          editor_id: 'sanctuary:light_pool_glow',
          record_type: 'Light',
          data: { light_kind: { type: 'omni' }, color_rgb: [56, 148, 255], lumen_fade: 4.8, radius_m: 5.5 },
        },
        {
          editor_id: 'sanctuary:actor_sebile',
          record_type: 'Actor',
          data: {
            sex: 'female',
            body_morphs: { Regular: 0.35, Athletic: 0.65 },
            body_meshes: {
              body: 'meshes/actors/humanoid/female_body.glb',
              hair: 'meshes/actors/sebile/long_fae_hair.glb',
              eyes: 'meshes/actors/humanoid/female_eyes.glb',
              arm_l: 'meshes/actors/humanoid/female_arm_l.glb',
            },
            body_parts: {
              body: { material_mg: { Bio: 4000000, H2O: 1000000 } },
              hair: { material_mg: { Bio: 320000 }, pigment_rgb: [0.84, 0.88, 0.95] },
              eyes: { material_mg: { Bio: 40000 }, diffuse_map: 'textures/actors/sebile/violet_eye_d.png' },
            },
            skin_albedo_path: 'textures/actors/humanoid/female_skin_albedo.png',
          },
        },
        {
          editor_id: 'sanctuary:cell_sanctuary_pool',
          record_type: 'Cell',
          data: {
            placed_refs: [
              { ref_id: 'brazier_nw', base: 'sanctuary:object_ember_brazier', position: [-4, 0.5, -4], rotation_deg: [0, 0, 0], scale: 1 },
              { ref_id: 'pool_glow_01', base: 'sanctuary:light_pool_glow', position: [0, 0.22, 0], rotation_deg: [0, 0, 0], scale: 1 },
              { ref_id: 'sebile_01', base: 'sanctuary:actor_sebile', position: [0, 0, -3], rotation_deg: [0, 0, 0], scale: 1, body_morphs: { Luscious: 0.4 } },
            ],
          },
        },
      ],
    },
  };

  const res = collectPreviewDraws(state);
  assert.equal(res.lights.length, 2);
  const brazierLight = res.lights.find((l) => l.position[0] === -4);
  assert.ok(brazierLight);
  assert.ok(Math.abs(brazierLight.position[1] - 1.04) < 1e-5);
  const brazierDraw = res.draws.find((d) => d.refId === 'brazier_nw');
  assert.ok(brazierDraw);
  assert.equal(brazierDraw.meshPath, 'meshes/furniture/ember_brazier.glb');
  assert.equal(brazierDraw.skinPaths?.albedo, 'textures/forged/brazier_d.png');
  const poolLight = res.lights.find((l) => l.position[0] === 0 && Math.abs(l.position[1] - 0.22) < 1e-5);
  assert.ok(poolLight);
  const actorDraw = res.draws.find((d) => d.meshPath === 'meshes/actors/humanoid/female_body.glb');
  assert.ok(actorDraw);
  assert.deepEqual(actorDraw.morphWeights, { Regular: 0.35, Athletic: 0.65, Luscious: 0.4 });
  assert.equal(actorDraw.skinPaths.albedo, 'textures/actors/humanoid/female_skin_albedo.png');
  assert.ok(Math.abs(actorDraw.elemRatios[0] - 1.0) < 1e-5);
  assert.ok(Math.abs(actorDraw.elemRatios[3] - 0.0) < 1e-5);
  const hairDraw = res.draws.find((d) => d.meshPath === 'meshes/actors/sebile/long_fae_hair.glb');
  assert.ok(hairDraw);
  assert.equal(hairDraw.matClass, 2.0);
  const eyeDraw = res.draws.find((d) => d.meshPath === 'meshes/actors/humanoid/female_eyes.glb');
  assert.ok(eyeDraw);
  assert.equal(eyeDraw.skinPaths?.albedo, 'textures/actors/sebile/violet_eye_d.png');
  const armDraw = res.draws.find((d) => d.meshPath === 'meshes/actors/humanoid/female_arm_l.glb');
  assert.equal(armDraw.skinPaths?.albedo, 'textures/actors/humanoid/female_skin_albedo.png');

  const liveResult = collectPreviewDraws({
    ...state,
    liveRefTransform: {
      ref_id: 'sebile_01',
      body_morphs: { Waist: 0.91 },
    },
  });
  const liveBodyDraw = liveResult.draws.find((d) => d.meshPath === 'meshes/actors/humanoid/female_body.glb');
  assert.deepEqual(liveBodyDraw.morphWeights, { Regular: 0.35, Athletic: 0.65, Waist: 0.91 });
});

test('shield animation previews resolve referenced equip metadata and attach to the left forearm', () => {
  const skeleton = {
    bones: [
      { name: 'Root', parent: null, rest_pos: [0, 0, 0] },
      { name: 'Forearm.L', parent: 'Root', rest_pos: [1, 2, 3] },
      { name: 'ShieldNode.L', parent: 'Forearm.L', rest_pos: [0, 0, 0] },
      { name: 'Hand.L', parent: 'Forearm.L', rest_pos: [10, 0, 0] },
      { name: 'WeaponHand.R', parent: 'Root', rest_pos: [-10, 0, 0] },
      { name: 'EquipNode.R', parent: 'WeaponHand.R', rest_pos: [0, 0, 0] },
      { name: 'EquipNode.L', parent: 'Hand.L', rest_pos: [0, 0, 0] },
    ],
  };
  const shield = {
    editor_id: 'core:item_aegis_shield',
    record_type: 'Item',
    data: {
      mesh_path: 'meshes/weapons/sanctuary_aegis_shield.glb',
      activators: [
        {
          id: 'grip_strap',
          activator: 'core:activator_equip_aegis_shield',
          offset: [0, 0, -0.042],
        },
      ],
    },
  };
  const records = [
    { editor_id: 'core:actor_visitor_template', record_type: 'Actor', data: { body_meshes: {} } },
    shield,
    {
      editor_id: 'core:activator_equip_aegis_shield',
      record_type: 'Activator',
      data: {
        activator_kind: 'pickup',
        equip_slot: 'left_hand',
        weapon_class: 'shield',
        grip_euler_deg: [0, 90, 0],
      },
    },
    ...['shield_carry', 'shield_block'].map((clipName) => ({
      editor_id: `core:anim_${clipName}`,
      record_type: 'Animation',
      data: {
        clip_name: clipName,
        duration_s: 2.4,
        preview_weapon: shield.editor_id,
        tracks: {},
      },
    })),
  ];

  for (const clipName of ['shield_carry', 'shield_block']) {
    const editorId = `core:anim_${clipName}`;
    const result = collectPreviewDraws({
      catalog: { records, skeleton },
      previewMode: 'object',
      selectedObjectId: editorId,
      animEditor: { editorId, tracks: {}, timeS: 0 },
    });
    const shieldDraw = result.draws.find((draw) => draw.meshPath === shield.data.mesh_path);
    assert.ok(shieldDraw?.customModelMat, `${clipName} should draw the preview shield`);
    assert.ok(Math.abs(shieldDraw.customModelMat[12] - 1.1) < 0.15);
    assert.ok(Math.abs(shieldDraw.customModelMat[13] - 1.87) < 0.01);
  }
});

test('pickRenderedDraw and pickPlacedRef hit centered props, pillars, actors, and lights and select by Editor ID in Cell View', async () => {
  const records = [
    {
      editor_id: 'sanctuary:object_stone_chamber_floor',
      record_type: 'Object',
      data: { mesh_path: 'meshes/architecture/chamber_floor.glb', dimensions_m: [14.0, 6.2, 14.0] },
    },
    {
      editor_id: 'core:object_pool_basin_rim',
      record_type: 'Object',
      data: { mesh_path: 'meshes/architecture/pool_basin_rim.glb', dimensions_m: [6.8, 0.32, 6.8] },
    },
    {
      editor_id: 'sanctuary:object_basalt_pillar',
      record_type: 'Object',
      data: { mesh_path: 'meshes/architecture/basalt_pillar.glb', dimensions_m: [0.85, 5.2, 0.85] },
    },
    {
      editor_id: 'sanctuary:object_ember_brazier',
      record_type: 'Object',
      data: { mesh_path: 'meshes/furniture/ember_brazier.glb', dimensions_m: [0.65, 1.05, 0.65], light: 'sanctuary:light_ember_brazier' },
    },
    {
      editor_id: 'sanctuary:light_ember_brazier',
      record_type: 'Light',
      data: { emit_offset: [0, 0.54, 0] },
    },
    {
      editor_id: 'sanctuary:light_pool_glow',
      record_type: 'Light',
      data: { light_kind: { type: 'omni' }, color_rgb: [56, 148, 255], lumen_fade: 4.8, radius_m: 5.5 },
    },
    {
      editor_id: 'sanctuary:actor_sebile',
      record_type: 'Actor',
      data: { sex: 'female', body_meshes: { body: 'meshes/actors/humanoid/female_body.glb' } },
    },
    {
      editor_id: 'sanctuary:cell_sanctuary_pool',
      record_type: 'Cell',
      data: {
        display_name: 'The Sanctuary',
        placed_refs: [
          { ref_id: 'floor_01', base: 'sanctuary:object_stone_chamber_floor', position: [0, -0.2, 0], rotation_deg: [0, 0, 0], scale: 1 },
          { ref_id: 'pool_rim_01', base: 'core:object_pool_basin_rim', position: [0, 0.05, 0], rotation_deg: [0, 0, 0], scale: 1 },
          { ref_id: 'pillar_nw', base: 'sanctuary:object_basalt_pillar', position: [-5.2, 2.5, -5.2], rotation_deg: [0, 0, 0], scale: 1 },
          { ref_id: 'brazier_nw', base: 'sanctuary:object_ember_brazier', position: [-4.2, 0.52, -4.2], rotation_deg: [0, 0, 0], scale: 1 },
          { ref_id: 'pool_glow_01', base: 'sanctuary:light_pool_glow', position: [0, 0.22, 0], rotation_deg: [0, 0, 0], scale: 1 },
          { ref_id: 'sebile_01', base: 'sanctuary:actor_sebile', position: [0, 0, -3.35], rotation_deg: [0, 0, 0], scale: 1 },
        ],
      },
    },
  ];
  const byId = new Map(records.map((r) => [r.editor_id, r]));
  const placedRefs = records.find((r) => r.record_type === 'Cell').data.placed_refs;

  // 1. Centered AABB fallback checks: brazier at y=0.52, lower half of pillar at y=1.0, sebile at y=0.9, pool_glow at y=0.22
  const brazierHit = pickPlacedRef([-4.2, 0.52, -1.0], [0, 0, -1], placedRefs, byId);
  assert.deepEqual({ refId: brazierHit?.refId, editorId: brazierHit?.editorId }, { refId: 'brazier_nw', editorId: 'sanctuary:object_ember_brazier' });

  const pillarHit = pickPlacedRef([-5.2, 1.0, -2.0], [0, 0, -1], placedRefs, byId);
  assert.deepEqual({ refId: pillarHit?.refId, editorId: pillarHit?.editorId }, { refId: 'pillar_nw', editorId: 'sanctuary:object_basalt_pillar' });

  const sebileHit = pickPlacedRef([0, 0.9, 0], [0, 0, -1], placedRefs, byId);
  assert.deepEqual({ refId: sebileHit?.refId, editorId: sebileHit?.editorId }, { refId: 'sebile_01', editorId: 'sanctuary:actor_sebile' });

  const glowHit = pickPlacedRef([0, 2.0, 0], [0, -1, 0], placedRefs, byId);
  assert.deepEqual({ refId: glowHit?.refId, editorId: glowHit?.editorId }, { refId: 'pool_glow_01', editorId: 'sanctuary:light_pool_glow' });

  // 2. Ray-triangle picking distinguishes hollow rim from floor inside the opening
  const gpuMeshes = new Map([
    [
      'meshes/architecture/chamber_floor.glb',
      {
        bounds: { min: [-7, -0.2, -7], max: [7, 0.2, 7] },
        positions: new Float32Array([-7, 0.2, -7, 7, 0.2, -7, 7, 0.2, 7, -7, 0.2, 7]),
        indices: new Uint32Array([0, 2, 1, 0, 3, 2]),
      },
    ],
    [
      'meshes/architecture/pool_basin_rim.glb',
      {
        bounds: { min: [-3.4, -0.14, -3.4], max: [3.4, 0.14, 3.4] },
        // Single rim bar along north edge (z in [-3.4, -3.0]), leaving center (0,0) open
        positions: new Float32Array([-3.4, 0.14, -3.4, 3.4, 0.14, -3.4, 3.4, 0.14, -3.0, -3.4, 0.14, -3.0]),
        indices: new Uint32Array([0, 2, 1, 0, 3, 2]),
      },
    ],
  ]);
  const draws = [
    { refId: 'floor_01', editorId: 'sanctuary:object_stone_chamber_floor', _meshKey: 'meshes/architecture/chamber_floor.glb', pos: [0, -0.2, 0], rotDeg: [0, 0, 0], scale: [1, 1, 1], isWater: 0 },
    { refId: 'pool_rim_01', editorId: 'core:object_pool_basin_rim', _meshKey: 'meshes/architecture/pool_basin_rim.glb', pos: [0, 0.05, 0], rotDeg: [0, 0, 0], scale: [1, 1, 1], isWater: 0 },
  ];
  const rimHit = pickRenderedDraw([0, 3.0, -3.2], [0, -1, 0], draws, gpuMeshes, [placedRefs[0], placedRefs[1]], byId);
  assert.equal(rimHit?.refId, 'pool_rim_01');
  assert.equal(rimHit?.editorId, 'core:object_pool_basin_rim');

  const centerFloorHit = pickRenderedDraw([0, 3.0, 0], [0, -1, 0], draws, gpuMeshes, [placedRefs[0], placedRefs[1]], byId);
  assert.equal(centerFloorHit?.refId, 'floor_01');
  assert.equal(centerFloorHit?.editorId, 'sanctuary:object_stone_chamber_floor');

  // 3. Selecting a Cell View row updates selectedRefId + selectedObjectId and clears blocking refFilter
  const dom = installMockDom();
  resetOasisStoreForTests();
  const doc = dom.document;
  const host = doc.createElement('div');
  doc.body.appendChild(host);
  const handle = mountOasisScreen(host, { skipInitialFetch: true });
  try {
    oasisStore.set({
      status: 'ready',
      refFilter: 'nonmatching_filter',
      catalog: { records, plugins: [], vfs_assets: [] },
    });
    // Clicking Cell View row after clearing filter (or calling select via row) selects both refId and Editor ID
    oasisStore.set({ refFilter: '' });
    const brazierRow = host.querySelector('tr[data-ref-id="brazier_nw"][data-editor-id="sanctuary:object_ember_brazier"]');
    assert.ok(brazierRow);
    brazierRow.click();
    assert.equal(oasisStore.get().selectedRefId, 'brazier_nw');
    assert.equal(oasisStore.get().selectedObjectId, 'sanctuary:object_ember_brazier');
    const selectedHead = host.querySelector('[data-selected-editor-id]');
    assert.equal(selectedHead?.textContent, 'sanctuary:object_ember_brazier');
  } finally {
    handle.destroy();
  }
});

test('Object Window right-click context menu supports New, Copy, and Delete via /api/oasis/ck/object', async () => {
  const dom = installMockDom();
  resetOasisStoreForTests();
  const prevFetch = globalThis.fetch;
  const calls = [];

  const baseRecords = [
    {
      form_id: '0x00000104',
      editor_id: 'sanctuary:item_plush_cushion',
      record_type: 'Item',
      defining_plugin: 'core',
      override_chain: ['core'],
      data: {
        item_class: 'Furniture',
        mesh_archetype: 'cushion_round',
        mesh_path: 'meshes/furniture/plush_cushion.glb',
        dimensions_m: [0.95, 0.24, 0.95],
        parts: { cover: { material_mg: { Bio: 1200000 } } },
      },
    },
    {
      form_id: '0x01000300',
      editor_id: 'sanctuary:cell_sanctuary_pool',
      record_type: 'Cell',
      defining_plugin: 'sanctuary',
      override_chain: ['sanctuary'],
      data: { display_name: 'The Sanctuary', placed_refs: [] },
    },
  ];

  globalThis.fetch = async (url, opts = {}) => {
    const u = String(url);
    const body = opts.body ? JSON.parse(opts.body) : null;
    calls.push({ url: u, method: opts.method || 'GET', body });
    if (u.includes('/api/oasis/ck/object')) {
      if (body.action === 'copy') {
        return new Response(
          JSON.stringify({
            ok: true,
            created_editor_id: 'staging:item_plush_cushion_copy',
            records: [
              ...baseRecords,
              {
                form_id: '0xFE000001',
                editor_id: 'staging:item_plush_cushion_copy',
                record_type: 'Item',
                defining_plugin: 'staging',
                override_chain: ['staging'],
                data: baseRecords[0].data,
              },
            ],
            elements: [{ symbol: 'AlSi' }],
            vfs_assets: [{ virtual_path: 'meshes/furniture/plush_cushion.glb' }],
          }),
          { status: 200, headers: { 'content-type': 'application/json' } }
        );
      }
      if (body.action === 'create') {
        return new Response(
          JSON.stringify({
            ok: true,
            created_editor_id: body.editor_id,
            records: [
              ...baseRecords,
              {
                form_id: '0xFE000002',
                editor_id: body.editor_id,
                record_type: body.record_type,
                defining_plugin: 'staging',
                override_chain: ['staging'],
                data: body.data,
              },
            ],
            elements: [{ symbol: 'AlSi' }],
            vfs_assets: [{ virtual_path: 'meshes/furniture/plush_cushion.glb' }],
          }),
          { status: 200, headers: { 'content-type': 'application/json' } }
        );
      }
      if (body.action === 'delete') {
        return new Response(
          JSON.stringify({
            ok: true,
            deleted_editor_id: body.editor_id,
            records: baseRecords.filter((r) => r.editor_id !== body.editor_id),
            elements: [{ symbol: 'AlSi' }],
            vfs_assets: [{ virtual_path: 'meshes/furniture/plush_cushion.glb' }],
          }),
          { status: 200, headers: { 'content-type': 'application/json' } }
        );
      }
    }
    return new Response(JSON.stringify({ ok: true }), { status: 200, headers: { 'content-type': 'application/json' } });
  };

  const doc = dom.document;
  const host = doc.createElement('div');
  doc.body.appendChild(host);
  const handle = mountOasisScreen(host, { skipInitialFetch: true });

  try {
    oasisStore.set({
      status: 'ready',
      catalog: {
        records: baseRecords,
        elements: [{ symbol: 'AlSi' }],
        vfs_assets: [{ virtual_path: 'meshes/furniture/plush_cushion.glb' }],
        plugins: [],
      },
    });

    host.querySelector('[data-oasis-category="Object"]').click();
    const row = host.querySelector('[data-editor-id="sanctuary:item_plush_cushion"]');
    assert.ok(row);
    row.dispatchEvent(Object.assign(new Event('contextmenu', { bubbles: true, cancelable: true }), { clientX: 160, clientY: 220 }));
    const ctx = host.querySelector('.oasis-context-menu');
    assert.equal(ctx.hidden, false);
    assert.ok(ctx.querySelector('[data-ctx-action="new"]'));
    assert.ok(ctx.querySelector('[data-ctx-action="copy"]'));
    assert.ok(ctx.querySelector('[data-ctx-action="delete"]'));

    // Copy
    ctx.querySelector('[data-ctx-action="copy"]').click();
    await new Promise((r) => setTimeout(r, 10));
    assert.ok(calls.some((c) => c.url.includes('/api/oasis/ck/object') && c.body?.action === 'copy' && c.body?.source_editor_id === 'sanctuary:item_plush_cushion'));
    assert.equal(oasisStore.get().selectedObjectId, 'staging:item_plush_cushion_copy');

    // New...
    row.dispatchEvent(Object.assign(new Event('contextmenu', { bubbles: true, cancelable: true }), { clientX: 160, clientY: 220 }));
    ctx.querySelector('[data-ctx-action="new"]').click();
    const modal = host.querySelector('dialog.oasis-ck-modal');
    assert.equal(modal.open, true);
    const categorySel = modal.querySelector('[data-field="create-category"]');
    assert.ok(Array.from(categorySel.children).some((o) => o.value === 'Object'));
    assert.ok(Array.from(categorySel.children).some((o) => o.value === 'Sound'));
    assert.ok(!Array.from(categorySel.children).some((o) => o.value === 'Activator'));
    categorySel.value = 'Sound';
    categorySel.dispatchEvent(new Event('change', { bubbles: true }));
    assert.equal(JSON.parse(modal.querySelector('textarea').value).max_distance_m, 14.0);
    categorySel.value = 'Object';
    categorySel.dispatchEvent(new Event('change', { bubbles: true }));
    assert.equal(JSON.parse(modal.querySelector('textarea').value).mesh_archetype, 'box');
    const idInp = modal.querySelector('[data-field="create-editor-id"]');
    idInp.value = 'staging:object_custom';
    modal.querySelector('[data-ck-action="confirm-create-object"]').click();
    await new Promise((r) => setTimeout(r, 10));
    assert.ok(calls.some((c) => c.url.includes('/api/oasis/ck/object') && c.body?.action === 'create' && c.body?.record_type === 'Object' && c.body?.editor_id === 'staging:object_custom'));

    // Delete...
    const delRow = host.querySelector('[data-editor-id="staging:object_custom"]');
    assert.ok(delRow);
    delRow.dispatchEvent(Object.assign(new Event('contextmenu', { bubbles: true, cancelable: true }), { clientX: 160, clientY: 220 }));
    ctx.querySelector('[data-ctx-action="delete"]').click();
    assert.equal(modal.open, true);
    modal.querySelector('[data-ck-action="confirm-delete-object"]').click();
    await new Promise((r) => setTimeout(r, 10));
    assert.ok(calls.some((c) => c.url.includes('/api/oasis/ck/object') && c.body?.action === 'delete' && c.body?.editor_id === 'staging:object_custom'));
  } finally {
    globalThis.fetch = prevFetch;
    handle.destroy();
  }
});

test('Dollhouse cutaway ray-picking ignores back-facing chamber_floor triangles to select interior props', () => {
  const rayOrigin = [0, 0.5, 10];
  const rayDir = [0, 0, -1];
  const gpuMeshes = new Map([
    [
      'chamber_floor',
      {
        bounds: { min: [-2, -2, 4.9], max: [2, 2, 5.1] },
        positions: new Float32Array([-2, -2, 5, -2, 2, 5, 2, -2, 5]),
        indices: new Uint16Array([0, 1, 2]),
      },
    ],
    [
      'cushion',
      {
        bounds: { min: [-1, -1, -0.5], max: [1, 1, 0.5] },
        positions: new Float32Array([-1, -1, 0, 1, -1, 0, 0, 2, 0]),
        indices: new Uint16Array([0, 1, 2]),
      },
    ],
  ]);
  const draws = [
    {
      refId: 'floor_01',
      editorId: 'sanctuary:object_stone_chamber_floor',
      _meshKey: 'chamber_floor',
      pos: [0, 0, 0],
      rotDeg: [0, 0, 0],
      scale: [1, 1, 1],
    },
    {
      refId: 'cushion_north',
      editorId: 'sanctuary:item_plush_cushion',
      _meshKey: 'cushion',
      pos: [0, 0, 0],
      rotDeg: [0, 0, 0],
      scale: [1, 1, 1],
    },
  ];
  const hit = pickRenderedDraw(rayOrigin, rayDir, draws, gpuMeshes);
  assert.equal(hit?.refId, 'cushion_north');
});

test('Object Forge drawer supports physical Objects and separate Light+Heat Forms', async () => {
  const dom = installMockDom();
  resetOasisStoreForTests();
  const prevFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u.includes('/api/oasis/ck/forge3d/status')) {
      return new Response(
        JSON.stringify({ ok: true, dcc_ready: false }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    return new Response(JSON.stringify({ ok: true }), { status: 200, headers: { 'content-type': 'application/json' } });
  };

  const doc = dom.document;
  const host = doc.createElement('div');
  doc.body.appendChild(host);
  const handle = mountOasisScreen(host, { skipInitialFetch: true });

  try {
    oasisStore.set({
      status: 'ready',
      catalog: {
        records: [
          {
            form_id: '0x00000106',
            editor_id: 'core:item_runed_warhammer',
            record_type: 'Item',
            defining_plugin: 'core',
            winning_plugin: 'core',
            override_chain: ['core'],
            data: { item_class: 'Weapon', mesh_path: 'meshes/weapons/runed_warhammer.glb', dimensions_m: [0.28, 1.35, 0.14] },
          },
          {
            form_id: '0x00000501',
            editor_id: 'sanctuary:light_ember_brazier',
            record_type: 'Light',
            defining_plugin: 'core',
            winning_plugin: 'core',
            override_chain: ['core'],
            data: {
              light_kind: { type: 'omni' },
              color_rgb: [226, 140, 63],
              lumen_fade: 22,
              radius_m: 9.5,
              emit_offset: [0, 0.54, 0],
              heat_temp_k: 950,
            },
          },
          {
            form_id: '0x00000506',
            editor_id: 'sanctuary:object_ember_brazier',
            record_type: 'Object',
            defining_plugin: 'core',
            winning_plugin: 'core',
            override_chain: ['core'],
            data: {
              display_name: 'Iron Brazier',
              mesh_path: 'meshes/furniture/ember_brazier.glb',
              dimensions_m: [0.65, 1.05, 0.65],
              light: 'sanctuary:light_ember_brazier',
            },
          },
        ],
        elements: [{ symbol: 'Fe' }],
        vfs_assets: [],
        plugins: [],
      },
    });

    // No standalone Forge 3D button in Object Window, and drawer is hidden in Cell mode
    assert.equal(host.querySelector('[data-ck-action="open-forge-3d"]'), null);
    assert.equal(host.querySelector('.oasis-object-forge-drawer'), null);

    // Context menu "Open in 3D Preview" isolates core:item_runed_warhammer and opens attached drawer
    host.querySelector('[data-oasis-category="Weapon"]').click();
    const hammerRow = host.querySelector('[data-editor-id="core:item_runed_warhammer"]');
    assert.ok(hammerRow);
    hammerRow.dispatchEvent(Object.assign(new Event('contextmenu', { bubbles: true, cancelable: true }), { clientX: 140, clientY: 200 }));
    const ctxOpen3d = host.querySelector('.oasis-context-menu [data-ctx-action="open-3d"]');
    assert.ok(ctxOpen3d);
    assert.equal(ctxOpen3d.textContent, 'Open in 3D Preview');
    assert.equal(host.querySelector('.oasis-context-menu [data-ctx-action="isolate"]'), null);
    ctxOpen3d.click();
    await new Promise((r) => setTimeout(r, 15));

    assert.equal(host.querySelector('dialog.oasis-ck-modal').open, false);
    const drawer = host.querySelector('.oasis-render-pane .oasis-object-forge-drawer');
    assert.ok(drawer);
    assert.equal(drawer.dataset.targetEditorId, 'core:item_runed_warhammer');
    const importBtn = drawer.querySelector('[data-ck-action="forge-import-glb"]');
    const importInp = drawer.querySelector('input[data-forge-field="import_files"]');
    assert.ok(importBtn);
    assert.ok(importInp);
    assert.equal(importInp.multiple, true);
    assert.equal(drawer.querySelector('[data-forge-map="diffuse"]'), null);
    assert.equal(drawer.textContent.includes('Blender/Mixar'), false);
    let pickerOpened = false;
    importInp.click = () => {
      pickerOpened = true;
    };
    importBtn.click();
    assert.equal(pickerOpened, true);

    // Isolating a Light+Heat object shows Emitter & Heat controls (emit_offset + heat_temp_k)
    oasisStore.set({ selectedObjectId: 'sanctuary:light_ember_brazier', previewMode: 'object', forge3d: { ...oasisStore.get().forge3d, tab: 'emitter' } });
    const lightDrawer = host.querySelector('.oasis-render-pane .oasis-object-forge-drawer');
    assert.ok(lightDrawer);
    assert.equal(lightDrawer.querySelector('[data-forge-field="emit-y"]')?.value, '0.540');
    assert.equal(lightDrawer.querySelector('[data-forge-field="heat-k"]')?.value, '950');
    assert.ok(lightDrawer.querySelector('[data-ck-action="save-light-emitter"]'));
  } finally {
    globalThis.fetch = prevFetch;
    handle.destroy();
  }
});


test('Oasis Builder manual compile shows progress bar and save actions show feedback pill', async () => {
  const dom = installMockDom();
  resetOasisStoreForTests();
  const prevFetch = globalThis.fetch;

  let resolveCompile;
  const compileGate = new Promise((r) => {
    resolveCompile = r;
  });

  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u.includes('/api/oasis/validate')) {
      return new Response(JSON.stringify({ ok: true, record_count: 43, warnings: [], errors: [] }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    if (u.includes('/api/oasis/compile')) {
      await compileGate;
      return new Response(JSON.stringify({ ok: true, compile_ms: 19 }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    return new Response(
      JSON.stringify({
        ok: true,
        elements: [],
        records: [
          {
            form_id: '0x01000300',
            editor_id: 'sanctuary:cell_sanctuary_pool',
            record_type: 'Cell',
            override_chain: ['sanctuary'],
            data: {
              display_name: 'The Sanctuary',
              placed_refs: [
                { ref_id: 'cushion_north', base: 'sanctuary:item_plush_cushion', position: [-1.3, 0.45, -3.55], rotation_deg: [0, 18, 0], scale: 1.0, disabled: false },
              ],
            },
          },
        ],
        plugins: [],
        vfs_assets: [],
      }),
      { status: 200, headers: { 'content-type': 'application/json' } }
    );
  };

  const doc = dom.document;
  const host = doc.createElement('div');
  doc.body.appendChild(host);
  const handle = mountOasisScreen(host, { skipInitialFetch: true });

  try {
    const compileBtn = host.querySelector('[data-ck-action="compile"]');
    assert.ok(compileBtn);
    compileBtn.click();
    await new Promise((r) => setTimeout(r, 10));

    const prog = host.querySelector('.oasis-toolbar-feedback [role="progressbar"]');
    assert.ok(prog);
    assert.equal(prog.hidden, false);
    assert.equal(compileBtn.disabled, true);
    assert.ok(prog.textContent.includes('Packing world.opak'));
    host.querySelector('[data-oasis-menu="file"]').click();
    const reloadItem = [...host.querySelectorAll('.oasis-menu-item')].find((item) =>
      item.textContent.includes('Reload Oasis')
    );
    assert.equal(reloadItem.disabled, true);

    resolveCompile();
    await new Promise((r) => setTimeout(r, 20));

    assert.equal(prog.hidden, true);
    assert.equal(compileBtn.disabled, false);
    const pill = host.querySelector('.oasis-toolbar-feedback .oasis-save-pill.is-ok');
    assert.ok(pill);
    assert.equal(pill.hidden, false);
    assert.ok(pill.textContent.includes('Compiled world.opak'));

    const { saveCellRefEdit } = await import('#oasis/state/oasisStore.js');
    await saveCellRefEdit({ ref_id: 'cushion_north', position: [-1.2, 0.45, -3.55] });
    assert.ok(pill.textContent.includes('Saved cushion_north to active plugin'));
  } finally {
    resetOasisStoreForTests();
    globalThis.fetch = prevFetch;
    handle.destroy();
  }
});

test('File > Reload Oasis recompiles with export_blends, refreshes the catalog, and advances the asset revision', async () => {
  const dom = installMockDom();
  resetOasisStoreForTests();
  const prevFetch = globalThis.fetch;
  const calls = [];

  globalThis.fetch = async (url, options = {}) => {
    const path = String(url);
    calls.push({ path, method: options.method || 'GET', body: options.body ? JSON.parse(options.body) : null });
    if (path.includes('/api/oasis/validate')) {
      return new Response(JSON.stringify({ ok: true, record_count: 1, warnings: [], errors: [] }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    if (path.includes('/api/oasis/compile')) {
      return new Response(JSON.stringify({ ok: true, compile_ms: 12 }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    return new Response(
      JSON.stringify({
        ok: true,
        elements: [],
        records: [{ editor_id: 'core:test_object', record_type: 'Object', data: {} }],
        plugins: [],
        vfs_assets: [],
      }),
      { status: 200, headers: { 'content-type': 'application/json' } }
    );
  };

  const host = dom.document.createElement('div');
  dom.document.body.appendChild(host);
  const handle = mountOasisScreen(host, { skipInitialFetch: true });

  try {
    oasisStore.set({ assetRev: 3 });
    host.querySelector('[data-oasis-menu="file"]').click();
    const reloadItem = [...host.querySelectorAll('.oasis-menu-item')].find((item) =>
      item.textContent.includes('Reload Oasis')
    );
    assert.ok(reloadItem);
    reloadItem.click();

    await new Promise((resolve) => setTimeout(resolve, 20));

    assert.deepEqual(
      calls.map(({ path, method }) => [path.split('?')[0], method]),
      [
        ['/api/oasis/validate', 'POST'],
        ['/api/oasis/compile', 'POST'],
        ['/api/oasis/ck/catalog', 'GET'],
      ]
    );
    assert.deepEqual(calls[1].body, { export_blends: true });
    assert.equal(oasisStore.get().assetRev, 4);
    assert.equal(oasisStore.get().catalog.records[0].editor_id, 'core:test_object');
    assert.match(oasisStore.get().saveNotice.text, /^Oasis reloaded · 1 record/);
  } finally {
    globalThis.fetch = prevFetch;
    handle.destroy();
  }
});

test('Data (Plugins & VFS) modal manages enable/disable, Set Active, load order move, and new plugin creation', async () => {
  const dom = installMockDom();
  resetOasisStoreForTests();
  const prevFetch = globalThis.fetch;
  const pluginCalls = [];

  globalThis.fetch = async (url, options = {}) => {
    const path = String(url);
    if (path.includes('/api/oasis/ck/plugins')) {
        const body = JSON.parse(options.body);
      pluginCalls.push(body);
      return new Response(
        JSON.stringify({
          ok: true,
          active_plugin: body.action === 'create' ? `${body.id}.oesp` : (body.plugin || 'sanctuary.oesp'),
          plugins: [
            { id: 'core', path: 'core.oesm', kind: 'master', enabled: true, is_active: false, slot_display: '0x00', record_count: 97 },
            { id: 'sanctuary', path: 'sanctuary.oesp', kind: 'plugin', enabled: true, is_active: body.action !== 'create', slot_display: '0x01', record_count: 66 },
            { id: 'custom_mod', path: 'custom_mod.oesp', kind: 'adaptive', enabled: body.action !== 'disable', is_active: false, slot_display: '0xFE000', record_count: 4 },
          ],
          records: [],
          vfs_assets: [],
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    return new Response(JSON.stringify({ ok: true, records: [], plugins: [], vfs_assets: [] }), { status: 200 });
  };

  const host = dom.document.createElement('div');
  dom.document.body.appendChild(host);
  const handle = mountOasisScreen(host, { skipInitialFetch: true });

  try {
    oasisStore.set({
      status: 'ready',
      catalog: {
        active_plugin: 'sanctuary.oesp',
        plugins: [
          { id: 'core', path: 'core.oesm', kind: 'master', enabled: true, is_active: false, slot_display: '0x00', record_count: 97 },
          { id: 'sanctuary', path: 'sanctuary.oesp', kind: 'plugin', enabled: true, is_active: true, slot_display: '0x01', record_count: 66 },
          { id: 'custom_mod', path: 'custom_mod.oesp', kind: 'adaptive', enabled: true, is_active: false, slot_display: '0xFE000', record_count: 4 },
        ],
        records: [],
        vfs_assets: [],
      },
    });

    host.querySelector('[data-oasis-menu="file"]').click();
    const dataItem = [...host.querySelectorAll('.oasis-menu-item')].find((b) =>
      b.textContent.includes('Data (Plugins & VFS)...')
    );
    dataItem.click();
    const modal = host.querySelector('dialog.oasis-ck-modal');
    assert.equal(modal.open, true);
    assert.equal(modal.querySelector('[data-plugin-field="new-plugin-kind"]'), null);

    const setActiveBtn = modal.querySelector('[data-plugin-set-active="custom_mod.oesp"]');
    assert.ok(setActiveBtn);
    setActiveBtn.click();
    await new Promise((r) => setTimeout(r, 15));
    assert.deepEqual(pluginCalls[0], { action: 'set_active', plugin: 'custom_mod.oesp', cell_id: 'sanctuary:cell_sanctuary_pool' });

    const toggleBox = modal.querySelector('input[data-plugin-toggle="custom_mod.oesp"]');
    assert.ok(toggleBox);
    toggleBox.checked = false;
    toggleBox.dispatchEvent(new Event('change', { bubbles: true }));
    await new Promise((r) => setTimeout(r, 15));
    assert.deepEqual(pluginCalls[1], { action: 'disable', plugin: 'custom_mod.oesp', cell_id: 'sanctuary:cell_sanctuary_pool' });

    const newIdInput = modal.querySelector('[data-plugin-field="new-plugin-id"]');
    newIdInput.value = 'my_armor_mod';
    modal.querySelector('[data-plugin-action="create-plugin"]').click();
    await new Promise((r) => setTimeout(r, 15));
    assert.deepEqual(pluginCalls[2], { action: 'create', id: 'my_armor_mod', set_active: true, cell_id: 'sanctuary:cell_sanctuary_pool' });

    assert.equal(modal.querySelector('[data-plugin-delete="core.oesm"]'), null);
    assert.equal(modal.querySelector('[data-plugin-delete="sanctuary.oesp"]'), null);
    const deleteCustomBtn = modal.querySelector('[data-plugin-delete="custom_mod.oesp"]');
    assert.ok(deleteCustomBtn);
    deleteCustomBtn.click();
    await new Promise((r) => setTimeout(r, 15));
    assert.deepEqual(pluginCalls[3], { action: 'delete', plugin: 'custom_mod.oesp', cell_id: 'sanctuary:cell_sanctuary_pool' });
  } finally {
    globalThis.fetch = prevFetch;
    handle.destroy();
  }
});

test('Animation Playback bar renders read-only transport, actor/weapon selectors, and Blender button without Studio pose sliders', () => {
  const dom = installMockDom();
  const host = dom.document.createElement('div');
  const editorId = 'core:anim_dense_clip';
  const keys = Array.from({ length: 60 }, (_, index) => ({
    time_s: index * 0.033,
    rot_deg: [index % 90, 0, 0],
  }));
  const targetRecord = {
    editor_id: editorId,
    record_type: 'Animation',
    data: { clip_name: 'dense_clip', duration_s: 1.98, preview_weapon: 'core:item_short_sword', tracks: { 'UpperArm.R': keys } },
  };
  const patches = [];
  const dccOpens = [];

  renderObjectPreviewDrawer(host, {
    state: {
      previewMode: 'object',
      objectForgeOpen: true,
      catalog: {
        skeleton: { bones: [] },
        records: [
          { editor_id: 'core:actor_visitor', record_type: 'Actor', data: { sex: 'male' } },
          { editor_id: 'sanctuary:actor_sebile', record_type: 'Actor', data: { sex: 'female' } },
        ],
      },
      animEditor: {
        editorId,
        tracks: targetRecord.data.tracks,
        durationS: 1.98,
        timeS: 0,
      },
      forge3d: {},
    },
    targetRecord,
    onAnimPatch: (patch) => patches.push(patch),
    onOpenDcc: (id) => dccOpens.push(id),
  });

  assert.ok(host.querySelector('.oasis-anim-playback'));
  assert.equal(host.querySelector('.oasis-anim-studio'), null);
  assert.equal(host.querySelector('select[data-anim-field="keyframe"]'), null);
  assert.equal(host.querySelector('input[data-anim-field="rx"]'), null);
  assert.equal(host.querySelector('[data-ck-action="save-animation"]'), null);

  const actorSel = host.querySelector('select[data-anim-field="preview-actor"]');
  assert.ok(actorSel);
  assert.equal(actorSel.value, 'sanctuary:actor_sebile');
  actorSel.value = 'core:actor_visitor';
  actorSel.dispatchEvent(new Event('change'));
  assert.deepEqual(patches, [{ previewActor: 'core:actor_visitor' }]);

  host.querySelector('[data-ck-action="anim-open-dcc"]').click();
  assert.deepEqual(dccOpens, [editorId]);
});

test('Animation Forms appear in Object Window, drive 3D skinning palette, and support live editing, L/R mirror, and staging save', async () => {
  const dom = installMockDom();
  resetOasisStoreForTests();
  const prevFetch = globalThis.fetch;
  const { collectPreviewDraws, evaluateAnimationPalette } = await import('#oasis/renderer/webgpuViewport.js');
  const calls = [];

  const skelDef = {
    bones: [
      { name: 'Root', parent: null, rest_pos: [0, 0, 0] },
      { name: 'Pelvis', parent: 'Root', rest_pos: [0, 0.9, 0] },
      { name: 'Chest', parent: 'Pelvis', rest_pos: [0, 0.42, 0] },
      { name: 'UpperArm.R', parent: 'Chest', rest_pos: [-0.21, 0.02, 0] },
      { name: 'Forearm.R', parent: 'UpperArm.R', rest_pos: [0, -0.26, 0] },
      { name: 'Hand.R', parent: 'Forearm.R', rest_pos: [0, -0.24, 0.02] },
      { name: 'WeaponHand.R', parent: 'Hand.R', rest_pos: [0, -0.04, 0.04] },
      { name: 'UpperArm.L', parent: 'Chest', rest_pos: [0.21, 0.02, 0] },
      { name: 'Forearm.L', parent: 'UpperArm.L', rest_pos: [0, -0.26, 0] },
      { name: 'Hand.L', parent: 'Forearm.L', rest_pos: [0, -0.24, 0.02] },
    ],
  };

  const animRecord = {
    form_id: '0x00000740',
    editor_id: 'core:anim_attack_rh_swipe_left',
    record_type: 'Animation',
    defining_plugin: 'core',
    override_chain: ['core'],
    data: {
      clip_name: 'attack_rh_swipe_left',
      category: 'Combat 1H (Right Hand)',
      duration_s: 0.54,
      looping: false,
      full_body: false,
      preview_weapon: 'core:item_short_sword',
      tracks: {
        'UpperArm.R': [
          { time_s: 0.0, rot_deg: [-28, 8, -12] },
          { time_s: 0.28, rot_deg: [-88, 6, -82] },
          { time_s: 0.54, rot_deg: [-28, 8, -12] },
        ],
      },
    },
  };

  const catalogRecords = [
    {
      form_id: '0x00000201',
      editor_id: 'core:actor_visitor_template',
      record_type: 'Actor',
      data: {
        sex: 'male',
        body_meshes: { body: 'meshes/actors/humanoid/male_body.glb' },
      },
    },
    {
      form_id: '0x00000400',
      editor_id: 'core:item_short_sword',
      record_type: 'Item',
      data: {
        item_class: 'Weapon',
        mesh_path: 'meshes/weapons/sanctuary_short_sword.glb',
        activators: [{ kind: 'pickup', equip_slot: 'right_hand', weapon_class: 'short', offset: [0, -0.22, 0], grip_euler_deg: [90, 0, 0] }],
        parts: { blade: { material_mg: { Fe: 1800000 } } },
      },
    },
    animRecord,
    {
      form_id: '0x01000300',
      editor_id: 'sanctuary:cell_sanctuary_pool',
      record_type: 'Cell',
      data: { display_name: 'The Sanctuary', placed_refs: [] },
    },
  ];

  globalThis.fetch = async (url, opts = {}) => {
    const u = String(url);
    const body = opts.body ? JSON.parse(opts.body) : null;
    calls.push({ url: u, method: opts.method || 'GET', body });
    if (u.includes('/api/oasis/ck/animation/tracks')) {
      return new Response(
        JSON.stringify({
          ok: true,
          editor_id: animRecord.editor_id,
          ...animRecord.data,
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (u.includes('/api/oasis/ck/animation/save')) {
      return new Response(
        JSON.stringify({
          ok: true,
          editor_id: body.editor_id,
          tracks: body.tracks,
          skeleton: skelDef,
          records: catalogRecords,
          plugins: [],
          vfs_assets: [],
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    return new Response(JSON.stringify({ ok: true, dcc_ready: false }), {
      status: 200,
      headers: { 'content-type': 'application/json' },
    });
  };

  const doc = dom.document;
  const host = doc.createElement('div');
  doc.body.appendChild(host);
  const handle = mountOasisScreen(host, { skipInitialFetch: true });

  try {
    oasisStore.set({
      status: 'ready',
      catalog: {
        skeleton: skelDef,
        records: catalogRecords,
        elements: [{ symbol: 'Fe' }],
        vfs_assets: [],
        plugins: [],
      },
    });

    // 1. Animation category exists under Actors in Object Window
    const animLeaf = host.querySelector('[data-oasis-category="Animation"]');
    assert.ok(animLeaf, 'Expected Animation leaf category in Object Window');
    animLeaf.click();
    const animRow = host.querySelector('[data-editor-id="core:anim_attack_rh_swipe_left"]');
    assert.ok(animRow, 'Expected core:anim_attack_rh_swipe_left row');

    // 2. Clicking Animation Form opens 3D Preview Playback bar and evaluates skinning palette
    animRow.click();
    await new Promise((r) => setTimeout(r, 15));
    assert.equal(oasisStore.get().previewMode, 'object');
    const playback = host.querySelector('.oasis-anim-playback');
    assert.ok(playback, 'Expected .oasis-anim-playback drawer in 3D Preview');
    assert.equal(host.querySelector('.oasis-anim-studio'), null);

    const previewOut = collectPreviewDraws(oasisStore.get(), 0.28);
    assert.ok(previewOut.animPaletteFloats instanceof Float32Array);
    assert.equal(previewOut.draws[0].paletteOffset, 0.0, 'Actor body draw must enable palette skinning');
    assert.ok(
      previewOut.draws.some((d) => d.meshPath === 'meshes/weapons/sanctuary_short_sword.glb' && d.customModelMat),
      'Preview weapon must attach to animated hand matrix'
    );

    const restEval = evaluateAnimationPalette(skelDef, {}, 0.0);
    const swingEval = evaluateAnimationPalette(skelDef, animRecord.data.tracks, 0.28);
    const whIdx = skelDef.bones.findIndex((b) => b.name === 'WeaponHand.R');
    assert.notEqual(
      Math.round(restEval.worldMats[whIdx][13] * 100),
      Math.round(swingEval.worldMats[whIdx][13] * 100),
      'Animated swing must move WeaponHand.R relative to rest pose'
    );

    // 3. Simplified 3D Render View & Playback bar button labels
    assert.equal(host.querySelector('[data-ck-action="toggle-object-forge"]')?.textContent.trim(), 'Playback');
    assert.equal(host.querySelector('[data-ck-action="open-object-dcc"]')?.textContent.trim(), 'Blender');
    assert.equal(host.querySelector('[data-ck-action="send-render-to-program"]')?.textContent.trim(), '→ Program');
    assert.equal(host.querySelector('[data-ck-action="return-cell"]')?.textContent.trim(), 'Cell');
    assert.equal(playback.querySelector('[data-ck-action="anim-open-dcc"]')?.textContent.trim(), 'Edit in Blender');

    oasisStore.set({ previewMode: 'object', selectedObjectId: 'core:actor_visitor_template' });
    await new Promise((r) => setTimeout(r, 15));
    const actorDccBtn = host.querySelector('[data-ck-action="open-object-dcc"]');
    assert.equal(actorDccBtn.hidden, false, 'Actor mesh assemblies should be openable in Blender');
    assert.match(actorDccBtn.title, /all Actor mesh parts together/);
  } finally {
    resetOasisStoreForTests();
    globalThis.fetch = prevFetch;
    handle.destroy();
  }
});

test('Base Form Properties supports manual JSON editing, Revert Override, and Send to Program card formatting', async () => {
  const dom = installMockDom();
  resetOasisStoreForTests();
  const prevFetch = globalThis.fetch;
  const {
    formatSharedPostForLlm,
    normalizeSharedPostCard,
    parseInlineSharedPostFallback,
  } = await import('#sanctuary/components/MessageRow.js');

  const calls = [];
  const sharedCards = [];
  const swordRecord = {
    form_id: 1024,
    editor_id: 'core:item_short_sword',
    record_type: 'Item',
    defining_plugin: 'core',
    winning_plugin: 'core',
    override_chain: ['core'],
    defining_file: 'packages/oasis/plugins/core.oesm/records/items/core_item_short_sword.yaml',
    winning_file: 'packages/oasis/plugins/core.oesm/records/items/core_item_short_sword.yaml',
    staging_file: 'packages/oasis/plugins/staging.oesl/records/items/core_item_short_sword.yaml',
    disabled: false,
    data: {
      display_name: 'Sanctuary Short Sword',
      item_class: 'Weapon',
      mesh_path: 'meshes/weapons/sanctuary_short_sword.glb',
    },
  };

  globalThis.fetch = async (url, opts = {}) => {
    const u = String(url);
    const body = opts.body ? JSON.parse(opts.body) : null;
    calls.push({ url: u, method: opts.method || 'GET', body });
    if (u.includes('/api/oasis/ck/object') && body?.action === 'update') {
      const updated = {
        ...swordRecord,
        winning_plugin: 'staging',
        override_chain: ['core', 'staging'],
        winning_file: swordRecord.staging_file,
        disabled: body.disabled,
        data: body.data,
      };
      return new Response(
        JSON.stringify({
          ok: true,
          updated_editor_id: updated.editor_id,
          records: [updated],
          elements: [],
          vfs_assets: [],
          plugins: [],
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (String(url).includes('/api/oasis/ck/object') && body?.action === 'rename') {
      const renamed = {
        ...swordRecord,
        editor_id: body.new_editor_id,
      };
      return new Response(
        JSON.stringify({
          ok: true,
          renamed_editor_id: body.new_editor_id,
          records: [renamed],
          elements: [],
          vfs_assets: [],
          plugins: [],
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    return new Response(JSON.stringify({ ok: true }), { status: 200, headers: { 'content-type': 'application/json' } });
  };

  const doc = dom.document;
  const host = doc.createElement('div');
  doc.body.appendChild(host);
  const handle = mountOasisScreen(host, {
    skipInitialFetch: true,
    onSendToProgram: (card) => sharedCards.push(card),
  });

  try {
    oasisStore.set({
      status: 'ready',
      catalog: {
        records: [swordRecord],
        elements: [],
        vfs_assets: [],
        plugins: [],
      },
    });

    host.querySelector('[data-oasis-category="Weapon"]').click();
    const row = host.querySelector('[data-editor-id="core:item_short_sword"]');
    assert.ok(row.textContent.includes('item_short_sword'), 'Object list should render plugin-stripped ID');
    assert.equal(row.textContent.includes('core:item_short_sword'), false);
    assert.equal(host.querySelector('[data-oasis-category="Codex"]'), null, 'Codex must not appear in Object Window');
    assert.ok(row.querySelector('.oasis-tree-form-main').title.includes('0x00000400'), 'Tooltip should preserve hex FormID');

    // Row Send to Program button
    row.querySelector('[data-ck-action="send-row-to-program"]').click();
    assert.equal(sharedCards.length, 1);
    assert.equal(sharedCards[0].network, 'oasis');
    assert.equal(sharedCards[0].oasisForm.editor_id, 'core:item_short_sword');

    const llmFormatted = formatSharedPostForLlm(normalizeSharedPostCard(sharedCards[0]), 'Tune grip_euler_deg');
    assert.ok(llmFormatted.startsWith('[Shared Oasis Form: core:item_short_sword (Item · 0x00000400)]'));
    assert.ok(llmFormatted.includes('Staging override YAML: packages/oasis/plugins/staging.oesl/'));
    assert.ok(llmFormatted.includes('"display_name": "Sanctuary Short Sword"'));
    assert.ok(llmFormatted.endsWith('Tune grip_euler_deg'));

    const parsedBack = parseInlineSharedPostFallback(llmFormatted);
    assert.equal(parsedBack?.sharedPost?.network, 'oasis');
    assert.equal(parsedBack?.sharedPost?.authorName, 'core:item_short_sword');
    assert.equal(parsedBack?.userNote, 'Tune grip_euler_deg');

    // Open Base Form Properties modal and edit JSON manually + verify modal Send to Program
    row.dispatchEvent(new Event('dblclick', { bubbles: true }));
    const modal = host.querySelector('dialog.oasis-ck-modal');
    assert.equal(modal.open, true);
    modal.querySelector('[data-ck-action="send-form-to-program"]').click();
    assert.equal(sharedCards.length, 2);
    assert.equal(sharedCards[1].oasisForm.editor_id, 'core:item_short_sword');

    const jsonTa = modal.querySelector('[data-form-field="data-json"]');
    assert.ok(jsonTa, 'Expected editable JSON textarea');
    jsonTa.value = JSON.stringify({ ...swordRecord.data, display_name: 'Sanctuary Starblade' }, null, 2);

    modal.querySelector('[data-ck-action="save-form-override"]').click();
    await new Promise((r) => setTimeout(r, 15));

    const updCall = calls.find((c) => c.url.includes('/api/oasis/ck/object') && c.body?.action === 'update');
    assert.ok(updCall, 'Expected POST /api/oasis/ck/object with action=update');
    assert.equal(updCall.body.data.display_name, 'Sanctuary Starblade');

    // Inline Editor ID rename inside Base Form Properties
    modal.querySelector('[data-form-action="edit-editor-id"]').click();
    const renameInp = modal.querySelector('[data-form-field="editor-id-edit"]');
    assert.ok(renameInp, 'Expected inline Editor ID input');
    renameInp.value = 'sanctuary:item_starblade';
    modal.querySelector('[data-form-action="save-editor-id"]').click();
    await new Promise((r) => setTimeout(r, 15));

    const renCall = calls.find((c) => c.url.includes('/api/oasis/ck/object') && c.body?.action === 'rename');
    assert.ok(renCall, 'Expected POST /api/oasis/ck/object with action=rename');
    assert.equal(renCall.body.editor_id, 'core:item_short_sword');
    assert.equal(renCall.body.new_editor_id, 'sanctuary:item_starblade');
    assert.equal(oasisStore.get().inspectedFormId, 'sanctuary:item_starblade');
  } finally {
    resetOasisStoreForTests();
    globalThis.fetch = prevFetch;
    handle.destroy();
  }
});

test('3D Preview frames full mesh bounds without 2.8m clamp and exposes Zoom/Fit controls', async () => {
  const { computeDrawsWorldBounds, computeFitCameraForBounds } = await import('#oasis/renderer/webgpuViewport.js');

  const smallFit = computeFitCameraForBounds({ min: [-0.25, 0, -0.25], max: [0.25, 0.5, 0.25] }, (52 * Math.PI) / 180, 1.5);
  assert.deepEqual(smallFit.target, [0, 0.25, 0]);
  assert.ok(smallFit.dist >= 0.6 && smallFit.dist < 3.0);

  const largeFit = computeFitCameraForBounds({ min: [-6, 0, -6], max: [6, 6, 6] }, (52 * Math.PI) / 180, 1.5);
  assert.deepEqual(largeFit.target, [0, 3, 0]);
  assert.ok(largeFit.dist > 15.0, `Expected large mesh fit dist > 15m, got ${largeFit.dist}`);

  const mockMeshes = new Map([
    ['meshes/test_hall.glb::', { bounds: { min: [-4, 0, -4], max: [4, 5, 4] } }],
  ]);
  const worldBounds = computeDrawsWorldBounds([{ meshPath: 'meshes/test_hall.glb', pos: [1, 0, 2], scale: [1, 1, 1] }], mockMeshes);
  assert.equal(worldBounds?.loadedCount, 1);
  assert.deepEqual(worldBounds?.bounds?.min[1], 0);
  assert.deepEqual(worldBounds?.bounds?.max[1], 5);

  const dom = installMockDom();
  resetOasisStoreForTests();
  const host = dom.document.createElement('div');
  dom.document.body.appendChild(host);
  const handle = mountOasisScreen(host, { skipInitialFetch: true });
  try {
    const zoomOut = host.querySelector('[data-ck-action="viewport-zoom-out"]');
    const zoomIn = host.querySelector('[data-ck-action="viewport-zoom-in"]');
    const fitBtn = host.querySelector('[data-ck-action="viewport-fit"]');
    assert.ok(zoomOut && zoomIn && fitBtn);

    zoomOut.click();
    assert.equal(oasisStore.get().cameraCommand?.type, 'zoom-out');
    zoomIn.click();
    assert.equal(oasisStore.get().cameraCommand?.type, 'zoom-in');
    fitBtn.click();
    assert.equal(oasisStore.get().cameraCommand?.type, 'fit');
  } finally {
    resetOasisStoreForTests();
    handle.destroy();
  }
});

test('full-width 3D Preview stacks above side-by-side Object Window / Scripts Browser and Cell View, with auto-generated script param panel', () => {
  const dom = installMockDom();
  resetOasisStoreForTests();
  const host = dom.document.createElement('div');
  dom.document.body.appendChild(host);
  const scripts = [
    {
      plugin_id: 'core',
      rel_path: 'scripts/warm_hands.rhai',
      source: '// Warm Hands at Flame\nfn on_interact(ctx) { ctx.warm_hands(); }\n',
      header: {
        id: 'core:warm_hands',
        display_name: 'Warm Hands at Flame',
        events: ['on_init', 'on_interact'],
      },
    },
    {
      plugin_id: 'sanctuary',
      rel_path: 'scripts/sebile_mind.rhai',
      source: '// Sebile Sanctuary Mind\nfn on_tick(ctx) {}\n',
      header: {
        id: 'sanctuary:sebile_mind',
        display_name: 'Sebile Sanctuary Mind',
        events: ['on_tick', 'on_dialogue'],
      },
    },
  ];
  const records = [
    {
      editor_id: 'sanctuary:object_ember_brazier',
      form_id: 1,
      record_type: 'Object',
      data: {
        display_name: 'Iron Brazier',
        scripts: [{ id: 'core:warm_hands', params: { prompt: 'Warm Hands at Flame' } }],
      },
    },
    { editor_id: 'sanctuary:cell_sanctuary_pool', form_id: 2, record_type: 'Cell', data: { placed_refs: [] } },
  ];
  const handle = mountOasisScreen(host, { skipInitialFetch: true });
  try {
    oasisStore.set({
      catalog: { records, scripts, plugins: [], elements: [], body_morphs: {} },
      activeCellId: 'sanctuary:cell_sanctuary_pool',
      selectedObjectId: 'sanctuary:object_ember_brazier',
    });

    const mainStack = host.querySelector('.oasis-main-stack');
    const topRow = host.querySelector('.oasis-top-row');
    const bottomRow = host.querySelector('.oasis-bottom-row');
    assert.ok(mainStack && topRow && bottomRow);
    assert.equal(mainStack.children[0], topRow);
    assert.equal(topRow.children[0].classList.contains('oasis-render-pane'), true);
    assert.equal(topRow.children[1].classList.contains('oasis-script-browser-pane'), true);
    assert.equal(mainStack.children[2], bottomRow);
    assert.equal(bottomRow.children[0].classList.contains('oasis-object-dock'), true);
    assert.equal(bottomRow.children[2].classList.contains('oasis-cell-pane'), true);
    assert.equal(host.querySelector('[data-oasis-category="Scripts"]'), null);

    oasisStore.set({ activeModal: 'form_inspector', inspectedFormId: 'sanctuary:object_ember_brazier' });
    assert.ok(host.querySelector('[data-form-field="data-json"]'));
    assert.equal(host.querySelector('[data-script-param]'), null);

    const openFromFormBtn = host.querySelector('[data-script-action="open-script"]');
    assert.ok(openFromFormBtn);
    assert.equal(openFromFormBtn.textContent, 'warm_hands');
    const modalStack = host.querySelector('.oasis-modal-stack');
    assert.ok(modalStack?.children[modalStack.children.length - 1]?.classList.contains('oasis-form-script-links'));
    openFromFormBtn.click();
    assert.equal(oasisStore.get().activeModal, 'script_inspector');
    assert.equal(oasisStore.get().inspectedScriptId, 'core:warm_hands');

    oasisStore.set({ scriptBrowserOpen: true, activeModal: null });
    assert.equal(host.querySelector('.oasis-script-browser-pane [data-script-field="source"]'), null);
    const scriptRows = host.querySelectorAll('.oasis-script-item');
    assert.equal(scriptRows.length, 2);
    assert.equal(scriptRows[0].dataset.scriptId, 'core:warm_hands');
    scriptRows[0].dispatchEvent(new Event('dblclick', { bubbles: true }));
    assert.equal(oasisStore.get().activeModal, 'script_inspector');
    assert.ok(host.querySelector('dialog.oasis-ck-modal [data-script-field="source"]'));
  } finally {
    resetOasisStoreForTests();
    handle.destroy();
  }
});

test('Scripts Browser Save & Reload and + New post to /api/oasis/scripts/save and /create', async () => {
  const dom = installMockDom();
  resetOasisStoreForTests();
  const host = dom.document.createElement('div');
  dom.document.body.appendChild(host);
  const origFetch = globalThis.fetch;
  const fetchCalls = [];
  const sampleSource = '// Warm Hands\nfn on_interact(ctx) { ctx.warm_hands(); }\n';
  globalThis.fetch = async (url, opts) => {
    fetchCalls.push({ url, opts });
    const body = JSON.parse(opts.body);
    const payload = {
      ok: true,
      script_id: body.script_id || 'staging:custom_fx',
      records: [],
      scripts: [
        {
          plugin_id: 'core',
          rel_path: 'scripts/warm_hands.rhai',
          source: body.source || sampleSource,
          header: { id: 'core:warm_hands', display_name: 'Warm Hands', events: ['on_interact'] },
        },
      ],
      plugins: [],
      elements: [],
      body_morphs: {},
    };
    return {
      ok: true,
      status: 200,
      async text() {
        return JSON.stringify(payload);
      },
      async json() {
        return payload;
      },
    };
  };
  const sharedCards = [];
  const handle = mountOasisScreen(host, {
    skipInitialFetch: true,
    onSendToProgram: (card) => sharedCards.push(card),
  });
  try {
    oasisStore.set({
      catalog: {
        records: [],
        scripts: [
          {
            plugin_id: 'core',
            rel_path: 'scripts/warm_hands.rhai',
            source: sampleSource,
            header: { id: 'core:warm_hands', display_name: 'Warm Hands', events: ['on_interact'] },
          },
        ],
        plugins: [],
        elements: [],
        body_morphs: {},
      },
      scriptBrowserOpen: true,
      selectedScriptId: 'core:warm_hands',
    });

    const row = host.querySelector('.oasis-script-item[data-script-id="core:warm_hands"]');
    assert.ok(row);
    assert.equal(row.querySelector('[data-ck-action="send-script-row-to-program"]').textContent, '');
    row.querySelector('[data-ck-action="send-script-row-to-program"]').click();
    assert.equal(sharedCards.length, 1);
    assert.equal(sharedCards[0].network, 'oasis');
    assert.equal(sharedCards[0].oasisForm.editor_id, 'core:warm_hands');

    // Selecting an unselected script row must NOT destroy the DOM node before dblclick lands
    oasisStore.set({ selectedScriptId: null });
    row.click();
    assert.equal(
      host.querySelector('.oasis-script-item[data-script-id="core:warm_hands"]'),
      row,
      'Selecting a script row must preserve DOM identity so native dblclick fires'
    );
    row.dispatchEvent(new Event('dblclick', { bubbles: true }));
    const modal = host.querySelector('dialog.oasis-ck-modal');
    assert.equal(modal.open, true);

    const srcArea = modal.querySelector('[data-script-field="source"]');
    assert.ok(srcArea);
    assert.equal(srcArea.value, sampleSource);
    srcArea.value = `${sampleSource}// edited\n`;

    const saveBtn = modal.querySelector('[data-script-action="save-script"]');
    assert.ok(saveBtn);
    saveBtn.click();
    await new Promise((r) => setTimeout(r, 10));

    assert.equal(fetchCalls.length, 1);
    assert.equal(fetchCalls[0].url, '/api/oasis/scripts/save');
    assert.equal(JSON.parse(fetchCalls[0].opts.body).script_id, 'core:warm_hands');
    assert.ok(JSON.parse(fetchCalls[0].opts.body).source.endsWith('// edited\n'));

    modal.querySelector('[data-script-action="send-script-to-program"]').click();
    assert.equal(sharedCards.length, 2);

    const newBtn = host.querySelector('[data-ck-action="new-script"]');
    const newName = host.querySelector('[data-script-field="new-name"]');
    assert.ok(newBtn && newName);
    newBtn.click();
    assert.equal(newName.hidden, false);
    newName.value = 'custom_fx';
    newBtn.click();
    await new Promise((r) => setTimeout(r, 10));
    assert.equal(fetchCalls[1].url, '/api/oasis/scripts/create');
    assert.equal(JSON.parse(fetchCalls[1].opts.body).name, 'custom_fx');
  } finally {
    globalThis.fetch = origFetch;
    resetOasisStoreForTests();
    handle.destroy();
  }
});

test('Oasis Builder World menu opens Modeling Pipeline modal', async () => {
  const dom = installMockDom();
  resetOasisStoreForTests();
  const host = dom.document.createElement('div');
  dom.document.body.appendChild(host);
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    if (String(url).includes('/api/oasis/modeling/status')) {
      return {
        ok: true,
        status: 200,
        text: async () =>
          JSON.stringify({
            ok: true,
            dcc_ready: true,
            dcc_exe_path: 'C:/Blender/blender.exe',
            services: {
              blender_mcp: { url: 'http://127.0.0.1:9191/mcp', reachable: false, installed: true },
              terrain_studio: { url: 'http://127.0.0.1:5179', reachable: false, installed: true },
            },
          }),
      };
    }
    return { ok: true, status: 200, text: async () => '{}' };
  };

  const handle = mountOasisScreen(host, { skipInitialFetch: true });
  try {
    host.querySelector('[data-oasis-menu="world"]').click();
    const mpItem = Array.from(host.querySelectorAll('.oasis-menu-item')).find((b) =>
      b.textContent.includes('3D Modeling Pipeline')
    );
    assert.ok(mpItem);
    mpItem.click();
    await new Promise((r) => setTimeout(r, 15));
    assert.equal(oasisStore.get().activeModal, 'modeling_pipeline');
    const dialog = host.querySelector('dialog');
    assert.ok(dialog);
    assert.ok(dialog.textContent.includes('Blender Lab MCP'));
    assert.ok(dialog.textContent.includes('Import Room / Outdoor Cell'));
  } finally {
    globalThis.fetch = origFetch;
    resetOasisStoreForTests();
    handle.destroy();
  }
});

test('Cell View poses placed Actor refs by posture and Attached Scripts modal renders merged ref scripts', async () => {
  const { collectPreviewDraws } = await import('#oasis/renderer/webgpuViewport.js');
  const { openObjectScriptsModal } = await import('#oasis/state/oasisStore.js');
  const { syncCkModalDialog } = await import('#oasis/panels/ckModalDialogs.js');

  const skelDef = {
    schema_version: 1,
    bones: [
      { name: 'Root', parent: null, rest_pos: [0, 0, 0] },
      { name: 'Pelvis', parent: 'Root', rest_pos: [0, 0.92, 0] },
      { name: 'Thigh.L', parent: 'Pelvis', rest_pos: [0.1, -0.05, 0] },
    ],
  };
  const sitTracks = {
    Pelvis: [{ time_s: 0, rot_deg: [0, 0, 0], pos_offset: [0, -0.615, 0] }],
    'Thigh.L': [{ time_s: 0, rot_deg: [-85, 0, 0] }],
  };
  const state = {
    previewMode: 'cell',
    activeCellId: 'sanctuary:cell_sanctuary_pool',
    selectedObjectId: null,
    selectedRefId: 'sebile_01',
    catalog: {
      skeleton: skelDef,
      light_placer_rules: [],
      scripts: [
        {
          header: { id: 'core:toggle_brazier', events: ['on_init', 'on_interact'] },
          plugin_id: 'core',
          rel_path: 'scripts/toggle_brazier.rhai',
          source: '// Toggle\nfn on_interact(ctx) {}\n',
        },
      ],
      records: [
        {
          editor_id: 'core:anim_sit_poolside',
          record_type: 'Animation',
          data: { clip_name: 'sit_poolside', tracks: sitTracks },
        },
        {
          editor_id: 'sanctuary:actor_sebile',
          record_type: 'Actor',
          data: { body_meshes: { body: 'meshes/actors/humanoid/female_body.glb' }, mind: { default_posture: 'sitting_poolside' } },
        },
        {
          editor_id: 'sanctuary:object_ember_brazier',
          record_type: 'Object',
          data: {
            mesh_path: 'meshes/furniture/ember_brazier.glb',
            scripts: [{ id: 'core:toggle_brazier', params: { prompt: 'Toggle Brazier Flame', target_light_ref_id: '' } }],
          },
        },
        {
          editor_id: 'sanctuary:cell_sanctuary_pool',
          record_type: 'Cell',
          data: {
            placed_refs: [
              { ref_id: 'sebile_01', base: 'sanctuary:actor_sebile', position: [0, 0, -3.16], rotation_deg: [0, 0, 0], scale: 1, posture: 'sitting_poolside' },
              {
                ref_id: 'brazier_nw',
                base: 'sanctuary:object_ember_brazier',
                position: [-4.25, 0, -4.25],
                rotation_deg: [0, 0, 0],
                scale: 1,
                scripts: [{ id: 'core:toggle_brazier', params: { target_light_ref_id: 'brazier_light_nw' } }],
              },
            ],
          },
        },
      ],
    },
  };

  const preview = collectPreviewDraws(state);
  const sebileDraw = preview.draws.find((d) => d.refId === 'sebile_01');
  assert.ok(sebileDraw, 'Expected sebile_01 draw in Cell View');
  assert.equal(sebileDraw.paletteOffset, 0);
  assert.ok(preview.animPaletteFloats && preview.animPaletteFloats.length >= 128 * 16);

  const dom = installMockDom();
  resetOasisStoreForTests();
  const dlg = dom.document.createElement('dialog');
  dom.document.body.appendChild(dlg);
  try {
    oasisStore.set({ catalog: state.catalog, activeCellId: 'sanctuary:cell_sanctuary_pool' });
    openObjectScriptsModal('brazier_nw', 'sanctuary:object_ember_brazier');
    syncCkModalDialog(dlg, { state: oasisStore.get(), onClose: () => {} });
    assert.equal(oasisStore.get().activeModal, 'object_scripts');
    assert.ok(dlg.textContent.includes('core:toggle_brazier'));
    assert.ok(dlg.textContent.includes('brazier_light_nw'));
  } finally {
    resetOasisStoreForTests();
  }
});

test('Actor eyes emissive_map stays isolated from skin draws and actor glint defaults to zero', async () => {
  const { collectPreviewDraws } = await import('#oasis/renderer/webgpuViewport.js');
  const preview = collectPreviewDraws({
    previewMode: 'object',
    selectedObjectId: 'sanctuary:actor_sebile',
    catalog: {
      light_placer_rules: [],
      records: [
        {
          editor_id: 'sanctuary:actor_sebile',
          record_type: 'Actor',
          data: {
            skin_albedo_path: 'textures/actors/humanoid/female_skin_albedo.png',
            body_meshes: {
              body: 'meshes/actors/humanoid/female_body.glb',
              eyes: 'meshes/actors/humanoid/female_eyes.glb',
              wings: 'meshes/actors/sebile/fairy_wings.glb',
            },
            body_parts: {
              body: { material_mg: { Bio: 44000000, H2O: 11000000 } },
              eyes: {
                material_mg: { Bio: 40000, H2O: 80000 },
                diffuse_map: 'textures/actors/sebile/violet_eye_d.png',
                emissive_map: 'textures/actors/sebile/violet_eye_e.png',
              },
              wings: { material_mg: { Bio: 180000 }, surface_coat_mg: { Ex: 24000 } },
            },
          },
        },
      ],
    },
  });
  const bodyDraw = preview.draws.find((d) => d.meshPath === 'meshes/actors/humanoid/female_body.glb');
  const eyesDraw = preview.draws.find((d) => d.meshPath === 'meshes/actors/humanoid/female_eyes.glb');
  const wingsDraw = preview.draws.find((d) => d.meshPath === 'meshes/actors/sebile/fairy_wings.glb');
  assert.equal(bodyDraw?.skinPaths?.emissive, null, 'body skin must not inherit eyes.emissive_map');
  assert.equal(bodyDraw?.glint, 0);
  assert.equal(eyesDraw?.skinPaths?.emissive, 'textures/actors/sebile/violet_eye_e.png');
  assert.equal(wingsDraw?.flux, 0.55);
  assert.equal(wingsDraw?.glint, 0);
});

test('3D Preview plain click selects reference while Shift+Click opens attached scripts', () => {
  const selected = [];
  const openedScripts = [];
  const handleSelect = createPreviewSelectRefHandler({
    onSelect: (refId, editorId) => selected.push({ refId, editorId }),
    onOpenScripts: (refId, editorId) => openedScripts.push({ refId, editorId }),
  });

  handleSelect('brazier_nw', 'sanctuary:object_ember_brazier', { shiftKey: false });
  assert.equal(selected.length, 1);
  assert.equal(openedScripts.length, 0);

  handleSelect('brazier_nw', 'sanctuary:object_ember_brazier', { shiftKey: true });
  assert.equal(selected.length, 2);
  assert.deepEqual(openedScripts, [{ refId: 'brazier_nw', editorId: 'sanctuary:object_ember_brazier' }]);

  handleSelect(null, null, { shiftKey: true });
  assert.equal(openedScripts.length, 1, 'Shift+Click on empty space must not open scripts modal');
});

test('mountWebGpuViewport Shift+Left-Click picks cell object instead of swallowing click as pan', () => {
  const dom = installMockDom();
  const prevNavDesc = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
  const prevAdd = globalThis.addEventListener;
  const prevRem = globalThis.removeEventListener;
  const globalListeners = new Map();
  globalThis.addEventListener = (type, fn) => {
    const list = globalListeners.get(type) || [];
    list.push(fn);
    globalListeners.set(type, list);
  };
  globalThis.removeEventListener = (type, fn) => {
    const list = globalListeners.get(type) || [];
    globalListeners.set(type, list.filter((f) => f !== fn));
  };
  Object.defineProperty(globalThis, 'navigator', {
    configurable: true,
    value: {
      gpu: {
        requestAdapter: async () => null,
      },
    },
  });

  try {
    const picked = [];
    const state = {
      previewMode: 'cell',
      activeCellId: 'sanctuary:cell_test',
      gizmoMode: 'select',
      catalog: {
        records: [
          {
            editor_id: 'sanctuary:object_test_brazier',
            record_type: 'Object',
            data: { dimensions_m: [1.2, 1.4, 1.2], scripts: [{ id: 'core:warm_hands' }] },
          },
          {
            editor_id: 'sanctuary:cell_test',
            record_type: 'Cell',
            data: {
              placed_refs: [
                {
                  ref_id: 'brazier_center',
                  base: 'sanctuary:object_test_brazier',
                  position: [0, 0.7, 0],
                  rotation_deg: [0, 0, 0],
                  scale: 1,
                },
              ],
            },
          },
        ],
      },
    };
    const host = dom.document.createElement('div');
    const handle = mountWebGpuViewport(host, {
      getState: () => state,
      onSelectRef: (refId, editorId, opts) => picked.push({ refId, editorId, opts }),
    });
    const canvas = host.querySelector('.oasis-webgpu-canvas');
    assert.ok(canvas, 'canvas should mount when navigator.gpu is exposed');

    canvas.dispatchEvent({
      type: 'pointerdown',
      button: 0,
      shiftKey: true,
      clientX: 200,
      clientY: 200,
      stopPropagation() {},
      stopImmediatePropagation() {},
      preventDefault() {},
    });
    for (const fn of globalListeners.get('pointermove') || []) {
      fn({ button: 0, shiftKey: true, clientX: 201, clientY: 201 });
    }
    for (const fn of globalListeners.get('pointerup') || []) {
      fn({ button: 0, shiftKey: true, clientX: 201, clientY: 201 });
    }
    handle.destroy();

    assert.deepEqual(picked, [
      {
        refId: 'brazier_center',
        editorId: 'sanctuary:object_test_brazier',
        opts: { shiftKey: true },
      },
    ]);
  } finally {
    if (prevNavDesc) Object.defineProperty(globalThis, 'navigator', prevNavDesc);
    else delete globalThis.navigator;
    globalThis.addEventListener = prevAdd;
    globalThis.removeEventListener = prevRem;
    dom.restore();
  }
});

test('parseGlb decodes sparse-only morph target accessors without bufferView', () => {
  const binBuf = new ArrayBuffer(64);
  const bv = new DataView(binBuf);
  // 0..8: 3x u16 indices [0, 1, 2] padded to 8
  bv.setUint16(0, 0, true);
  bv.setUint16(2, 1, true);
  bv.setUint16(4, 2, true);
  // 8..44: 3x VEC3 f32 positions
  [0, 0, 0, 1, 0, 0, 0, 1, 0].forEach((val, idx) => bv.setFloat32(8 + idx * 4, val, true));
  // 44..48: sparse index u16 [1] (padded to 4)
  bv.setUint16(44, 1, true);
  // 48..60: sparse delta VEC3 f32 [0.25, -0.1, 0.05]
  [0.25, -0.1, 0.05].forEach((val, idx) => bv.setFloat32(48 + idx * 4, val, true));

  const doc = {
    asset: { version: '2.0' },
    scene: 0,
    scenes: [{ nodes: [0] }],
    nodes: [{ mesh: 0 }],
    meshes: [{
      primitives: [{ attributes: { POSITION: 1 }, indices: 0, targets: [{ POSITION: 2 }] }],
      extras: { targetNames: ['Lusty'] },
    }],
    buffers: [{ byteLength: 64 }],
    bufferViews: [
      { buffer: 0, byteOffset: 0, byteLength: 6 },
      { buffer: 0, byteOffset: 8, byteLength: 36 },
      { buffer: 0, byteOffset: 44, byteLength: 2 },
      { buffer: 0, byteOffset: 48, byteLength: 12 },
    ],
    accessors: [
      { bufferView: 0, componentType: 5123, count: 3, type: 'SCALAR' },
      { bufferView: 1, componentType: 5126, count: 3, type: 'VEC3' },
      {
        componentType: 5126,
        count: 3,
        type: 'VEC3',
        sparse: {
          count: 1,
          indices: { bufferView: 2, byteOffset: 0, componentType: 5123 },
          values: { bufferView: 3, byteOffset: 0 },
        },
      },
    ],
  };

  let jsonText = JSON.stringify(doc);
  while (Buffer.byteLength(jsonText, 'utf8') % 4 !== 0) jsonText += ' ';
  const jsonBytes = Buffer.from(jsonText, 'utf8');
  const totalLen = 12 + 8 + jsonBytes.byteLength + 8 + binBuf.byteLength;
  const glb = new ArrayBuffer(totalLen);
  const hv = new DataView(glb);
  hv.setUint32(0, 0x46546c67, true);
  hv.setUint32(4, 2, true);
  hv.setUint32(8, totalLen, true);
  hv.setUint32(12, jsonBytes.byteLength, true);
  hv.setUint32(16, 0x4e4f534a, true);
  new Uint8Array(glb, 20, jsonBytes.byteLength).set(jsonBytes);
  const binHdrOff = 20 + jsonBytes.byteLength;
  hv.setUint32(binHdrOff, binBuf.byteLength, true);
  hv.setUint32(binHdrOff + 4, 0x004e4942, true);
  new Uint8Array(glb, binHdrOff + 8, binBuf.byteLength).set(new Uint8Array(binBuf));

  const parsed = parseGlb(glb);
  assert.equal(parsed.morphTargets.length, 1);
  assert.equal(parsed.morphTargets[0].name, 'Lusty');
  const d = Array.from(parsed.morphTargets[0].posDeltas);
  assert.deepEqual(d.slice(0, 3), [0, 0, 0]);
  assert.ok(Math.abs(d[3] - 0.25) < 1e-6);
  assert.ok(Math.abs(d[4] - -0.1) < 1e-6);
  assert.ok(Math.abs(d[5] - 0.05) < 1e-6);
  assert.deepEqual(d.slice(6, 9), [0, 0, 0]);
});

test('WebGPU WGSL shaders expose required fragment entry points', () => {
  assert.match(ELEMENTAL_PBR_WGSL, /@fragment\s+fn\s+fs_main\b/);
  assert.match(ELEMENTAL_PBR_WGSL, /@fragment\s+fn\s+fs_cutout\b/);
  assert.match(POST_TONEMAP_WGSL, /@fragment\s+fn\s+fs_main\b/);
});

test('collectPreviewDraws applies staged/live ref body_morphs in Isolated Actor and Animation previews', () => {
  resetOasisStoreForTests();
  try {
    const catalog = {
      records: [
        {
          editor_id: 'sanctuary:actor_sebile',
          record_type: 'Actor',
          data: {
            sex: 'female',
            body_morphs: { Regular: 0.35, Athletic: 0.65 },
            body_meshes: { body: 'meshes/actors/humanoid/female_body.glb' },
          },
        },
        {
          editor_id: 'sanctuary:anim_idle',
          record_type: 'Animation',
          data: { clip_name: 'idle_breathe', duration_s: 1.0, tracks: {} },
        },
        {
          editor_id: 'sanctuary:cell_sanctuary_pool',
          record_type: 'Cell',
          data: {
            placed_refs: [
              { ref_id: 'sebile_01', base: 'sanctuary:actor_sebile', position: [0, 0, -2], body_morphs: { Athletic: 0.5 } },
            ],
          },
        },
      ],
    };

    oasisStore.set({
      catalog,
      activeCellId: 'sanctuary:cell_sanctuary_pool',
      selectedRefId: 'sebile_01',
      selectedObjectId: 'sanctuary:actor_sebile',
      previewMode: 'object',
    });

    stageCellRefPatch({ ref_id: 'sebile_01', body_morphs: { Regular: 0.1, Athletic: 0.95, Luscious: 0.6 } });
    const isoBody = collectPreviewDraws(oasisStore.get()).draws.find(
      (d) => d.meshPath === 'meshes/actors/humanoid/female_body.glb'
    );
    assert.deepEqual(isoBody?.morphWeights, { Regular: 0.1, Athletic: 0.95, Luscious: 0.6 });

    oasisStore.set({
      selectedObjectId: 'sanctuary:anim_idle',
      animEditor: { editorId: 'sanctuary:anim_idle', previewActor: 'sanctuary:actor_sebile', timeS: 0 },
    });
    const animBody = collectPreviewDraws(oasisStore.get()).draws.find(
      (d) => d.meshPath === 'meshes/actors/humanoid/female_body.glb'
    );
    assert.deepEqual(animBody?.morphWeights, { Regular: 0.1, Athletic: 0.95, Luscious: 0.6 });
  } finally {
    resetOasisStoreForTests();
  }
});

test('Mounted Bodyslide slider drag syncs selected actor ref and preserves slider DOM across input events', async () => {
  resetOasisStoreForTests();
  const dom = installMockDom();
  const host = dom.document.createElement('div');
  dom.document.body.appendChild(host);
  const handle = mountOasisScreen(host, { skipInitialFetch: true });

  try {
    oasisStore.set({
      status: 'ready',
      activeCellId: 'sanctuary:cell_sanctuary_pool',
      selectedRefId: 'floor_01',
      catalog: {
        plugins: [],
        elements: [],
        vfs_assets: [],
        body_morphs: {
          'meshes/actors/humanoid/female_body.glb': ['Petite', 'Regular', 'Athletic', 'Luscious'],
        },
        records: [
          {
            editor_id: 'core:object_floor',
            record_type: 'Object',
            data: { mesh_path: 'meshes/stone_floor.glb' },
          },
          {
            editor_id: 'sanctuary:actor_sebile',
            record_type: 'Actor',
            data: {
              sex: 'female',
              body_morphs: { Regular: 0.35, Athletic: 0.65 },
              body_meshes: { body: 'meshes/actors/humanoid/female_body.glb' },
            },
          },
          {
            editor_id: 'sanctuary:cell_sanctuary_pool',
            record_type: 'Cell',
            data: {
              placed_refs: [
                { ref_id: 'floor_01', base: 'core:object_floor', position: [0, 0, 0] },
                { ref_id: 'sebile_01', base: 'sanctuary:actor_sebile', position: [0, 0, -2] },
              ],
            },
          },
        ],
      },
    });

    await isolateObjectForForge('sanctuary:actor_sebile');
    assert.equal(oasisStore.get().selectedRefId, 'sebile_01');

    const athleticSlider = host.querySelector('[aria-label="Morph Athletic"]');
    assert.ok(athleticSlider, 'Bodyslide slider for Athletic should render after isolating Sebile');

    athleticSlider.value = '0.85';
    athleticSlider.dispatchEvent(new Event('input', { bubbles: true }));
    assert.equal(
      host.querySelector('[aria-label="Morph Athletic"]'),
      athleticSlider,
      'Slider DOM element must not be destroyed on first drag input event'
    );

    athleticSlider.value = '0.95';
    athleticSlider.dispatchEvent(new Event('input', { bubbles: true }));
    assert.equal(
      host.querySelector('[aria-label="Morph Athletic"]'),
      athleticSlider,
      'Slider DOM element must survive continuous drag input events'
    );

    const isoBody = collectPreviewDraws(oasisStore.get()).draws.find(
      (d) => d.meshPath === 'meshes/actors/humanoid/female_body.glb'
    );
    assert.equal(isoBody?.morphWeights?.Athletic, 0.95);
  } finally {
    handle.destroy();
    resetOasisStoreForTests();
    dom.restore();
  }
});
