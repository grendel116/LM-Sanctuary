export const MAP_VRM_HUMANOID_TO_OASIS = {
  hips: 'Pelvis',
  spine: 'Spine',
  chest: 'Chest',
  upperChest: 'Chest',
  neck: 'Neck',
  head: 'Head',
  leftShoulder: 'Clavicle.L',
  leftUpperArm: 'UpperArm.L',
  leftLowerArm: 'Forearm.L',
  leftHand: 'Hand.L',
  rightShoulder: 'Clavicle.R',
  rightUpperArm: 'UpperArm.R',
  rightLowerArm: 'Forearm.R',
  rightHand: 'Hand.R',
  leftUpperLeg: 'Thigh.L',
  leftLowerLeg: 'Calf.L',
  leftFoot: 'Foot.L',
  rightUpperLeg: 'Thigh.R',
  rightLowerLeg: 'Calf.R',
  rightFoot: 'Foot.R',
};

export function extractVrmMetadataFromGltf(gltf) {
  const exts = gltf?.extensions;
  if (!exts || typeof exts !== 'object') return null;
  const nodes = Array.isArray(gltf?.nodes) ? gltf.nodes : [];
  const nodeName = (idx) => {
    const n = nodes[idx];
    return typeof n?.name === 'string' && n.name.trim() ? n.name : `node_${idx}`;
  };
  const humanoidBoneMap = {};
  const springChains = [];
  const mtoonMaterials = [];
  let version = null;

  if (exts.VRMC_vrm) {
    version = '1.0';
    const bones = exts.VRMC_vrm?.humanoid?.humanBones || {};
    for (const [vname, entry] of Object.entries(bones)) {
      if (Number.isInteger(entry?.node)) {
        humanoidBoneMap[nodeName(entry.node)] = MAP_VRM_HUMANOID_TO_OASIS[vname] || vname;
      }
    }
    const springs = exts.VRMC_springBone?.springs || [];
    for (const sp of springs) {
      const joints = Array.isArray(sp?.joints) ? sp.joints : [];
      const first = joints[0] || {};
      springChains.push({
        comment: sp?.name || 'spring',
        stiffness: Number(first.stiffness ?? 1.0),
        gravityPower: Number(first.gravityPower ?? 0.2),
        dragForce: Number(first.dragForce ?? 0.4),
        hitRadius: Number(first.hitRadius ?? 0.03),
        bones: joints.filter((j) => Number.isInteger(j?.node)).map((j) => nodeName(j.node)),
      });
    }
  } else if (exts.VRM) {
    version = '0.x';
    for (const entry of exts.VRM?.humanoid?.humanBones || []) {
      if (entry?.bone && Number.isInteger(entry?.node)) {
        humanoidBoneMap[nodeName(entry.node)] = MAP_VRM_HUMANOID_TO_OASIS[entry.bone] || entry.bone;
      }
    }
    for (const bg of exts.VRM?.secondaryAnimation?.boneGroups || []) {
      springChains.push({
        comment: bg?.comment || 'chain',
        stiffness: Number(bg?.stiffiness ?? bg?.stiffness ?? 1.0),
        gravityPower: Number(bg?.gravityPower ?? 0.2),
        dragForce: Number(bg?.dragForce ?? 0.4),
        hitRadius: Number(bg?.hitRadius ?? 0.03),
        bones: Array.isArray(bg?.bones) ? bg.bones.filter(Number.isInteger).map(nodeName) : [],
      });
    }
    for (const mp of exts.VRM?.materialProperties || []) {
      const vec = mp?.vectorProperties || {};
      const flt = mp?.floatProperties || {};
      mtoonMaterials.push({
        name: mp?.name || 'mtoon',
        shadeColor: Array.isArray(vec._ShadeColor) ? vec._ShadeColor.slice(0, 3).map(Number) : [0.6, 0.6, 0.7],
        toonyFactor: Math.max(0, Math.min(1, Number(flt._ShadeToony ?? 0.85))),
        rimColor: Array.isArray(vec._RimColor) ? vec._RimColor.slice(0, 3).map(Number) : [0.9, 0.9, 1.0],
      });
    }
  } else {
    return null;
  }
  return { version, humanoidBoneMap, mtoonMaterials, springChains };
}

export function stepVrmSpringBones(chains, stateMap, actorVel = [0, 0, 0], dt = 1 / 60) {
  const dtS = Math.max(0.001, Math.min(0.05, Number(dt) || 0.016));
  for (const chain of chains || []) {
    const damp = Math.max(0.05, 1.0 - Math.max(0, Math.min(0.95, chain.dragForce ?? 0.4)));
    for (const bone of chain.bones || []) {
      let entry = stateMap.get(bone);
      if (!entry) {
        entry = { prev: [0, -0.15, 0], curr: [0, -0.15, 0] };
        stateMap.set(bone, entry);
      }
      const { prev, curr } = entry;
      const gx = curr[0] + (curr[0] - prev[0]) * damp - (actorVel[0] || 0) * dtS * 0.25;
      const gy = curr[1] + (curr[1] - prev[1]) * damp - (chain.gravityPower ?? 0.2) * 9.81 * dtS * dtS;
      const gz = curr[2] + (curr[2] - prev[2]) * damp - (actorVel[2] || 0) * dtS * 0.25;
      const stiff = Math.max(0, Math.min(0.95, (chain.stiffness ?? 1.0) * dtS * 8.0));
      let nx = gx + (0 - gx) * stiff;
      let ny = gy + (-0.15 - gy) * stiff;
      let nz = gz + (0 - gz) * stiff;
      const len = Math.max(1e-4, Math.hypot(nx, ny, nz));
      const next = [(nx / len) * 0.15, (ny / len) * 0.15, (nz / len) * 0.15];
      entry.prev = curr;
      entry.curr = next;
    }
  }
}

