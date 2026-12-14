import test from 'node:test';
import assert from 'node:assert/strict';

import {
  buildGizmoDraws,
  computeDropToFloorY,
  computeOrbitEye,
  computeRotateDrag,
  computeScaleDrag,
  computeTranslateDrag,
  mat4Invert,
  mat4LookAt,
  mat4ModelEuler,
  mat4Mul,
  mat4ReverseZPerspective,
  pickGizmoHandle,
  pickPlacedRef,
  screenPointToWorldRay,
} from '#oasis/renderer/gizmoMath.js';

test('mat4Invert round-trips a 3-axis Euler transform matrix', () => {
  const m = mat4ModelEuler([1.5, 0.25, -2.0], [15, 45, -10], [1.2, 1.2, 1.2]);
  const inv = mat4Invert(m);
  assert.ok(inv);
  const prod = mat4Mul(m, inv);
  for (let c = 0; c < 4; c += 1) {
    for (let r = 0; r < 4; r += 1) {
      const expected = c === r ? 1 : 0;
      assert.ok(Math.abs(prod[c * 4 + r] - expected) < 1e-4, `Mismatch at [${c},${r}]`);
    }
  }
});

test('screenPointToWorldRay unprojects Reverse-Z NDC center to camera forward direction', () => {
  const target = [0, 0.5, 0];
  const eye = computeOrbitEye(target, 0, 0.25, 8.0);
  const proj = mat4ReverseZPerspective((52 * Math.PI) / 180, 16 / 9, 0.08, 120.0);
  const view = mat4LookAt(eye, target, [0, 1, 0]);
  const invVp = mat4Invert(mat4Mul(proj, view));
  assert.ok(invVp);

  const ray = screenPointToWorldRay(0, 0, invVp, eye);
  const toTargetLen = Math.hypot(target[0] - eye[0], target[1] - eye[1], target[2] - eye[2]);
  const dot =
    (ray.dir[0] * (target[0] - eye[0]) +
      ray.dir[1] * (target[1] - eye[1]) +
      ray.dir[2] * (target[2] - eye[2])) /
    toTargetLen;
  assert.ok(dot > 0.999);
});

test('pickPlacedRef selects props over chamber floor and skips disabled refs', () => {
  const recordsById = new Map([
    ['core:arch_floor', { record_type: 'Item', data: { item_class: 'Prefab', mesh_path: 'meshes/arch/chamber_floor.obj' } }],
    ['sanctuary:item_plush_cushion', { record_type: 'Item', data: { item_class: 'Furniture', mesh_path: 'meshes/furniture/plush_cushion.obj' } }],
  ]);
  const refs = [
    { ref_id: 'floor_01', base: 'core:arch_floor', position: [0, 0, 0], rotation_deg: [0, 0, 0], scale: 1.0, disabled: false },
    { ref_id: 'cushion_disabled', base: 'sanctuary:item_plush_cushion', position: [0, 0, 0], rotation_deg: [0, 0, 0], scale: 1.0, disabled: true },
    { ref_id: 'cushion_active', base: 'sanctuary:item_plush_cushion', position: [0, 0, 0], rotation_deg: [0, 35, 0], scale: 1.0, disabled: false },
  ];

  const hit = pickPlacedRef([0, 4, 0], [0, -1, 0], refs, recordsById);
  assert.equal(hit?.refId, 'cushion_active');
});

test('pickGizmoHandle detects translate, rotate, scale, and select modes', () => {
  const pivot = [0, 0, 0];
  assert.equal(pickGizmoHandle([0.6, 2, 0], [0, -1, 0], pivot, 'select', 1.0), null);
  assert.equal(pickGizmoHandle([0.6, 2, 0], [0, -1, 0], pivot, 'translate', 1.0), 'x');
  assert.equal(pickGizmoHandle([0.3, 2, 0.3], [0, -1, 0], pivot, 'translate', 1.0), 'xz');
  assert.equal(pickGizmoHandle([0.92, 2, 0], [0, -1, 0], pivot, 'rotate', 1.0), 'y');
  assert.equal(pickGizmoHandle([0, 2, 0], [0, -1, 0], pivot, 'scale', 1.0), 'xyz');

  assert.equal(buildGizmoDraws(pivot, 'translate', 1.0, 'x').length, 7);
  assert.equal(buildGizmoDraws(pivot, 'rotate', 1.0, 'y').length, 48);
  assert.equal(buildGizmoDraws(pivot, 'scale', 1.0, 'xyz').length, 7);
});

