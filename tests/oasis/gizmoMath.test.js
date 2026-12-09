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
});