export function parseSpatialShaderTraits(source = '') {
  const out = {
    isSpatial: true,
    windSpeed: 2.2,
    windStrength: 0.25,
    trampleRadiusM: 0.85,
    toonyFactor: 0.0,
    albedoTint: null,
    roughnessOverride: null,
  };
  const readNum = (line, key) => {
    if (!line.includes(key) || !line.includes('=')) return null;
    const raw = line.split('=').slice(1).join('=').split(';')[0].trim();
    const num = Number(raw);
    return Number.isFinite(num) ? num : null;
  };
  for (const rawLine of String(source || '').split('\n')) {
    const line = rawLine.trim();
    if (!line || line.startsWith('//')) continue;
    if (line.includes('shader_type')) out.isSpatial = line.includes('spatial');
    const ws = readNum(line, 'wind_speed');
    if (ws != null) out.windSpeed = Math.max(0, Math.min(20, ws));
    const wstr = readNum(line, 'wind_strength');
    if (wstr != null) out.windStrength = Math.max(0, Math.min(3, wstr));
    const tr = readNum(line, 'trample_radius');
    if (tr != null) out.trampleRadiusM = Math.max(0, Math.min(6, tr));
    const ty = readNum(line, 'toony');
    if (ty != null) out.toonyFactor = Math.max(0, Math.min(1, ty));
    if (line.includes('ROUGHNESS')) {
      const r = readNum(line, 'ROUGHNESS');
      if (r != null) out.roughnessOverride = Math.max(0.04, Math.min(1, r));
    }
    if (line.includes('ALBEDO') && line.includes('vec3')) {
      const m = line.match(/vec3\s*\(\s*([^)]+)\)/);
      if (m) {
        const vals = m[1].split(',').map((s) => Number(s.trim())).filter(Number.isFinite);
        if (vals.length >= 3) {
          out.albedoTint = vals.slice(0, 3).map((v) => Math.max(0, Math.min(1, v)));
        }
      }
    }
  }
  return out;
}

const GLB_MAGIC = 0x46546c67;
const CHUNK_JSON = 0x4e4f534a;
const CHUNK_BIN = 0x004e4942;
const VERTEX_STRIDE = 72;

const meshCache = new Map();
const failedMeshPaths = new Set();
const textureCache = new Map();
const pendingTexturePromises = new Map();
let assetCacheGeneration = 0;

function mat4Identity() {
  return [
    1, 0, 0, 0,
    0, 1, 0, 0,
    0, 0, 1, 0,
    0, 0, 0, 1,
  ];
}

function mat4Mul(a, b) {
  const out = new Array(16).fill(0);
  for (let col = 0; col < 4; col++) {
    for (let row = 0; row < 4; row++) {
      let sum = 0;
      for (let k = 0; k < 4; k++) {
        sum += a[k * 4 + row] * b[col * 4 + k];
      }
      out[col * 4 + row] = sum;
    }
  }
  return out;
}

function mat4FromTrs(pos, rot, scale) {
  const [qx, qy, qz, qw] = rot || [0, 0, 0, 1];
  const n = Math.hypot(qx, qy, qz, qw) || 1;
  const x = qx / n, y = qy / n, z = qz / n, w = qw / n;
  const [sx, sy, sz] = scale || [1, 1, 1];
  const [px, py, pz] = pos || [0, 0, 0];
  return [
    (1 - 2 * (y * y + z * z)) * sx, (2 * (x * y + z * w)) * sx, (2 * (x * z - y * w)) * sx, 0,
    (2 * (x * y - z * w)) * sy, (1 - 2 * (x * x + z * z)) * sy, (2 * (y * z + x * w)) * sy, 0,
    (2 * (x * z + y * w)) * sz, (2 * (y * z - x * w)) * sz, (1 - 2 * (x * x + y * y)) * sz, 0,
    px, py, pz, 1,
  ];
}

function transformPointMat4(m, p, off = 0) {
  const x = p[off], y = p[off + 1], z = p[off + 2];
  return [
    m[0] * x + m[4] * y + m[8] * z + m[12],
    m[1] * x + m[5] * y + m[9] * z + m[13],
    m[2] * x + m[6] * y + m[10] * z + m[14],
  ];
}

function transformDirMat4(m, d, off = 0) {
  const x = d[off], y = d[off + 1], z = d[off + 2];
  return [
    m[0] * x + m[4] * y + m[8] * z,
    m[1] * x + m[5] * y + m[9] * z,
    m[2] * x + m[6] * y + m[10] * z,
  ];
}

function readAccessor(gltf, binBytes, accessorIdx) {
  if (accessorIdx === undefined || accessorIdx === null) return null;
  const acc = gltf.accessors?.[accessorIdx];
  if (!acc) return null;

  const numComps =
    acc.type === 'SCALAR' ? 1 :
    acc.type === 'VEC2' ? 2 :
    acc.type === 'VEC3' ? 3 :
    acc.type === 'VEC4' ? 4 : 1;

  const compType = acc.componentType;
  const compBytes =
    compType === 5126 ? 4 : // FLOAT
    compType === 5125 ? 4 : // UNSIGNED_INT
    compType === 5123 ? 2 : // UNSIGNED_SHORT
    compType === 5121 ? 1 : 0; // UNSIGNED_BYTE
  if (!compBytes) return null;

  const count = acc.count || 0;
  const out =
    compType === 5126 ? new Float32Array(count * numComps) :
    compType === 5125 ? new Uint32Array(count * numComps) :
    new Uint16Array(count * numComps);

  const view = new DataView(binBytes.buffer, binBytes.byteOffset, binBytes.byteLength);
  const readComp = (ct, pos) => (
    ct === 5126 ? view.getFloat32(pos, true) :
    ct === 5125 ? view.getUint32(pos, true) :
    ct === 5123 ? view.getUint16(pos, true) :
    view.getUint8(pos)
  );

  if (acc.bufferView !== undefined && acc.bufferView !== null) {
    const bv = gltf.bufferViews?.[acc.bufferView];
    if (!bv) return null;
    const byteOffset = (bv.byteOffset || 0) + (acc.byteOffset || 0);
    const stride = bv.byteStride || numComps * compBytes;
    for (let i = 0; i < count; i++) {
      const base = byteOffset + i * stride;
      for (let c = 0; c < numComps; c++) {
        out[i * numComps + c] = readComp(compType, base + c * compBytes);
      }
    }
  }

  const sp = acc.sparse;
  if (sp && sp.count > 0) {
    const idxBv = gltf.bufferViews?.[sp.indices?.bufferView];
    const valBv = gltf.bufferViews?.[sp.values?.bufferView];
    if (!idxBv || !valBv) return null;
    const idxCt = sp.indices.componentType;
    const idxStep = idxCt === 5125 ? 4 : idxCt === 5123 ? 2 : idxCt === 5121 ? 1 : 0;
    if (!idxStep) return null;
    const idxOff = (idxBv.byteOffset || 0) + (sp.indices.byteOffset || 0);
    const valOff = (valBv.byteOffset || 0) + (sp.values.byteOffset || 0);
    const valStride = numComps * compBytes;
    for (let k = 0; k < sp.count; k++) {
      const targetIdx = readComp(idxCt, idxOff + k * idxStep);
      if (targetIdx >= count) continue;
      const valBase = valOff + k * valStride;
      for (let c = 0; c < numComps; c++) {
        out[targetIdx * numComps + c] = readComp(compType, valBase + c * compBytes);
      }
    }
  }

  return out;
}

