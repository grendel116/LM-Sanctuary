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
const textureCache = new Map();
let assetCacheGeneration = 0;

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
    else { for (let i = 0; i < pt.vc; i++) { tangents[(vOff + i) * 4] = 1; tangents[(vOff + i) * 4 + 3] = 1; } }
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
      if (posDeltas) {
        morphTargets.push({ name: String(targetNames[t] || `target_${t}`), posDeltas });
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
    vrmMeta: extractVrmMetadataFromGltf(gltf),
  };
}

export function evaluateMorphedGlb(parsed, morphWeights = null) {
  const n = parsed.vertexCount;

  const pos = new Float32Array(parsed.positions);
  if (morphWeights && parsed.morphTargets?.length) {
    for (const target of parsed.morphTargets) {
      const targetWeight = Math.max(0, Math.min(1, Number(morphWeights[target.name] ?? 0)));
      if (targetWeight === 0) continue;
      for (let i = 0; i < pos.length; i++) pos[i] += target.posDeltas[i] * targetWeight;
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

    f32[fb + 3] = parsed.normals ? parsed.normals[i * 3] : 0;
    f32[fb + 4] = parsed.normals ? parsed.normals[i * 3 + 1] : 1;
    f32[fb + 5] = parsed.normals ? parsed.normals[i * 3 + 2] : 0;

    f32[fb + 6] = parsed.tangents ? parsed.tangents[i * 4] : 1;
    f32[fb + 7] = parsed.tangents ? parsed.tangents[i * 4 + 1] : 0;
    f32[fb + 8] = parsed.tangents ? parsed.tangents[i * 4 + 2] : 0;
    f32[fb + 9] = parsed.tangents ? parsed.tangents[i * 4 + 3] : 1;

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

export function getCachedParsedGlb(virtualPath) {
  return virtualPath ? (meshCache.get(virtualPath) || null) : null;
}

export async function fetchGlbMesh(virtualPath) {
  if (!virtualPath) return null;
  if (meshCache.has(virtualPath)) return meshCache.get(virtualPath);
  const generation = assetCacheGeneration;
  const res = await fetch(`/api/oasis/vfs/${virtualPath}`);
  if (!res.ok) return null;
  const buf = await res.arrayBuffer();
  const parsed = parseGlb(buf);
  if (generation === assetCacheGeneration) meshCache.set(virtualPath, parsed);
  return parsed;
}

export function clearAssetCaches() {
  assetCacheGeneration += 1;
  meshCache.clear();
  for (const { texture } of textureCache.values()) {
    try {
      texture?.destroy?.();
    } catch {
      // Ignore already-destroyed GPU texture
    }
  }
  textureCache.clear();
}

export async function loadRgbaTextureFromUrl(device, virtualPath, assetRev = 0) {
  if (!virtualPath) return null;
  const requestPath = assetRev
    ? `${virtualPath}${virtualPath.includes('?') ? '&' : '?'}rev=${encodeURIComponent(assetRev)}`
    : virtualPath;
  const cached = textureCache.get(requestPath);
  if (cached && cached.device === device) return cached.view;
  if (cached && cached.device !== device) {
    try {
      cached.texture?.destroy?.();
    } catch {
      // Ignore stale texture from destroyed GPUDevice
    }
    textureCache.delete(requestPath);
  }
  const generation = assetCacheGeneration;
  const res = await fetch(`/api/oasis/vfs/${requestPath}`);
  if (!res.ok) return null;
  const blob = await res.blob();
  let bmp;
  try {
    bmp = await createImageBitmap(blob, { premultiplyAlpha: 'none' });
  } catch {
    bmp = await createImageBitmap(blob);
  }
  if (generation !== assetCacheGeneration) {
    bmp.close?.();
    return null;
  }
  const tex = device.createTexture({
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
  const view = tex.createView();
  bmp.close?.();
  textureCache.set(requestPath, { device, texture: tex, view });
  return view;
}
