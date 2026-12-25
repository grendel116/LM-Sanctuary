const DEG_TO_RAD = Math.PI / 180.0;

function normalize3(v) {
  const len = Math.hypot(v[0], v[1], v[2]);
  if (len < 1e-12) return [0, 0, 1];
  return [v[0] / len, v[1] / len, v[2] / len];
}

function dot3(a, b) {
  return a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
}

function cross3(a, b) {
  return [
    a[1] * b[2] - a[2] * b[1],
    a[2] * b[0] - a[0] * b[2],
    a[0] * b[1] - a[1] * b[0],
  ];
}

function sub3(a, b) {
  return [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
}

function add3(a, b) {
  return [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
}

function mulScalar3(v, s) {
  return [v[0] * s, v[1] * s, v[2] * s];
}

export function mat4ReverseZPerspective(fovYRad, aspect, near, far) {
  const f = 1.0 / Math.tan(fovYRad * 0.5);
  const fn = 1.0 / (far - near);
  const out = new Float32Array(16);
  out[0] = f / Math.max(aspect, 0.01);
  out[5] = f;
  out[10] = near * fn;
  out[11] = -1.0;
  out[14] = far * near * fn;
  return out;
}

export function mat4LookAt(eye, target, up = [0, 1, 0]) {
  const fz = normalize3(sub3(eye, target));
  const sx = normalize3(cross3(up, fz));
  const ux = cross3(fz, sx);
  const out = new Float32Array(16);
  out[0] = sx[0]; out[1] = ux[0]; out[2] = fz[0];
  out[4] = sx[1]; out[5] = ux[1]; out[6] = fz[1];
  out[8] = sx[2]; out[9] = ux[2]; out[10] = fz[2];
  out[12] = -dot3(sx, eye);
  out[13] = -dot3(ux, eye);
  out[14] = -dot3(fz, eye);
  out[15] = 1;
  return out;
}

export function mat4Mul(a, b) {
  const out = new Float32Array(16);
  for (let c = 0; c < 4; c += 1) {
    for (let r = 0; r < 4; r += 1) {
      out[c * 4 + r] =
        a[r] * b[c * 4] +
        a[4 + r] * b[c * 4 + 1] +
        a[8 + r] * b[c * 4 + 2] +
        a[12 + r] * b[c * 4 + 3];
    }
  }
  return out;
}

export function mat4Invert(m) {
  const inv = new Float32Array(16);
  inv[0] =
    m[5] * m[10] * m[15] - m[5] * m[11] * m[14] - m[9] * m[6] * m[15] +
    m[9] * m[7] * m[14] + m[13] * m[6] * m[11] - m[13] * m[7] * m[10];
  inv[4] =
    -m[4] * m[10] * m[15] + m[4] * m[11] * m[14] + m[8] * m[6] * m[15] -
    m[8] * m[7] * m[14] - m[12] * m[6] * m[11] + m[12] * m[7] * m[10];
  inv[8] =
    m[4] * m[9] * m[15] - m[4] * m[11] * m[13] - m[8] * m[5] * m[15] +
    m[8] * m[7] * m[13] + m[12] * m[5] * m[11] - m[12] * m[7] * m[9];
  inv[12] =
    -m[4] * m[9] * m[14] + m[4] * m[10] * m[13] + m[8] * m[5] * m[14] -
    m[8] * m[6] * m[13] - m[12] * m[5] * m[10] + m[12] * m[6] * m[9];

  inv[1] =
    -m[1] * m[10] * m[15] + m[1] * m[11] * m[14] + m[9] * m[2] * m[15] -
    m[9] * m[3] * m[14] - m[13] * m[2] * m[11] + m[13] * m[3] * m[10];
  inv[5] =
    m[0] * m[10] * m[15] - m[0] * m[11] * m[14] - m[8] * m[2] * m[15] +
    m[8] * m[3] * m[14] + m[12] * m[2] * m[11] - m[12] * m[3] * m[10];
  inv[9] =
    -m[0] * m[9] * m[15] + m[0] * m[11] * m[13] + m[8] * m[1] * m[15] -
    m[8] * m[3] * m[13] - m[12] * m[1] * m[11] + m[12] * m[3] * m[9];
  inv[13] =
    m[0] * m[9] * m[14] - m[0] * m[10] * m[13] - m[8] * m[1] * m[14] +
    m[8] * m[2] * m[13] + m[12] * m[1] * m[10] - m[12] * m[2] * m[9];

  inv[2] =
    m[1] * m[6] * m[15] - m[1] * m[7] * m[14] - m[5] * m[2] * m[15] +
    m[5] * m[3] * m[14] + m[13] * m[2] * m[7] - m[13] * m[3] * m[6];
  inv[6] =
    -m[0] * m[6] * m[15] + m[0] * m[7] * m[14] + m[4] * m[2] * m[15] -
    m[4] * m[3] * m[14] - m[12] * m[2] * m[7] + m[12] * m[3] * m[6];
  inv[10] =
    m[0] * m[5] * m[15] - m[0] * m[7] * m[13] - m[4] * m[1] * m[15] +
    m[4] * m[3] * m[13] + m[12] * m[1] * m[7] - m[12] * m[3] * m[5];
  inv[14] =
    -m[0] * m[5] * m[14] + m[0] * m[6] * m[13] + m[4] * m[1] * m[14] -
    m[4] * m[2] * m[13] - m[12] * m[1] * m[6] + m[12] * m[2] * m[5];

  inv[3] =
    -m[1] * m[6] * m[11] + m[1] * m[7] * m[10] + m[5] * m[2] * m[11] -
    m[5] * m[3] * m[10] - m[9] * m[2] * m[7] + m[9] * m[3] * m[6];
  inv[7] =
    m[0] * m[6] * m[11] - m[0] * m[7] * m[10] - m[4] * m[2] * m[11] +
    m[4] * m[3] * m[10] + m[8] * m[2] * m[7] - m[8] * m[3] * m[6];
  inv[11] =
    -m[0] * m[5] * m[11] + m[0] * m[7] * m[9] + m[4] * m[1] * m[11] -
    m[4] * m[3] * m[9] - m[8] * m[1] * m[7] + m[8] * m[3] * m[5];
  inv[15] =
    m[0] * m[5] * m[10] - m[0] * m[6] * m[9] - m[4] * m[1] * m[10] +
    m[4] * m[2] * m[9] + m[8] * m[1] * m[6] - m[8] * m[2] * m[5];

  const det = m[0] * inv[0] + m[1] * inv[4] + m[2] * inv[8] + m[3] * inv[12];
  if (Math.abs(det) < 1e-12) return null;
  const invDet = 1.0 / det;
  for (let i = 0; i < 16; i += 1) inv[i] *= invDet;
  return inv;
}

/**
 * Column-major model matrix: T(pos) * Ry(yaw) * Rx(pitch) * Rz(roll) * S(scale).
 */
export function mat4ModelEuler(pos = [0, 0, 0], rotDeg = [0, 0, 0], scaleVec = [1, 1, 1]) {
  const rx = (rotDeg[0] || 0) * DEG_TO_RAD;
  const ry = (rotDeg[1] || 0) * DEG_TO_RAD;
  const rz = (rotDeg[2] || 0) * DEG_TO_RAD;

  const cx = Math.cos(rx); const sx = Math.sin(rx);
  const cy = Math.cos(ry); const sy = Math.sin(ry);
  const cz = Math.cos(rz); const sz = Math.sin(rz);

  // R = Ry * Rx * Rz (column-major basis vectors)
  const r00 = cy * cz + sy * sx * sz;
  const r10 = cx * sz;
  const r20 = -sy * cz + cy * sx * sz;

  const r01 = -cy * sz + sy * sx * cz;
  const r11 = cx * cz;
  const r21 = sy * sz + cy * sx * cz;

  const r02 = sy * cx;
  const r12 = -sx;
  const r22 = cy * cx;

  const [scx, scy, scz] = scaleVec;
  return [
    r00 * scx, r10 * scx, r20 * scx, 0,
    r01 * scy, r11 * scy, r21 * scy, 0,
    r02 * scz, r12 * scz, r22 * scz, 0,
    pos[0] || 0, pos[1] || 0, pos[2] || 0, 1,
  ];
}

export function computeOrbitEye(target = [0, 0.7, 0], yawRad = 0.45, pitchRad = 0.44, dist = 9.8) {
  const cosP = Math.cos(pitchRad);
  return [
    target[0] + Math.sin(yawRad) * cosP * dist,
    target[1] + Math.sin(pitchRad) * dist,
    target[2] + Math.cos(yawRad) * cosP * dist,
  ];
}

function transformVec4(m, v) {
  return [
    m[0] * v[0] + m[4] * v[1] + m[8] * v[2] + m[12] * v[3],
    m[1] * v[0] + m[5] * v[1] + m[9] * v[2] + m[13] * v[3],
    m[2] * v[0] + m[6] * v[1] + m[10] * v[2] + m[14] * v[3],
    m[3] * v[0] + m[7] * v[1] + m[11] * v[2] + m[15] * v[3],
  ];
}

export function screenPointToWorldRay(ndcX, ndcY, invViewProj, cameraEye) {
  // Reverse-Z near plane is at z_ndc = 1.0
  const clipNear = [ndcX, ndcY, 1.0, 1.0];
  const worldNearH = transformVec4(invViewProj, clipNear);
  const w = Math.abs(worldNearH[3]) > 1e-8 ? worldNearH[3] : 1.0;
  const nearWorld = [worldNearH[0] / w, worldNearH[1] / w, worldNearH[2] / w];
  return {
    origin: [cameraEye[0], cameraEye[1], cameraEye[2]],
    dir: normalize3(sub3(nearWorld, cameraEye)),
  };
}

export function intersectRayPlane(rayOrigin, rayDir, planePoint, planeNormal) {
  const denom = dot3(rayDir, planeNormal);
  if (Math.abs(denom) < 1e-6) return null;
  const t = dot3(sub3(planePoint, rayOrigin), planeNormal) / denom;
  if (t < 0) return null;
  return { t, point: add3(rayOrigin, mulScalar3(rayDir, t)) };
}

export function projectRayOntoAxis(rayOrigin, rayDir, axisOrigin, axisUnit) {
  const w0 = sub3(rayOrigin, axisOrigin);
  const a = dot3(rayDir, rayDir);
  const b = dot3(rayDir, axisUnit);
  const c = dot3(axisUnit, axisUnit);
  const d = dot3(rayDir, w0);
  const e = dot3(axisUnit, w0);
  const denom = a * c - b * b;
  if (Math.abs(denom) < 1e-8) return 0;
  return (a * e - b * d) / denom;
}

export function intersectRayAabb(rayOrigin, rayDir, minCorner, maxCorner) {
  let tMin = 0;
  let tMax = Infinity;
  for (let i = 0; i < 3; i += 1) {
    const o = rayOrigin[i];
    const d = rayDir[i];
    if (Math.abs(d) < 1e-8) {
      if (o < minCorner[i] || o > maxCorner[i]) return null;
    } else {
      let t1 = (minCorner[i] - o) / d;
      let t2 = (maxCorner[i] - o) / d;
      if (t1 > t2) {
        const tmp = t1;
        t1 = t2;
        t2 = tmp;
      }
      tMin = Math.max(tMin, t1);
      tMax = Math.min(tMax, t2);
      if (tMin > tMax) return null;
    }
  }
  return tMin;
}

export function estimateRecordLocalBounds(baseRecord) {
  if (!baseRecord) {
    return { min: [-0.5, -0.5, -0.5], max: [0.5, 0.5, 0.5], isEnvironmentShell: false };
  }
  const rawMpath = String(baseRecord.data?.mesh_path || '').replace(/\\/g, '/').replace(/^\/+/, '');
  const cachedBounds = rawMpath && globalThis.__oasisMeshBounds ? globalThis.__oasisMeshBounds[rawMpath] : null;
  if (cachedBounds?.min && cachedBounds?.max) {
    const isFloorCached = rawMpath.toLowerCase().includes('floor') || String(baseRecord.editor_id || '').includes('floor');
    return { min: [...cachedBounds.min], max: [...cachedBounds.max], isEnvironmentShell: isFloorCached };
  }
  if (baseRecord.record_type === 'Actor') {
    return { min: [-0.35, 0.0, -0.25], max: [0.35, 1.72, 0.25], isEnvironmentShell: false };
  }
  if (baseRecord.record_type === 'Light') {
    const dims = baseRecord.data?.dimensions_m;
    if (Array.isArray(dims) && dims.length >= 3) {
      const hx = Math.max(0.08, Number(dims[0]) * 0.5 || 0.25);
      const hy = Math.max(0.08, Number(dims[1]) * 0.5 || 0.25);
      const hz = Math.max(0.08, Number(dims[2]) * 0.5 || 0.25);
      return { min: [-hx, -hy, -hz], max: [hx, hy, hz], isEnvironmentShell: false };
    }
    return { min: [-0.18, -0.18, -0.18], max: [0.18, 0.18, 0.18], isEnvironmentShell: false };
  }
  if (baseRecord.record_type === 'Item' || baseRecord.record_type === 'Object' || baseRecord.record_type === 'Prefab') {
    const cls = baseRecord.data?.item_class;
    const mpath = String(baseRecord.data?.mesh_path || '').toLowerCase();
    const isFloor =
      (baseRecord.record_type === 'Object' || baseRecord.record_type === 'Prefab' || cls === 'Prefab') &&
      (mpath.includes('floor') || String(baseRecord.editor_id || '').includes('floor'));
    const dims = baseRecord.data?.dimensions_m;
    if (Array.isArray(dims) && dims.length >= 3) {
      const hx = Math.max(0.05, Number(dims[0]) * 0.5 || 0.5);
      const hy = Math.max(0.05, Number(dims[1]) * 0.5 || 0.5);
      const hz = Math.max(0.05, Number(dims[2]) * 0.5 || 0.5);
      if (isFloor) {
        return { min: [-hx, -0.9, -hz], max: [hx, 0.2, hz], isEnvironmentShell: true };
      }
      return { min: [-hx, -hy, -hz], max: [hx, hy, hz], isEnvironmentShell: false };
    }
    if (cls === 'Furniture') {
      return { min: [-0.48, -0.14, -0.48], max: [0.48, 0.14, 0.48], isEnvironmentShell: false };
    }
    if (cls === 'Weapon') {
      return { min: [-0.18, -0.68, -0.12], max: [0.18, 0.68, 0.12], isEnvironmentShell: false };
    }
    if (cls === 'Prefab' || baseRecord.record_type === 'Prefab') {
      if (mpath.includes('pillar')) {
        return { min: [-0.55, -2.6, -0.55], max: [0.55, 2.6, 0.55], isEnvironmentShell: false };
      }
      return { min: [-4.5, -0.9, -4.5], max: [4.5, 0.2, 4.5], isEnvironmentShell: true };
    }
  }
  return { min: [-0.5, -0.5, -0.5], max: [0.5, 0.5, 0.5], isEnvironmentShell: false };
}

export function intersectRayTriangle(orig, dir, ax, ay, az, bx, by, bz, cx, cy, cz, backfaceCull = false) {
  const e1x = bx - ax;
  const e1y = by - ay;
  const e1z = bz - az;
  const e2x = cx - ax;
  const e2y = cy - ay;
  const e2z = cz - az;
  const px = dir[1] * e2z - dir[2] * e2y;
  const py = dir[2] * e2x - dir[0] * e2z;
  const pz = dir[0] * e2y - dir[1] * e2x;
  const det = e1x * px + e1y * py + e1z * pz;
  if (backfaceCull ? det < 1e-7 : Math.abs(det) < 1e-7) return null;
  const invDet = 1.0 / det;
  const tx = orig[0] - ax;
  const ty = orig[1] - ay;
  const tz = orig[2] - az;
  const u = (tx * px + ty * py + tz * pz) * invDet;
  if (u < 0.0 || u > 1.0) return null;
  const qx = ty * e1z - tz * e1y;
  const qy = tz * e1x - tx * e1z;
  const qz = tx * e1y - ty * e1x;
  const v = (dir[0] * qx + dir[1] * qy + dir[2] * qz) * invDet;
  if (v < 0.0 || u + v > 1.0) return null;
  const t = (e2x * qx + e2y * qy + e2z * qz) * invDet;
  return t > 1e-4 ? t : null;
}

export function pickPlacedRef(rayOrigin, rayDir, placedRefs = [], recordsById = new Map(), maxWorldY = Infinity, cutawayXz = null) {
  let bestProp = null;
  let bestShell = null;

  for (const ref of placedRefs) {
    if (!ref || ref.disabled) continue;
    const base = recordsById.get(ref.base);
    const bounds = estimateRecordLocalBounds(base);
    const sc = ref.scale ?? 1.0;
    const model = mat4ModelEuler(ref.position || [0, 0, 0], ref.rotation_deg || [0, 0, 0], [sc, sc, sc]);
    const invModel = mat4Invert(model);
    if (!invModel) continue;

    const localO = transformVec4(invModel, [rayOrigin[0], rayOrigin[1], rayOrigin[2], 1.0]);
    const localD = transformVec4(invModel, [rayDir[0], rayDir[1], rayDir[2], 0.0]);
    const localT = intersectRayAabb(
      [localO[0], localO[1], localO[2]],
      [localD[0], localD[1], localD[2]],
      bounds.min,
      bounds.max
    );
    if (localT == null) continue;

    const worldHit = add3([localO[0], localO[1], localO[2]], mulScalar3([localD[0], localD[1], localD[2]], localT));
    const worldPt = transformVec4(model, [worldHit[0], worldHit[1], worldHit[2], 1.0]);
    if (Number.isFinite(maxWorldY) && worldPt[1] > maxWorldY) continue;
    if (
      cutawayXz &&
      worldPt[1] > 0.05 &&
      (worldPt[0] < cutawayXz[0] || worldPt[0] > cutawayXz[1] || worldPt[2] < cutawayXz[2] || worldPt[2] > cutawayXz[3])
    ) {
      continue;
    }
    const worldDist = Math.hypot(worldPt[0] - rayOrigin[0], worldPt[1] - rayOrigin[1], worldPt[2] - rayOrigin[2]);

    const candidate = { refId: ref.ref_id, editorId: ref.base, t: worldDist };
    if (bounds.isEnvironmentShell) {
      if (!bestShell || worldDist < bestShell.t) bestShell = candidate;
    } else if (!bestProp || worldDist < bestProp.t) {
      bestProp = candidate;
    }
  }

  return bestProp || bestShell;
}

export function pickRenderedDraw(
  rayOrigin,
  rayDir,
  draws = [],
  gpuMeshes = new Map(),
  placedRefs = [],
  recordsById = new Map(),
  maxWorldY = Infinity,
  cutawayXz = null
) {
  let bestHit = null;
  const testedRefsWithMesh = new Set();

  for (const d of draws) {
    if (!d?.refId || d.isWater > 0.5) continue;
    const gm = d._meshKey ? gpuMeshes.get(d._meshKey) : gpuMeshes.get('__box__');
    if (!gm || !gm.bounds || !gm.positions || !gm.indices) continue;
    testedRefsWithMesh.add(d.refId);

    const model = d.customModelMat || mat4ModelEuler(d.pos || [0, 0, 0], d.rotDeg || [0, 0, 0], d.scale || [1, 1, 1]);
    const invModel = mat4Invert(model);
    if (!invModel) continue;

    const localO4 = transformVec4(invModel, [rayOrigin[0], rayOrigin[1], rayOrigin[2], 1.0]);
    const localD4 = transformVec4(invModel, [rayDir[0], rayDir[1], rayDir[2], 0.0]);
    const localO = [localO4[0], localO4[1], localO4[2]];
    const localD = [localD4[0], localD4[1], localD4[2]];

    const pad = 0.02;
    const paddedMin = [gm.bounds.min[0] - pad, gm.bounds.min[1] - pad, gm.bounds.min[2] - pad];
    const paddedMax = [gm.bounds.max[0] + pad, gm.bounds.max[1] + pad, gm.bounds.max[2] + pad];
    if (intersectRayAabb(localO, localD, paddedMin, paddedMax) == null) continue;

    let bestLocalT = Infinity;
    const pos = gm.positions;
    const idx = gm.indices;
    const cullBack =
      String(d.editorId || '').includes('chamber_floor') ||
      String(d._meshKey || '').includes('chamber_floor');
    for (let i = 0; i + 2 < idx.length; i += 3) {
      const i0 = idx[i] * 3;
      const i1 = idx[i + 1] * 3;
      const i2 = idx[i + 2] * 3;
      const t = intersectRayTriangle(
        localO,
        localD,
        pos[i0], pos[i0 + 1], pos[i0 + 2],
        pos[i1], pos[i1 + 1], pos[i1 + 2],
        pos[i2], pos[i2 + 1], pos[i2 + 2],
        cullBack
      );
      if (t != null && t < bestLocalT) {
        if (Number.isFinite(maxWorldY) || cutawayXz) {
          const lx = localO[0] + localD[0] * t;
          const ly = localO[1] + localD[1] * t;
          const lz = localO[2] + localD[2] * t;
          const worldY = model[1] * lx + model[5] * ly + model[9] * lz + model[13];
          if (Number.isFinite(maxWorldY) && worldY > maxWorldY) continue;
          if (cutawayXz && worldY > 0.05) {
            const worldX = model[0] * lx + model[4] * ly + model[8] * lz + model[12];
            const worldZ = model[2] * lx + model[6] * ly + model[10] * lz + model[14];
            if (
              worldX < cutawayXz[0] ||
              worldX > cutawayXz[1] ||
              worldZ < cutawayXz[2] ||
              worldZ > cutawayXz[3]
            ) {
              continue;
            }
          }
        }
        bestLocalT = t;
      }
    }

    if (bestLocalT < Infinity) {
      const localHit = add3(localO, mulScalar3(localD, bestLocalT));
      const worldPt = transformVec4(model, [localHit[0], localHit[1], localHit[2], 1.0]);
      const worldDist = Math.hypot(
        worldPt[0] - rayOrigin[0],
        worldPt[1] - rayOrigin[1],
        worldPt[2] - rayOrigin[2]
      );
      if (!bestHit || worldDist < bestHit.t) {
        bestHit = { refId: d.refId, editorId: d.editorId || null, t: worldDist };
      }
    }
  }

  const unloadedRefs = placedRefs.filter((r) => r && !r.disabled && !testedRefsWithMesh.has(r.ref_id));
  if (unloadedRefs.length > 0) {
    const fallbackHit = pickPlacedRef(rayOrigin, rayDir, unloadedRefs, recordsById, maxWorldY, cutawayXz);
    if (fallbackHit && (!bestHit || fallbackHit.t < bestHit.t)) {
      bestHit = fallbackHit;
    }
  }

  return bestHit;
}

export function computeGizmoScale(cameraEye, pivotPos) {
  const dist = Math.hypot(
    cameraEye[0] - pivotPos[0],
    cameraEye[1] - pivotPos[1],
    cameraEye[2] - pivotPos[2]
  );
  return Math.max(0.45, Math.min(3.5, dist * 0.16));
}

export function pickGizmoHandle(rayOrigin, rayDir, pivotPos, gizmoMode, gizmoScale = 1.0) {
  if (gizmoMode === 'select' || !pivotPos) return null;
  const s = gizmoScale;

  if (gizmoMode === 'translate') {
    const planeHit = intersectRayPlane(rayOrigin, rayDir, pivotPos, [0, 1, 0]);
    if (planeHit) {
      const dx = planeHit.point[0] - pivotPos[0];
      const dz = planeHit.point[2] - pivotPos[2];
      if (dx >= 0.14 * s && dx <= 0.48 * s && dz >= 0.14 * s && dz <= 0.48 * s) {
        return 'xz';
      }
    }
    const r = 0.12 * s;
    const len = 1.12 * s;
    const boxes = [
      ['x', [pivotPos[0], pivotPos[1] - r, pivotPos[2] - r], [pivotPos[0] + len, pivotPos[1] + r, pivotPos[2] + r]],
      ['y', [pivotPos[0] - r, pivotPos[1], pivotPos[2] - r], [pivotPos[0] + r, pivotPos[1] + len, pivotPos[2] + r]],
      ['z', [pivotPos[0] - r, pivotPos[1] - r, pivotPos[2]], [pivotPos[0] + r, pivotPos[1] + r, pivotPos[2] + len]],
    ];
    let best = null;
    for (const [axis, mn, mx] of boxes) {
      const t = intersectRayAabb(rayOrigin, rayDir, mn, mx);
      if (t != null && (!best || t < best.t)) best = { axis, t };
    }
    return best ? best.axis : null;
  }

  if (gizmoMode === 'rotate') {
    const planes = [
      ['x', [1, 0, 0]],
      ['y', [0, 1, 0]],
      ['z', [0, 0, 1]],
    ];
    let best = null;
    for (const [axis, normal] of planes) {
      const hit = intersectRayPlane(rayOrigin, rayDir, pivotPos, normal);
      if (!hit) continue;
      const distFromPivot = Math.hypot(
        hit.point[0] - pivotPos[0],
        hit.point[1] - pivotPos[1],
        hit.point[2] - pivotPos[2]
      );
      if (distFromPivot >= 0.72 * s && distFromPivot <= 1.14 * s) {
        if (!best || hit.t < best.t) best = { axis, t: hit.t };
      }
    }
    return best ? best.axis : null;
  }

  if (gizmoMode === 'scale') {
    const c = 0.18 * s;
    const centerT = intersectRayAabb(
      rayOrigin,
      rayDir,
      [pivotPos[0] - c, pivotPos[1] - c, pivotPos[2] - c],
      [pivotPos[0] + c, pivotPos[1] + c, pivotPos[2] + c]
    );
    if (centerT != null) return 'xyz';

    const r = 0.11 * s;
    const len = 1.05 * s;
    const boxes = [
      ['x', [pivotPos[0], pivotPos[1] - r, pivotPos[2] - r], [pivotPos[0] + len, pivotPos[1] + r, pivotPos[2] + r]],
      ['y', [pivotPos[0] - r, pivotPos[1], pivotPos[2] - r], [pivotPos[0] + r, pivotPos[1] + len, pivotPos[2] + r]],
      ['z', [pivotPos[0] - r, pivotPos[1] - r, pivotPos[2]], [pivotPos[0] + r, pivotPos[1] + r, pivotPos[2] + len]],
    ];
    let best = null;
    for (const [axis, mn, mx] of boxes) {
      const t = intersectRayAabb(rayOrigin, rayDir, mn, mx);
      if (t != null && (!best || t < best.t)) best = { axis, t };
    }
    return best ? best.axis : null;
  }

  return null;
}

export function snapValue(val, step, enabled) {
  if (!enabled || !step || step <= 0) return Number(val.toFixed(4));
  return Number((Math.round(val / step) * step).toFixed(4));
}

const AXIS_VECS = {
  x: [1, 0, 0],
  y: [0, 1, 0],
  z: [0, 0, 1],
};

export function computeTranslateDrag({
  startPos,
  axis,
  rayOrigin,
  rayDir,
  startRayOrigin,
  startRayDir,
  snapGrid = true,
  gridStep = 0.25,
}) {
  if (axis === 'xz') {
    const h0 = intersectRayPlane(startRayOrigin, startRayDir, startPos, [0, 1, 0]);
    const h1 = intersectRayPlane(rayOrigin, rayDir, startPos, [0, 1, 0]);
    if (!h0 || !h1) return [...startPos];
    return [
      snapValue(startPos[0] + (h1.point[0] - h0.point[0]), gridStep, snapGrid),
      Number(startPos[1].toFixed(4)),
      snapValue(startPos[2] + (h1.point[2] - h0.point[2]), gridStep, snapGrid),
    ];
  }

  const unit = AXIS_VECS[axis];
  if (!unit) return [...startPos];
  const s0 = projectRayOntoAxis(startRayOrigin, startRayDir, startPos, unit);
  const s1 = projectRayOntoAxis(rayOrigin, rayDir, startPos, unit);
  const delta = s1 - s0;
  const idx = axis === 'x' ? 0 : axis === 'y' ? 1 : 2;
  const next = [...startPos];
  next[idx] = snapValue(startPos[idx] + delta, gridStep, snapGrid);
  return next;
}

function wrapDeg(deg) {
  let d = ((deg + 180) % 360 + 360) % 360 - 180;
  if (Object.is(d, -0)) d = 0;
  return Number(d.toFixed(2));
}

export function computeRotateDrag({
  startRotDeg,
  pivotPos,
  axis,
  rayOrigin,
  rayDir,
  startRayOrigin,
  startRayDir,
  snapAngle = true,
  angleStep = 15,
}) {
  const normal = AXIS_VECS[axis];
  if (!normal) return [...startRotDeg];
  const h0 = intersectRayPlane(startRayOrigin, startRayDir, pivotPos, normal);
  const h1 = intersectRayPlane(rayOrigin, rayDir, pivotPos, normal);
  if (!h0 || !h1) return [...startRotDeg];

  const v0 = normalize3(sub3(h0.point, pivotPos));
  const v1 = normalize3(sub3(h1.point, pivotPos));
  const sinA = dot3(normal, cross3(v0, v1));
  const cosA = dot3(v0, v1);
  const deltaDeg = Math.atan2(sinA, cosA) / DEG_TO_RAD;

  const idx = axis === 'x' ? 0 : axis === 'y' ? 1 : 2;
  const next = [...startRotDeg];
  next[idx] = wrapDeg(snapValue(startRotDeg[idx] + deltaDeg, angleStep, snapAngle));
  return next;
}

export function computeScaleDrag({
  startScale,
  pivotPos,
  rayOrigin,
  rayDir,
  startRayOrigin,
  startRayDir,
  cameraEye,
  snapGrid = true,
}) {
  const viewNormal = normalize3(sub3(cameraEye, pivotPos));
  const h0 = intersectRayPlane(startRayOrigin, startRayDir, pivotPos, viewNormal);
  const h1 = intersectRayPlane(rayOrigin, rayDir, pivotPos, viewNormal);
  if (!h0 || !h1) return startScale;

  const d0 = Math.hypot(h0.point[0] - pivotPos[0], h0.point[1] - pivotPos[1], h0.point[2] - pivotPos[2]);
  const d1 = Math.hypot(h1.point[0] - pivotPos[0], h1.point[1] - pivotPos[1], h1.point[2] - pivotPos[2]);
  const raw = Math.max(0.1, Math.min(10.0, startScale * (1.0 + (d1 - d0) * 0.65)));
  return snapGrid ? Math.max(0.1, snapValue(raw, 0.05, true)) : Number(raw.toFixed(3));
}

export function computeDropToFloorY(pos, cellData, localBounds = null, scale = 1.0, options = {}) {
  const basePlaneY = Number.isFinite(options?.activePlaneY) ? Number(options.activePlaneY) : 0.0;
  let floorSurfaceY = basePlaneY;
  let insideWaterPool = false;
  const wp = cellData?.water_pool;
  if (wp?.center && wp?.size && Math.abs(basePlaneY) < 0.01) {
    const halfW = (wp.size[0] || 0) * 0.5;
    const halfD = (wp.size[2] || 0) * 0.5;
    if (Math.abs(pos[0] - wp.center[0]) <= halfW && Math.abs(pos[2] - wp.center[2]) <= halfD) {
      floorSurfaceY = (wp.center[1] || 0) - (wp.size[1] || 0) * 0.5;
      insideWaterPool = true;
    }
  }

  const placedRefs = Array.isArray(options?.placedRefs) ? options.placedRefs : null;
  const recordsById = options?.recordsById instanceof Map ? options.recordsById : null;
  const excludeRefId = options?.excludeRefId || null;
  if (placedRefs && recordsById) {
    for (const ref of placedRefs) {
      if (!ref || ref.disabled || ref.ref_id === excludeRefId) continue;
      const baseRec = recordsById.get(ref.base);
      if (!baseRec) continue;
      if (baseRec.record_type !== 'Object' && baseRec.record_type !== 'Prefab' && baseRec.record_type !== 'Item') {
        continue;
      }
      const b = estimateRecordLocalBounds(baseRec);
      if (insideWaterPool && b.isEnvironmentShell) continue;
      const rScale = Number(ref.scale) || 1.0;
      const spanX = (b.max[0] - b.min[0]) * rScale;
      const spanZ = (b.max[2] - b.min[2]) * rScale;
      if (spanX < 0.25 || spanZ < 0.25) continue;

      const rPos = ref.position || [0, 0, 0];
      const yawRad = ((Number(ref.rotation_deg?.[1]) || 0) * Math.PI) / 180.0;
      const cy = Math.cos(yawRad);
      const sy = Math.sin(yawRad);
      const dx = pos[0] - (Number(rPos[0]) || 0);
      const dz = pos[2] - (Number(rPos[2]) || 0);
      const localX = (dx * cy - dz * sy) / Math.max(0.05, rScale);
      const localZ = (dx * sy + dz * cy) / Math.max(0.05, rScale);
      if (localX < b.min[0] || localX > b.max[0] || localZ < b.min[2] || localZ > b.max[2]) {
        continue;
      }
      const topY = (Number(rPos[1]) || 0) + b.max[1] * rScale;
      if (topY > floorSurfaceY) {
        floorSurfaceY = topY;
      }
    }
  }

  const minY = Array.isArray(localBounds?.min) ? Number(localBounds.min[1]) || 0.0 : 0.0;
  const scl = Number(scale) || 1.0;
  return Number((floorSurfaceY - minY * scl).toFixed(3));
}

export function buildGizmoDraws(pivotPos, gizmoMode, gizmoScale = 1.0, activeAxis = null) {
  if (!pivotPos || gizmoMode === 'select') return [];
  const s = gizmoScale;
  const draws = [];
  const col = (axis, baseRgb) => (activeAxis === axis ? [1.0, 0.94, 0.32] : baseRgb);

  if (gizmoMode === 'translate' || gizmoMode === 'scale') {
    const shaftLen = 0.88 * s;
    const thick = 0.045 * s;
    const tipSize = gizmoMode === 'scale' ? 0.14 * s : 0.12 * s;

    draws.push({
      model: mat4ModelEuler([pivotPos[0] + shaftLen * 0.5, pivotPos[1], pivotPos[2]], [0, 0, 0], [shaftLen, thick, thick]),
      color: col('x', [0.96, 0.26, 0.26]),
    });
    draws.push({
      model: mat4ModelEuler([pivotPos[0] + shaftLen + tipSize * 0.4, pivotPos[1], pivotPos[2]], [0, 0, 0], [tipSize, tipSize, tipSize]),
      color: col('x', [0.96, 0.26, 0.26]),
    });

    draws.push({
      model: mat4ModelEuler([pivotPos[0], pivotPos[1] + shaftLen * 0.5, pivotPos[2]], [0, 0, 0], [thick, shaftLen, thick]),
      color: col('y', [0.24, 0.9, 0.38]),
    });
    draws.push({
      model: mat4ModelEuler([pivotPos[0], pivotPos[1] + shaftLen + tipSize * 0.4, pivotPos[2]], [0, 0, 0], [tipSize, tipSize, tipSize]),
      color: col('y', [0.24, 0.9, 0.38]),
    });

    draws.push({
      model: mat4ModelEuler([pivotPos[0], pivotPos[1], pivotPos[2] + shaftLen * 0.5], [0, 0, 0], [thick, thick, shaftLen]),
      color: col('z', [0.28, 0.58, 0.98]),
    });
    draws.push({
      model: mat4ModelEuler([pivotPos[0], pivotPos[1], pivotPos[2] + shaftLen + tipSize * 0.4], [0, 0, 0], [tipSize, tipSize, tipSize]),
      color: col('z', [0.28, 0.58, 0.98]),
    });

    if (gizmoMode === 'translate') {
      draws.push({
        model: mat4ModelEuler([pivotPos[0] + 0.31 * s, pivotPos[1] + 0.01 * s, pivotPos[2] + 0.31 * s], [0, 0, 0], [0.28 * s, 0.025 * s, 0.28 * s]),
        color: col('xz', [0.95, 0.78, 0.25]),
      });
    } else {
      draws.push({
        model: mat4ModelEuler(pivotPos, [0, 0, 0], [0.2 * s, 0.2 * s, 0.2 * s]),
        color: col('xyz', [0.92, 0.92, 0.98]),
      });
    }
    return draws;
  }

  if (gizmoMode === 'rotate') {
    const segs = 16;
    const radius = 0.92 * s;
    const segLen = (2 * Math.PI * radius) / segs;
    const ringThick = 0.045 * s;

    for (let i = 0; i < segs; i += 1) {
      const a = ((i + 0.5) / segs) * Math.PI * 2;
      const deg = (a / DEG_TO_RAD);

      // Y ring (XZ plane)
      draws.push({
        model: mat4ModelEuler(
          [pivotPos[0] + Math.cos(a) * radius, pivotPos[1], pivotPos[2] + Math.sin(a) * radius],
          [0, -deg, 0],
          [ringThick, ringThick, segLen]
        ),
        color: col('y', [0.24, 0.9, 0.38]),
      });

      // X ring (YZ plane)
      draws.push({
        model: mat4ModelEuler(
          [pivotPos[0], pivotPos[1] + Math.cos(a) * radius, pivotPos[2] + Math.sin(a) * radius],
          [deg, 0, 0],
          [ringThick, ringThick, segLen]
        ),
        color: col('x', [0.96, 0.26, 0.26]),
      });

      // Z ring (XY plane)
      draws.push({
        model: mat4ModelEuler(
          [pivotPos[0] + Math.cos(a) * radius, pivotPos[1] + Math.sin(a) * radius, pivotPos[2]],
          [0, 0, deg],
          [ringThick, segLen, ringThick]
        ),
        color: col('z', [0.28, 0.58, 0.98]),
      });
    }
  }

  return draws;
}