export function parseGlb(arrayBuffer) {
  const bytes = new Uint8Array(arrayBuffer);
  if (bytes.byteLength < 12) {
    throw new Error('Invalid GLB: file too short');
  }
  const dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const magic = dv.getUint32(0, true);
  const version = dv.getUint32(4, true);
  if (magic !== GLB_MAGIC || version !== 2) {
    throw new Error(`Invalid GLB header: magic=0x${magic.toString(16)} version=${version}`);
  }

  let offset = 12;
  let gltf = null;
  let binBytes = null;
  while (offset + 8 <= bytes.byteLength) {
    const chunkLen = dv.getUint32(offset, true);
    const chunkType = dv.getUint32(offset + 4, true);
    const chunkStart = offset + 8;
    const chunkEnd = Math.min(chunkStart + chunkLen, bytes.byteLength);
    if (chunkType === CHUNK_JSON) {
      const jsonText = new TextDecoder('utf-8').decode(bytes.subarray(chunkStart, chunkEnd));
      gltf = JSON.parse(jsonText);
    } else if (chunkType === CHUNK_BIN) {
      binBytes = bytes.subarray(chunkStart, chunkEnd);
    }
    offset = chunkStart + chunkLen;
  }

  if (!gltf || !binBytes) {
    throw new Error('GLB missing JSON or BIN chunk');
  }
  const meshes = Array.isArray(gltf.meshes) ? gltf.meshes : [];
  const primEntries = [];
  for (const m of meshes) {
    for (const pr of (m?.primitives || [])) primEntries.push({ meshDef: m, prim: pr });
  }
  if (primEntries.length === 0) {
    throw new Error('GLB missing mesh primitive');
  }

  let totalVerts = 0;
  let totalIdx = 0;
  const parts = [];
  for (const { meshDef, prim } of primEntries) {
    const attrs = prim.attributes || {};
    const pPos = readAccessor(gltf, binBytes, attrs.POSITION);
    if (!pPos) continue;
    const vc = pPos.length / 3;
    const rawIdx = readAccessor(gltf, binBytes, prim.indices);
    const pIdx = new Uint32Array(rawIdx ? rawIdx.length : vc);
    if (rawIdx) { for (let i = 0; i < rawIdx.length; i++) pIdx[i] = rawIdx[i]; }
    else { for (let i = 0; i < vc; i++) pIdx[i] = i; }
    let pNorm = readAccessor(gltf, binBytes, attrs.NORMAL);
    if (!pNorm) {
      pNorm = new Float32Array(vc * 3);
      for (let i = 0; i + 2 < pIdx.length; i += 3) {
        const a = pIdx[i] * 3, b = pIdx[i + 1] * 3, c = pIdx[i + 2] * 3;
        const e1x = pPos[b] - pPos[a], e1y = pPos[b + 1] - pPos[a + 1], e1z = pPos[b + 2] - pPos[a + 2];
        const e2x = pPos[c] - pPos[a], e2y = pPos[c + 1] - pPos[a + 1], e2z = pPos[c + 2] - pPos[a + 2];
        const nx = e1y * e2z - e1z * e2y, ny = e1z * e2x - e1x * e2z, nz = e1x * e2y - e1y * e2x;
        pNorm[a] += nx; pNorm[a + 1] += ny; pNorm[a + 2] += nz;
        pNorm[b] += nx; pNorm[b + 1] += ny; pNorm[b + 2] += nz;
        pNorm[c] += nx; pNorm[c + 1] += ny; pNorm[c + 2] += nz;
      }
      for (let i = 0; i < vc; i += 1) {
        const o = i * 3, l = Math.hypot(pNorm[o], pNorm[o + 1], pNorm[o + 2]) || 1;
        pNorm[o] /= l; pNorm[o + 1] /= l; pNorm[o + 2] /= l;
      }
    }
    parts.push({
      meshDef, prim, vc, pPos, pNorm, pIdx,
      pTan: readAccessor(gltf, binBytes, attrs.TANGENT),
      pUv: readAccessor(gltf, binBytes, attrs.TEXCOORD_0),
      pJnt: readAccessor(gltf, binBytes, attrs.JOINTS_0),
      pWgt: readAccessor(gltf, binBytes, attrs.WEIGHTS_0),
    });
    totalVerts += vc;
    totalIdx += pIdx.length;
  }
  if (totalVerts === 0) throw new Error('GLB primitive missing POSITION');

  const vertexCount = totalVerts;
  const positions = new Float32Array(vertexCount * 3);
  const normals = new Float32Array(vertexCount * 3);
  const tangents = new Float32Array(vertexCount * 4);
  const uvs = new Float32Array(vertexCount * 2);
  const joints = new Uint16Array(vertexCount * 4);
  const weights = new Float32Array(vertexCount * 4);
  const indices = new Uint32Array(totalIdx);

  let vOff = 0, iOff = 0;
  for (const pt of parts) {
    positions.set(pt.pPos, vOff * 3);
    normals.set(pt.pNorm, vOff * 3);
    if (pt.pTan) tangents.set(pt.pTan, vOff * 4);
    else {
      for (let i = 0; i < pt.vc; i += 1) {
        const no = i * 3;
        const to = (vOff + i) * 4;
        const nx = pt.pNorm[no];
        const ny = pt.pNorm[no + 1];
        const nz = pt.pNorm[no + 2];
        const fbx = Math.abs(nx) > 0.9 ? 0.0 : 1.0;
        const fbz = Math.abs(nx) > 0.9 ? 1.0 : 0.0;
        const d = nx * fbx + nz * fbz;
        let tx = fbx - nx * d;
        let ty = -ny * d;
        let tz = fbz - nz * d;
        const tl = Math.hypot(tx, ty, tz) || 1.0;
        tangents[to] = tx / tl;
        tangents[to + 1] = ty / tl;
        tangents[to + 2] = tz / tl;
        tangents[to + 3] = 1.0;
      }
    }
    if (pt.pUv) uvs.set(pt.pUv, vOff * 2);
    if (pt.pJnt) joints.set(pt.pJnt, vOff * 4);
    if (pt.pWgt) weights.set(pt.pWgt, vOff * 4);
    else { for (let i = 0; i < pt.vc; i++) weights[(vOff + i) * 4] = 1; }
    for (let i = 0; i < pt.pIdx.length; i++) indices[iOff + i] = pt.pIdx[i] + vOff;
    vOff += pt.vc;
    iOff += pt.pIdx.length;
  }

  const firstPart = parts[0];
  const targetNames = firstPart.meshDef.extras?.targetNames || [];
  const morphTargets = [];
  if (Array.isArray(firstPart.prim.targets) && parts.length === 1) {
    for (let t = 0; t < firstPart.prim.targets.length; t++) {
      const posDeltas = readAccessor(gltf, binBytes, firstPart.prim.targets[t].POSITION);
      const normDeltas = firstPart.prim.targets[t].NORMAL !== undefined
        ? readAccessor(gltf, binBytes, firstPart.prim.targets[t].NORMAL)
        : null;
      if (posDeltas) {
        morphTargets.push({ name: String(targetNames[t] || `target_${t}`), posDeltas, normDeltas });
      }
    }
  }

  let skinJoints = [];
  const nodes = Array.isArray(gltf.nodes) ? gltf.nodes : [];
  const skins = Array.isArray(gltf.skins) ? gltf.skins : [];
  const skinNode = nodes.find((n) => n?.mesh === 0 && n.skin !== undefined && n.skin !== null);
  const skinIdx = skinNode ? skinNode.skin : (skins.length > 0 ? 0 : null);
  if (skinIdx !== null && skins[skinIdx]) {
    const skin = skins[skinIdx];
    const parentOf = new Map();
    for (let pi = 0; pi < nodes.length; pi++) {
      for (const ci of (nodes[pi]?.children || [])) parentOf.set(ci, pi);
    }
    const worldCache = new Map();
    const nodeLocalMat = (n) => (
      Array.isArray(n?.matrix) && n.matrix.length === 16
        ? n.matrix
        : mat4FromTrs(n?.translation, n?.rotation, n?.scale)
    );
    const nodeWorldMat = (ni) => {
      if (worldCache.has(ni)) return worldCache.get(ni);
      const chain = [];
      let cur = ni;
      let guard = 0;
      while (cur !== undefined && !worldCache.has(cur) && guard <= nodes.length) {
        chain.push(cur);
        cur = parentOf.get(cur);
        guard += 1;
      }
      let acc = cur !== undefined && worldCache.has(cur) ? worldCache.get(cur) : mat4Identity();
      for (let k = chain.length - 1; k >= 0; k--) {
        const idx = chain[k];
        acc = mat4Mul(acc, nodeLocalMat(nodes[idx]));
        worldCache.set(idx, acc);
      }
      return acc;
    };
    const ibmsRaw = skin.inverseBindMatrices !== undefined && skin.inverseBindMatrices !== null
      ? readAccessor(gltf, binBytes, skin.inverseBindMatrices)
      : null;
    const jointNodeIndices = Array.isArray(skin.joints) ? skin.joints : [];
    skinJoints = jointNodeIndices.map((ni, ji) => {
      const name = String(nodes[ni]?.name || '');
      const ancestorNames = [];
      let cur = parentOf.get(ni);
      let guard = 0;
      while (cur !== undefined && guard <= nodes.length) {
        const pname = String(nodes[cur]?.name || '');
        if (pname) ancestorNames.push(pname);
        cur = parentOf.get(cur);
        guard += 1;
      }
      const restWorldMatrix = nodeWorldMat(ni);
      const inverseBindMatrix = ibmsRaw && ibmsRaw.length >= (ji + 1) * 16
        ? Array.from(ibmsRaw.subarray(ji * 16, ji * 16 + 16))
        : null;
      return { name, ancestorNames, restWorldMatrix, inverseBindMatrix };
    });
  }

  const attMeta = gltf.extras?.oasis_attachment || null;
  const attachSocket =
    (attMeta?.attach_socket ? String(attMeta.attach_socket).trim() : '') ||
    (gltf.extras?.attach_socket ? String(gltf.extras.attach_socket).trim() : '') ||
    null;
  const physicsMode =
    (attMeta?.physics_mode ? String(attMeta.physics_mode).trim() : '') ||
    (gltf.extras?.physics_mode ? String(gltf.extras.physics_mode).trim() : '') ||
    null;
  const firstPrim = parts[0]?.prim || null;
  const firstMeshDef = parts[0]?.meshDef || gltf.meshes?.[0] || null;
  const matIdx = firstPrim?.material;
  const matDef =
    (typeof matIdx === 'number' ? gltf.materials?.[matIdx] : gltf.materials?.[0]) || null;
  const rawSkinFlag =
    attMeta?.use_skin_pigment ??
    gltf.extras?.use_skin_pigment ??
    firstMeshDef?.extras?.use_skin_pigment ??
    matDef?.extras?.use_skin_pigment ??
    null;
  const useSkinPigment = typeof rawSkinFlag === 'boolean' ? rawSkinFlag : null;
  const pbr = matDef?.pbrMetallicRoughness || null;
  const materialPbr = pbr
    ? {
        baseColorFactor: Array.isArray(pbr.baseColorFactor) ? pbr.baseColorFactor.slice(0, 4) : null,
        metallicFactor: typeof pbr.metallicFactor === 'number' ? pbr.metallicFactor : null,
        roughnessFactor: typeof pbr.roughnessFactor === 'number' ? pbr.roughnessFactor : null,
      }
    : null;
  const rawClothSim = gltf.extras?.cloth_sim || attMeta?.cloth_sim || null;
  const clothSim = rawClothSim && typeof rawClothSim === 'object' ? rawClothSim : null;
  let clothPinMask = null;
  const rawPinB64 = typeof gltf.extras?.cloth_pin_mask_b64 === 'string' ? gltf.extras.cloth_pin_mask_b64.trim() : '';
  if (rawPinB64) {
    let bytes = null;
    if (typeof globalThis.atob === 'function') {
      const binStr = globalThis.atob(rawPinB64);
      bytes = new Uint8Array(binStr.length);
      for (let i = 0; i < binStr.length; i += 1) bytes[i] = binStr.charCodeAt(i);
    } else if (typeof globalThis.Buffer === 'function') {
      bytes = new Uint8Array(globalThis.Buffer.from(rawPinB64, 'base64'));
    }
    if (bytes && bytes.length >= Math.ceil(vertexCount / 8)) {
      clothPinMask = new Uint8Array(vertexCount);
      for (let i = 0; i < vertexCount; i += 1) {
        clothPinMask[i] = (bytes[i >> 3] >> (i & 7)) & 1;
      }
    }
  }

  return {
    vertexCount,
    positions,
    normals,
    tangents,
    uvs,
    joints,
    weights,
    indices,
    morphTargets,
    skinJoints,
    skinRemapped: false,
    attachSocket,
    physicsMode,
    useSkinPigment,
    materialPbr,
    clothSim,
    clothPinMask,
    vrmMeta: extractVrmMetadataFromGltf(gltf),
  };
}