test('computeTranslateDrag, computeRotateDrag, computeScaleDrag, and computeDropToFloorY snap accurately', () => {
  const nextPos = computeTranslateDrag({
    startPos: [0, 0, 0],
    axis: 'x',
    startRayOrigin: [0, 5, 0],
    startRayDir: [0, -1, 0],
    rayOrigin: [0.64, 5, 0],
    rayDir: [0, -1, 0],
    snapGrid: true,
    gridStep: 0.25,
  });
  assert.deepEqual(nextPos, [0.75, 0, 0]);

  const nextRot = computeRotateDrag({
    startRotDeg: [0, 0, 0],
    pivotPos: [0, 0, 0],
    axis: 'y',
    startRayOrigin: [1, 5, 0],
    startRayDir: [0, -1, 0],
    rayOrigin: [0, 5, -1],
    rayDir: [0, -1, 0],
    snapAngle: true,
    angleStep: 15,
  });
  assert.deepEqual(nextRot, [0, 90, 0]);

  const nextScale = computeScaleDrag({
    startScale: 1.0,
    pivotPos: [0, 0, 0],
    startRayOrigin: [0.5, 5, 0],
    startRayDir: [0, -1, 0],
    rayOrigin: [1.5, 5, 0],
    rayDir: [0, -1, 0],
    cameraEye: [0, 5, 0],
    snapGrid: true,
  });
  assert.ok(nextScale > 1.5);

  const cellData = { water_pool: { center: [0, -0.25, 0], size: [4.2, 0.6, 4.2] } };
  assert.equal(computeDropToFloorY([0.5, 1.2, 0.5], cellData), -0.55);
  assert.equal(computeDropToFloorY([3.5, 1.2, 3.5], cellData), 0.0);

  const recordsById = new Map([
    ['core:obj_table', { record_type: 'Object', data: { dimensions_m: [1.4, 0.8, 1.0] } }],
    ['core:obj_cup', { record_type: 'Object', data: { dimensions_m: [0.12, 0.2, 0.12] } }],
  ]);
  const tableRef = { ref_id: 'table_01', base: 'core:obj_table', position: [3.5, 0.4, 3.5], rotation_deg: [0, 0, 0], scale: 1.0 };
  const cupBounds = { min: [-0.06, -0.1, -0.06], max: [0.06, 0.1, 0.06] };
  const dropOnTable = computeDropToFloorY([3.5, 0.0, 3.5], cellData, cupBounds, 1.0, {
    placedRefs: [tableRef],
    recordsById,
  });
  assert.equal(dropOnTable, 0.9);
});

import {
  collectPreviewDraws,
  computePopScaleFactor,
  evaluateBlendedAnimationPalette,
  evaluateClockLighting,
} from '#oasis/renderer/webgpuViewport.js';
import {
  extractVrmMetadataFromGltf,
  MAP_VRM_HUMANOID_TO_OASIS,
  parseSpatialShaderTraits,
  stepVrmSpringBones,
} from '#oasis/renderer/glbLoader.js';

test('computePopScaleFactor and collectPreviewDraws support drag ghost and drop pop tween', () => {
  assert.ok(Math.abs(computePopScaleFactor(0) - 0.2) < 1e-4);
  assert.ok(computePopScaleFactor(90) > 1.05);
  assert.equal(computePopScaleFactor(200), 1.0);

  const state = {
    previewMode: 'cell',
    activeCellId: 'core:cell_test',
    nowMs: 1093.5,
    popTweens: { 'ref_brazier': 1000.0 },
    placementGhost: { editorId: 'core:obj_brazier', pos: [1.0, 0.0, 2.0], rotDeg: [0, 45, 0] },
    catalog: {
      records: [
        { editor_id: 'core:obj_brazier', record_type: 'Object', data: { mesh_path: 'meshes/brazier.glb', dimensions_m: [0.5, 0.6, 0.5] } },
        {
          editor_id: 'core:cell_test',
          record_type: 'Cell',
          data: {
            placed_refs: [
              { ref_id: 'ref_brazier', base: 'core:obj_brazier', position: [0, 0, 0], rotation_deg: [0, 0, 0], scale: 1.0 },
            ],
          },
        },
      ],
    },
  };
  const { draws } = collectPreviewDraws(state);
  const realDraw = draws.find((d) => d.refId === 'ref_brazier');
  const ghostDraw = draws.find((d) => d.refId === '__placement_ghost__');
  assert.ok(realDraw && realDraw.scale[0] > 1.05, 'newly placed ref should pop above 1.0 during tween');
  assert.ok(ghostDraw && ghostDraw.isGhost === true && ghostDraw.rotDeg[1] === 45);
});

