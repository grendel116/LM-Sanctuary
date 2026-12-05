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
  const bv = gltf.bufferViews?.[acc.bufferView];
  if (!bv) return null;

  const numComps =
    acc.type === 'SCALAR' ? 1 :
    acc.type === 'VEC2' ? 2 :
    acc.type === 'VEC3' ? 3 :
    acc.type === 'VEC4' ? 4 : 1;

  const compBytes =
    acc.componentType === 5126 ? 4 : // FLOAT
    acc.componentType === 5125 ? 4 : // UNSIGNED_INT
    acc.componentType === 5123 ? 2 : // UNSIGNED_SHORT
    acc.componentType === 5121 ? 1 : 4; // UNSIGNED_BYTE

  const byteOffset = (bv.byteOffset || 0) + (acc.byteOffset || 0);
  const stride = bv.byteStride || numComps * compBytes;
  const view = new DataView(binBytes.buffer, binBytes.byteOffset, binBytes.byteLength);
  const count = acc.count || 0;

  if (acc.componentType === 5126) {
    const out = new Float32Array(count * numComps);
    for (let i = 0; i < count; i++) {
      const base = byteOffset + i * stride;
      for (let c = 0; c < numComps; c++) {
        out[i * numComps + c] = view.getFloat32(base + c * 4, true);
      }
    }
    return out;
  }
  if (acc.componentType === 5125) {
    const out = new Uint32Array(count * numComps);
    for (let i = 0; i < count; i++) {
      const base = byteOffset + i * stride;
      for (let c = 0; c < numComps; c++) {
        out[i * numComps + c] = view.getUint32(base + c * 4, true);
      }
    }
    return out;
  }
  if (acc.componentType === 5123) {
    const out = new Uint16Array(count * numComps);
    for (let i = 0; i < count; i++) {
      const base = byteOffset + i * stride;
      for (let c = 0; c < numComps; c++) {
        out[i * numComps + c] = view.getUint16(base + c * 2, true);
      }
    }
    return out;
  }
  if (acc.componentType === 5121) {
    const out = new Uint16Array(count * numComps);
    for (let i = 0; i < count; i++) {
      const base = byteOffset + i * stride;
      for (let c = 0; c < numComps; c++) {
        out[i * numComps + c] = view.getUint8(base + c);
      }
    }
    return out;
  }
  return null;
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
  const meshDef = gltf.meshes?.[0];
  const prim = meshDef?.primitives?.[0];
  if (!prim) {
    throw new Error('GLB missing mesh primitive');
  }

  const attrs = prim.attributes || {};
  const positions = readAccessor(gltf, binBytes, attrs.POSITION);
  if (!positions) {
    throw new Error('GLB primitive missing POSITION');
  }
  const vertexCount = positions.length / 3;
  let normals = readAccessor(gltf, binBytes, attrs.NORMAL);
  if (!normals) {
    normals = new Float32Array(vertexCount * 3);
    for (let i = 0; i + 2 < indices.length; i += 3) {
      const a = indices[i] * 3;
      const b = indices[i + 1] * 3;
      const c = indices[i + 2] * 3;
      const e1x = positions[b] - positions[a];
      const e1y = positions[b + 1] - positions[a + 1];
      const e1z = positions[b + 2] - positions[a + 2];
      const e2x = positions[c] - positions[a];
      const e2y = positions[c + 1] - positions[a + 1];
      const e2z = positions[c + 2] - positions[a + 2];
      const nx = e1y * e2z - e1z * e2y;
      const ny = e1z * e2x - e1x * e2z;
      const nz = e1x * e2y - e1y * e2x;
      normals[a] += nx; normals[a + 1] += ny; normals[a + 2] += nz;
      normals[b] += nx; normals[b + 1] += ny; normals[b + 2] += nz;
      normals[c] += nx; normals[c + 1] += ny; normals[c + 2] += nz;
    }
    for (let i = 0; i < vertexCount; i += 1) {
      const o = i * 3;
      const l = Math.hypot(normals[o], normals[o + 1], normals[o + 2]) || 1;
      normals[o] /= l; normals[o + 1] /= l; normals[o + 2] /= l;
    }
  }
  const tangents = readAccessor(gltf, binBytes, attrs.TANGENT);
  const uvs = readAccessor(gltf, binBytes, attrs.TEXCOORD_0);
  const joints = readAccessor(gltf, binBytes, attrs.JOINTS_0);
  const weights = readAccessor(gltf, binBytes, attrs.WEIGHTS_0);

  const rawIdx = readAccessor(gltf, binBytes, prim.indices);
  let indices;
  if (rawIdx instanceof Uint32Array) {
    indices = rawIdx;
  } else if (rawIdx) {
    indices = new Uint32Array(rawIdx.length);
    for (let i = 0; i < rawIdx.length; i++) indices[i] = rawIdx[i];
  } else {
    indices = new Uint32Array(vertexCount);
    for (let i = 0; i < vertexCount; i++) indices[i] = i;
  }

  const targetNames = meshDef.extras?.targetNames || [];
  const morphTargets = [];
  if (Array.isArray(prim.targets)) {
    for (let t = 0; t < prim.targets.length; t++) {
      const posDeltas = readAccessor(gltf, binBytes, prim.targets[t].POSITION);
      if (posDeltas) {
        morphTargets.push({
          name: String(targetNames[t] || `target_${t}`),
          posDeltas,
        });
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
  };
}

export function evaluateMorphedGlb(parsed, presetName = null, bodyWeight = 0.5, morphWeights = null) {
  const n = parsed.vertexCount;
  const w = Math.max(0, Math.min(1, Number(bodyWeight ?? 0.5)));

  const pos = new Float32Array(parsed.positions);
  if (morphWeights && parsed.morphTargets?.length) {
    for (const target of parsed.morphTargets) {
      const targetWeight = Math.max(0, Math.min(1, Number(morphWeights[target.name] ?? 0)));
      if (targetWeight === 0) continue;
      for (let i = 0; i < pos.length; i++) pos[i] += target.posDeltas[i] * targetWeight;
    }
  } else if (presetName && parsed.morphTargets?.length) {
    const lowName = `${presetName}_low`;
    const highName = `${presetName}_high`;
    const lowTarget = parsed.morphTargets.find((t) => t.name === lowName);
    const highTarget = parsed.morphTargets.find((t) => t.name === highName);
    if (lowTarget) {
      const k = 1 - w;
      for (let i = 0; i < pos.length; i++) pos[i] += lowTarget.posDeltas[i] * k;
    }
    if (highTarget) {
      for (let i = 0; i < pos.length; i++) pos[i] += highTarget.posDeltas[i] * w;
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
    texture.destroy();
  }
  textureCache.clear();
}

export async function loadRgbaTextureFromUrl(device, virtualPath, assetRev = 0) {
  if (!virtualPath) return null;
  const requestPath = assetRev
    ? `${virtualPath}${virtualPath.includes('?') ? '&' : '?'}rev=${encodeURIComponent(assetRev)}`
    : virtualPath;
  if (textureCache.has(requestPath)) return textureCache.get(requestPath).view;
  const generation = assetCacheGeneration;
  const res = await fetch(`/api/oasis/vfs/${requestPath}`);
  if (!res.ok) return null;
  const blob = await res.blob();
  const bmp = await createImageBitmap(blob);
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
  textureCache.set(requestPath, { texture: tex, view });
  return view;
}