export function remapGlbSkinToSkeleton(parsed, skeletonDef) {
  if (!parsed || parsed.skinRemapped || !parsed.skinJoints?.length || !skeletonDef?.bones?.length) {
    return parsed;
  }
  if (parsed.attachSocket) {
    parsed.skinRemapped = true;
    return parsed;
  }
  const boneIndex = new Map();
  for (let i = 0; i < skeletonDef.bones.length; i++) {
    boneIndex.set(skeletonDef.bones[i].name, i);
  }
  const aliases = skeletonDef.retarget_aliases || null;
  const resolveBone = (name) => {
    if (!name) return undefined;
    if (boneIndex.has(name)) return boneIndex.get(name);
    if (aliases && aliases[name] && boneIndex.has(aliases[name])) return boneIndex.get(aliases[name]);
    return undefined;
  };

  const id = mat4Identity();
  const oldToNew = [];
  const alignMats = [];
  let needsBindAlign = false;
  for (const j of parsed.skinJoints) {
    let mapped = resolveBone(j.name);
    if (mapped === undefined && Array.isArray(j.ancestorNames)) {
      for (const a of j.ancestorNames) {
        mapped = resolveBone(a);
        if (mapped !== undefined) break;
      }
    }
    oldToNew.push(mapped ?? 0);
    const align = j.inverseBindMatrix ? mat4Mul(j.restWorldMatrix || id, j.inverseBindMatrix) : id;
    if (!needsBindAlign) {
      for (let k = 0; k < 16; k++) {
        if (Math.abs(align[k] - id[k]) > 1e-4) {
          needsBindAlign = true;
          break;
        }
      }
    }
    alignMats.push(align);
  }

  const n = parsed.vertexCount;
  const positions = new Float32Array(parsed.positions);
  const normals = new Float32Array(parsed.normals);
  const tangents = new Float32Array(parsed.tangents);
  const joints = new Uint16Array(parsed.joints);
  const weights = new Float32Array(parsed.weights);
  let morphTargets = parsed.morphTargets;

  if (needsBindAlign) {
    const vMats = new Array(n);
    for (let i = 0; i < n; i++) {
      const mBind = new Array(16).fill(0);
      let wSum = 0;
      for (let slot = 0; slot < 4; slot++) {
        const w = weights[i * 4 + slot];
        const ji = joints[i * 4 + slot];
        if (w > 0 && ji < alignMats.length) {
          wSum += w;
          const am = alignMats[ji];
          for (let k = 0; k < 16; k++) mBind[k] += am[k] * w;
        }
      }
      if (wSum <= 1e-6) {
        for (let k = 0; k < 16; k++) mBind[k] = id[k];
      } else if (Math.abs(wSum - 1.0) > 1e-4) {
        for (let k = 0; k < 16; k++) mBind[k] /= wSum;
      }
      const p = transformPointMat4(mBind, positions, i * 3);
      positions[i * 3] = p[0]; positions[i * 3 + 1] = p[1]; positions[i * 3 + 2] = p[2];
      const nm = transformDirMat4(mBind, normals, i * 3);
      const nl = Math.hypot(nm[0], nm[1], nm[2]);
      if (nl > 1e-6) {
        normals[i * 3] = nm[0] / nl; normals[i * 3 + 1] = nm[1] / nl; normals[i * 3 + 2] = nm[2] / nl;
      }
      const t3 = transformDirMat4(mBind, tangents, i * 4);
      const tl = Math.hypot(t3[0], t3[1], t3[2]);
      if (tl > 1e-6) {
        tangents[i * 4] = t3[0] / tl; tangents[i * 4 + 1] = t3[1] / tl; tangents[i * 4 + 2] = t3[2] / tl;
      }
      vMats[i] = mBind;
    }
    if (morphTargets?.length) {
      morphTargets = morphTargets.map((mt) => {
        const pd = new Float32Array(mt.posDeltas.length);
        const nd = mt.normDeltas ? new Float32Array(mt.normDeltas.length) : null;
        for (let i = 0; i < n; i++) {
          const d = transformDirMat4(vMats[i], mt.posDeltas, i * 3);
          pd[i * 3] = d[0]; pd[i * 3 + 1] = d[1]; pd[i * 3 + 2] = d[2];
          if (nd) {
            const dn = transformDirMat4(vMats[i], mt.normDeltas, i * 3);
            nd[i * 3] = dn[0]; nd[i * 3 + 1] = dn[1]; nd[i * 3 + 2] = dn[2];
          }
        }
        return { name: mt.name, posDeltas: pd, normDeltas: nd };
      });
    }
  }

  for (let i = 0; i < n; i++) {
    const accum = new Map();
    for (let slot = 0; slot < 4; slot++) {
      const w = weights[i * 4 + slot];
      if (w <= 0) continue;
      const nj = oldToNew[joints[i * 4 + slot]] ?? 0;
      accum.set(nj, (accum.get(nj) || 0) + w);
    }
    const entries = Array.from(accum.entries()).sort((a, b) => b[1] - a[1]).slice(0, 4);
    const total = entries.reduce((acc, e) => acc + e[1], 0);
    if (total <= 1e-6) {
      joints[i * 4] = 0; joints[i * 4 + 1] = 0; joints[i * 4 + 2] = 0; joints[i * 4 + 3] = 0;
      weights[i * 4] = 1; weights[i * 4 + 1] = 0; weights[i * 4 + 2] = 0; weights[i * 4 + 3] = 0;
    } else {
      for (let slot = 0; slot < 4; slot++) {
        if (slot < entries.length) {
          joints[i * 4 + slot] = entries[slot][0];
          weights[i * 4 + slot] = entries[slot][1] / total;
        } else {
          joints[i * 4 + slot] = 0;
          weights[i * 4 + slot] = 0;
        }
      }
    }
  }

  return {
    ...parsed,
    positions,
    normals,
    tangents,
    joints,
    weights,
    morphTargets,
    skinRemapped: true,
  };
}