test('evaluateClockLighting, evaluateBlendedAnimationPalette, and VRM/gdshader helpers work cleanly', () => {
  const morning = evaluateClockLighting('morning');
  const day = evaluateClockLighting(13);
  const night = evaluateClockLighting('night');
  assert.equal(morning.phase, 'morning');
  assert.equal(day.nightEmissiveBoost, 0.0);
  assert.ok(night.nightEmissiveBoost > 1.0 && night.dialTop[2] > morning.dialTop[2]);

  const skel = { bones: [{ name: 'Pelvis', parent: null, rest_pos: [0, 0, 0] }] };
  const prevTracks = { Pelvis: [{ time_s: 0, rot_deg: [0, 0, 0], pos_offset: [0, 0, 0] }] };
  const nextTracks = { Pelvis: [{ time_s: 0, rot_deg: [0, 0, 0], pos_offset: [2, 0, 0] }] };
  const mid = evaluateBlendedAnimationPalette(skel, prevTracks, 0, nextTracks, 0, 0.5);
  assert.ok(mid && Math.abs(mid.paletteFloats[12] - 1.0) < 1e-4);

  const traits = parseSpatialShaderTraits(`
    shader_type spatial;
    uniform float wind_speed = 3.5;
    uniform float wind_strength = 0.6;
    uniform float trample_radius = 1.25;
    void fragment() {
      ALBEDO = vec3(0.2, 0.7, 0.3);
      ROUGHNESS = 0.65;
    }
  `);
  assert.equal(traits.isSpatial, true);
  assert.equal(traits.windSpeed, 3.5);
  assert.equal(traits.trampleRadiusM, 1.25);
  assert.deepEqual(traits.albedoTint, [0.2, 0.7, 0.3]);

  assert.equal(MAP_VRM_HUMANOID_TO_OASIS.hips, 'Pelvis');
  const vrm = extractVrmMetadataFromGltf({
    nodes: [{ name: 'J_Bip_C_Hips' }, { name: 'Hair_01' }],
    extensions: {
      VRMC_vrm: { humanoid: { humanBones: { hips: { node: 0 } } } },
      VRMC_springBone: { springs: [{ name: 'hair', joints: [{ node: 1, stiffness: 0.6, dragForce: 0.3 }] }] },
    },
  });
  assert.equal(vrm?.version, '1.0');
  assert.equal(vrm?.humanoidBoneMap.J_Bip_C_Hips, 'Pelvis');
  const springState = new Map();
  stepVrmSpringBones(vrm.springChains, springState, [3.0, 0.0, 0.0], 1 / 60);
  assert.ok(springState.get('Hair_01').curr[0] < 0);
});

test('collectPreviewDraws streams linked cells, foliage patches, and SCENE mode markers', () => {
  const state = {
    previewMode: 'cell',
    activeCellId: 'sanctuary:cell_a',
    sceneModeOpen: true,
    activeSceneId: 'sanctuary:scene_intro',
    worldClockPhase: 'night',
    catalog: {
      records: [
        { editor_id: 'core:obj_post', record_type: 'Object', data: { dimensions_m: [0.5, 1.0, 0.5] } },
        {
          editor_id: 'sanctuary:cell_a',
          record_type: 'Cell',
          data: {
            world_origin_m: [0, 0, 0],
            linked_cells: ['sanctuary:cell_b'],
            placed_refs: [],
            foliage_patches: [
              { id: 'grass_a', mesh_path: null, instances: [[1, 0, 2, 1.2]], wind_strength: 0.4, trample_radius_m: 0.9 },
            ],
          },
        },
        {
          editor_id: 'sanctuary:cell_b',
          record_type: 'Cell',
          data: {
            world_origin_m: [20, 0, -5],
            placed_refs: [{ ref_id: 'post_b', base: 'core:obj_post', position: [1, 0, 2], rotation_deg: [0, 0, 0], scale: 1.0 }],
          },
        },
        {
          editor_id: 'sanctuary:scene_intro',
          record_type: 'Scene',
          data: {
            participants: [{ actor_ref: 'actor_guide', start_pos: [2, 0, 3], start_yaw_deg: 90 }],
            steps: [{ phase: 0, actor_ref: 'actor_guide', action: { kind: 'move_to', target: [5, 0, 4] } }],
          },
        },
      ],
    },
  };
  const { draws } = collectPreviewDraws(state);
  const linkedDraw = draws.find((d) => d.refId === 'sanctuary:cell_b::post_b');
  const foliageDraw = draws.find((d) => d.refId === '__foliage_grass_a');
  const startMarker = draws.find((d) => d.refId === '__scene_marker_actor_guide');
  const waypointMarker = draws.find((d) => d.refId === '__scene_waypoint_actor_guide_0');
  assert.deepEqual(linkedDraw?.pos, [21, 0, -3]);
  assert.equal(foliageDraw?.matClass, 4.0);
  assert.ok(startMarker && waypointMarker);
});