export function resolveEffectiveMorphWeights(morphTargets, morphWeights) {
  const out = {};
  if (!morphWeights || !Array.isArray(morphTargets) || !morphTargets.length) return out;
  const clamp01 = (v) => Math.max(0, Math.min(1, Number(v) || 0));
  const targetSet = new Set(morphTargets.map((t) => t.name));
  const wFemale = clamp01(morphWeights.female);
  const pairs = [
    ['slim', 'female_slim'],
    ['muscular', 'female_muscular'],
    ['large', 'female_large'],
  ];
  const handled = new Set();
  for (const [baseK, femK] of pairs) {
    if (targetSet.has(femK)) {
      const wBase = clamp01(morphWeights[baseK]);
      const wDirectFem = clamp01(morphWeights[femK]);
      out[baseK] = (1 - wFemale) * wBase;
      out[femK] = clamp01(wFemale * wBase + wDirectFem);
      handled.add(baseK);
      handled.add(femK);
    }
  }
  for (const t of morphTargets) {
    if (handled.has(t.name)) continue;
    out[t.name] = clamp01(morphWeights[t.name]);
  }
  return out;
}

export function evaluateMorphedGlb(parsed, morphWeights = null) {
  const n = parsed.vertexCount;

  const pos = new Float32Array(parsed.positions);
  const norm = parsed.normals ? new Float32Array(parsed.normals) : null;
  const tan = parsed.tangents ? new Float32Array(parsed.tangents) : null;
  let anyApplied = false;
  let missingNormDelta = false;
  if (morphWeights && parsed.morphTargets?.length) {
    const eff = resolveEffectiveMorphWeights(parsed.morphTargets, morphWeights);
    for (const target of parsed.morphTargets) {
      const targetWeight = eff[target.name] || 0;
      if (targetWeight === 0) continue;
      anyApplied = true;
      for (let i = 0; i < pos.length; i++) pos[i] += target.posDeltas[i] * targetWeight;
      if (norm && target.normDeltas) {
        for (let i = 0; i < norm.length; i++) norm[i] += target.normDeltas[i] * targetWeight;
      } else {
        missingNormDelta = true;
      }
    }
  }
  if (anyApplied && norm) {
    if (missingNormDelta && parsed.indices?.length) {
      norm.fill(0);
      const idx = parsed.indices;
      for (let t = 0; t + 2 < idx.length; t += 3) {
        const i0 = idx[t] * 3, i1 = idx[t + 1] * 3, i2 = idx[t + 2] * 3;
        const e1x = pos[i1] - pos[i0], e1y = pos[i1 + 1] - pos[i0 + 1], e1z = pos[i1 + 2] - pos[i0 + 2];
        const e2x = pos[i2] - pos[i0], e2y = pos[i2 + 1] - pos[i0 + 1], e2z = pos[i2 + 2] - pos[i0 + 2];
        const fx = e1y * e2z - e1z * e2y;
        const fy = e1z * e2x - e1x * e2z;
        const fz = e1x * e2y - e1y * e2x;
        norm[i0] += fx; norm[i0 + 1] += fy; norm[i0 + 2] += fz;
        norm[i1] += fx; norm[i1 + 1] += fy; norm[i1 + 2] += fz;
        norm[i2] += fx; norm[i2 + 1] += fy; norm[i2 + 2] += fz;
      }
    }
    for (let i = 0; i < n; i++) {
      const j = i * 3;
      const len = Math.hypot(norm[j], norm[j + 1], norm[j + 2]);
      if (len > 1e-6) {
        norm[j] /= len; norm[j + 1] /= len; norm[j + 2] /= len;
      }
      if (tan) {
        const ti = i * 4;
        const ndott = norm[j] * tan[ti] + norm[j + 1] * tan[ti + 1] + norm[j + 2] * tan[ti + 2];
        const ox = tan[ti] - norm[j] * ndott;
        const oy = tan[ti + 1] - norm[j + 1] * ndott;
        const oz = tan[ti + 2] - norm[j + 2] * ndott;
        const tl = Math.hypot(ox, oy, oz);
        if (tl > 1e-6) {
          tan[ti] = ox / tl; tan[ti + 1] = oy / tl; tan[ti + 2] = oz / tl;
        }
      }
    }
  }

  const buffer = new ArrayBuffer(n * VERTEX_STRIDE);
  const f32 = new Float32Array(buffer);
  const u16 = new Uint16Array(buffer);

  const min = [Infinity, Infinity, Infinity];
  const max = [-Infinity, -Infinity, -Infinity];

  for (let i = 0; i < n; i++) {
    const x = pos[i * 3];
    const y = pos[i * 3 + 1];
    const z = pos[i * 3 + 2];
    if (x < min[0]) min[0] = x;
    if (y < min[1]) min[1] = y;
    if (z < min[2]) min[2] = z;
    if (x > max[0]) max[0] = x;
    if (y > max[1]) max[1] = y;
    if (z > max[2]) max[2] = z;

    const fb = i * 18; // 72 / 4 = 18 floats
    f32[fb + 0] = x;
    f32[fb + 1] = y;
    f32[fb + 2] = z;

    f32[fb + 3] = norm ? norm[i * 3] : 0;
    f32[fb + 4] = norm ? norm[i * 3 + 1] : 1;
    f32[fb + 5] = norm ? norm[i * 3 + 2] : 0;

    f32[fb + 6] = tan ? tan[i * 4] : 1;
    f32[fb + 7] = tan ? tan[i * 4 + 1] : 0;
    f32[fb + 8] = tan ? tan[i * 4 + 2] : 0;
    f32[fb + 9] = tan ? tan[i * 4 + 3] : 1;

    f32[fb + 10] = parsed.uvs ? parsed.uvs[i * 2] : 0;
    f32[fb + 11] = parsed.uvs ? parsed.uvs[i * 2 + 1] : 0;

    const ub = i * 36 + 24; // byte offset 48 -> u16 offset 24
    u16[ub + 0] = parsed.joints ? parsed.joints[i * 4] : 0;
    u16[ub + 1] = parsed.joints ? parsed.joints[i * 4 + 1] : 0;
    u16[ub + 2] = parsed.joints ? parsed.joints[i * 4 + 2] : 0;
    u16[ub + 3] = parsed.joints ? parsed.joints[i * 4 + 3] : 0;

    f32[fb + 14] = parsed.weights ? parsed.weights[i * 4] : 1;
    f32[fb + 15] = parsed.weights ? parsed.weights[i * 4 + 1] : 0;
    f32[fb + 16] = parsed.weights ? parsed.weights[i * 4 + 2] : 0;
    f32[fb + 17] = parsed.weights ? parsed.weights[i * 4 + 3] : 0;
  }

  return {
    vertexBuffer: buffer,
    positions: pos,
    indices: parsed.indices,
    vertexCount: n,
    indexCount: parsed.indices.length,
    bounds: {
      min: min[0] === Infinity ? [0, 0, 0] : min,
      max: max[0] === -Infinity ? [0, 0, 0] : max,
    },
  };
}

const MAX_CACHED_GLBS = 64;
const MAX_CACHED_TEXTURES = 32;
let _scratchTexCanvas = null;

function _touchLru(map, key, val) {
  if (map.has(key)) map.delete(key);
  map.set(key, val);
}

function _decodeBitmapToRgba(bmp, maxDim = 1024) {
  const srcW = Math.max(1, Number(bmp?.width) || 1);
  const srcH = Math.max(1, Number(bmp?.height) || 1);
  const scale = maxDim > 0 && Math.max(srcW, srcH) > maxDim ? maxDim / Math.max(srcW, srcH) : 1;
  const w = Math.max(1, Math.round(srcW * scale));
  const h = Math.max(1, Math.round(srcH * scale));
  try {
    if (!_scratchTexCanvas) {
      if (typeof globalThis.OffscreenCanvas === 'function') {
        _scratchTexCanvas = new globalThis.OffscreenCanvas(w, h);
      } else if (typeof globalThis.document?.createElement === 'function') {
        _scratchTexCanvas = globalThis.document.createElement('canvas');
      }
    }
    if (_scratchTexCanvas) {
      if (_scratchTexCanvas.width !== w) _scratchTexCanvas.width = w;
      if (_scratchTexCanvas.height !== h) _scratchTexCanvas.height = h;
      const ctx2d = _scratchTexCanvas.getContext?.('2d', { willReadFrequently: true });
      if (ctx2d && typeof ctx2d.drawImage === 'function' && typeof ctx2d.getImageData === 'function') {
        ctx2d.clearRect(0, 0, w, h);
        ctx2d.drawImage(bmp, 0, 0, w, h);
        const imgData = ctx2d.getImageData(0, 0, w, h);
        if (imgData?.data) {
          return { width: w, height: h, data: new Uint8Array(imgData.data.buffer, imgData.data.byteOffset, imgData.data.byteLength) };
        }
      }
    }
  } catch {
    // Fall back to copyExternalImageToTexture when 2D canvas pixel readback is unavailable.
  }
  return null;
}

export function getCachedParsedGlb(virtualPath) {
  if (!virtualPath) return null;
  const hit = meshCache.get(virtualPath);
  if (!hit) return null;
  _touchLru(meshCache, virtualPath, hit);
  return hit;
}

export async function fetchGlbMesh(virtualPath, assetRev = 0) {
  if (!virtualPath) return null;
  const rev = Number(assetRev) || 0;
  const requestPath =
    rev && !String(virtualPath).includes('rev=')
      ? `${virtualPath}${String(virtualPath).includes('?') ? '&' : '?'}rev=${encodeURIComponent(rev)}`
      : virtualPath;
  if (meshCache.has(requestPath)) {
    const hit = meshCache.get(requestPath);
    _touchLru(meshCache, requestPath, hit);
    return hit;
  }
  if (failedMeshPaths.has(requestPath)) return null;
  const generation = assetCacheGeneration;
  try {
    const res = await fetch(`/api/oasis/vfs/${requestPath}`, { cache: 'no-store' });
    if (!res.ok) {
      if (generation === assetCacheGeneration) failedMeshPaths.add(requestPath);
      return null;
    }
    const buf = await res.arrayBuffer();
    const parsed = parseGlb(buf);
    if (!parsed) {
      if (generation === assetCacheGeneration) failedMeshPaths.add(requestPath);
      return null;
    }
    if (generation === assetCacheGeneration) {
      _touchLru(meshCache, requestPath, parsed);
      while (meshCache.size > MAX_CACHED_GLBS) {
        const oldestKey = meshCache.keys().next().value;
        if (oldestKey === undefined) break;
        meshCache.delete(oldestKey);
      }
    }
    return parsed;
  } catch {
    if (generation === assetCacheGeneration) failedMeshPaths.add(requestPath);
    return null;
  }
}

export function clearAssetCaches() {
  assetCacheGeneration += 1;
  meshCache.clear();
  failedMeshPaths.clear();
  pendingTexturePromises.clear();
  for (const { texture } of textureCache.values()) {
    try {
      texture?.destroy?.();
    } catch {
      // Ignore already-destroyed GPU texture
    }
  }
  textureCache.clear();
}

export async function loadRgbaTextureFromUrl(device, virtualPath, assetRev = 0, options = null) {
  if (!virtualPath) return null;
  const isAlive = typeof options?.isAlive === 'function' ? options.isAlive : null;
  const maxDim = Number(options?.maxDim) > 0 ? Number(options.maxDim) : 1024;
  const requestPath = assetRev
    ? `${virtualPath}${virtualPath.includes('?') ? '&' : '?'}rev=${encodeURIComponent(assetRev)}`
    : virtualPath;
  const cached = textureCache.get(requestPath);
  if (cached && cached.device === device) {
    _touchLru(textureCache, requestPath, cached);
    return cached.view;
  }
  if (cached && cached.device !== device) {
    try {
      cached.texture?.destroy?.();
    } catch {
      // Ignore stale texture from destroyed GPUDevice
    }
    textureCache.delete(requestPath);
  }
  const existingPromise = pendingTexturePromises.get(requestPath);
  if (existingPromise) return existingPromise;
  const generation = assetCacheGeneration;
  const loadPromise = (async () => {
    const res = await fetch(`/api/oasis/vfs/${requestPath}`, { cache: 'no-store' });
    if (!res.ok) return null;
    if (generation !== assetCacheGeneration || (isAlive && !isAlive())) return null;
    const blob = await res.blob();
    if (generation !== assetCacheGeneration || (isAlive && !isAlive())) return null;
    let bmp;
    try {
      bmp = await createImageBitmap(blob, { premultiplyAlpha: 'none' });
    } catch {
      bmp = await createImageBitmap(blob);
    }
    if (generation !== assetCacheGeneration || (isAlive && !isAlive())) {
      bmp.close?.();
      return null;
    }
    const decoded = _decodeBitmapToRgba(bmp, maxDim);
    let tex;
    if (decoded && typeof device.queue?.writeTexture === 'function') {
      tex = device.createTexture({
        size: [decoded.width, decoded.height, 1],
        format: 'rgba8unorm',
        usage: GPUTextureUsage.TEXTURE_BINDING | GPUTextureUsage.COPY_DST,
      });
      device.queue.writeTexture(
        { texture: tex },
        decoded.data,
        { bytesPerRow: decoded.width * 4, rowsPerImage: decoded.height },
        [decoded.width, decoded.height, 1]
      );
    } else {
      tex = device.createTexture({
        size: [bmp.width, bmp.height, 1],
        format: 'rgba8unorm',
        usage:
          GPUTextureUsage.TEXTURE_BINDING |
          GPUTextureUsage.COPY_DST |
          GPUTextureUsage.RENDER_ATTACHMENT,
      });
      device.queue.copyExternalImageToTexture(
        { source: bmp },
        { texture: tex },
        [bmp.width, bmp.height]
      );
    }
    const view = tex.createView();
    bmp.close?.();
    if (generation !== assetCacheGeneration || (isAlive && !isAlive())) {
      try {
        tex.destroy?.();
      } catch {
        // Ignore already-destroyed GPU texture
      }
      return null;
    }
    const prev = textureCache.get(requestPath);
    if (prev && prev.texture !== tex) {
      try {
        prev.texture?.destroy?.();
      } catch {
        // Ignore already-destroyed GPU texture
      }
    }
    _touchLru(textureCache, requestPath, { device, texture: tex, view });
    while (textureCache.size > MAX_CACHED_TEXTURES) {
      const oldestKey = textureCache.keys().next().value;
      if (oldestKey === undefined || oldestKey === requestPath) break;
      const victim = textureCache.get(oldestKey);
      textureCache.delete(oldestKey);
      try {
        victim?.texture?.destroy?.();
      } catch {
        // Ignore already-destroyed GPU texture
      }
    }
    return view;
  })().finally(() => {
    pendingTexturePromises.delete(requestPath);
  });
  pendingTexturePromises.set(requestPath, loadPromise);
  return loadPromise;
}
