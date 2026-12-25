import {
  buildGizmoDraws,
  computeDropToFloorY,
  computeGizmoScale,
  computeOrbitEye,
  computeRotateDrag,
  computeScaleDrag,
  computeTranslateDrag,
  estimateRecordLocalBounds,
  intersectRayPlane,
  mat4Invert,
  mat4LookAt,
  mat4ModelEuler,
  mat4Mul,
  mat4ReverseZPerspective,
  pickGizmoHandle,
  pickRenderedDraw,
  screenPointToWorldRay,
  snapValue,
} from './gizmoMath.js';

export { computeDropToFloorY };

export function computePopScaleFactor(elapsedMs, durationMs = 170) {
  if (elapsedMs == null || !Number.isFinite(elapsedMs) || elapsedMs < 0 || elapsedMs >= durationMs) {
    return 1.0;
  }
  const t = elapsedMs / Math.max(1, durationMs);
  if (t < 0.55) {
    const u = t / 0.55;
    const easeOut = 1.0 - (1.0 - u) * (1.0 - u);
    return 0.2 + (1.14 - 0.2) * easeOut;
  }
  const u = (t - 0.55) / 0.45;
  return 1.14 + (1.0 - 1.14) * u;
}
import { ELEMENTAL_PBR_WGSL, POST_TONEMAP_WGSL } from './shaders/elementalPbrWgsl.js';
import {
  clearAssetCaches,
  evaluateMorphedGlb,
  fetchGlbMesh,
  getCachedParsedGlb,
  loadRgbaTextureFromUrl,
  remapGlbSkinToSkeleton,
} from './glbLoader.js';

const SKIN_ACTOR_SLOTS = new Set([
  'body',
  'torso',
  'head',
  'ears',
  'arm_l',
  'arm_r',
  'leg_l',
  'leg_r',
  'hand_l',
  'hand_r',
  'foot_l',
  'foot_r',
  'seam_cover',
]);

function isSkinActorSlot(slot) {
  const name = String(slot || '').toLowerCase();
  return SKIN_ACTOR_SLOTS.has(name) || name.startsWith('seam_');
}

export function parseBodyMeshEntry(raw) {
  if (typeof raw === 'string') {
    return { path: raw, useSkinPigment: null, clothSim: null };
  }
  if (raw && typeof raw === 'object' && typeof raw.path === 'string') {
    return {
      path: raw.path,
      useSkinPigment: typeof raw.use_skin_pigment === 'boolean' ? raw.use_skin_pigment : null,
      clothSim: raw.cloth_sim && typeof raw.cloth_sim === 'object' ? raw.cloth_sim : null,
    };
  }
  return { path: '', useSkinPigment: null, clothSim: null };
}

export function resolveSlotUsesSkinPigment(slot, yamlOverride, partSpec, parsedGlb) {
  if (typeof yamlOverride === 'boolean') return yamlOverride;
  if (typeof partSpec?.use_skin_pigment === 'boolean') return partSpec.use_skin_pigment;
  if (typeof parsedGlb?.useSkinPigment === 'boolean') return parsedGlb.useSkinPigment;
  return isSkinActorSlot(slot);
}

function quatNormalize(q) {
  const n2 = q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3];
  if (n2 <= 1e-12) return [0, 0, 0, 1];
  const inv = 1 / Math.sqrt(n2);
  return [q[0] * inv, q[1] * inv, q[2] * inv, q[3] * inv];
}

function quatMul(a, b) {
  return [
    a[3] * b[0] + a[0] * b[3] + a[1] * b[2] - a[2] * b[1],
    a[3] * b[1] - a[0] * b[2] + a[1] * b[3] + a[2] * b[0],
    a[3] * b[2] + a[0] * b[1] - a[1] * b[0] + a[2] * b[3],
    a[3] * b[3] - a[0] * b[0] - a[1] * b[1] - a[2] * b[2],
  ];
}

export function quatFromEulerXyzDeg(deg = [0, 0, 0]) {
  const hx = ((Number(deg[0]) || 0) * Math.PI) / 360;
  const hy = ((Number(deg[1]) || 0) * Math.PI) / 360;
  const hz = ((Number(deg[2]) || 0) * Math.PI) / 360;
  const qx = [Math.sin(hx), 0, 0, Math.cos(hx)];
  const qy = [0, Math.sin(hy), 0, Math.cos(hy)];
  const qz = [0, 0, Math.sin(hz), Math.cos(hz)];
  return quatNormalize(quatMul(qz, quatMul(qy, qx)));
}

function quatSlerp(a, bIn, tRaw) {
  const t = Math.max(0, Math.min(1, tRaw));
  let b = bIn;
  let dot = a[0] * b[0] + a[1] * b[1] + a[2] * b[2] + a[3] * b[3];
  if (dot < 0) {
    dot = -dot;
    b = [-b[0], -b[1], -b[2], -b[3]];
  }
  if (dot > 0.9995) {
    return quatNormalize([
      a[0] + (b[0] - a[0]) * t,
      a[1] + (b[1] - a[1]) * t,
      a[2] + (b[2] - a[2]) * t,
      a[3] + (b[3] - a[3]) * t,
    ]);
  }
  const theta = Math.acos(Math.min(1, dot));
  const sinT = Math.sin(theta);
  const wa = Math.sin((1 - t) * theta) / sinT;
  const wb = Math.sin(t * theta) / sinT;
  return [
    a[0] * wa + b[0] * wb,
    a[1] * wa + b[1] * wb,
    a[2] * wa + b[2] * wb,
    a[3] * wa + b[3] * wb,
  ];
}

function mat4FromQuatPos(q, pos) {
  const [x, y, z, w] = quatNormalize(q);
  const xx = x * x;
  const yy = y * y;
  const zz = z * z;
  const xy = x * y;
  const xz = x * z;
  const yz = y * z;
  const wx = w * x;
  const wy = w * y;
  const wz = w * z;
  return new Float32Array([
    1 - 2 * (yy + zz), 2 * (xy + wz), 2 * (xz - wy), 0,
    2 * (xy - wz), 1 - 2 * (xx + zz), 2 * (yz + wx), 0,
    2 * (xz + wy), 2 * (yz - wx), 1 - 2 * (xx + yy), 0,
    pos[0], pos[1], pos[2], 1,
  ]);
}

export function sampleAnimBoneTrack(tracks, boneName, timeS) {
  const keys = tracks?.[boneName];
  if (!Array.isArray(keys) || keys.length === 0) {
    return { quat: [0, 0, 0, 1], rotDeg: [0, 0, 0], posOffset: [0, 0, 0] };
  }
  const keyQuat = (k) =>
    Array.isArray(k.rot_quat) && k.rot_quat.length === 4
      ? quatNormalize(k.rot_quat.map(Number))
      : quatFromEulerXyzDeg(k.rot_deg || [0, 0, 0]);
  const keyPos = (k) =>
    Array.isArray(k.pos_offset) && k.pos_offset.length >= 3
      ? [Number(k.pos_offset[0]) || 0, Number(k.pos_offset[1]) || 0, Number(k.pos_offset[2]) || 0]
      : [0, 0, 0];
  const keyDeg = (k) =>
    Array.isArray(k.rot_deg) && k.rot_deg.length >= 3
      ? [Number(k.rot_deg[0]) || 0, Number(k.rot_deg[1]) || 0, Number(k.rot_deg[2]) || 0]
      : [0, 0, 0];

  if (keys.length === 1 || timeS <= Number(keys[0].time_s)) {
    return { quat: keyQuat(keys[0]), rotDeg: keyDeg(keys[0]), posOffset: keyPos(keys[0]) };
  }
  for (let i = 0; i < keys.length - 1; i += 1) {
    const a = keys[i];
    const b = keys[i + 1];
    const ta = Number(a.time_s);
    const tb = Number(b.time_s);
    if (timeS >= ta && timeS <= tb) {
      const alpha = Math.max(0, Math.min(1, (timeS - ta) / Math.max(0.0001, tb - ta)));
      const pa = keyPos(a);
      const pb = keyPos(b);
      const da = keyDeg(a);
      const db = keyDeg(b);
      return {
        quat: quatSlerp(keyQuat(a), keyQuat(b), alpha),
        rotDeg: [
          da[0] + (db[0] - da[0]) * alpha,
          da[1] + (db[1] - da[1]) * alpha,
          da[2] + (db[2] - da[2]) * alpha,
        ],
        posOffset: [
          pa[0] + (pb[0] - pa[0]) * alpha,
          pa[1] + (pb[1] - pa[1]) * alpha,
          pa[2] + (pb[2] - pa[2]) * alpha,
        ],
      };
    }
  }
  const last = keys[keys.length - 1];
  return { quat: keyQuat(last), rotDeg: keyDeg(last), posOffset: keyPos(last) };
}

const BUILTIN_BONE_ALIASES = {
  pelvis: ['Pelvis', 'hips', 'Hips'],
  Pelvis: ['pelvis', 'hips', 'Hips'],
  spine_01: ['Spine0', 'spine', 'Spine'],
  Spine0: ['spine_01', 'spine', 'Spine'],
  spine_02: ['Spine1'],
  Spine1: ['spine_02'],
  spine_03: ['Chest', 'chest', 'upperChest', 'UpperChest', 'Spine2'],
  Chest: ['spine_03', 'chest', 'upperChest', 'UpperChest', 'Spine2'],
  neck_01: ['Neck', 'neck'],
  Neck: ['neck_01', 'neck'],
  head: ['Head'],
  Head: ['head'],
  clavicle_l: ['Clavicle.L', 'leftShoulder', 'LeftShoulder'],
  'Clavicle.L': ['clavicle_l', 'leftShoulder', 'LeftShoulder'],
  clavicle_r: ['Clavicle.R', 'rightShoulder', 'RightShoulder'],
  'Clavicle.R': ['clavicle_r', 'rightShoulder', 'RightShoulder'],
  upperarm_l: ['UpperArm.L', 'leftUpperArm', 'LeftUpperArm'],
  'UpperArm.L': ['upperarm_l', 'leftUpperArm', 'LeftUpperArm'],
  upperarm_r: ['UpperArm.R', 'rightUpperArm', 'RightUpperArm'],
  'UpperArm.R': ['upperarm_r', 'rightUpperArm', 'RightUpperArm'],
  lowerarm_l: ['Forearm.L', 'leftLowerArm', 'LeftLowerArm', 'ShieldNode.L'],
  'Forearm.L': ['lowerarm_l', 'leftLowerArm', 'LeftLowerArm'],
  lowerarm_r: ['Forearm.R', 'rightLowerArm', 'RightLowerArm'],
  'Forearm.R': ['lowerarm_r', 'rightLowerArm', 'RightLowerArm'],
  hand_l: ['Hand.L', 'leftHand', 'LeftHand', 'WeaponHand.L', 'EquipNode.L'],
  'Hand.L': ['hand_l', 'leftHand', 'LeftHand', 'WeaponHand.L', 'EquipNode.L'],
  hand_r: ['Hand.R', 'rightHand', 'RightHand', 'WeaponHand.R', 'EquipNode.R'],
  'Hand.R': ['hand_r', 'rightHand', 'RightHand', 'WeaponHand.R', 'EquipNode.R'],
  thigh_l: ['Thigh.L', 'leftUpperLeg'],
  'Thigh.L': ['thigh_l', 'leftUpperLeg'],
  thigh_r: ['Thigh.R', 'rightUpperLeg'],
  'Thigh.R': ['thigh_r', 'rightUpperLeg'],
  calf_l: ['Calf.L', 'leftLowerLeg'],
  'Calf.L': ['calf_l', 'leftLowerLeg'],
  calf_r: ['Calf.R', 'rightLowerLeg'],
  'Calf.R': ['calf_r', 'rightLowerLeg'],
  foot_l: ['Foot.L', 'leftFoot'],
  'Foot.L': ['foot_l', 'leftFoot'],
  foot_r: ['Foot.R', 'rightFoot'],
  'Foot.R': ['foot_r', 'rightFoot'],
};

function resolveTrackBoneName(tracks, boneName, aliases) {
  if (!tracks) return boneName;
  if (Array.isArray(tracks[boneName])) return boneName;
  for (const cand of BUILTIN_BONE_ALIASES[boneName] || []) {
    if (Array.isArray(tracks[cand])) return cand;
  }
  if (aliases) {
    for (const [aliasKey, target] of Object.entries(aliases)) {
      if (target === boneName && Array.isArray(tracks[aliasKey])) return aliasKey;
    }
  }
  return boneName;
}

function resolveBoneIdx(nameToIdx, aliases, name) {
  if (!nameToIdx || !name) return undefined;
  if (nameToIdx.has(name)) return nameToIdx.get(name);
  const aliased = aliases?.[name];
  if (aliased && nameToIdx.has(aliased)) return nameToIdx.get(aliased);
  for (const cand of BUILTIN_BONE_ALIASES[name] || []) {
    if (nameToIdx.has(cand)) return nameToIdx.get(cand);
  }
  const lower = String(name).toLowerCase();
  for (const [k, idx] of nameToIdx.entries()) {
    if (k.toLowerCase() === lower) return idx;
  }
  return undefined;
}

const SOCKET_NAME_ALIASES = {
  'WeaponHand.L': 'left_hand',
  'EquipNode.L': 'left_hand',
  'HandMount.L': 'left_hand',
  'WeaponHand.R': 'right_hand',
  'EquipNode.R': 'right_hand',
  'HandMount.R': 'right_hand',
  'ShieldNode.L': 'left_shield',
  'ShieldMount.L': 'left_shield',
  'ShieldNode.R': 'right_shield',
  'ShieldMount.R': 'right_shield',
  HeadMount: 'head_mount',
  BackMount: 'back_mount',
  TailMount: 'tail_mount',
  PelvisMount: 'pelvis_mount',
  'HipEquip.L': 'hip_sheath_l',
  'HipEquip.R': 'hip_sheath_r',
};

function computeRestWorldMats(skeletonDef) {
  const bones = skeletonDef?.bones || [];
  const nameToIdx = new Map(bones.map((b, i) => [b.name, i]));
  const worldMats = new Array(bones.length);
  for (let i = 0; i < bones.length; i += 1) {
    const b = bones[i];
    const pIdx = b.parent ? nameToIdx.get(b.parent) : undefined;
    const localM = mat4FromQuatPos(b.rest_rot || [0, 0, 0, 1], b.rest_pos || [0, 0, 0]);
    worldMats[i] = pIdx !== undefined ? mat4Mul(worldMats[pIdx], localM) : localM;
  }
  return { nameToIdx, worldMats };
}

export function resolveSocketWorldMat(animEval, skeletonDef, socketName) {
  if (!socketName || !skeletonDef?.sockets) return null;
  const canonKey = SOCKET_NAME_ALIASES[String(socketName).trim()] || String(socketName).trim();
  const sock = skeletonDef.sockets[canonKey] || skeletonDef.sockets[socketName];
  if (!sock) return null;
  let worldMats = animEval?.worldMats;
  let nameToIdx = animEval?.nameToIdx;
  if (!worldMats || !nameToIdx) {
    const rest = computeRestWorldMats(skeletonDef);
    worldMats = rest.worldMats;
    nameToIdx = rest.nameToIdx;
  }
  const bi = resolveBoneIdx(nameToIdx, skeletonDef?.retarget_aliases, sock.parent_bone);
  if (bi === undefined || !worldMats[bi]) return null;
  const localM = mat4FromQuatPos(
    quatFromEulerXyzDeg(sock.local_euler_deg || [0, 0, 0]),
    sock.local_pos || [0, 0, 0]
  );
  return mat4Mul(worldMats[bi], localM);
}

export function computeAttachmentSubRigPalette(parsed, timeS = 0, outTarget = null) {
  const joints = parsed?.skinJoints || [];
  const n = joints.length;
  if (n === 0) return null;
  const out = outTarget || new Float32Array(n * 16);
  const id = new Float32Array([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]);
  for (let i = 0; i < n; i += 1) {
    out.set(id, i * 16);
  }
  const hasHairBones = joints.some((j) => /^Hair(?:Front|Back)/i.test(String(j?.name || '')));
  if (parsed?.physicsMode === 'wings') {
    const beat = Math.sin(timeS * 1.6 * Math.PI * 2.0) * 0.09;
    const tipBeat = Math.sin(timeS * 1.6 * Math.PI * 2.0 - 0.45) * 0.14;
    for (let i = 0; i < n; i += 1) {
      const j = joints[i];
      const nm = String(j?.name || '');
      let angY = 0;
      if (nm.includes('WingMid.L')) angY = beat;
      else if (nm.includes('WingMid.R')) angY = -beat;
      else if (nm.includes('WingTip.L')) angY = tipBeat;
      else if (nm.includes('WingTip.R')) angY = -tipBeat;
      if (Math.abs(angY) > 1e-6) {
        const wm = j.restWorldMatrix || id;
        const px = wm[12], py = wm[13], pz = wm[14];
        const s = Math.sin(angY * 0.5), c = Math.cos(angY * 0.5);
        const rot = mat4FromQuatPos([0, s, 0, c], [px, py, pz]);
        const ibm = j.inverseBindMatrix
          ? j.inverseBindMatrix
          : new Float32Array([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, -px, -py, -pz, 1]);
        out.set(mat4Mul(rot, ibm), i * 16);
      }
    }
  } else if (parsed?.physicsMode === 'hair_chain' || hasHairBones) {
    const nameToIdx = new Map();
    for (let i = 0; i < n; i += 1) {
      nameToIdx.set(String(joints[i]?.name || ''), i);
    }
    const localMats = new Array(n);
    const computed = new Uint8Array(n);
    const getDeltaMat = (idx) => {
      if (computed[idx]) return localMats[idx];
      computed[idx] = 1;
      const j = joints[idx];
      const nm = String(j?.name || '');
      const m = /^Hair(Back|Front\.L|Front\.R)\.(\d+)$/i.exec(nm);
      if (!m) {
        localMats[idx] = id;
        return localMats[idx];
      }
      const chainTag = m[1].toLowerCase();
      const linkNum = Math.max(1, Number(m[2]) || 1);
      const chainPhase = chainTag === 'back' ? 0.0 : (chainTag.endsWith('.l') ? 1.15 : 2.30);
      let parentIdx = -1;
      if (Array.isArray(j?.ancestorNames)) {
        for (const an of j.ancestorNames) {
          if (nameToIdx.has(an)) {
            parentIdx = nameToIdx.get(an);
            break;
          }
        }
      }
      if (parentIdx < 0 && linkNum > 1) {
        const prefix = nm.slice(0, nm.lastIndexOf('.') + 1);
        const fallbackParent = nameToIdx.get(`${prefix}${linkNum - 1}`);
        if (fallbackParent !== undefined) parentIdx = fallbackParent;
      }
      const parentM = parentIdx >= 0 ? getDeltaMat(parentIdx) : id;
      const linkIdx = linkNum - 1;
      const amp = 0.022 + Math.min(3, linkIdx) * 0.015;
      const ph = timeS * 0.52 * Math.PI * 2.0 + chainPhase - linkIdx * 0.55;
      const ph2 = timeS * 0.86 * Math.PI * 2.0 + chainPhase * 1.4 - linkIdx * 0.72;
      const rx = (Math.sin(ph) * 0.7 + Math.cos(ph2) * 0.3) * amp;
      const rz = (Math.cos(ph * 0.92) * 0.75 + Math.sin(ph2) * 0.25) * (amp * 0.85);
      const qx = [Math.sin(rx * 0.5), 0, 0, Math.cos(rx * 0.5)];
      const qz = [0, 0, Math.sin(rz * 0.5), Math.cos(rz * 0.5)];
      const q = quatNormalize(quatMul(qz, qx));
      const wm = j?.restWorldMatrix || id;
      const px = wm[12], py = wm[13], pz = wm[14];
      const toPivot = mat4FromQuatPos(q, [px, py, pz]);
      const fromPivot = new Float32Array([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, -px, -py, -pz, 1]);
      const dLocal = mat4Mul(toPivot, fromPivot);
      localMats[idx] = mat4Mul(parentM, dLocal);
      return localMats[idx];
    };
    for (let i = 0; i < n; i += 1) {
      out.set(getDeltaMat(i), i * 16);
    }
  }
  return out;
}

function quatFromMat4Upper3(m) {
  const m00 = m[0], m01 = m[4], m02 = m[8];
  const m10 = m[1], m11 = m[5], m12 = m[9];
  const m20 = m[2], m21 = m[6], m22 = m[10];
  const tr = m00 + m11 + m22;
  let qx, qy, qz, qw;
  if (tr > 0) {
    const s = Math.sqrt(tr + 1.0) * 2.0;
    qw = 0.25 * s; qx = (m21 - m12) / s; qy = (m02 - m20) / s; qz = (m10 - m01) / s;
  } else if (m00 > m11 && m00 > m22) {
    const s = Math.sqrt(1.0 + m00 - m11 - m22) * 2.0;
    qw = (m21 - m12) / s; qx = 0.25 * s; qy = (m01 + m10) / s; qz = (m02 + m20) / s;
  } else if (m11 > m22) {
    const s = Math.sqrt(1.0 + m11 - m00 - m22) * 2.0;
    qw = (m02 - m20) / s; qx = (m01 + m10) / s; qy = 0.25 * s; qz = (m12 + m21) / s;
  } else {
    const s = Math.sqrt(1.0 + m22 - m00 - m11) * 2.0;
    qw = (m10 - m01) / s; qx = (m02 + m20) / s; qy = (m12 + m21) / s; qz = 0.25 * s;
  }
  return quatNormalize([qx, qy, qz, qw]);
}

function rotateVecQuat(q, x, y, z) {
  const [qx, qy, qz, qw] = q;
  const tx = 2 * (qy * z - qz * y);
  const ty = 2 * (qz * x - qx * z);
  const tz = 2 * (qx * y - qy * x);
  return [
    x + qw * tx + (qy * tz - qz * ty),
    y + qw * ty + (qz * tx - qx * tz),
    z + qw * tz + (qx * ty - qy * tx),
  ];
}

export function createSocketClothState(parsedGlb, clothSimConfig, morphSig = '') {
  const origVertCount = parsedGlb?.vertexCount || 0;
  const rawPos = parsedGlb?.positions || new Float32Array(0);
  const rawIndices = parsedGlb?.indices || new Uint32Array(0);
  const rawJoints = parsedGlb?.joints || null;
  const rawWeights = parsedGlb?.weights || null;
  const isSkinned = !parsedGlb?.attachSocket && Boolean(rawJoints?.length && rawWeights?.length);
  const simMap = new Map();
  const origToSim = new Uint32Array(origVertCount);
  const simToOrigArr = [];
  const simRestArr = [];
  const simJointsArr = [];
  const simWeightsArr = [];

  for (let i = 0; i < origVertCount; i += 1) {
    const x = rawPos[i * 3], y = rawPos[i * 3 + 1], z = rawPos[i * 3 + 2];
    const key = `${Math.round(x * 10000)},${Math.round(y * 10000)},${Math.round(z * 10000)}`;
    let si = simMap.get(key);
    if (si === undefined) {
      si = simRestArr.length / 3;
      simMap.set(key, si);
      simToOrigArr.push(i);
      simRestArr.push(x, y, z);
      if (isSkinned) {
        const j4 = i * 4;
        simJointsArr.push(rawJoints[j4], rawJoints[j4 + 1], rawJoints[j4 + 2], rawJoints[j4 + 3]);
        simWeightsArr.push(rawWeights[j4], rawWeights[j4 + 1], rawWeights[j4 + 2], rawWeights[j4 + 3]);
      }
    }
    origToSim[i] = si;
  }

  const simCount = simRestArr.length / 3;
  const simRestPos = new Float32Array(simRestArr);
  const simJoints = isSkinned ? new Uint16Array(simJointsArr) : null;
  const simWeights = isSkinned ? new Float32Array(simWeightsArr) : null;
  const simPos = new Float32Array(simRestPos);
  const simPrev = new Float32Array(simRestPos);
  const simInvMass = new Float32Array(simCount);
  const simNormals = new Float32Array(simCount * 3);
  const simAdjNorm = new Float32Array(simCount * 3);

  const pinMode = String(clothSimConfig?.pin_mode || 'socket_y');
  const pinThresh = Number(clothSimConfig?.pin_threshold ?? -0.08);
  let maxY = -Infinity;
  for (let i = 0; i < simCount; i += 1) {
    if (simRestPos[i * 3 + 1] > maxY) maxY = simRestPos[i * 3 + 1];
  }
  const pinMask = parsedGlb?.clothPinMask;
  if (pinMask && pinMask.length === origVertCount) {
    simInvMass.fill(1.0);
    for (let oi = 0; oi < origVertCount; oi += 1) {
      if (pinMask[oi]) simInvMass[origToSim[oi]] = 0.0;
    }
  } else {
    for (let i = 0; i < simCount; i += 1) {
      const y = simRestPos[i * 3 + 1];
      const pinned = pinMode === 'top_ring' ? y >= maxY - Math.max(0.012, pinThresh) : y >= pinThresh;
      simInvMass[i] = pinned ? 0.0 : 1.0;
    }
  }

  const anchorIdx = new Int32Array(simCount);
  const anchorRestDist = new Float32Array(simCount);
  for (let i = 0; i < simCount; i += 1) {
    if (simInvMass[i] <= 0) {
      anchorIdx[i] = i;
      anchorRestDist[i] = 0;
      continue;
    }
    let bestA = -1;
    let bestD = Infinity;
    const ix = simRestPos[i * 3], iy = simRestPos[i * 3 + 1], iz = simRestPos[i * 3 + 2];
    for (let j = 0; j < simCount; j += 1) {
      if (simInvMass[j] > 0) continue;
      const dx = ix - simRestPos[j * 3], dy = iy - simRestPos[j * 3 + 1], dz = iz - simRestPos[j * 3 + 2];
      const d = Math.hypot(dx, dy, dz);
      if (d < bestD) { bestD = d; bestA = j; }
    }
    anchorIdx[i] = bestA;
    anchorRestDist[i] = bestA >= 0 ? bestD : 0;
  }

  const simTrisArr = [];
  const edgeOpps = new Map();
  for (let t = 0; t + 2 < rawIndices.length; t += 3) {
    const s0 = origToSim[rawIndices[t]];
    const s1 = origToSim[rawIndices[t + 1]];
    const s2 = origToSim[rawIndices[t + 2]];
    if (s0 === s1 || s1 === s2 || s2 === s0) continue;
    simTrisArr.push(s0, s1, s2);
    for (const [sa, sb, sc] of [[s0, s1, s2], [s1, s2, s0], [s2, s0, s1]]) {
      const a = Math.min(sa, sb), b = Math.max(sa, sb);
      const ek = `${a},${b}`;
      let arr = edgeOpps.get(ek);
      if (!arr) { arr = []; edgeOpps.set(ek, arr); }
      arr.push(sc);
    }
  }
  const simTris = new Uint32Array(simTrisArr);

  const existingEdges = new Set();
  const structList = [];
  const bendList = [];
  const edgeDist = (a, b) => Math.hypot(
    simRestPos[a * 3] - simRestPos[b * 3],
    simRestPos[a * 3 + 1] - simRestPos[b * 3 + 1],
    simRestPos[a * 3 + 2] - simRestPos[b * 3 + 2]
  );

  for (const [ek] of edgeOpps) {
    const [aS, bS] = ek.split(',');
    const a = Number(aS), b = Number(bS);
    if (simInvMass[a] <= 0 && simInvMass[b] <= 0) continue;
    const d = edgeDist(a, b);
    if (d <= 1e-5) continue;
    existingEdges.add(ek);
    structList.push(a, b, d);
  }
  for (const [, opps] of edgeOpps) {
    if (opps.length !== 2 || opps[0] === opps[1]) continue;
    const a = Math.min(opps[0], opps[1]), b = Math.max(opps[0], opps[1]);
    if (simInvMass[a] <= 0 && simInvMass[b] <= 0) continue;
    const bk = `${a},${b}`;
    if (existingEdges.has(bk)) continue;
    const d = edgeDist(a, b);
    if (d <= 1e-5) continue;
    existingEdges.add(bk);
    bendList.push(a, b, d);
  }

  // Opposing-normal thickness cross-ties within 1 cm for solidified hair ribbons / cords (free verts only)
  const thickM = Number(clothSimConfig?.thickness_m ?? 0.0);
  if (thickM <= 1e-5 && simTris.length > 0 && simInvMass.some((w) => w > 0)) {
    simAdjNorm.fill(0);
    for (let t = 0; t < simTris.length; t += 3) {
      const i0 = simTris[t] * 3, i1 = simTris[t + 1] * 3, i2 = simTris[t + 2] * 3;
      const e1x = simRestPos[i1] - simRestPos[i0], e1y = simRestPos[i1 + 1] - simRestPos[i0 + 1], e1z = simRestPos[i1 + 2] - simRestPos[i0 + 2];
      const e2x = simRestPos[i2] - simRestPos[i0], e2y = simRestPos[i2 + 1] - simRestPos[i0 + 1], e2z = simRestPos[i2 + 2] - simRestPos[i0 + 2];
      const fx = e1y * e2z - e1z * e2y, fy = e1z * e2x - e1x * e2z, fz = e1x * e2y - e1y * e2x;
      simAdjNorm[i0] += fx; simAdjNorm[i0 + 1] += fy; simAdjNorm[i0 + 2] += fz;
      simAdjNorm[i1] += fx; simAdjNorm[i1 + 1] += fy; simAdjNorm[i1 + 2] += fz;
      simAdjNorm[i2] += fx; simAdjNorm[i2 + 1] += fy; simAdjNorm[i2 + 2] += fz;
    }
    for (let i = 0; i < simCount; i += 1) {
      const o = i * 3, l = Math.hypot(simAdjNorm[o], simAdjNorm[o + 1], simAdjNorm[o + 2]) || 1;
      simAdjNorm[o] /= l; simAdjNorm[o + 1] /= l; simAdjNorm[o + 2] /= l;
    }
    for (let i = 0; i < simCount; i += 1) {
      if (simInvMass[i] <= 0) continue;
      let bestJ = -1, bestD = 0.010;
      const ni = i * 3;
      for (let j = 0; j < simCount; j += 1) {
        if (i === j) continue;
        const nj = j * 3;
        const dotN = simAdjNorm[ni] * simAdjNorm[nj] + simAdjNorm[ni + 1] * simAdjNorm[nj + 1] + simAdjNorm[ni + 2] * simAdjNorm[nj + 2];
        if (dotN >= -0.5) continue;
        const d = edgeDist(i, j);
        if (d > 1e-4 && d < bestD) { bestD = d; bestJ = j; }
      }
      if (bestJ >= 0) {
        const a = Math.min(i, bestJ), b = Math.max(i, bestJ);
        const ek = `${a},${b}`;
        if (!existingEdges.has(ek)) {
          existingEdges.add(ek);
          structList.push(a, b, bestD);
        }
      }
    }
  }

  const structCount = structList.length / 3;
  const bendCount = bendList.length / 3;
  const structEdgePairs = new Uint32Array(structCount * 2);
  const structEdgeLens = new Float32Array(structCount);
  for (let k = 0; k < structCount; k += 1) {
    structEdgePairs[k * 2] = structList[k * 3];
    structEdgePairs[k * 2 + 1] = structList[k * 3 + 1];
    structEdgeLens[k] = structList[k * 3 + 2];
  }
  const bendEdgePairs = new Uint32Array(bendCount * 2);
  const bendEdgeLens = new Float32Array(bendCount);
  for (let k = 0; k < bendCount; k += 1) {
    bendEdgePairs[k * 2] = bendList[k * 3];
    bendEdgePairs[k * 2 + 1] = bendList[k * 3 + 1];
    bendEdgeLens[k] = bendList[k * 3 + 2];
  }

  const vertexBuffer = new ArrayBuffer(origVertCount * 72);
  const f32 = new Float32Array(vertexBuffer);
  const u16 = new Uint16Array(vertexBuffer);
  const positions = new Float32Array(origVertCount * 3);
  for (let i = 0; i < origVertCount; i += 1) {
    const fb = i * 18;
    const ub = i * 36 + 24;
    f32[fb + 0] = rawPos[i * 3];
    f32[fb + 1] = rawPos[i * 3 + 1];
    f32[fb + 2] = rawPos[i * 3 + 2];
    f32[fb + 3] = parsedGlb.normals ? parsedGlb.normals[i * 3] : 0;
    f32[fb + 4] = parsedGlb.normals ? parsedGlb.normals[i * 3 + 1] : 1;
    f32[fb + 5] = parsedGlb.normals ? parsedGlb.normals[i * 3 + 2] : 0;
    f32[fb + 6] = parsedGlb.tangents ? parsedGlb.tangents[i * 4] : 1;
    f32[fb + 7] = parsedGlb.tangents ? parsedGlb.tangents[i * 4 + 1] : 0;
    f32[fb + 8] = parsedGlb.tangents ? parsedGlb.tangents[i * 4 + 2] : 0;
    f32[fb + 9] = parsedGlb.tangents ? parsedGlb.tangents[i * 4 + 3] : 1;
    f32[fb + 10] = parsedGlb.uvs ? parsedGlb.uvs[i * 2] : 0;
    f32[fb + 11] = parsedGlb.uvs ? parsedGlb.uvs[i * 2 + 1] : 0;
    u16[ub + 0] = parsedGlb.joints ? parsedGlb.joints[i * 4] : 0;
    u16[ub + 1] = parsedGlb.joints ? parsedGlb.joints[i * 4 + 1] : 0;
    u16[ub + 2] = parsedGlb.joints ? parsedGlb.joints[i * 4 + 2] : 0;
    u16[ub + 3] = parsedGlb.joints ? parsedGlb.joints[i * 4 + 3] : 0;
    f32[fb + 14] = parsedGlb.weights ? parsedGlb.weights[i * 4] : 1;
    f32[fb + 15] = parsedGlb.weights ? parsedGlb.weights[i * 4 + 1] : 0;
    f32[fb + 16] = parsedGlb.weights ? parsedGlb.weights[i * 4 + 2] : 0;
    f32[fb + 17] = parsedGlb.weights ? parsedGlb.weights[i * 4 + 3] : 0;
  }

  return {
    attachSocket: parsedGlb?.attachSocket || (isSkinned ? null : 'head_mount'),
    isSkinned,
    simJoints,
    simWeights,
    config: clothSimConfig || {},
    origVertCount,
    simCount,
    origToSim,
    simToOrig: new Uint32Array(simToOrigArr),
    morphSig: String(morphSig || ''),
    simRestPos,
    simPos,
    simPrev,
    simInvMass,
    anchorIdx,
    anchorRestDist,
    simTris,
    structEdgeCount: structCount,
    structEdgePairs,
    structEdgeLens,
    bendEdgeCount: bendCount,
    bendEdgePairs,
    bendEdgeLens,
    simNormals,
    simAdjNorm,
    vertexBuffer,
    f32,
    positions,
    indices: rawIndices,
    bounds: { min: [0, 0, 0], max: [0, 0, 0] },
    initialized: false,
  };
}

/** Update cloth rest positions and edge lengths when actor morph sliders change. */
export function updateSocketClothMorph(state, srcPositions, morphSig = '', animEval = null) {
  const nextSig = String(morphSig || '');
  if (!state || !srcPositions || state.morphSig === nextSig) return false;
  const palFloats = state.isSkinned ? (animEval?.paletteFloats || null) : null;
  const evalSkinnedPt = (i, rx, ry, rz) => {
    if (!palFloats || !state.simJoints || !state.simWeights) return [rx, ry, rz];
    let sx = 0, sy = 0, sz = 0, wSum = 0;
    const j4 = i * 4;
    for (let k = 0; k < 4; k += 1) {
      const w = state.simWeights[j4 + k];
      if (w <= 1e-6) continue;
      const mBase = state.simJoints[j4 + k] * 16;
      if (mBase + 15 >= palFloats.length) continue;
      sx += w * (palFloats[mBase + 0] * rx + palFloats[mBase + 4] * ry + palFloats[mBase + 8] * rz + palFloats[mBase + 12]);
      sy += w * (palFloats[mBase + 1] * rx + palFloats[mBase + 5] * ry + palFloats[mBase + 9] * rz + palFloats[mBase + 13]);
      sz += w * (palFloats[mBase + 2] * rx + palFloats[mBase + 6] * ry + palFloats[mBase + 10] * rz + palFloats[mBase + 14]);
      wSum += w;
    }
    if (wSum <= 1e-4) return [rx, ry, rz];
    if (Math.abs(wSum - 1.0) > 1e-3) return [sx / wSum, sy / wSum, sz / wSum];
    return [sx, sy, sz];
  };

  for (let i = 0; i < state.simCount; i += 1) {
    const o = i * 3;
    const oi = state.simToOrig[i] * 3;
    const nx = srcPositions[oi], ny = srcPositions[oi + 1], nz = srcPositions[oi + 2];
    const ox = state.simRestPos[o], oy = state.simRestPos[o + 1], oz = state.simRestPos[o + 2];
    state.simRestPos[o] = nx;
    state.simRestPos[o + 1] = ny;
    state.simRestPos[o + 2] = nz;
    if (state.initialized && state.simInvMass[i] > 0) {
      const [oldX, oldY, oldZ] = evalSkinnedPt(i, ox, oy, oz);
      const [newX, newY, newZ] = evalSkinnedPt(i, nx, ny, nz);
      const dx = newX - oldX, dy = newY - oldY, dz = newZ - oldZ;
      state.simPos[o] += dx; state.simPos[o + 1] += dy; state.simPos[o + 2] += dz;
      state.simPrev[o] += dx; state.simPrev[o + 1] += dy; state.simPrev[o + 2] += dz;
    }
  }

  const edgeDist = (a, b) => Math.hypot(
    state.simRestPos[a * 3] - state.simRestPos[b * 3],
    state.simRestPos[a * 3 + 1] - state.simRestPos[b * 3 + 1],
    state.simRestPos[a * 3 + 2] - state.simRestPos[b * 3 + 2]
  );
  for (let k = 0; k < state.structEdgeCount; k += 1) {
    state.structEdgeLens[k] = edgeDist(state.structEdgePairs[k * 2], state.structEdgePairs[k * 2 + 1]);
  }
  for (let k = 0; k < state.bendEdgeCount; k += 1) {
    state.bendEdgeLens[k] = edgeDist(state.bendEdgePairs[k * 2], state.bendEdgePairs[k * 2 + 1]);
  }
  for (let i = 0; i < state.simCount; i += 1) {
    const ai = state.anchorIdx[i];
    state.anchorRestDist[i] = state.simInvMass[i] > 0 && ai >= 0 ? edgeDist(i, ai) : 0;
  }
  state.morphSig = nextSig;
  return true;
}

const _SOCK_IDENT = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];

export function stepSocketClothState(state, skeletonDef, animEval, dt = 1 / 60) {
  const sc = state.simCount;
  if (sc === 0) {
    return { vertexBuffer: state.vertexBuffer, positions: state.positions, indices: state.indices, bounds: state.bounds };
  }
  const dtClamped = Math.max(0.001, Math.min(0.035, Number(dt) || 1 / 60));
  const palFloats = animEval?.paletteFloats || null;
  const mountMat = state.isSkinned
    ? _SOCK_IDENT
    : (resolveSocketWorldMat(animEval || null, skeletonDef || null, state.attachSocket) || _SOCK_IDENT);

  let worldMats = animEval?.worldMats;
  let nameToIdx = animEval?.nameToIdx;
  if (!worldMats || !nameToIdx) {
    const rest = computeRestWorldMats(skeletonDef);
    worldMats = rest.worldMats;
    nameToIdx = rest.nameToIdx;
  }
  const evalTargetVertex = (i) => {
    const o = i * 3;
    const rx = state.simRestPos[o], ry = state.simRestPos[o + 1], rz = state.simRestPos[o + 2];
    if (state.isSkinned) {
      if (!palFloats || !state.simJoints || !state.simWeights) return [rx, ry, rz];
      let sx = 0, sy = 0, sz = 0, wSum = 0;
      const j4 = i * 4;
      for (let k = 0; k < 4; k += 1) {
        const w = state.simWeights[j4 + k];
        if (w <= 1e-6) continue;
        const mBase = state.simJoints[j4 + k] * 16;
        if (mBase + 15 >= palFloats.length) continue;
        sx += w * (palFloats[mBase + 0] * rx + palFloats[mBase + 4] * ry + palFloats[mBase + 8] * rz + palFloats[mBase + 12]);
        sy += w * (palFloats[mBase + 1] * rx + palFloats[mBase + 5] * ry + palFloats[mBase + 9] * rz + palFloats[mBase + 13]);
        sz += w * (palFloats[mBase + 2] * rx + palFloats[mBase + 6] * ry + palFloats[mBase + 10] * rz + palFloats[mBase + 14]);
        wSum += w;
      }
      if (wSum <= 1e-4) return [rx, ry, rz];
      if (Math.abs(wSum - 1.0) > 1e-3) return [sx / wSum, sy / wSum, sz / wSum];
      return [sx, sy, sz];
    }
    return [
      mountMat[0] * rx + mountMat[4] * ry + mountMat[8] * rz + mountMat[12],
      mountMat[1] * rx + mountMat[5] * ry + mountMat[9] * rz + mountMat[13],
      mountMat[2] * rx + mountMat[6] * ry + mountMat[10] * rz + mountMat[14],
    ];
  };
  const aliases = skeletonDef?.retarget_aliases || null;
  const bonePt = (bname, ox, oy, oz) => {
    const bi = resolveBoneIdx(nameToIdx, aliases, bname);
    const m = bi !== undefined ? worldMats[bi] : null;
    if (!m) return null;
    return [
      m[0] * ox + m[4] * oy + m[8] * oz + m[12],
      m[1] * ox + m[5] * oy + m[9] * oz + m[13],
      m[2] * ox + m[6] * oy + m[10] * oz + m[14],
    ];
  };
  const boneRot = (bname) => {
    const bi = resolveBoneIdx(nameToIdx, aliases, bname);
    const m = bi !== undefined ? worldMats[bi] : null;
    if (!m) return [0, 0, 0, 1];
    return quatFromMat4Upper3(m);
  };

  if (!state.initialized) {
    for (let i = 0; i < sc; i += 1) {
      const o = i * 3;
      const [wx, wy, wz] = evalTargetVertex(i);
      state.simPos[o] = wx; state.simPos[o + 1] = wy; state.simPos[o + 2] = wz;
      state.simPrev[o] = wx; state.simPrev[o + 1] = wy; state.simPrev[o + 2] = wz;
    }
    state.initialized = true;
  }

  const groups = Array.isArray(state.config?.collider_groups) ? state.config.collider_groups : ['head', 'neck', 'chest', 'arms'];
  const useHead = groups.includes('head');
  const useNeck = groups.includes('neck');
  const useChest = groups.includes('chest');
  const useArms = groups.includes('arms');
  const usePelvis = groups.includes('pelvis');
  const useThighs = groups.includes('thighs');
  const thickMCol = Number(state.config?.thickness_m ?? 0.0);
  const pelvPad = thickMCol > 1e-4 ? 0.011 : 0.0025;
  const pelvDepthPad = thickMCol > 1e-4 ? 0.013 : 0.003;
  const thighPadA = thickMCol > 1e-4 ? 0.016 : 0.003;
  const thighPadB = thickMCol > 1e-4 ? 0.012 : 0.003;
  const pelvCenter = usePelvis ? bonePt('Pelvis', 0, -0.005, 0.0213) : null;
  const pelvRot = usePelvis ? boneRot('Pelvis') : [0, 0, 0, 1];
  const pelvInvRot = [-pelvRot[0], -pelvRot[1], -pelvRot[2], pelvRot[3]];
  const thighLA = useThighs ? bonePt('Thigh.L', -0.012, -0.02, 0.036) : null;
  const thighLB = useThighs ? bonePt('Calf.L', -0.008, 0.02, 0.022) : null;
  const thighRA = useThighs ? bonePt('Thigh.R', 0.012, -0.02, 0.036) : null;
  const thighRB = useThighs ? bonePt('Calf.R', 0.008, 0.02, 0.022) : null;
  const gluteL = usePelvis ? bonePt('Pelvis', 0.084, -0.055, -0.020) : null;
  const gluteR = usePelvis ? bonePt('Pelvis', -0.084, -0.055, -0.020) : null;

  const headCenter = useHead ? bonePt('Head', 0, 0.068, 0.006) : null;
  const headRot = useHead ? boneRot('Head') : [0, 0, 0, 1];
  const headInvRot = [-headRot[0], -headRot[1], -headRot[2], headRot[3]];
  const jawA = useHead ? bonePt('Head', 0, 0.025, 0.025) : null;
  const jawB = useHead ? bonePt('Head', 0, -0.042, 0.048) : null;
  const neckA = useNeck ? bonePt('Neck', 0, -0.015, 0) : null;
  const neckB = useNeck ? bonePt('Head', 0, 0.008, 0.004) : null;
  const chestCenter = useChest ? bonePt('Chest', 0, 0.145, 0.008) : null;
  const chestRot = useChest ? boneRot('Chest') : [0, 0, 0, 1];
  const chestInvRot = [-chestRot[0], -chestRot[1], -chestRot[2], chestRot[3]];
  const clavLA = useChest ? bonePt('Neck', 0.030, -0.045, 0) : null;
  const clavLB = useChest ? bonePt('UpperArm.L', 0, 0.005, 0) : null;
  const clavRA = useChest ? bonePt('Neck', -0.030, -0.045, 0) : null;
  const clavRB = useChest ? bonePt('UpperArm.R', 0, 0.005, 0) : null;
  const armLA = useArms ? bonePt('UpperArm.L', 0, 0, 0) : null;
  const armLB = useArms ? bonePt('Forearm.L', 0, 0, 0) : null;
  const armRA = useArms ? bonePt('UpperArm.R', 0, 0, 0) : null;
  const armRB = useArms ? bonePt('Forearm.R', 0, 0, 0) : null;

  const substeps = 4;
  const subDt = dtClamped / substeps;
  const subDt2 = subDt * subDt;
  const invDt2 = 1.0 / subDt2;
  const alphaS = Math.max(0, Number(state.config?.structural_compliance ?? 0.00001)) * invDt2;
  const alphaB = Math.max(0, Number(state.config?.bend_compliance ?? 0.0018)) * invDt2;
  const dampSub = Math.pow(Math.max(0.55, Math.min(0.99, Number(state.config?.damping ?? 0.91))), 1.0 / substeps);
  const gravY = -9.81 * subDt2;

  const pushCap = (pArr, o, a, b, ra, rb) => {
    const abx = b[0] - a[0], aby = b[1] - a[1], abz = b[2] - a[2];
    const ab2 = abx * abx + aby * aby + abz * abz;
    const t = ab2 > 1e-6 ? Math.max(0, Math.min(1, ((pArr[o] - a[0]) * abx + (pArr[o + 1] - a[1]) * aby + (pArr[o + 2] - a[2]) * abz) / ab2)) : 0;
    const cx = a[0] + abx * t, cy = a[1] + aby * t, cz = a[2] + abz * t;
    const rad = ra + (rb - ra) * t;
    const dx = pArr[o] - cx, dy = pArr[o + 1] - cy, dz = pArr[o + 2] - cz;
    const d = Math.hypot(dx, dy, dz);
    if (d < rad) {
      const inv = d > 1e-5 ? 1.0 / d : 0;
      const nx = d > 1e-5 ? dx * inv : 0, ny = d > 1e-5 ? dy * inv : 0, nz = d > 1e-5 ? dz * inv : 1;
      pArr[o] = cx + nx * rad; pArr[o + 1] = cy + ny * rad; pArr[o + 2] = cz + nz * rad;
    }
  };
  const pushEllip = (pArr, o, center, invRot, rot, ax, ay, az) => {
    const lx = pArr[o] - center[0], ly = pArr[o + 1] - center[1], lz = pArr[o + 2] - center[2];
    const loc = rotateVecQuat(invRot, lx, ly, lz);
    const qx = loc[0] / ax, qy = loc[1] / ay, qz = loc[2] / az;
    const q2 = qx * qx + qy * qy + qz * qz;
    if (q2 < 1.0 && q2 > 1e-8) {
      const q = Math.sqrt(q2);
      const w = rotateVecQuat(rot, loc[0] / q, loc[1] / q, loc[2] / q);
      pArr[o] = center[0] + w[0]; pArr[o + 1] = center[1] + w[1]; pArr[o + 2] = center[2] + w[2];
    }
  };

  for (let sub = 0; sub < substeps; sub += 1) {
    for (let i = 0; i < sc; i += 1) {
      const o = i * 3;
      if (state.simInvMass[i] <= 0) {
        const [tx, ty, tz] = evalTargetVertex(i);
        const rem = 1.0 / (substeps - sub);
        const px = state.simPos[o], py = state.simPos[o + 1], pz = state.simPos[o + 2];
        const nx = px + (tx - px) * rem, ny = py + (ty - py) * rem, nz = pz + (tz - pz) * rem;
        state.simPos[o] = nx; state.simPos[o + 1] = ny; state.simPos[o + 2] = nz;
        state.simPrev[o] = nx; state.simPrev[o + 1] = ny; state.simPrev[o + 2] = nz;
        continue;
      }
      const px = state.simPos[o], py = state.simPos[o + 1], pz = state.simPos[o + 2];
      let vx = (px - state.simPrev[o]) * dampSub;
      let vy = (py - state.simPrev[o + 1]) * dampSub + gravY;
      let vz = (pz - state.simPrev[o + 2]) * dampSub;
      const vl = Math.hypot(vx, vy, vz);
      if (vl > 0.015) {
        const s = 0.015 / vl;
        vx *= s; vy *= s; vz *= s;
      }
      state.simPrev[o] = px; state.simPrev[o + 1] = py; state.simPrev[o + 2] = pz;
      state.simPos[o] = px + vx; state.simPos[o + 1] = py + vy; state.simPos[o + 2] = pz + vz;
    }

    for (let iter = 0; iter < 2; iter += 1) {
      for (let k = 0; k < state.structEdgeCount; k += 1) {
        const a = state.structEdgePairs[k * 2], b = state.structEdgePairs[k * 2 + 1];
        const wa = state.simInvMass[a], wb = state.simInvMass[b], wSum = wa + wb;
        if (wSum <= 1e-6) continue;
        const ao = a * 3, bo = b * 3;
        const dx = state.simPos[ao] - state.simPos[bo], dy = state.simPos[ao + 1] - state.simPos[bo + 1], dz = state.simPos[ao + 2] - state.simPos[bo + 2];
        const d = Math.hypot(dx, dy, dz);
        if (d <= 1e-6) continue;
        const lam = (d - state.structEdgeLens[k]) / (d * (wSum + alphaS));
        if (wa > 0) { state.simPos[ao] -= dx * wa * lam; state.simPos[ao + 1] -= dy * wa * lam; state.simPos[ao + 2] -= dz * wa * lam; }
        if (wb > 0) { state.simPos[bo] += dx * wb * lam; state.simPos[bo + 1] += dy * wb * lam; state.simPos[bo + 2] += dz * wb * lam; }
      }
      for (let k = 0; k < state.bendEdgeCount; k += 1) {
        const a = state.bendEdgePairs[k * 2], b = state.bendEdgePairs[k * 2 + 1];
        const wa = state.simInvMass[a], wb = state.simInvMass[b], wSum = wa + wb;
        if (wSum <= 1e-6) continue;
        const ao = a * 3, bo = b * 3;
        const dx = state.simPos[ao] - state.simPos[bo], dy = state.simPos[ao + 1] - state.simPos[bo + 1], dz = state.simPos[ao + 2] - state.simPos[bo + 2];
        const d = Math.hypot(dx, dy, dz);
        if (d <= 1e-6) continue;
        const lam = (d - state.bendEdgeLens[k]) / (d * (wSum + alphaB));
        if (wa > 0) { state.simPos[ao] -= dx * wa * lam; state.simPos[ao + 1] -= dy * wa * lam; state.simPos[ao + 2] -= dz * wa * lam; }
        if (wb > 0) { state.simPos[bo] += dx * wb * lam; state.simPos[bo + 1] += dy * wb * lam; state.simPos[bo + 2] += dz * wb * lam; }
      }
    }

    for (let i = 0; i < sc; i += 1) {
      if (state.simInvMass[i] <= 0) continue;
      const o = i * 3;
      const ai = state.anchorIdx[i];
      if (ai >= 0) {
        const ao = ai * 3, maxD = Math.max(0.02, state.anchorRestDist[i] * 1.12);
        const dx = state.simPos[o] - state.simPos[ao], dy = state.simPos[o + 1] - state.simPos[ao + 1], dz = state.simPos[o + 2] - state.simPos[ao + 2];
        const d = Math.hypot(dx, dy, dz);
        if (d > maxD && d > 1e-6) {
          const s = maxD / d;
          state.simPos[o] = state.simPos[ao] + dx * s;
          state.simPos[o + 1] = state.simPos[ao + 1] + dy * s;
          state.simPos[o + 2] = state.simPos[ao + 2] + dz * s;
        }
      }
      if (pelvCenter) pushEllip(state.simPos, o, pelvCenter, pelvInvRot, pelvRot, 0.1614 + pelvPad, 0.120, 0.1013 + pelvDepthPad);
      if (gluteL && thighLA) pushCap(state.simPos, o, gluteL, thighLA, 0.066, 0.0705 + thighPadA);
      if (gluteR && thighRA) pushCap(state.simPos, o, gluteR, thighRA, 0.066, 0.0705 + thighPadA);
      if (thighLA && thighLB) pushCap(state.simPos, o, thighLA, thighLB, 0.0705 + thighPadA, 0.0564 + thighPadB);
      if (thighRA && thighRB) pushCap(state.simPos, o, thighRA, thighRB, 0.0705 + thighPadA, 0.0564 + thighPadB);
      if (headCenter) pushEllip(state.simPos, o, headCenter, headInvRot, headRot, 0.078, 0.094, 0.100);
      if (jawA && jawB) pushCap(state.simPos, o, jawA, jawB, 0.064, 0.052);
      if (neckA && neckB) pushCap(state.simPos, o, neckA, neckB, 0.055, 0.050);
      if (chestCenter) pushEllip(state.simPos, o, chestCenter, chestInvRot, chestRot, 0.152, 0.145, 0.108);
      if (clavLA && clavLB) pushCap(state.simPos, o, clavLA, clavLB, 0.054, 0.058);
      if (clavRA && clavRB) pushCap(state.simPos, o, clavRA, clavRB, 0.054, 0.058);
      if (armLA && armLB) pushCap(state.simPos, o, armLA, armLB, 0.054, 0.042);
      if (armRA && armRB) pushCap(state.simPos, o, armRA, armRB, 0.054, 0.042);
    }
  }

  state.simAdjNorm.fill(0);
  for (let t = 0; t < state.simTris.length; t += 3) {
    const i0 = state.simTris[t] * 3, i1 = state.simTris[t + 1] * 3, i2 = state.simTris[t + 2] * 3;
    const e1x = state.simPos[i1] - state.simPos[i0], e1y = state.simPos[i1 + 1] - state.simPos[i0 + 1], e1z = state.simPos[i1 + 2] - state.simPos[i0 + 2];
    const e2x = state.simPos[i2] - state.simPos[i0], e2y = state.simPos[i2 + 1] - state.simPos[i0 + 1], e2z = state.simPos[i2 + 2] - state.simPos[i0 + 2];
    const fx = e1y * e2z - e1z * e2y, fy = e1z * e2x - e1x * e2z, fz = e1x * e2y - e1y * e2x;
    state.simAdjNorm[i0] += fx; state.simAdjNorm[i0 + 1] += fy; state.simAdjNorm[i0 + 2] += fz;
    state.simAdjNorm[i1] += fx; state.simAdjNorm[i1 + 1] += fy; state.simAdjNorm[i1 + 2] += fz;
    state.simAdjNorm[i2] += fx; state.simAdjNorm[i2 + 1] += fy; state.simAdjNorm[i2 + 2] += fz;
  }
  for (let i = 0; i < sc; i += 1) {
    const o = i * 3, l = Math.hypot(state.simAdjNorm[o], state.simAdjNorm[o + 1], state.simAdjNorm[o + 2]) || 1;
    state.simNormals[o] = state.simAdjNorm[o] / l;
    state.simNormals[o + 1] = state.simAdjNorm[o + 1] / l;
    state.simNormals[o + 2] = state.simAdjNorm[o + 2] / l;
  }

  let minX = Infinity, minY = Infinity, minZ = Infinity;
  let maxX = -Infinity, maxY = -Infinity, maxZ = -Infinity;
  const f32 = state.f32;
  for (let oi = 0; oi < state.origVertCount; oi += 1) {
    const si = state.origToSim[oi] * 3;
    const x = state.simPos[si], y = state.simPos[si + 1], z = state.simPos[si + 2];
    if (x < minX) minX = x; if (y < minY) minY = y; if (z < minZ) minZ = z;
    if (x > maxX) maxX = x; if (y > maxY) maxY = y; if (z > maxZ) maxZ = z;
    state.positions[oi * 3] = x; state.positions[oi * 3 + 1] = y; state.positions[oi * 3 + 2] = z;
    const fb = oi * 18;
    f32[fb + 0] = x; f32[fb + 1] = y; f32[fb + 2] = z;
    f32[fb + 3] = state.simNormals[si]; f32[fb + 4] = state.simNormals[si + 1]; f32[fb + 5] = state.simNormals[si + 2];
  }
  state.bounds.min[0] = minX === Infinity ? 0 : minX;
  state.bounds.min[1] = minY === Infinity ? 0 : minY;
  state.bounds.min[2] = minZ === Infinity ? 0 : minZ;
  state.bounds.max[0] = maxX === -Infinity ? 0 : maxX;
  state.bounds.max[1] = maxY === -Infinity ? 0 : maxY;
  state.bounds.max[2] = maxZ === -Infinity ? 0 : maxZ;

  return {
    vertexBuffer: state.vertexBuffer,
    positions: state.positions,
    indices: state.indices,
    bounds: state.bounds,
  };
}

const _morphedSkeletonCache = new WeakMap();

export function morphSkeletonDef(skeletonDef, bodyMorphs) {
  const deltas = skeletonDef?.morph_bone_deltas;
  if (!skeletonDef?.bones?.length || !deltas || !bodyMorphs || typeof bodyMorphs !== 'object') {
    return skeletonDef;
  }
  const active = [];
  for (const [k, raw] of Object.entries(bodyMorphs)) {
    const w = Number(raw);
    if (Number.isFinite(w) && Math.abs(w) > 1e-4 && deltas[k]) {
      active.push([k, w]);
    }
  }
  if (active.length === 0) return skeletonDef;
  active.sort((a, b) => (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));
  const sig = active.map(([k, w]) => `${k}=${Math.round(w * 1000)}`).join('|');
  let bySig = _morphedSkeletonCache.get(skeletonDef);
  if (!bySig) {
    bySig = new Map();
    _morphedSkeletonCache.set(skeletonDef, bySig);
  }
  const hit = bySig.get(sig);
  if (hit) return hit;
  if (bySig.size >= 64) bySig.clear();
  const bones = skeletonDef.bones.map((b) => {
    const rp = b.rest_pos || [0, 0, 0];
    let x = rp[0];
    let y = rp[1];
    let z = rp[2];
    for (const [k, w] of active) {
      const d = deltas[k]?.[b.name];
      if (d && d.length >= 3) {
        x += w * Number(d[0]);
        y += w * Number(d[1]);
        z += w * Number(d[2]);
      }
    }
    return { ...b, rest_pos: [x, y, z] };
  });
  const morphed = { ...skeletonDef, bones };
  bySig.set(sig, morphed);
  return morphed;
}

export function evaluateAnimationPalette(skeletonDef, tracks, timeS = 0, outPalette = null) {
  const bones = skeletonDef?.bones || [];
  if (bones.length === 0) return null;
  const aliases = skeletonDef?.retarget_aliases || null;
  const nameToIdx = new Map(bones.map((b, i) => [b.name, i]));
  const worldRest = new Array(bones.length);
  const worldMats = new Array(bones.length);
  const needLen = Math.max(128, bones.length) * 16;
  const paletteFloats = outPalette && outPalette.length >= needLen ? outPalette : new Float32Array(needLen);
  if (outPalette) paletteFloats.fill(0, 0, needLen);

  for (let i = 0; i < bones.length; i += 1) {
    const b = bones[i];
    const rp = b.rest_pos || [0, 0, 0];
    const pIdx = b.parent ? nameToIdx.get(b.parent) : undefined;
    const wr =
      pIdx !== undefined
        ? [worldRest[pIdx][0] + rp[0], worldRest[pIdx][1] + rp[1], worldRest[pIdx][2] + rp[2]]
        : [rp[0], rp[1], rp[2]];
    worldRest[i] = wr;

    const tk = resolveTrackBoneName(tracks, b.name, aliases);
    const sampled = sampleAnimBoneTrack(tracks, tk, timeS);
    const localM = mat4FromQuatPos(sampled.quat, [
      rp[0] + sampled.posOffset[0],
      rp[1] + sampled.posOffset[1],
      rp[2] + sampled.posOffset[2],
    ]);
    const wm = pIdx !== undefined ? mat4Mul(worldMats[pIdx], localM) : localM;
    worldMats[i] = wm;

    const invBind = new Float32Array([
      1, 0, 0, 0,
      0, 1, 0, 0,
      0, 0, 1, 0,
      -wr[0], -wr[1], -wr[2], 1,
    ]);
    const skinM = mat4Mul(wm, invBind);
    paletteFloats.set(skinM, i * 16);
  }
  return { worldMats, nameToIdx, paletteFloats };
}

export function evaluateBlendedAnimationPalette(
  skeletonDef,
  prevTracks,
  prevTimeS = 0,
  nextTracks,
  nextTimeS = 0,
  blendAlpha = 1.0
) {
  const bones = skeletonDef?.bones || [];
  if (bones.length === 0) return null;
  const alpha = Math.max(0, Math.min(1, Number(blendAlpha) ?? 1.0));
  if (alpha >= 0.9999 || !prevTracks) return evaluateAnimationPalette(skeletonDef, nextTracks, nextTimeS);
  if (alpha <= 0.0001 || !nextTracks) return evaluateAnimationPalette(skeletonDef, prevTracks, prevTimeS);

  const nameToIdx = new Map(bones.map((b, i) => [b.name, i]));
  const worldRest = new Array(bones.length);
  const worldMats = new Array(bones.length);
  const paletteFloats = new Float32Array(Math.max(128, bones.length) * 16);

  for (let i = 0; i < bones.length; i += 1) {
    const b = bones[i];
    const rp = b.rest_pos || [0, 0, 0];
    const pIdx = b.parent ? nameToIdx.get(b.parent) : undefined;
    const wr =
      pIdx !== undefined
        ? [worldRest[pIdx][0] + rp[0], worldRest[pIdx][1] + rp[1], worldRest[pIdx][2] + rp[2]]
        : [rp[0], rp[1], rp[2]];
    worldRest[i] = wr;

    const tkA = resolveTrackBoneName(prevTracks, b.name, skeletonDef?.retarget_aliases);
    const tkB = resolveTrackBoneName(nextTracks, b.name, skeletonDef?.retarget_aliases);
    const sA = sampleAnimBoneTrack(prevTracks, tkA, prevTimeS);
    const sB = sampleAnimBoneTrack(nextTracks, tkB, nextTimeS);
    const q = quatSlerp(sA.quat, sB.quat, alpha);
    const posOff = [
      sA.posOffset[0] + (sB.posOffset[0] - sA.posOffset[0]) * alpha,
      sA.posOffset[1] + (sB.posOffset[1] - sA.posOffset[1]) * alpha,
      sA.posOffset[2] + (sB.posOffset[2] - sA.posOffset[2]) * alpha,
    ];
    const localM = mat4FromQuatPos(q, [rp[0] + posOff[0], rp[1] + posOff[1], rp[2] + posOff[2]]);
    const wm = pIdx !== undefined ? mat4Mul(worldMats[pIdx], localM) : localM;
    worldMats[i] = wm;
    const invBind = new Float32Array([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, -wr[0], -wr[1], -wr[2], 1]);
    paletteFloats.set(mat4Mul(wm, invBind), i * 16);
  }
  return { worldMats, nameToIdx, paletteFloats };
}

export function evaluateClockLighting(phaseOrHour = 'day', baseTop = [0.022, 0.026, 0.044], baseBot = [0.010, 0.014, 0.024], baseExposure = 1.0) {
  let phase = 'day';
  if (typeof phaseOrHour === 'number') {
    const h = ((phaseOrHour % 24) + 24) % 24;
    phase = h >= 4 && h < 10 ? 'morning' : h >= 10 && h < 18 ? 'day' : 'night';
  } else {
    const p = String(phaseOrHour || 'day').toLowerCase();
    phase = p === 'morning' || p === 'night' ? p : 'day';
  }
  const presets = {
    morning: { top: [1.18, 1.04, 0.92], bot: [0.95, 0.85, 0.78], exp: 1.04, nightBoost: 0.35 },
    day: { top: [1.35, 1.38, 1.42], bot: [1.10, 1.08, 1.05], exp: 1.08, nightBoost: 0.0 },
    night: { top: [0.62, 0.68, 1.05], bot: [0.52, 0.56, 0.84], exp: 0.94, nightBoost: 1.35 },
  };
  const pr = presets[phase];
  return {
    phase,
    dialTop: [baseTop[0] * pr.top[0], baseTop[1] * pr.top[1], baseTop[2] * pr.top[2]],
    dialBottom: [baseBot[0] * pr.bot[0], baseBot[1] * pr.bot[1], baseBot[2] * pr.bot[2]],
    exposure: baseExposure * pr.exp,
    nightEmissiveBoost: pr.nightBoost,
  };
}

function createBoxFallback() {
  const faces = [
    [-0.5, -0.5, 0.5, 0, 0, 1], [0.5, -0.5, 0.5, 0, 0, 1], [0.5, 0.5, 0.5, 0, 0, 1], [-0.5, 0.5, 0.5, 0, 0, 1],
    [0.5, -0.5, -0.5, 0, 0, -1], [-0.5, -0.5, -0.5, 0, 0, -1], [-0.5, 0.5, -0.5, 0, 0, -1], [0.5, 0.5, -0.5, 0, 0, -1],
    [-0.5, 0.5, 0.5, 0, 1, 0], [0.5, 0.5, 0.5, 0, 1, 0], [0.5, 0.5, -0.5, 0, 1, 0], [-0.5, 0.5, -0.5, 0, 1, 0],
    [-0.5, -0.5, -0.5, 0, -1, 0], [0.5, -0.5, -0.5, 0, -1, 0], [0.5, -0.5, 0.5, 0, -1, 0], [-0.5, -0.5, 0.5, 0, -1, 0],
    [0.5, -0.5, 0.5, 1, 0, 0], [0.5, -0.5, -0.5, 1, 0, 0], [0.5, 0.5, -0.5, 1, 0, 0], [0.5, 0.5, 0.5, 1, 0, 0],
    [-0.5, -0.5, -0.5, -1, 0, 0], [-0.5, -0.5, 0.5, -1, 0, 0], [-0.5, 0.5, 0.5, -1, 0, 0], [-0.5, 0.5, -0.5, -1, 0, 0],
  ];
  const buf = new ArrayBuffer(faces.length * 72);
  const f32 = new Float32Array(buf);
  const positions = new Float32Array(faces.length * 3);
  for (let i = 0; i < faces.length; i += 1) {
    const [x, y, z, nx, ny, nz] = faces[i];
    positions[i * 3 + 0] = x;
    positions[i * 3 + 1] = y;
    positions[i * 3 + 2] = z;
    const fb = i * 18;
    f32[fb + 0] = x;
    f32[fb + 1] = y;
    f32[fb + 2] = z;
    f32[fb + 3] = nx;
    f32[fb + 4] = ny;
    f32[fb + 5] = nz;
    f32[fb + 6] = 1;
    f32[fb + 9] = 1;
    f32[fb + 14] = 1;
  }
  const idx = [];
  for (let f = 0; f < 6; f += 1) {
    const o = f * 4;
    idx.push(o, o + 1, o + 2, o, o + 2, o + 3);
  }
  return {
    vertexBuffer: buf,
    positions,
    indices: new Uint32Array(idx),
    bounds: { min: [-0.5, -0.5, -0.5], max: [0.5, 0.5, 0.5] },
  };
}

export function computeFitCameraForBounds(
  bounds,
  fovRad = (52 * Math.PI) / 180,
  aspect = 1.5,
  padding = 1.28
) {
  const bMin = bounds?.min || [-0.5, 0, -0.5];
  const bMax = bounds?.max || [0.5, 1, 0.5];
  const cx = (bMin[0] + bMax[0]) * 0.5;
  const cy = (bMin[1] + bMax[1]) * 0.5;
  const cz = (bMin[2] + bMax[2]) * 0.5;
  const dx = Math.max(0.05, bMax[0] - bMin[0]);
  const dy = Math.max(0.05, bMax[1] - bMin[1]);
  const dz = Math.max(0.05, bMax[2] - bMin[2]);
  const radius = Math.max(0.25, 0.5 * Math.hypot(dx, dy, dz));
  const halfV = fovRad * 0.5;
  const halfH = Math.atan(Math.tan(halfV) * Math.max(0.4, aspect));
  const limitingHalf = Math.max(0.15, Math.min(halfV, halfH));
  const dist = Math.max(0.6, Math.min(160.0, (radius / Math.sin(limitingHalf)) * padding));
  return { target: [cx, cy, cz], dist, radius };
}

export function computeDrawsWorldBounds(draws, gpuMeshes, resolveMeshKey = null) {
  if (!Array.isArray(draws) || draws.length === 0 || !gpuMeshes) return null;
  let minX = Infinity;
  let minY = Infinity;
  let minZ = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  let maxZ = -Infinity;
  let loadedCount = 0;

  for (const d of draws) {
    const key = d._meshKey || (typeof resolveMeshKey === 'function' ? resolveMeshKey(d) : (d.meshPath ? `${d.meshPath}::` : '__box__'));
    const mesh = gpuMeshes.get(key) || (d.meshPath ? gpuMeshes.get(`${d.meshPath}::`) : null);
    if (!mesh?.bounds) continue;
    loadedCount += 1;
    const pos = d.pos || [0, 0, 0];
    const scl = d.scale || [1, 1, 1];
    const b = mesh.bounds;
    const x0 = b.min[0] * scl[0];
    const x1 = b.max[0] * scl[0];
    const y0 = b.min[1] * scl[1];
    const y1 = b.max[1] * scl[1];
    const z0 = b.min[2] * scl[2];
    const z1 = b.max[2] * scl[2];
    const rx = Math.max(Math.abs(x0), Math.abs(x1));
    const rz = Math.max(Math.abs(z0), Math.abs(z1));
    const rHoriz = Math.hypot(rx, rz);
    minX = Math.min(minX, pos[0] - rHoriz);
    maxX = Math.max(maxX, pos[0] + rHoriz);
    minY = Math.min(minY, pos[1] + Math.min(y0, y1));
    maxY = Math.max(maxY, pos[1] + Math.max(y0, y1));
    minZ = Math.min(minZ, pos[2] - rHoriz);
    maxZ = Math.max(maxZ, pos[2] + rHoriz);
  }
  if (!Number.isFinite(minX)) return null;
  return {
    bounds: { min: [minX, minY, minZ], max: [maxX, maxY, maxZ] },
    loadedCount,
  };
}

function lightDirFromDeg(rotDeg = [0, 0, 0]) {
  const pitch = ((rotDeg[0] || 0) * Math.PI) / 180;
  const yaw = ((rotDeg[1] || 0) * Math.PI) / 180;
  const x = -Math.sin(yaw) * Math.cos(pitch);
  const y = Math.sin(pitch);
  const z = -Math.cos(yaw) * Math.cos(pitch);
  const len = Math.hypot(x, y, z) || 1;
  return [x / len, y / len, z / len];
}

function resolveLightRecord(lightRec, pos, rotDeg = [0, 0, 0], overrides = {}) {
  const d = lightRec?.data || {};
  const rgb = overrides.color_override || d.color_rgb || [255, 220, 180];
  const srgbToLinear = (c) => Math.pow(Math.max(0, c / 255), 2.2);
  const kind = d.light_kind || { type: 'omni' };
  const isSpot = kind.type === 'spot';
  const innerDeg = isSpot ? Number(kind.inner_deg ?? 24) : 180;
  const outerDeg = isSpot ? Number(kind.outer_deg ?? 48) : 180;
  return {
    position: pos,
    direction: lightDirFromDeg(rotDeg),
    colorLinear: [srgbToLinear(rgb[0]), srgbToLinear(rgb[1]), srgbToLinear(rgb[2])],
    lumenFade: Number(d.lumen_fade ?? 20) * Number(overrides.lumen_scale ?? 1),
    radiusM: Number(overrides.radius_override ?? d.radius_m ?? 8),
    sourceRadiusM: Number(d.source_radius_m ?? 0.14),
    isSpot,
    innerCos: isSpot ? Math.cos((innerDeg * Math.PI) / 180) : -1,
    outerCos: isSpot ? Math.cos((outerDeg * Math.PI) / 180) : -1,
    outerDeg,
  };
}

function buildLightWireframeVertices(lights) {
  const verts = [];
  const pushSeg = (ax, ay, az, bx, by, bz) => {
    verts.push(ax, ay, az, 1.0, 0.78, 0.25, bx, by, bz, 1.0, 0.78, 0.25);
  };
  for (const l of lights) {
    const [px, py, pz] = l.position;
    const r = Math.min(l.radiusM, 12);
    const segs = 24;
    if (l.isSpot) {
      const [dx, dy, dz] = l.direction;
      const up = Math.abs(dy) > 0.9 ? [0, 0, 1] : [0, 1, 0];
      const rx = up[1] * dz - up[2] * dy;
      const ry = up[2] * dx - up[0] * dz;
      const rz = up[0] * dy - up[1] * dx;
      const rlen = Math.hypot(rx, ry, rz) || 1;
      const ux = rx / rlen, uy = ry / rlen, uz = rz / rlen;
      const vx = dy * uz - dz * uy;
      const vy = dz * ux - dx * uz;
      const vz = dx * uy - dy * ux;
      const tanA = Math.tan(((l.outerDeg || 40) * Math.PI) / 180);
      const coneLen = Math.min(r, 5.5);
      const cr = coneLen * tanA;
      const cx = px + dx * coneLen;
      const cy = py + dy * coneLen;
      const cz = pz + dz * coneLen;
      for (let i = 0; i < segs; i += 1) {
        const a0 = (i / segs) * Math.PI * 2;
        const a1 = ((i + 1) / segs) * Math.PI * 2;
        const x0 = cx + (ux * Math.cos(a0) + vx * Math.sin(a0)) * cr;
        const y0 = cy + (uy * Math.cos(a0) + vy * Math.sin(a0)) * cr;
        const z0 = cz + (uz * Math.cos(a0) + vz * Math.sin(a0)) * cr;
        const x1 = cx + (ux * Math.cos(a1) + vx * Math.sin(a1)) * cr;
        const y1 = cy + (uy * Math.cos(a1) + vy * Math.sin(a1)) * cr;
        const z1 = cz + (uz * Math.cos(a1) + vz * Math.sin(a1)) * cr;
        pushSeg(x0, y0, z0, x1, y1, z1);
        if (i % 6 === 0) pushSeg(px, py, pz, x0, y0, z0);
      }
    } else {
      for (let i = 0; i < segs; i += 1) {
        const a0 = (i / segs) * Math.PI * 2;
        const a1 = ((i + 1) / segs) * Math.PI * 2;
        pushSeg(px + Math.cos(a0) * r, py, pz + Math.sin(a0) * r, px + Math.cos(a1) * r, py, pz + Math.sin(a1) * r);
        pushSeg(px + Math.cos(a0) * r, py + Math.sin(a0) * r, pz, px + Math.cos(a1) * r, py + Math.sin(a1) * r, pz);
      }
    }
  }
  return new Float32Array(verts);
}

function buildGridAndPlacementWireframe(state, placementEditorId, placementRecord) {
  const verts = [];
  const pushSeg = (ax, ay, az, bx, by, bz, color) => {
    verts.push(ax, ay, az, color[0], color[1], color[2], bx, by, bz, color[0], color[1], color[2]);
  };

  if (state.previewMode === 'object') {
    const segs = 48;
    const innerC = [0.26, 0.42, 0.56];
    const outerC = [0.18, 0.28, 0.38];
    for (let i = 0; i < segs; i += 1) {
      const a0 = (i / segs) * Math.PI * 2;
      const a1 = ((i + 1) / segs) * Math.PI * 2;
      pushSeg(Math.cos(a0) * 0.72, 0.002, Math.sin(a0) * 0.72, Math.cos(a1) * 0.72, 0.002, Math.sin(a1) * 0.72, innerC);
      pushSeg(Math.cos(a0) * 1.25, 0.002, Math.sin(a0) * 1.25, Math.cos(a1) * 1.25, 0.002, Math.sin(a1) * 1.25, outerC);
    }
    pushSeg(-1.25, 0.002, 0, 1.25, 0.002, 0, outerC);
    pushSeg(0, 0.002, -1.25, 0, 0.002, 1.25, outerC);
    return new Float32Array(verts);
  }

  if (state.snapGrid) {
    const step = Number(state.gridStep) || 0.25;
    const y = (Number(state.activePlane) || 0) * 3.0;
    const extent = 8.0;
    const gridColor = [0.24, 0.36, 0.48];
    for (let x = -extent; x <= extent + 1e-5; x += step) {
      pushSeg(x, y, -extent, x, y, extent, gridColor);
    }
    for (let z = -extent; z <= extent + 1e-5; z += step) {
      pushSeg(-extent, y, z, extent, y, z, gridColor);
    }
  }

  if (placementEditorId && placementRecord) {
    const pos = placementRecord.position || [0, 0, 0];
    const y = (Number(state.activePlane) || 0) * 3.0;
    if (placementRecord.recordType === 'Prefab') {
      const span = Array.isArray(placementRecord.tileSpan) ? placementRecord.tileSpan : [1, 1];
      const flags = Number(placementRecord.collisionFlags) || 0;
      const solid = (flags & 1) !== 0 || (flags & (1 << 7)) !== 0;
      const losPassable = (flags & (1 << 1)) !== 0;
      const color = solid ? [1.0, 0.28, 0.28] : losPassable ? [1.0, 0.72, 0.22] : [0.28, 0.82, 0.52];
      const hx = span[0] * 1.0;
      const hz = span[1] * 1.0;
      const x0 = pos[0] - hx;
      const x1 = pos[0] + hx;
      const z0 = pos[2] - hz;
      const z1 = pos[2] + hz;
      pushSeg(x0, y + 0.012, z0, x1, y + 0.012, z0, color);
      pushSeg(x1, y + 0.012, z0, x1, y + 0.012, z1, color);
      pushSeg(x1, y + 0.012, z1, x0, y + 0.012, z1, color);
      pushSeg(x0, y + 0.012, z1, x0, y + 0.012, z0, color);
    } else if (placementRecord.recordType === 'Particle') {
      const color = [0.22, 0.62, 1.0];
      pushSeg(pos[0] - 0.12, y + 0.012, pos[2], pos[0] + 0.12, y + 0.012, pos[2], color);
      pushSeg(pos[0], y + 0.012, pos[2] - 0.12, pos[0], y + 0.012, pos[2] + 0.12, color);
    }
  }
  return new Float32Array(verts);
}

function resolveEffectiveRefs(cell, liveRefTransform, pendingCellRefEdits = null) {
  const refs = cell?.data?.placed_refs || [];
  if (!liveRefTransform?.ref_id && !pendingCellRefEdits) return refs;
  return refs.map((ref) => {
    const staged = pendingCellRefEdits?.[ref.ref_id];
    const live = liveRefTransform?.ref_id === ref.ref_id ? liveRefTransform : null;
    if (!staged && !live) return ref;
    const merged = { ...staged, ...live };
    return {
      ...ref,
      position: merged.position ? [...merged.position] : ref.position,
      rotation_deg: merged.rotation_deg ? [...merged.rotation_deg] : ref.rotation_deg,
      scale: merged.scale ?? ref.scale,
      disabled: merged.disabled ?? ref.disabled,
      body_morphs: merged.body_morphs ?? ref.body_morphs,
    };
  });
}

const NON_SKIN_ACTOR_PART_KEYS = new Set([
  'eyes',
  'lashes',
  'brows',
  'eyebrows',
  'hair',
  'facial_hair',
  'head_mount',
  'back',
  'tail',
  'wings',
  'mouth',
]);

export function resolveActorSkinPaths(actorRec) {
  const bodyParts =
    actorRec?.data?.body_parts && !Array.isArray(actorRec.data.body_parts)
      ? actorRec.data.body_parts
      : {};
  const bodySpec = bodyParts.body || null;
  const albedo = bodySpec?.diffuse_map || actorRec?.data?.skin_albedo_path || null;
  const normal = bodySpec?.normal_map || actorRec?.data?.skin_normal_path || null;
  const sss = bodySpec?.pbr_map || actorRec?.data?.skin_sss_path || null;
  if (!albedo && !normal && !sss) return null;
  return { albedo, normal, sss, emissive: null };
}

function computePartMaterialHints(parts, fallbackSkin = null) {
  const entries = Array.isArray(parts)
    ? parts.map((p, idx) => [String(idx), p])
    : parts && typeof parts === 'object'
      ? Object.entries(parts)
      : [];
  const isActorBodyParts = Boolean(parts && !Array.isArray(parts) && fallbackSkin !== null);
  let bio = 0;
  let min = 0;
  let hc = 0;
  let h2o = 0;
  let metal = 0;
  let total = 0;
  let pigment = null;
  let finishRoughness = null;
  let explicitMetallic = null;
  let explicitThinFilm = null;
  let hasEx = false;
  const maps = {
    albedo: fallbackSkin?.albedo || null,
    normal: fallbackSkin?.normal || null,
    sss: fallbackSkin?.sss || null,
    emissive: null,
  };
  for (const [partKey, p] of entries) {
    const allowActorSkinInherit = !isActorBodyParts || !NON_SKIN_ACTOR_PART_KEYS.has(partKey);
    const mat = p?.material_mg || {};
    for (const [el, rawMg] of Object.entries(mat)) {
      const mg = Number(rawMg) || 0;
      if (mg <= 0) continue;
      total += mg;
      if (el === 'Bio') bio += mg;
      else if (el === 'HC') hc += mg;
      else if (el === 'H2O') h2o += mg;
      else if (el === 'AlSi' || el === 'Si' || el === 'Ca') min += mg;
      else if (el === 'Fe' || el === 'Cu' || el === 'Au' || el === 'Ag' || el === 'Ti' || el === 'Al') metal += mg;
      else if (el === 'Ex') hasEx = true;
    }
    if (Number(p?.surface_coat_mg?.Ex || 0) > 0) hasEx = true;
    if (allowActorSkinInherit) {
      if (!pigment && Array.isArray(p?.pigment_rgb) && p.pigment_rgb.length >= 3) {
        pigment = p.pigment_rgb;
      }
      if (finishRoughness == null && typeof p?.finish_roughness === 'number') {
        finishRoughness = p.finish_roughness;
      }
      if (explicitMetallic == null && typeof p?.metallic === 'number') {
        explicitMetallic = p.metallic;
      }
      if (explicitThinFilm == null && typeof p?.thin_film === 'number') {
        explicitThinFilm = p.thin_film;
      }
      if (!maps.albedo && p?.diffuse_map) maps.albedo = p.diffuse_map;
      if (!maps.normal && p?.normal_map) maps.normal = p.normal_map;
      if (!maps.sss && p?.pbr_map) maps.sss = p.pbr_map;
      if (!fallbackSkin && !maps.emissive && p?.emissive_map) maps.emissive = p.emissive_map;
    }
  }
  const denom = Math.max(total, 1e-6);
  const bioR = Math.min(1, Math.max(0, bio / denom));
  const h2oR = Math.min(1, Math.max(0, h2o / denom));
  const minR = Math.min(1, Math.max(0, min / denom));
  const hcR = Math.min(1, Math.max(0, hc / denom));
  const metalR = Math.min(1, Math.max(0, metal / denom));
  const organicRatio = bioR > 0.1 && h2oR > 0.05 ? Math.min(1, bioR + h2oR) : 0;
  const fiberRatio = bioR > 0.1 && h2oR <= 0.05 ? Math.min(1, bioR + hcR) : 0;
  const fluidRatio = h2oR > 0.6 && bioR < 0.05 ? h2oR : 0;
  const elemRatios = total > 0 ? [organicRatio, minR, fiberRatio, fluidRatio] : [0, 0, 0, 0];
  const hasAnyMap = Boolean(maps.albedo || maps.normal || maps.sss || maps.emissive);
  const metallic = explicitMetallic != null ? explicitMetallic : total > 0 ? (metalR > 0.35 ? metalR : 0.0) : null;
  const thinFilm = explicitThinFilm != null ? explicitThinFilm : hasEx ? 0.85 : 0.0;
  return { elemRatios, pigment, finishRoughness, metallic, thinFilm, hasEx, skinPaths: hasAnyMap ? maps : null };
}

function addSlotWithAlias(hidden, rawKey) {
  const k = String(rawKey || '').trim();
  if (!k) return;
  hidden.add(k);
  if (k === 'brows' || k === 'eyebrows') {
    hidden.add('brows');
    hidden.add('eyebrows');
  } else if (k === 'back' || k === 'wings') {
    hidden.add('back');
    hidden.add('wings');
  } else if (k === 'pelvis' || k === 'pelvis_attachment' || k === 'genital') {
    hidden.add('pelvis');
    hidden.add('pelvis_attachment');
    hidden.add('genital');
  }
}

export function computeHiddenBodySlots(actorRec, byId) {
  const hidden = new Set();
  for (const itemId of actorRec?.data?.starting_outfit || []) {
    const itemRec = byId.get(itemId);
    if (!itemRec || itemRec.record_type !== 'Item' || itemRec.deleted || itemRec.disabled) continue;
    for (const hs of itemRec.data?.hide_slots || []) {
      addSlotWithAlias(hidden, hs);
    }
    const slot = String(itemRec.data?.apparel_slot || '').trim();
    if (slot === 'lower_body' || slot === 'outfit' || slot === 'swimwear') {
      addSlotWithAlias(hidden, 'pelvis');
    }
    if (slot && slot !== 'body') {
      addSlotWithAlias(hidden, slot);
    }
  }
  return hidden;
}

export function resolveActorVisualScale(actorRec, morphs, overrideScale = null, refScale = 1.0) {
  const baseSc = Number(refScale) || 1.0;
  if (overrideScale != null && Number.isFinite(Number(overrideScale))) {
    const s = baseSc * Math.max(0.5, Math.min(1.5, Number(overrideScale)));
    return [s, s, s];
  }
  const explicitScale = Number(actorRec?.data?.scale);
  if (Number.isFinite(explicitScale) && explicitScale > 0.0) {
    const s = baseSc * Math.max(0.5, Math.min(1.5, explicitScale));
    return [s, s, s];
  }
  const h = Number(actorRec?.data?.height_m) || 0;
  const usesHumanoidBody = Object.values(actorRec?.data?.body_meshes || {}).some((entry) =>
    String(parseBodyMeshEntry(entry).path || '').includes('actors/humanoid/body_base.glb')
  );
  if (h > 0.4 && usesHumanoidBody) {
    const fem = Math.max(0, Math.min(1, Number(morphs?.female || 0)));
    const baseH = 1.803 - 0.101 * fem;
    const s = baseSc * Math.max(0.5, Math.min(1.5, h / baseH));
    return [s, s, s];
  }
  return [baseSc, baseSc, baseSc];
}

export function resolveActorEffectiveMorphs(actorRec, matchingRef = null) {
  const baseMorphs = actorRec?.data?.body_morphs;
  const refMorphs = matchingRef?.body_morphs;
  if (!baseMorphs && !refMorphs) return null;
  return { ...(baseMorphs || {}), ...(refMorphs || {}) };
}

function resolveDirectPartSpec(bodyPartsObj, part) {
  if (!bodyPartsObj || typeof bodyPartsObj !== 'object') return null;
  if (bodyPartsObj[part]) return bodyPartsObj[part];
  if (part === 'brows' && bodyPartsObj.eyebrows) return bodyPartsObj.eyebrows;
  if (part === 'eyebrows' && bodyPartsObj.brows) return bodyPartsObj.brows;
  if (part === 'back' && bodyPartsObj.wings) return bodyPartsObj.wings;
  if (part === 'wings' && bodyPartsObj.back) return bodyPartsObj.back;
  if (part === 'pelvis' || part === 'pelvis_attachment' || part === 'genital') {
    return bodyPartsObj.pelvis || bodyPartsObj.pelvis_attachment || bodyPartsObj.genital || null;
  }
  return null;
}

export function resolveActorPartSpec(bodyPartsObj, part) {
  const direct = resolveDirectPartSpec(bodyPartsObj, part);
  if (direct) return direct;
  if (isSkinActorSlot(part) && bodyPartsObj?.body) return bodyPartsObj.body;
  return null;
}

function isWingAttachmentSlot(part, pSpec, mpath) {
  if (part === 'wings') return true;
  if (part === 'back') {
    return Boolean(
      pSpec?.surface_coat_mg?.Ex ||
        pSpec?.material_mg?.Ex ||
        String(mpath || '').toLowerCase().includes('wing')
    );
  }
  return false;
}

function buildActorBodyMeshDraw({
  part,
  mpath,
  yamlUseSkinPigment,
  yamlClothSim = null,
  bodyPartsObj,
  actorSkinPaths,
  hints,
  morphs,
  pos = [0, 0, 0],
  rotDeg = [0, 0, 0],
  scale = [1, 1, 1],
  paletteOffset = -1.0,
  animEval = null,
  skeletonDef = null,
  jiggleKey = '',
  refId = undefined,
  editorId = undefined,
  isGhost = false,
  isSel = false,
  defaultSkinAlbedo = [0.88, 0.76, 0.70],
  defaultSkinRoughness = 0.42,
  actorRec = null,
  byId = null,
}) {
  const directSpec = resolveDirectPartSpec(bodyPartsObj, part);
  const bodySpec = bodyPartsObj?.body || null;
  const isCoreSkin = isSkinActorSlot(part);
  const skinSpec = directSpec || (isCoreSkin ? bodySpec : null);
  const pMaps =
    directSpec &&
    (directSpec.diffuse_map || directSpec.normal_map || directSpec.pbr_map || directSpec.emissive_map)
      ? {
          albedo: directSpec.diffuse_map || null,
          normal: directSpec.normal_map || null,
          sss: directSpec.pbr_map || null,
          emissive: directSpec.emissive_map || null,
        }
      : null;
  const isFaceDecal = Boolean(
    pMaps?.albedo && (part === 'eyes' || part === 'brows' || part === 'lashes' || part === 'mouth')
  );
  const isHair = part === 'hair' || part === 'facial_hair' || (part === 'brows' && !isFaceDecal);
  const isWing = isWingAttachmentSlot(part, directSpec, mpath);
  const skipSkinOverride =
    isGhost || isSel || isWing || part === 'eyes' || part === 'lashes' || isFaceDecal || isHair || part === 'mouth';
  const skinFallback = {
    albedo: (directSpec?.pigment_rgb || bodySpec?.pigment_rgb || defaultSkinAlbedo).slice(0, 3),
    metallic: 0.0,
    roughness: directSpec?.finish_roughness ?? bodySpec?.finish_roughness ?? defaultSkinRoughness,
    elemRatios: hints.elemRatios,
    skinPaths: pMaps || actorSkinPaths || null,
  };
  const useSkinNow = resolveSlotUsesSkinPigment(part, yamlUseSkinPigment, directSpec, null);

  return {
    ...(refId !== undefined ? { refId } : {}),
    ...(editorId !== undefined ? { editorId } : {}),
    ...(isGhost ? { isGhost } : {}),
    meshPath: mpath,
    slotName: part,
    yamlUseSkinPigment,
    yamlClothSim,
    directPartSpec: directSpec,
    directMaps: pMaps,
    actorSkinFallback: skinFallback,
    skipSkinPigmentOverride: skipSkinOverride,
    morphWeights: morphs,
    skinPaths: isGhost
      ? null
      : pMaps || (useSkinNow ? actorSkinPaths : null),
    pos,
    rotDeg,
    scale,
    paletteOffset,
    animEval,
    skeletonDef,
    jiggleMeta:
      part === 'body' && jiggleKey
        ? { key: jiggleKey, morphs, animEval, skel: skeletonDef }
        : null,
    enableBodyJiggle: part === 'body' && !(actorRec && byId ? (actorRec.data?.starting_outfit || []).some((iid) => {
      const ir = byId?.get?.(iid);
      if (!ir || ir.record_type !== 'Item' || ir.deleted || ir.disabled) return false;
      const sl = String(ir.data?.apparel_slot || 'outfit').trim() || 'outfit';
      const isCover = sl === 'upper_body' || sl === 'lower_body' || sl === 'outfit' || sl === 'swimwear' || sl === 'torso' || sl === 'waist_wrap';
      return isCover && (ir.data?.jiggle_enabled === false || Boolean(ir.data?.cloth_sim?.enabled));
    }) : false),
    albedo: isGhost
      ? [0.58, 0.86, 1.0]
      : isSel
        ? [1.0, 0.9, 0.3]
        : (skinSpec?.pigment_rgb ||
            (part === 'eyes'
              ? [1.0, 1.0, 1.0]
              : part === 'lashes'
                ? [0.018, 0.012, 0.016]
                : isHair
                  ? [0.22, 0.16, 0.13]
                  : part === 'mouth'
                    ? [0.52, 0.24, 0.24]
                    : isWing
                      ? [0.72, 0.42, 0.98]
                      : useSkinNow
                        ? skinFallback.albedo
                        : [0.85, 0.85, 0.85])),
    metallic: isWing ? 0.2 : 0.0,
    roughness:
      skinSpec?.finish_roughness ??
      (part === 'eyes'
        ? 0.05
        : part === 'lashes'
          ? 0.45
          : isHair
            ? 0.36
            : part === 'mouth'
              ? 0.32
              : isWing
                ? 0.14
                : useSkinNow
                  ? skinFallback.roughness
                  : 0.5),
    tempK: 309.65,
    flux: isGhost ? 0.52 : isWing ? 0.55 : part === 'eyes' && pMaps?.emissive ? 0.32 : 0.0,
    thinFilm: isGhost ? 0.7 : isWing ? 0.95 : 0.0,
    glint: 0.0,
    isWater: 0.0,
    isWing: isWing ? 1.0 : 0.0,
    isFaceDecal,
    matClass: isFaceDecal ? 0.0 : isHair ? 2.0 : useSkinNow || part === 'mouth' ? 1.0 : 0.0,
    elemRatios: isWing ? [0, 0, 0, 0] : useSkinNow ? hints.elemRatios : [0, 0, 0, 0],
  };
}

export function resolveDrawInstanceVisuals(draw, resolvedParsed, skeletonDef, timeS = 0, paletteOut = null) {
  let modelMatrix = draw.customModelMat || mat4ModelEuler(draw.pos, draw.rotDeg, draw.scale);
  let paletteOffset = draw.paletteOffset !== undefined ? draw.paletteOffset : -1.0;
  let useBodyJiggle = Boolean(draw.enableBodyJiggle && paletteOffset >= 0.0);
  let useHairShaderJiggle = false;
  let attachmentPalette = null;

  if (resolvedParsed?.attachSocket && !draw._isDynamicCloth) {
    useBodyJiggle = false;
    const sockMat = resolveSocketWorldMat(
      draw.animEval || null,
      draw.skeletonDef || skeletonDef || null,
      resolvedParsed.attachSocket
    );
    if (sockMat) {
      modelMatrix = mat4Mul(modelMatrix, sockMat);
    }
    const nj = resolvedParsed.skinJoints?.length || 0;
    if (nj > 0) {
      attachmentPalette = computeAttachmentSubRigPalette(resolvedParsed, timeS, paletteOut);
    } else if (resolvedParsed.physicsMode === 'shader_jiggle' && paletteOffset >= 0.0) {
      useHairShaderJiggle = true;
    }
  } else if (draw._isDynamicCloth) {
    useBodyJiggle = false;
    paletteOffset = -1.0;
  }

  let albedo = draw.albedo;
  let metallic = draw.metallic ?? 0.0;
  let roughness = draw.roughness ?? 0.5;
  let matClass = draw.matClass || 0.0;
  let elemRatios = draw.elemRatios || [0, 0, 0, 0];
  let skinPaths = draw.skinPaths || null;

  if (draw.slotName !== undefined && !draw.skipSkinPigmentOverride) {
    const usesSkin = resolveSlotUsesSkinPigment(
      draw.slotName,
      draw.yamlUseSkinPigment,
      draw.directPartSpec,
      resolvedParsed
    );
    if (usesSkin && draw.actorSkinFallback) {
      albedo = draw.actorSkinFallback.albedo;
      metallic = draw.actorSkinFallback.metallic ?? 0.0;
      roughness = draw.actorSkinFallback.roughness ?? 0.48;
      matClass = 1.0;
      elemRatios = draw.actorSkinFallback.elemRatios || [0, 0, 0, 0];
      skinPaths = draw.directMaps || draw.actorSkinFallback.skinPaths || null;
    } else if (!usesSkin) {
      if (draw.directPartSpec) {
        albedo = draw.directPartSpec.pigment_rgb || draw.albedo;
        metallic = draw.metallic ?? 0.0;
        roughness = draw.directPartSpec.finish_roughness ?? draw.roughness ?? 0.5;
      } else {
        const pbr = resolvedParsed?.materialPbr;
        albedo = Array.isArray(pbr?.baseColorFactor) ? pbr.baseColorFactor.slice(0, 3) : [0.85, 0.85, 0.85];
        metallic = typeof pbr?.metallicFactor === 'number' ? pbr.metallicFactor : 0.0;
        roughness = typeof pbr?.roughnessFactor === 'number' ? pbr.roughnessFactor : 0.5;
      }
      matClass = (draw.slotName === 'hair' || draw.slotName === 'facial_hair') ? 2.0 : 0.0;
      elemRatios = [0, 0, 0, 0];
      skinPaths = draw.directMaps || null;
    }
  } else if (
    (draw.slotName === 'hair' || draw.slotName === 'facial_hair') &&
    !draw.directPartSpec &&
    resolvedParsed?.materialPbr
  ) {
    const pbr = resolvedParsed.materialPbr;
    if (Array.isArray(pbr.baseColorFactor)) albedo = pbr.baseColorFactor.slice(0, 3);
    if (typeof pbr.metallicFactor === 'number') metallic = pbr.metallicFactor;
    if (typeof pbr.roughnessFactor === 'number') roughness = pbr.roughnessFactor;
    matClass = 2.0;
  }

  return {
    modelMatrix,
    paletteOffset,
    useBodyJiggle,
    useHairShaderJiggle,
    attachmentPalette,
    albedo,
    metallic,
    roughness,
    matClass,
    elemRatios,
    skinPaths,
  };
}

function collectStartingOutfitDraws(
  actorRec,
  byId,
  {
    morphs,
    pos = [0, 0, 0],
    rotDeg = [0, 0, 0],
    scale = [1, 1, 1],
    paletteOffset = -1.0,
    animEval = null,
    skeletonDef = null,
    refId = undefined,
    editorId = undefined,
    isGhost = false,
    isSel = false,
  } = {}
) {
  const outBySlot = new Map();
  for (const itemId of actorRec?.data?.starting_outfit || []) {
    const itemRec = byId.get(itemId);
    if (!itemRec || itemRec.record_type !== 'Item' || itemRec.deleted || itemRec.disabled) continue;
    const wpath = itemRec.data?.worn_mesh_path || itemRec.data?.mesh_path || null;
    if (!wpath) continue;
    const slot = String(itemRec.data?.apparel_slot || 'outfit').trim() || 'outfit';
    const itemHints = computePartMaterialHints(itemRec.data?.parts);
    const partsArr = Array.isArray(itemRec.data?.parts)
      ? itemRec.data.parts
      : Object.values(itemRec.data?.parts || {});
    const hasEx = partsArr.some(
      (p) => Number(p?.material_mg?.Ex || 0) > 0 || Number(p?.surface_coat_mg?.Ex || 0) > 0
    );
    const itemClothEnabled = Boolean(itemRec.data?.cloth_sim?.enabled);
    const itemJiggleDisabled = itemRec.data?.jiggle_enabled === false || itemClothEnabled;
    outBySlot.set(slot, {
      ...(refId !== undefined ? { refId } : {}),
      ...(editorId !== undefined ? { editorId } : {}),
      slotName: slot,
      skipSkinPigmentOverride: true,
      meshPath: wpath,
      morphWeights: morphs,
      skinPaths: isGhost ? null : itemHints.skinPaths,
      pos,
      rotDeg,
      scale,
      paletteOffset,
      animEval,
      skeletonDef,
      yamlClothSim: itemRec.data?.cloth_sim || null,
      enableBodyJiggle: !itemJiggleDisabled && (
        slot === 'upper_body' || slot === 'lower_body' || slot === 'outfit' || slot === 'swimwear' || slot === 'torso' || slot === 'waist_wrap'
      ),
      albedo: isGhost
        ? [0.58, 0.86, 1.0]
        : isSel
          ? [1.0, 0.9, 0.3]
          : itemHints.pigment || [0.68, 0.62, 0.72],
      metallic: itemHints.metallic ?? 0.0,
      roughness: itemHints.finishRoughness ?? 0.38,
      tempK: 309.65,
      flux: isGhost ? 0.52 : 0.0,
      thinFilm: isGhost ? 0.7 : itemHints.thinFilm ?? (hasEx ? 0.85 : 0.0),
      glint: 0.15,
      isWater: 0.0,
      isWing: 0.0,
      isFaceDecal: false,
      isApparel: true,
      ...(isGhost ? { isGhost: true } : {}),
      matClass: 0.0,
      elemRatios: itemHints.elemRatios[2] > 0 ? itemHints.elemRatios : [0.0, 0.0, 1.0, 0.0],
    });
  }
  return [...outBySlot.values()];
}

function resolvePostureClipName(posture) {
  switch (String(posture || 'standing')) {
    case 'sitting_poolside':
      return 'sit_idle';
    case 'sitting_lounge':
      return 'sit_idle';
    case 'grooving':
      return 'groove_dance';
    case 'warming_hands':
      return 'warm_hands';
    case 'swimming':
      return 'paddle_tread';
    case 'sneaking':
      return 'prowl_idle';
    default:
      return 'idle_breathe';
  }
}

function resolveAnimRecordTracks(animRec, animTracksCache) {
  if (!animRec) return null;
  if (animRec.data?.tracks && Object.keys(animRec.data.tracks).length > 0) return animRec.data.tracks;
  const cached = animTracksCache?.[animRec.editor_id];
  if (cached && Object.keys(cached).length > 0) return cached;
  return null;
}

function evaluateActorPosturePalette(
  catalog,
  records,
  actorRec,
  ref = null,
  outPalette = null,
  { animTracksCache = null, clipEditorId = '', timeS = 0, onNeedAnimTracks = null, overrideMorphs = null } = {}
) {
  const skelPath = actorRec?.data?.skeleton_path;
  const baseSkel = (skelPath && catalog?.skeletons?.[skelPath]) || catalog?.skeleton;
  if (!baseSkel?.bones?.length) return null;
  const morphs = overrideMorphs ?? resolveActorEffectiveMorphs(actorRec, ref);
  const skel = morphSkeletonDef(baseSkel, morphs);
  if (clipEditorId === '__tpose__') {
    const animEval = evaluateAnimationPalette(skel, {}, 0, outPalette);
    return animEval ? { animEval, posture: 'tpose', skel } : null;
  }
  const posture = ref?.posture || actorRec?.data?.mind?.default_posture || 'standing';
  const clipName = resolvePostureClipName(posture);
  const animRec =
    (clipEditorId && records.find((r) => r.record_type === 'Animation' && r.editor_id === clipEditorId)) ||
    records.find((r) => r.record_type === 'Animation' && r.data?.clip_name === clipName) ||
    records.find((r) => r.record_type === 'Animation' && r.data?.clip_name === 'idle_breathe') ||
    null;
  if (!animRec) return null;
  const tracks = resolveAnimRecordTracks(animRec, animTracksCache);
  if (!tracks) {
    onNeedAnimTracks?.(animRec.editor_id);
    return null;
  }
  const dur = Math.max(0.05, Number(animRec.data?.duration_s) || 1.0);
  const evalT = timeS > 0 ? (animRec.data?.looping !== false ? timeS % dur : Math.min(dur, timeS)) : 0;
  const animEval = evaluateAnimationPalette(skel, tracks, evalT, outPalette);
  return animEval ? { animEval, posture, skel } : null;
}

function pushNeutralMannequinDraws(draws, { morphs = null, paletteOffset = -1.0, skeletonDef = null } = {}) {
  const parts = [
    ['body', 'meshes/actors/humanoid/body_base.glb', [0.54, 0.56, 0.60], 0.56, 1.0],
    ['head', 'meshes/actors/humanoid/heads/head_default.glb', [0.54, 0.56, 0.60], 0.56, 1.0],
    ['eyes', 'meshes/actors/humanoid/eyes/eyes_default.glb', [0.82, 0.84, 0.88], 0.12, 0.0],
  ];
  for (const [, meshPath, albedo, roughness, matClass] of parts) {
    draws.push({
      meshPath,
      morphWeights: morphs,
      skinPaths: null,
      pos: [0, 0, 0],
      rotDeg: [0, 0, 0],
      scale: [1, 1, 1],
      paletteOffset,
      skeletonDef,
      albedo,
      metallic: 0.0,
      roughness,
      tempK: 298.15,
      flux: 0.0,
      thinFilm: 0.0,
      glint: 0.0,
      isWater: 0.0,
      isWing: 0.0,
      isFaceDecal: false,
      matClass,
      elemRatios: [0, 0, 0, 0],
    });
  }
}

export function computeCellCeilingCutaway({
  previewMode = 'cell',
  eye = null,
  camPitch = 0,
  camDist = 0,
  cellData = null,
  activePlane = 0,
  hideAbovePlane = false,
} = {}) {
  const defaultXz = [-1e6, 1e6, -1e6, 1e6];
  if (previewMode !== 'cell' || !eye) {
    return { hideCeiling: false, ceilingClipY: null, cutawayXz: defaultXz };
  }
  if (hideAbovePlane) {
    return {
      hideCeiling: true,
      ceilingClipY: ((Number(activePlane) || 0) + 1) * 3.0,
      cutawayXz: defaultXz,
    };
  }
  const bounds = cellData?.bounds_m || [14.0, 6.0, 14.0];
  const halfX = (Number(bounds[0]) || 14.0) * 0.5;
  const boundsY = Number(bounds[1]) || 6.0;
  const halfZ = (Number(bounds[2]) || 14.0) * 0.5;
  const eaveY = Math.min(boundsY * 0.73, 4.38);
  const outsideHoriz = Math.abs(eye[0]) > halfX - 0.1 || Math.abs(eye[2]) > halfZ - 0.1;
  const hideCeiling =
    eye[1] >= eaveY ||
    (camPitch >= 0.55 && camDist >= 6.5) ||
    (outsideHoriz && eye[1] >= 2.0);
  const cutawayXz = [...defaultXz];
  if (cellData?.interior !== false) {
    const wallInset = 0.62;
    if (eye[0] < -halfX + 0.35) cutawayXz[0] = -halfX + wallInset;
    if (eye[0] > halfX - 0.35) cutawayXz[1] = halfX - wallInset;
    if (eye[2] < -halfZ + 0.35) cutawayXz[2] = -halfZ + wallInset;
    if (eye[2] > halfZ - 0.35) cutawayXz[3] = halfZ - wallInset;
  }
  return { hideCeiling, ceilingClipY: hideCeiling ? eaveY : null, cutawayXz };
}

export function collectPreviewDraws(state, animTimeOverride = null) {
  const {
    catalog,
    previewMode,
    activeCellId,
    selectedObjectId,
    selectedRefId,
    liveRefTransform,
    pendingCellRefEdits,
    hideAbovePlane = false,
    hideCeiling = false,
    activePlane = 0,
  } = state;
  const defaultGrade = {
    exposure: 1.0,
    bloomIntensity: 0.42,
    bloomThreshold: 0.95,
    fogDensity: 0.014,
    accentRgb: [0.66, 0.33, 0.97],
    contrast: 1.06,
  };
  if (!catalog) return { draws: [], lights: [], selectedRef: null, effectiveRefs: [], recordsById: new Map(), dialTop: [0.022, 0.026, 0.044], dialBottom: [0.010, 0.014, 0.024], grade: defaultGrade };

  const records = catalog.records || [];
  const rules = catalog.light_placer_rules || [];
  const byId = new Map(records.map((r) => [r.editor_id, r]));
  const draws = [];
  const lights = [];

  const cell = byId.get(activeCellId) || records.find((r) => r.record_type === 'Cell') || null;
  const effectiveRefsRaw = cell ? resolveEffectiveRefs(cell, liveRefTransform, pendingCellRefEdits) : [];
  const findMatchingActorRef = (actorRec) => {
    if (!actorRec?.editor_id) return null;
    if (selectedRefId) {
      const exact = effectiveRefsRaw.find((r) => r.ref_id === selectedRefId && r.base === actorRec.editor_id);
      if (exact) return exact;
    }
    return effectiveRefsRaw.find((r) => r.base === actorRec.editor_id) || null;
  };

  if (previewMode === 'object' && selectedObjectId) {
    const rec = byId.get(selectedObjectId);
    let isolatedActorPaletteFloats = null;
    if (
      rec?.record_type === 'Item' ||
      rec?.record_type === 'Object' ||
      rec?.record_type === 'Prefab' ||
      rec?.record_type === 'Monster'
    ) {
      const hints = computePartMaterialHints(rec.data?.parts);
      const wornPath = rec.record_type === 'Item' ? rec.data?.worn_mesh_path || null : null;
      const worldPath = rec.data?.mesh_path || null;
      const ip = state.itemPreview?.editorId === rec.editor_id ? state.itemPreview : null;
      const isApparelItem = rec.record_type === 'Item' && Boolean(wornPath || rec.data?.apparel_slot);
      const useWorn = Boolean(wornPath) && (ip?.viewMode !== 'world' || !worldPath);

      if (useWorn) {
        const manMorphs = ip?.female ? { female: 1.0 } : null;
        const manSkel = morphSkeletonDef(catalog?.skeleton || null, manMorphs);
        const idleRec = records.find((r) => r.record_type === 'Animation' && r.data?.clip_name === 'idle_breathe') || null;
        const idleTracks = resolveAnimRecordTracks(idleRec, state.animTracksCache);
        if (idleRec && !idleTracks) state.onNeedAnimTracks?.(idleRec.editor_id);
        const animEval =
          manSkel && idleTracks ? evaluateAnimationPalette(manSkel, idleTracks, 0, state.paletteScratch || null) : null;
        isolatedActorPaletteFloats = animEval?.paletteFloats || null;
        const palOff = animEval ? 0.0 : -1.0;

        if (ip?.showMannequin !== false) {
          pushNeutralMannequinDraws(draws, {
            morphs: manMorphs,
            paletteOffset: palOff,
            skeletonDef: manSkel || catalog?.skeleton || null,
          });
        }
        draws.push({
          editorId: rec.editor_id,
          slotName: String(rec.data?.apparel_slot || 'outfit').trim() || 'outfit',
          meshPath: wornPath,
          morphWeights: manMorphs,
          skinPaths: hints.skinPaths,
          pos: [0, 0, 0],
          rotDeg: [0, 0, 0],
          scale: [1, 1, 1],
          paletteOffset: palOff,
          animEval,
          yamlClothSim: rec.data?.cloth_sim || null,
          skeletonDef: manSkel || catalog?.skeleton || null,
          albedo: hints.pigment || [0.72, 0.70, 0.74],
          metallic: hints.metallic ?? 0.0,
          roughness: hints.finishRoughness ?? 0.42,
          tempK: 309.65,
          flux: 0.0,
          thinFilm: hints.thinFilm ?? 0.0,
          glint: 0.15,
          isWater: 0.0,
          isWing: 0.0,
          isFaceDecal: false,
          isApparel: true,
          matClass: 0.0,
          elemRatios: hints.elemRatios[2] > 0 ? hints.elemRatios : [0, 0, 1, 0],
        });
      } else {
        draws.push({
          meshPath: worldPath || wornPath || null,
          skinPaths: hints.skinPaths,
          pos: [0, 0, 0],
          rotDeg: [0, 0, 0],
          scale: [1, 1, 1],
          albedo: hints.pigment || [0.65, 0.63, 0.60],
          metallic: hints.metallic ?? (rec.data?.item_class === 'Weapon' ? 0.8 : 0.08),
          roughness: hints.finishRoughness ?? 0.4,
          tempK: 294.15,
          flux: 0.25,
          thinFilm: hints.thinFilm ?? 0.0,
          isWater: 0.0,
          isWing: 0.0,
          isApparel: Boolean(isApparelItem && !worldPath),
          matClass: 0.0,
          elemRatios: hints.elemRatios,
        });
      }
      if (rec.record_type === 'Object' && rec.data?.light) {
        const lightRecord = byId.get(rec.data.light);
        if (lightRecord?.record_type === 'Light') {
          const emitPos = lightRecord.data?.emit_offset || [0, 0, 0];
          lights.push(resolveLightRecord(lightRecord, emitPos, [0, 0, 0]));
          draws.push({
            meshPath: null,
            pos: emitPos,
            rotDeg: [0, 0, 0],
            scale: [0.14, 0.14, 0.14],
            albedo: [1.0, 0.88, 0.35],
            metallic: 0.0,
            roughness: 0.2,
            tempK: Math.max(1400, lightRecord.data?.heat_temp_k || 1400),
            flux: 1.5,
            thinFilm: 0.0,
            isWater: 0.0,
            isWing: 0.0,
            matClass: 0.0,
          });
        }
      }
      if (rec.record_type === 'Object' || rec.record_type === 'Item') {
        for (const att of rec.data?.lights || []) {
          if (att.enabled === false) continue;
          const lrec = byId.get(att.base || att.light);
          if (lrec?.record_type === 'Light') {
            const emitPos = att.offset_m || lrec.data?.emit_offset || [0, 0, 0];
            lights.push(resolveLightRecord(lrec, emitPos, [0, 0, 0]));
            draws.push({
              meshPath: null,
              pos: emitPos,
              rotDeg: [0, 0, 0],
              scale: [0.14, 0.14, 0.14],
              albedo: [1.0, 0.88, 0.35],
              metallic: 0.0,
              roughness: 0.2,
              tempK: Math.max(1400, lrec.data?.heat_temp_k || 1400),
              flux: 1.5,
              thinFilm: 0.0,
              isWater: 0.0,
              isWing: 0.0,
              matClass: 0.0,
            });
          }
        }
      }
    } else if (rec?.record_type === 'Actor') {
      const matchingRef = findMatchingActorRef(rec);
      const ap = state.actorPreview?.editorId === rec.editor_id ? state.actorPreview : null;
      const baseMorphs = resolveActorEffectiveMorphs(rec, matchingRef);
      const morphs = ap?.morphs ? { ...(baseMorphs || {}), ...ap.morphs } : baseMorphs;
      const fem = Math.max(0, Math.min(1, Number(morphs?.female || 0)));
      const baseH = 1.803 - 0.101 * fem;
      const overrideSc =
        ap?.actorScale != null
          ? Number(ap.actorScale)
          : ap?.heightM != null
            ? Number(ap.heightM) / baseH
            : null;
      const actorScale = resolveActorVisualScale(rec, morphs, overrideSc, 1.0);
      const actorAnimT = animTimeOverride != null ? animTimeOverride : Number(ap?.timeS || 0);
      const postureEval = evaluateActorPosturePalette(catalog, records, rec, matchingRef, state.paletteScratch || null, {
        animTracksCache: state.animTracksCache,
        clipEditorId: ap?.clipId || '',
        timeS: actorAnimT,
        onNeedAnimTracks: state.onNeedAnimTracks,
        overrideMorphs: morphs,
      });
      isolatedActorPaletteFloats = postureEval?.animEval?.paletteFloats || null;
      const actorPaletteOffset = postureEval ? 0.0 : -1.0;
      const actorSkinPaths = resolveActorSkinPaths(rec);
      const bodyPartsObj = rec.data?.body_parts && !Array.isArray(rec.data.body_parts) ? rec.data.body_parts : {};
      const hints = computePartMaterialHints(rec.data?.body_parts, actorSkinPaths || {});
      const hiddenSlots = computeHiddenBodySlots(rec, byId);
      for (const [part, rawEntry] of Object.entries(rec.data?.body_meshes || {})) {
        if (hiddenSlots.has(part)) continue;
        const { path: mpath, useSkinPigment, clothSim } = parseBodyMeshEntry(rawEntry);
        if (!mpath) continue;
        draws.push(
          buildActorBodyMeshDraw({
            part,
            mpath,
            yamlUseSkinPigment: useSkinPigment,
            yamlClothSim: clothSim,
            bodyPartsObj,
            actorSkinPaths,
            hints,
            morphs,
            scale: actorScale,
            paletteOffset: actorPaletteOffset,
            animEval: postureEval?.animEval || null,
            skeletonDef: postureEval?.skel || catalog?.skeleton || null,
            jiggleKey: `iso::${rec.editor_id}`,
            actorRec: rec,
            byId,
          })
        );
      }
      draws.push(
        ...collectStartingOutfitDraws(rec, byId, {
          morphs,
          scale: actorScale,
          paletteOffset: actorPaletteOffset,
          animEval: postureEval?.animEval || null,
          skeletonDef: postureEval?.skel || catalog?.skeleton || null,
        })
      );
    } else if (rec?.record_type === 'Animation') {
      const ae = state.animEditor || {};
      const actorRec =
        ae.previewActor === '__mannequin__'
          ? null
          : (ae.previewActor && byId.get(ae.previewActor)) ||
            records.find((r) => r.record_type === 'Actor' && Object.keys(r.data?.body_meshes || {}).length > 0) ||
            records.find((r) => r.record_type === 'Actor') ||
            null;
      const activeTracks =
        (ae.editorId === rec.editor_id && ae.tracks && Object.keys(ae.tracks).length > 0 ? ae.tracks : null) ||
        resolveAnimRecordTracks(rec, state.animTracksCache) ||
        {};
      if (Object.keys(activeTracks).length === 0) {
        state.onNeedAnimTracks?.(rec.editor_id);
      }
      const baseAnimSkel =
        (actorRec?.data?.skeleton_path && catalog?.skeletons?.[actorRec.data.skeleton_path]) ||
        catalog.skeleton;
      const animActorMorphs = actorRec
        ? resolveActorEffectiveMorphs(actorRec, findMatchingActorRef(actorRec))
        : null;
      const animSkel = morphSkeletonDef(baseAnimSkel, animActorMorphs);
      const evalT = animTimeOverride != null ? animTimeOverride : Number(ae.timeS || 0);
      const animEval = evaluateAnimationPalette(animSkel, activeTracks, evalT, state.paletteScratch || null);
      const paletteOffset = animEval ? 0.0 : -1.0;

      if (actorRec) {
        const actorSkinPaths = resolveActorSkinPaths(actorRec);
        const bodyPartsObj =
          actorRec.data?.body_parts && !Array.isArray(actorRec.data.body_parts)
            ? actorRec.data.body_parts
            : {};
        const hints = computePartMaterialHints(actorRec.data?.body_parts, actorSkinPaths || {});
        const matchingRef = findMatchingActorRef(actorRec);
        const morphs = resolveActorEffectiveMorphs(actorRec, matchingRef);
        const actorScale = resolveActorVisualScale(actorRec, morphs, null, 1.0);
        const hiddenSlots = computeHiddenBodySlots(actorRec, byId);
        for (const [part, rawEntry] of Object.entries(actorRec.data?.body_meshes || {})) {
          if (hiddenSlots.has(part)) continue;
          const { path: mpath, useSkinPigment, clothSim } = parseBodyMeshEntry(rawEntry);
          if (!mpath) continue;
          draws.push(
            buildActorBodyMeshDraw({
              part,
              mpath,
              yamlUseSkinPigment: useSkinPigment,
              yamlClothSim: clothSim,
              bodyPartsObj,
              actorSkinPaths,
              hints,
              morphs,
              scale: actorScale,
              paletteOffset,
              animEval: animEval || null,
              skeletonDef: animSkel || catalog?.skeleton || null,
              jiggleKey: `anim::${actorRec.editor_id}`,
              actorRec,
              byId,
            })
          );
        }
        draws.push(
          ...collectStartingOutfitDraws(actorRec, byId, {
            morphs,
            scale: actorScale,
            paletteOffset,
            animEval: animEval || null,
            skeletonDef: animSkel || catalog?.skeleton || null,
          })
        );
      } else {
        pushNeutralMannequinDraws(draws, {
          morphs: null,
          paletteOffset,
          skeletonDef: animSkel || catalog?.skeleton || null,
        });
      }

      const previewWeapId =
        (ae.editorId === rec.editor_id ? ae.previewWeapon : null) ?? rec.data?.preview_weapon ?? null;
      const weapRec = previewWeapId ? byId.get(previewWeapId) : null;
      if (weapRec?.data?.mesh_path && animEval) {
        const clipName = String((ae.editorId === rec.editor_id ? ae.clipName : null) || rec.data?.clip_name || '');
        let pickupAct =
          (weapRec.data?.activators || [])
            .map((attachment) => {
              const activator = byId.get(attachment.activator);
              const definition = activator?.record_type === 'Activator' ? activator.data || {} : {};
              return {
                ...definition,
                ...attachment,
                kind: attachment.kind ?? attachment.activator_kind ?? definition.activator_kind,
                equip_slot: attachment.equip_slot ?? definition.equip_slot,
                weapon_class: attachment.weapon_class ?? definition.weapon_class,
                grip_euler_deg: attachment.grip_euler_deg ?? definition.grip_euler_deg,
                attach_offset: attachment.attach_offset ?? definition.attach_offset,
                attach_euler_deg: attachment.attach_euler_deg ?? definition.attach_euler_deg,
              };
            })
            .find((a) => a.kind === 'pickup') || null;
        if (!pickupAct) {
          const equipScript = (weapRec.data?.scripts || []).find(
            (sc) => sc?.id === 'sanctuary:equip_weapon',
          );
          pickupAct = equipScript?.params ? { ...equipScript.params } : {};
        }
        const isShield = pickupAct.weapon_class === 'shield';
        const useLeftHand =
          clipName.includes('_lh_') ||
          pickupAct.weapon_class === 'bow' ||
          isShield ||
          pickupAct.equip_slot === 'left_hand';
        const sockName = isShield ? 'left_shield' : useLeftHand ? 'left_hand' : 'right_hand';
        let mountMat = resolveSocketWorldMat(animEval, animSkel, sockName);
        if (!mountMat) {
          const handIdx = isShield
            ? (resolveBoneIdx(animEval.nameToIdx, animSkel?.retarget_aliases, 'ShieldNode.L') ??
               resolveBoneIdx(animEval.nameToIdx, animSkel?.retarget_aliases, 'Forearm.L') ??
               resolveBoneIdx(animEval.nameToIdx, animSkel?.retarget_aliases, 'Hand.L'))
            : (resolveBoneIdx(animEval.nameToIdx, animSkel?.retarget_aliases, useLeftHand ? 'EquipNode.L' : 'EquipNode.R') ??
               resolveBoneIdx(animEval.nameToIdx, animSkel?.retarget_aliases, useLeftHand ? 'WeaponHand.L' : 'WeaponHand.R'));
          if (handIdx !== undefined) mountMat = animEval.worldMats[handIdx];
        }
        if (mountMat) {
          const defaultArmOff = isShield
            ? [0.055, -0.13, 0.0]
            : [0, 0, 0];
          const gOff = pickupAct.offset || [0, -0.22, 0];
          const gDeg = pickupAct.grip_euler_deg || [90, 0, 0];
          const aOff = pickupAct.attach_offset || defaultArmOff;
          const aDeg = pickupAct.attach_euler_deg || [0, 0, 0];
          const rotDeg =
            useLeftHand && pickupAct.weapon_class !== 'bow' && !isShield
              ? [gDeg[0], -gDeg[1], -gDeg[2]]
              : gDeg;
          const attachM = mat4FromQuatPos(quatFromEulerXyzDeg(aDeg), aOff);
          const rotM = mat4FromQuatPos(quatFromEulerXyzDeg(rotDeg), [0, 0, 0]);
          const negOffM = mat4FromQuatPos([0, 0, 0, 1], [-gOff[0], -gOff[1], -gOff[2]]);
          const gripM = mat4Mul(attachM, mat4Mul(rotM, negOffM));
          const customModelMat = mat4Mul(mountMat, gripM);
          const whints = computePartMaterialHints(weapRec.data?.parts);
          draws.push({
            meshPath: weapRec.data.mesh_path,
            skinPaths: whints.skinPaths,
            pos: [0, 0, 0],
            rotDeg: [0, 0, 0],
            scale: [1, 1, 1],
            customModelMat,
            albedo: whints.pigment || [0.68, 0.66, 0.64],
            metallic: 0.85,
            roughness: whints.finishRoughness ?? 0.35,
            tempK: 294.15,
            flux: 0.15,
            thinFilm: 0.0,
            isWater: 0.0,
            isWing: 0.0,
            matClass: 0.0,
            elemRatios: whints.elemRatios,
          });
        }
      }

      lights.push({
        position: [2.0, 2.5, 2.6],
        direction: [0, -1, 0],
        colorLinear: [1.0, 0.95, 0.90],
        lumenFade: 20,
        radiusM: 12,
        sourceRadiusM: 0.2,
        isSpot: false,
        innerCos: -1,
        outerCos: -1,
        outerDeg: 180,
      });
      return {
        draws,
        lights,
        selectedRef: null,
        effectiveRefs: [],
        recordsById: byId,
        dialTop: [0.025, 0.024, 0.038],
        dialBottom: [0.012, 0.010, 0.018],
        grade: defaultGrade,
        animPaletteFloats: animEval?.paletteFloats || null,
      };
    } else if (rec?.record_type === 'Light') {
      const emitPos = state.liveEmitOffset || rec.data?.emit_offset || [0, 0, 0];
      if (rec.data?.mesh_path) {
        const hints = computePartMaterialHints(rec.data?.parts);
        draws.push({
          meshPath: rec.data.mesh_path,
          skinPaths: hints.skinPaths,
          pos: [0, 0, 0],
          rotDeg: [0, 0, 0],
          scale: [1, 1, 1],
          albedo: hints.pigment || [0.36, 0.34, 0.32],
          metallic: 0.72,
          roughness: hints.finishRoughness ?? 0.42,
          tempK: rec.data?.heat_temp_k || 294.15,
          flux: 0.25,
          thinFilm: 0.0,
          isWater: 0.0,
          isWing: 0.0,
          matClass: 0.0,
          elemRatios: hints.elemRatios,
        });
      }
      draws.push({
        meshPath: null,
        pos: emitPos,
        rotDeg: [0, 0, 0],
        scale: [0.14, 0.14, 0.14],
        albedo: [1.0, 0.88, 0.35],
        metallic: 0.0,
        roughness: 0.2,
        tempK: Math.max(1400, rec.data?.heat_temp_k || 1400),
        flux: 1.5,
        thinFilm: 0.0,
        isWater: 0.0,
        isWing: 0.0,
        matClass: 0.0,
      });
      lights.push(resolveLightRecord(rec, emitPos, [0, 0, 0]));
    }
    if (lights.length === 0 || rec?.record_type === 'Light') {
      lights.push({
        position: [2.2, 2.6, 2.4],
        direction: [0, -1, 0],
        colorLinear: [1.0, 0.94, 0.88],
        lumenFade: rec?.record_type === 'Light' ? 6.0 : 18,
        radiusM: 12,
        sourceRadiusM: 0.2,
        isSpot: false,
        innerCos: -1,
        outerCos: -1,
        outerDeg: 180,
      });
    }
    return {
      draws,
      lights,
      selectedRef: null,
      effectiveRefs: [],
      recordsById: byId,
      dialTop: [0.025, 0.022, 0.035],
      dialBottom: [0.01, 0.008, 0.014],
      grade: defaultGrade,
      animPaletteFloats: isolatedActorPaletteFloats,
    };
  }

  if (!cell) {
    return {
      draws,
      lights,
      selectedRef: null,
      effectiveRefs: [],
      recordsById: byId,
      dialTop: [0.022, 0.026, 0.044],
      dialBottom: [0.010, 0.014, 0.024],
      grade: defaultGrade,
    };
  }

  const gradeRec = cell.data?.location_grade ? byId.get(cell.data.location_grade) : null;
  const rawDialTop = gradeRec?.data?.interior_top_lux || [0.022, 0.026, 0.044];
  const rawDialBot = gradeRec?.data?.interior_bottom_lux || [0.010, 0.014, 0.024];
  const clockLight = evaluateClockLighting(
    state.worldClockPhase ?? 'day',
    rawDialTop,
    rawDialBot,
    gradeRec?.data?.exposure ?? defaultGrade.exposure
  );
  const dialTop = clockLight.dialTop;
  const dialBottom = clockLight.dialBottom;
  const grade = {
    exposure: clockLight.exposure,
    bloomIntensity: gradeRec?.data?.bloom_intensity ?? defaultGrade.bloomIntensity,
    bloomThreshold: gradeRec?.data?.bloom_threshold ?? defaultGrade.bloomThreshold,
    fogDensity: gradeRec?.data?.fog_density ?? defaultGrade.fogDensity,
    accentRgb: gradeRec?.data?.accent_rgb || defaultGrade.accentRgb,
    contrast: gradeRec?.data?.contrast ?? defaultGrade.contrast,
  };

  if (cell.data?.water_pool) {
    const wp = cell.data.water_pool;
    draws.push({
      meshPath: null,
      pos: [wp.center[0], -0.04, wp.center[2]],
      rotDeg: [0, 0, 0],
      scale: [wp.size[0], 0.08, wp.size[2]],
      albedo: [0.14, 0.28, 0.42],
      metallic: 0.0,
      roughness: 0.05,
      tempK: wp.temp_k,
      flux: 0.25,
      thinFilm: 0.2,
      isWater: 1.0,
      isWing: 0.0,
      matClass: 0.0,
      elemRatios: [0.0, 0.0, 0.0, 1.0],
    });
  }

  const effectiveRefsFiltered = hideAbovePlane
    ? effectiveRefsRaw.filter(
        (ref) => (Number(ref.position?.[1]) || 0) <= (Number(activePlane) || 0) * 3.0
      )
    : effectiveRefsRaw;
  const effectiveRefs = hideCeiling
    ? effectiveRefsFiltered.filter(
        (ref) => !(ref.is_roof || byId.get(ref.base)?.data?.building_role === 'roof')
      )
    : effectiveRefsFiltered;
  const selectedRef = effectiveRefs.find((r) => r.ref_id === selectedRefId && !r.disabled) || null;
  const cellPaletteChunks = [];
  const nowMs = state.nowMs ?? (typeof performance !== 'undefined' ? performance.now() : 0);

  const emitRefDraws = (ref, isSel, isGhost = false) => {
    const base = byId.get(ref.base);
    if (!base) return;
    const pos = ref.position || [0, 0, 0];
    const rotDeg = ref.rotation_deg || [0, 0, 0];
    const popStartedAt = !isGhost ? state.popTweens?.[ref.ref_id] : null;
    const popMult = popStartedAt != null ? computePopScaleFactor(nowMs - popStartedAt) : 1.0;
    const sc = (ref.scale ?? 1.0) * popMult;

    if (base.record_type === 'Light') {
      const off = base.data?.emit_offset || [0, 0, 0];
      const yaw = ((rotDeg[1] || 0) * Math.PI) / 180;
      const sy = Math.sin(yaw);
      const cy = Math.cos(yaw);
      const ox = off[0] * cy + off[2] * sy;
      const oz = -off[0] * sy + off[2] * cy;
      const emitWorldPos = [pos[0] + ox * sc, pos[1] + off[1] * sc, pos[2] + oz * sc];
      if (!isGhost) {
        lights.push(resolveLightRecord(base, emitWorldPos, rotDeg));
      }

      if (base.data?.mesh_path) {
        const hints = computePartMaterialHints(base.data?.parts);
        const effTemp = ref.initial_temp_k ?? base.data?.heat_temp_k ?? 294.15;
        draws.push({
          refId: ref.ref_id,
          editorId: ref.base,
          meshPath: base.data.mesh_path,
          skinPaths: hints.skinPaths,
          pos,
          rotDeg,
          scale: [sc, sc, sc],
          albedo: isGhost ? [0.55, 0.85, 1.0] : isSel ? [1.0, 0.85, 0.25] : hints.pigment || [0.36, 0.34, 0.32],
          metallic: 0.72,
          roughness: hints.finishRoughness ?? 0.42,
          tempK: effTemp,
          flux: isGhost ? 0.55 : isSel ? 0.6 : 0.15,
          thinFilm: isGhost ? 0.6 : 0.0,
          isWater: 0.0,
          isWing: 0.0,
          isGhost,
          matClass: 0.0,
          elemRatios: hints.elemRatios,
        });
      } else {
        draws.push({
          refId: ref.ref_id,
          editorId: ref.base,
          meshPath: null,
          pos: emitWorldPos,
          rotDeg,
          scale: [0.18 * sc, 0.18 * sc, 0.18 * sc],
          albedo: isGhost ? [0.55, 0.85, 1.0] : isSel ? [1.0, 0.9, 0.25] : [0.95, 0.85, 0.55],
          metallic: 0.0,
          roughness: 0.2,
          tempK: Math.max(1450, base.data?.heat_temp_k || 1450),
          flux: 0.9,
          thinFilm: 0.0,
          isWater: 0.0,
          isWing: 0.0,
          isGhost,
          matClass: 0.0,
        });
      }
    } else if (base.record_type === 'Actor') {
      let actorPaletteOffset = -1.0;
      let actorPos = pos;
      const morphs = { ...(base.data?.body_morphs || {}), ...(ref.body_morphs || {}) };
      const actorScale = resolveActorVisualScale(base, morphs, null, sc);
      const effSc = actorScale[1];
      const postureSlotScratch =
        state.cellPalettePool && cellPaletteChunks.length < state.cellPalettePool.length
          ? state.cellPalettePool[cellPaletteChunks.length]
          : null;
      const postureEval = evaluateActorPosturePalette(catalog, records, base, ref, postureSlotScratch, {
        animTracksCache: state.animTracksCache,
        onNeedAnimTracks: state.onNeedAnimTracks,
      });
      if (postureEval && cellPaletteChunks.length < 24) {
        const slotIdx = cellPaletteChunks.length;
        const { animEval, posture } = postureEval;
        if (!isGhost && String(posture).startsWith('sitting')) {
          const seatY = posture === 'sitting_lounge' ? 0.49 : 0.19;
          const pelvIdx = resolveBoneIdx(animEval.nameToIdx, postureEval.skel?.retarget_aliases, 'Pelvis');
          if (pelvIdx !== undefined && animEval.worldMats?.[pelvIdx]) {
            const targetPelvisActorY = (seatY - pos[1]) / Math.max(0.05, effSc) + 0.085;
            const currentPelvisActorY = animEval.worldMats[pelvIdx][13];
            const deltaWorldY = (targetPelvisActorY - currentPelvisActorY) * effSc;
            if (Number.isFinite(deltaWorldY)) {
              actorPos = [pos[0], pos[1] + deltaWorldY, pos[2]];
            }
          }
        }
        cellPaletteChunks.push(animEval.paletteFloats);
        actorPaletteOffset = slotIdx * 128;
      }
      const actorSkinPaths = resolveActorSkinPaths(base);
      const bodyPartsObj = base.data?.body_parts && !Array.isArray(base.data.body_parts) ? base.data.body_parts : {};
      const hints = computePartMaterialHints(base.data?.body_parts, actorSkinPaths || {});
      const hiddenSlots = computeHiddenBodySlots(base, byId);
      for (const [part, rawEntry] of Object.entries(base.data?.body_meshes || {})) {
        if (hiddenSlots.has(part)) continue;
        const { path: mpath, useSkinPigment, clothSim } = parseBodyMeshEntry(rawEntry);
        if (!mpath) continue;
        draws.push(
          buildActorBodyMeshDraw({
            part,
            mpath,
            yamlUseSkinPigment: useSkinPigment,
            yamlClothSim: clothSim,
            bodyPartsObj,
            actorSkinPaths,
            hints,
            morphs,
            pos: actorPos,
            rotDeg,
            scale: actorScale,
            paletteOffset: actorPaletteOffset,
            animEval: postureEval?.animEval || null,
            skeletonDef: postureEval?.skel || catalog?.skeleton || null,
            jiggleKey: `cell::${ref.ref_id}`,
            refId: ref.ref_id,
            editorId: ref.base,
            isGhost,
            isSel,
            defaultSkinAlbedo: [0.94, 0.84, 0.78],
            defaultSkinRoughness: 0.5,
            actorRec: base,
            byId,
          })
        );
      }
      draws.push(
        ...collectStartingOutfitDraws(base, byId, {
          morphs,
          pos: actorPos,
          rotDeg,
          scale: actorScale,
          paletteOffset: actorPaletteOffset,
          animEval: postureEval?.animEval || null,
          skeletonDef: postureEval?.skel || catalog?.skeleton || null,
          refId: ref.ref_id,
          editorId: ref.base,
          isGhost,
          isSel,
        })
      );
    } else if (
      base.record_type === 'Item' ||
      base.record_type === 'Object' ||
      base.record_type === 'Prefab' ||
      base.record_type === 'Monster'
    ) {
      const isItem = base.record_type === 'Item';
      const isMonster = base.record_type === 'Monster';
      const hints = computePartMaterialHints(base.data?.parts);
      draws.push({
        refId: ref.ref_id,
        editorId: ref.base,
        meshPath: base.data?.mesh_path || null,
        skinPaths: isGhost ? null : hints.skinPaths,
        pos,
        rotDeg,
        scale: [sc, sc, sc],
        albedo: isGhost
          ? [0.55, 0.85, 1.0]
          : isSel
            ? [1.0, 0.85, 0.25]
            : hints.pigment
              ? hints.pigment
              : isMonster
                ? [0.56, 0.44, 0.82]
                : isItem && base.data?.item_class === 'Furniture'
                  ? [0.42, 0.24, 0.52]
                  : [0.44, 0.41, 0.39],
        metallic:
          isItem && (base.data?.item_class === 'Weapon' || base.data?.item_class === 'Armor')
            ? 0.85
            : 0.05,
        roughness: hints.finishRoughness ?? 0.65,
        tempK: ref.initial_temp_k || 294.15,
        flux: isGhost ? 0.52 : isSel ? 0.6 : 0.0,
        thinFilm: isGhost ? 0.6 : 0.0,
        isWater: 0.0,
        isWing: 0.0,
        isGhost,
        matClass: 0.0,
        elemRatios: hints.elemRatios,
      });

      if (isGhost) return;

      const mpath = base.data?.mesh_path || '';
      if (!isItem && !isMonster && base.data?.light) {
        const lightRecord = byId.get(base.data.light);
        if (lightRecord?.record_type === 'Light') {
          const off = lightRecord.data?.emit_offset || [0, 0, 0];
          const yaw = ((rotDeg[1] || 0) * Math.PI) / 180;
          const sy = Math.sin(yaw);
          const cy = Math.cos(yaw);
          const ox = off[0] * cy + off[2] * sy;
          const oz = -off[0] * sy + off[2] * cy;
          const emitWorldPos = [
            pos[0] + ox * sc,
            pos[1] + off[1] * sc,
            pos[2] + oz * sc,
          ];
          lights.push(resolveLightRecord(lightRecord, emitWorldPos, rotDeg));
        }
      }
      if (isItem || base.record_type === 'Object') {
        for (const att of base.data?.lights || []) {
          if (att.enabled === false) continue;
          const lrec = byId.get(att.base || att.light);
          if (lrec?.record_type === 'Light') {
            const off = att.offset_m || lrec.data?.emit_offset || [0, 0, 0];
            const yaw = ((rotDeg[1] || 0) * Math.PI) / 180;
            const sy = Math.sin(yaw);
            const cy = Math.cos(yaw);
            const ox = off[0] * cy + off[2] * sy;
            const oz = -off[0] * sy + off[2] * cy;
            const emitWorldPos = [
              pos[0] + ox * sc,
              pos[1] + off[1] * sc,
              pos[2] + oz * sc,
            ];
            lights.push(resolveLightRecord(lrec, emitWorldPos, rotDeg));
          }
        }
      }
      for (const rule of rules) {
        const recMatch = (rule.records || []).includes(base.editor_id);
        const modMatch = mpath && (rule.models || []).includes(mpath);
        if (recMatch || modMatch) {
          for (const att of rule.lights || []) {
            const lrec = byId.get(att.light);
            if (lrec?.record_type === 'Light') {
              const off = att.offset || [0, 0, 0];
              const yaw = ((rotDeg[1] || 0) * Math.PI) / 180;
              const sy = Math.sin(yaw);
              const cy = Math.cos(yaw);
              const ox = off[0] * cy + off[2] * sy;
              const oz = -off[0] * sy + off[2] * cy;
              lights.push(
                resolveLightRecord(
                  lrec,
                  [pos[0] + ox * sc, pos[1] + off[1] * sc, pos[2] + oz * sc],
                  att.rotation_deg || rotDeg,
                  att
                )
              );
            }
          }
        }
      }
    }
  };

  for (const ref of effectiveRefs) {
    if (ref.disabled) continue;
    emitRefDraws(ref, ref.ref_id === selectedRefId, false);
  }

  // Linked neighboring cells streamed relative to root cell origin
  const rootOrigin = Array.isArray(cell.data?.world_origin_m) ? cell.data.world_origin_m : [0, 0, 0];
  const visitedLinks = new Set([cell.editor_id]);
  for (const linkedId of cell.data?.linked_cells || []) {
    if (!linkedId || visitedLinks.has(linkedId)) continue;
    visitedLinks.add(linkedId);
    const linkedCell = byId.get(linkedId);
    if (!linkedCell || linkedCell.record_type !== 'Cell') continue;
    const lOrig = Array.isArray(linkedCell.data?.world_origin_m) ? linkedCell.data.world_origin_m : [0, 0, 0];
    const off = [lOrig[0] - rootOrigin[0], lOrig[1] - rootOrigin[1], lOrig[2] - rootOrigin[2]];
    for (const lref of linkedCell.data?.placed_refs || []) {
      if (lref.disabled) continue;
      const lp = lref.position || [0, 0, 0];
      emitRefDraws(
        {
          ...lref,
          ref_id: `${linkedId}::${lref.ref_id}`,
          position: [lp[0] + off[0], lp[1] + off[1], lp[2] + off[2]],
        },
        false,
        false
      );
    }
  }

  // Wind-swaying & capsule-trample foliage patches (matClass = 4.0)
  const emitFoliagePatches = (patches, offset = [0, 0, 0]) => {
    for (const patch of patches || []) {
      const windStr = Number(patch?.wind_strength ?? 0.25);
      const trampleR = Number(patch?.trample_radius_m ?? 0.85);
      for (const inst of patch?.instances || []) {
        const s = Number(inst?.[3]) || 1.0;
        draws.push({
          refId: `__foliage_${patch.id}`,
          editorId: patch.id,
          meshPath: patch.mesh_path || null,
          skinPaths: null,
          pos: [(inst[0] || 0) + offset[0], (inst[1] || 0) + offset[1], (inst[2] || 0) + offset[2]],
          rotDeg: [0, 0, 0],
          scale: [s, s, s],
          albedo: [0.22, 0.56, 0.24],
          metallic: 0.0,
          roughness: 0.72,
          tempK: 294.15,
          flux: 0.0,
          thinFilm: windStr,
          glint: trampleR,
          isWater: 0.0,
          isWing: 0.0,
          matClass: 4.0,
          elemRatios: [0, 0, 0, 0],
        });
      }
    }
  };
  emitFoliagePatches(cell.data?.foliage_patches, [0, 0, 0]);

  // SCENE Mode viewport start markers & waypoint previews
  if (state.sceneModeOpen) {
    const sceneRec =
      (state.activeSceneId && byId.get(state.activeSceneId)) ||
      (state.selectedObjectId && byId.get(state.selectedObjectId)?.record_type === 'Scene' && byId.get(state.selectedObjectId)) ||
      records.find((r) => r.record_type === 'Scene') ||
      null;
    if (sceneRec?.record_type === 'Scene') {
      for (const p of sceneRec.data?.participants || []) {
        if (!Array.isArray(p?.start_pos)) continue;
        draws.push({
          refId: `__scene_marker_${p.actor_ref}`,
          editorId: sceneRec.editor_id,
          meshPath: null,
          pos: [p.start_pos[0], (p.start_pos[1] || 0) + 0.15, p.start_pos[2]],
          rotDeg: [0, p.start_yaw_deg || 0, 0],
          scale: [0.35, 0.3, 0.35],
          albedo: [0.32, 0.92, 0.68],
          metallic: 0.1,
          roughness: 0.25,
          tempK: 1200,
          flux: 0.8,
          thinFilm: 0.4,
          isWater: 0.0,
          isWing: 0.0,
          matClass: 0.0,
        });
      }
      for (const stStep of sceneRec.data?.steps || []) {
        if (stStep?.action?.kind === 'move_to' && Array.isArray(stStep.action.target)) {
          draws.push({
            refId: `__scene_waypoint_${stStep.actor_ref}_${stStep.phase}`,
            editorId: sceneRec.editor_id,
            meshPath: null,
            pos: [stStep.action.target[0], (stStep.action.target[1] || 0) + 0.12, stStep.action.target[2]],
            rotDeg: [0, 0, 0],
            scale: [0.22, 0.22, 0.22],
            albedo: [0.96, 0.78, 0.22],
            metallic: 0.1,
            roughness: 0.3,
            tempK: 1100,
            flux: 0.7,
            thinFilm: 0.2,
            isWater: 0.0,
            isWing: 0.0,
            matClass: 0.0,
          });
        }
      }
    }
  }

  if (state.placementGhost?.editorId && state.placementGhost?.pos) {
    emitRefDraws(
      {
        ref_id: '__placement_ghost__',
        base: state.placementGhost.editorId,
        position: state.placementGhost.pos,
        rotation_deg: state.placementGhost.rotDeg || [0, 0, 0],
        scale: 1.0,
        posture: state.placementGhost.posture || 'standing',
      },
      false,
      true
    );
  }

  let animPaletteFloats = null;
  if (cellPaletteChunks.length > 0) {
    const totalFloats = cellPaletteChunks.reduce((sum, c) => sum + c.length, 0);
    animPaletteFloats = new Float32Array(totalFloats);
    let offset = 0;
    for (const chunk of cellPaletteChunks) {
      animPaletteFloats.set(chunk, offset);
      offset += chunk.length;
    }
  }
  return { draws, lights, selectedRef, effectiveRefs, recordsById: byId, dialTop, dialBottom, grade, animPaletteFloats };
}

export function mountWebGpuViewport(
  hostEl,
  { getState, onSelectRef, onPreviewTransform, onCommitTransform, onDropCreateRef, onPreviewEmitOffset, onCommitEmitOffset, onNeedAnimTracks }
) {
  const doc = globalThis.document;
  hostEl.replaceChildren();
  let placementDragEditorId = null;
  let placementDragRecord = null;
  let placementPointerPos = null;
  let placementYawDeg = 0;

  const wrap = doc.createElement('div');
  wrap.className = 'oasis-viewport-wrap';

  let camTarget = [0, 0.7, 0];
  let camYaw = 0.45;
  let camPitch = 0.44;
  let camDist = 9.8;
  let objCamTarget = [0, 0.5, 0];
  let objCamDist = 3.2;
  let lastFramedObjKey = '';

  const getCameraState = (aspect = 1.5, previewMode = 'cell') => {
    const isObj = previewMode === 'object';
    const dist = isObj ? objCamDist : camDist;
    const target = isObj ? objCamTarget : camTarget;
    const eye = computeOrbitEye(target, camYaw, camPitch, dist);
    const near = Math.max(0.02, Math.min(0.08, dist * 0.01));
    const far = Math.max(120.0, dist * 6.0);
    const proj = mat4ReverseZPerspective((52 * Math.PI) / 180, aspect, near, far);
    const view = mat4LookAt(eye, target, [0, 1, 0]);
    const vp = mat4Mul(proj, view);
    const invVp = mat4Invert(vp);
    return { eye, vp, invVp };
  };

  const computeDropWorldPos = (clientX, clientY, targetRecord = null) => {
    const st = getState();
    const rect = wrap.getBoundingClientRect?.();
    if (!rect || rect.width <= 0 || rect.height <= 0) {
      return [0.0, 0.0, 2.0];
    }
    const { eye, invVp } = getCameraState(rect.width / rect.height, st.previewMode);
    if (!invVp) return [0.0, 0.0, 2.0];
    const ndcX = ((clientX - rect.left) / rect.width) * 2 - 1;
    const ndcY = 1 - ((clientY - rect.top) / rect.height) * 2;
    const ray = screenPointToWorldRay(ndcX, ndcY, invVp, eye);
    const activePlaneY = (Number(st.activePlane) || 0) * 3.0;
    const hit = intersectRayPlane(ray.origin, ray.dir, [0, activePlaneY, 0], [0, 1, 0]);
    if (!hit) return [0.0, 0.0, 2.0];
    const snapX = Math.max(-16, Math.min(16, snapValue(hit.point[0], st.gridStep, st.snapGrid)));
    const snapZ = Math.max(-16, Math.min(16, snapValue(hit.point[2], st.gridStep, st.snapGrid)));
    const records = st.catalog?.records || [];
    const byId = new Map(records.map((r) => [r.editor_id, r]));
    const cell = byId.get(st.activeCellId) || records.find((r) => r.record_type === 'Cell') || null;
    const effectiveRefs = cell ? resolveEffectiveRefs(cell, st.liveRefTransform, st.pendingCellRefEdits) : [];
    const localBounds = targetRecord ? estimateRecordLocalBounds(targetRecord) : null;
    const dropY = computeDropToFloorY([snapX, activePlaneY, snapZ], cell?.data, localBounds, 1.0, {
      placedRefs: effectiveRefs,
      recordsById: byId,
      activePlaneY,
    });
    return [snapX, dropY, snapZ];
  };

  const onDragOver = (e) => {
    e.preventDefault();
    wrap.classList.add('is-drop-target');
    const dtId = e.dataTransfer?.getData('text/oasis-editor-id') || e.dataTransfer?.getData('text/plain');
    placementDragEditorId = dtId || getState().dragObjectEditorId || placementDragEditorId;
    if (placementDragEditorId) {
      const rec = (getState().catalog?.records || []).find(
        (candidate) => candidate.editor_id === placementDragEditorId
      );
      if (rec) {
        const dropPos = computeDropWorldPos(e.clientX ?? 0, e.clientY ?? 0, rec);
        placementDragRecord = {
          recordType: rec.record_type,
          tileSpan: rec.data?.tile_span,
          collisionFlags: rec.data?.collision_flags,
          position: dropPos,
        };
        placementPointerPos = [...dropPos];
      }
    }
  };
  const onDragLeave = (e) => {
    if (e?.relatedTarget && wrap.contains?.(e.relatedTarget)) return;
    wrap.classList.remove('is-drop-target');
    placementDragEditorId = null;
    placementDragRecord = null;
    placementPointerPos = null;
    placementYawDeg = 0;
  };
  const onDrop = (e) => {
    e.preventDefault();
    wrap.classList.remove('is-drop-target');
    const editorId =
      e.dataTransfer?.getData('text/oasis-editor-id') ||
      e.dataTransfer?.getData('text/plain') ||
      getState().dragObjectEditorId ||
      placementDragEditorId;
    if (editorId) {
      const rec = (getState().catalog?.records || []).find((c) => c.editor_id === editorId) || null;
      const dropPos = computeDropWorldPos(e.clientX ?? 0, e.clientY ?? 0, rec);
      onDropCreateRef?.(editorId, dropPos, [0, placementYawDeg, 0]);
    }
    placementDragEditorId = null;
    placementDragRecord = null;
    placementPointerPos = null;
    placementYawDeg = 0;
  };
  const onWrapWheel = (e) => {
    const activeDrag = placementDragEditorId || getState().dragObjectEditorId;
    if (!activeDrag) return;
    e.preventDefault();
    e.stopPropagation();
    const step = Number(getState().angleStep) || 15;
    placementYawDeg = ((placementYawDeg + (e.deltaY > 0 ? step : -step)) % 360 + 360) % 360;
  };
  wrap.addEventListener('dragover', onDragOver);
  wrap.addEventListener('dragleave', onDragLeave);
  wrap.addEventListener('drop', onDrop);
  wrap.addEventListener('wheel', onWrapWheel, { passive: false });

  if (!globalThis.navigator?.gpu) {
    const errBox = doc.createElement('div');
    errBox.className = 'oasis-webgpu-diagnostic';
    const title = doc.createElement('strong');
    title.textContent = 'WebGPU Unavailable (Fail-Loud Diagnostic)';
    const msg = doc.createElement('p');
    msg.textContent =
      'navigator.gpu is not exposed in this runtime. Oasis 3D Preview requires WebGPU for Reverse-Z depth32float rendering and does not fall back to WebGL.';
    errBox.append(title, msg);
    wrap.appendChild(errBox);
    hostEl.appendChild(wrap);
    return {
      isWebGpuActive: false,
      destroy() {
        wrap.removeEventListener('dragover', onDragOver);
        wrap.removeEventListener('dragleave', onDragLeave);
        wrap.removeEventListener('drop', onDrop);
        wrap.removeEventListener('wheel', onWrapWheel);
        hostEl.replaceChildren();
      },
    };
  }

  const canvas = doc.createElement('canvas');
  canvas.className = 'oasis-webgpu-canvas';
  canvas.setAttribute('aria-label', 'Oasis 3D Preview');
  canvas.tabIndex = 0;

  const hud = doc.createElement('div');
  hud.className = 'oasis-viewport-hud';
  hud.textContent = '3D Preview (Reverse-Z) initializing...';
  wrap.append(canvas, hud);
  hostEl.appendChild(wrap);

  let destroyed = false;
  let deviceLost = false;
  let rafId = null;
  let gpuCleanup = null;
  let lastCameraNonce = 0;
  let resizeObserver = null;
  let viewportSizeDirty = true;
  if (typeof globalThis.ResizeObserver === 'function') {
    resizeObserver = new globalThis.ResizeObserver(() => {
      viewportSizeDirty = true;
    });
    resizeObserver.observe(wrap);
  }

  let dragMode = null; // null | 'gizmo' | 'orbit' | 'orbit-or-pick' | 'pan'
  let hoveredAxis = null;
  let activeAxis = null;
  let startX = 0;
  let startY = 0;
  let lastX = 0;
  let lastY = 0;
  let travelPx = 0;
  let downButton = 0;
  let downShiftKey = false;
  let startRay = null;
  let startRefSnapshot = null;
  let latestLivePatch = null;
  let lastAssetRev = null;
  const remappedParsedCache = new WeakMap();
  const getSkinnedParsed = (parsed, skeletonDef) => {
    if (!parsed || !skeletonDef || !parsed.skinJoints?.length) return parsed;
    let bySkel = remappedParsedCache.get(parsed);
    if (!bySkel) {
      bySkel = new WeakMap();
      remappedParsedCache.set(parsed, bySkel);
    }
    let remapped = bySkel.get(skeletonDef);
    if (!remapped) {
      remapped = remapGlbSkinToSkeleton(parsed, skeletonDef);
      bySkel.set(skeletonDef, remapped);
    }
    return remapped;
  };
  const gpuMeshes = new Map();
  const dynamicClothStates = new Map();
  let frameCounter = 0;
  const morphSignature = (morphWeights) => {
    if (!morphWeights) return '';
    return Object.entries(morphWeights)
      .filter(([, value]) => Math.abs(Number(value) || 0) > 1e-4)
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([name, value]) => `${name}:${Number(value).toFixed(3)}`)
      .join(',');
  };
  const drawMeshKey = (d) => {
    if (!d.meshPath) return null;
    const sig = morphSignature(d.morphWeights);
    if (!sig) return `${d.meshPath}::`;
    const owner = d.refId || d.editorId || 'preview';
    return `dynMorph::${owner}::${d.meshPath}`;
  };

  const getViewportCssSize = () => {
    const rect = canvas.getBoundingClientRect?.() || wrap.getBoundingClientRect?.();
    const cssW = Math.max(1, rect?.width || canvas.clientWidth || wrap.clientWidth || 640);
    const cssH = Math.max(1, rect?.height || canvas.clientHeight || wrap.clientHeight || 360);
    return { rect, cssW, cssH };
  };

  const makeRayFromPointer = (clientX, clientY) => {
    const st = getState();
    const { rect, cssW, cssH } = getViewportCssSize();
    const { eye, invVp } = getCameraState(cssW / cssH, st.previewMode);
    if (!invVp) return null;
    const left = rect?.left ?? 0;
    const top = rect?.top ?? 0;
    const ndcX = ((clientX - left) / cssW) * 2 - 1;
    const ndcY = 1 - ((clientY - top) / cssH) * 2;
    return { eye, ray: screenPointToWorldRay(ndcX, ndcY, invVp, eye) };
  };

  const onContextMenu = (e) => e.preventDefault();

  const getIsoLightEmitPivot = (st) => {
    if (st.previewMode !== 'object' || !st.selectedObjectId) return null;
    const rec = (st.catalog?.records || []).find((r) => r.editor_id === st.selectedObjectId);
    if (rec?.record_type !== 'Light') return null;
    return [...(st.liveEmitOffset || rec.data?.emit_offset || [0, 0, 0])];
  };

  const onPointerDown = (e) => {
    canvas.focus?.();
    const st = getState();
    startX = e.clientX;
    startY = e.clientY;
    lastX = e.clientX;
    lastY = e.clientY;
    travelPx = 0;
    downButton = e.button ?? 0;
    downShiftKey = Boolean(e.shiftKey);

    if (e.button === 1 || (e.button === 0 && e.shiftKey)) {
      dragMode = 'pan';
      return;
    }
    if (e.button === 2 || (e.button === 0 && e.altKey)) {
      dragMode = 'orbit';
      return;
    }

    if (e.button === 0 && st.previewMode === 'object' && st.gizmoMode === 'translate') {
      const emitPivot = getIsoLightEmitPivot(st);
      const info = makeRayFromPointer(e.clientX, e.clientY);
      if (info && emitPivot) {
        const gScale = computeGizmoScale(info.eye, emitPivot);
        const hitAxis = pickGizmoHandle(info.ray.origin, info.ray.dir, emitPivot, 'translate', gScale);
        if (hitAxis) {
          dragMode = 'emit-gizmo';
          activeAxis = hitAxis;
          startRay = info.ray;
          startRefSnapshot = { position: emitPivot };
          latestLivePatch = null;
          canvas.style.cursor = 'grabbing';
          return;
        }
      }
    }

    if (e.button === 0 && st.previewMode === 'cell') {
      const info = makeRayFromPointer(e.clientX, e.clientY);
      const { selectedRef } = collectPreviewDraws(st);
      if (info && selectedRef && st.gizmoMode !== 'select') {
        const gScale = computeGizmoScale(info.eye, selectedRef.position || [0, 0, 0]);
        const hitAxis = pickGizmoHandle(
          info.ray.origin,
          info.ray.dir,
          selectedRef.position || [0, 0, 0],
          st.gizmoMode,
          gScale
        );
        if (hitAxis) {
          dragMode = 'gizmo';
          activeAxis = hitAxis;
          startRay = info.ray;
          startRefSnapshot = {
            ref_id: selectedRef.ref_id,
            position: [...(selectedRef.position || [0, 0, 0])],
            rotation_deg: [...(selectedRef.rotation_deg || [0, 0, 0])],
            scale: selectedRef.scale ?? 1.0,
          };
          latestLivePatch = null;
          canvas.style.cursor = 'grabbing';
          return;
        }
      }
      dragMode = 'orbit-or-pick';
      return;
    }

    dragMode = 'orbit';
  };

  const onPointerMove = (e) => {
    const st = getState();
    if (!dragMode) {
      if (st.previewMode === 'object' && st.gizmoMode === 'translate') {
        const emitPivot = getIsoLightEmitPivot(st);
        const info = makeRayFromPointer(e.clientX, e.clientY);
        if (info && emitPivot) {
          const gScale = computeGizmoScale(info.eye, emitPivot);
          hoveredAxis = pickGizmoHandle(info.ray.origin, info.ray.dir, emitPivot, 'translate', gScale);
          canvas.style.cursor = hoveredAxis ? 'grab' : 'default';
          return;
        }
      }
      if (st.previewMode === 'cell' && st.gizmoMode !== 'select') {
        const info = makeRayFromPointer(e.clientX, e.clientY);
        const { selectedRef } = collectPreviewDraws(st);
        if (info && selectedRef) {
          const gScale = computeGizmoScale(info.eye, selectedRef.position || [0, 0, 0]);
          hoveredAxis = pickGizmoHandle(
            info.ray.origin,
            info.ray.dir,
            selectedRef.position || [0, 0, 0],
            st.gizmoMode,
            gScale
          );
          canvas.style.cursor = hoveredAxis ? 'grab' : 'default';
          return;
        }
      }
      hoveredAxis = null;
      canvas.style.cursor = 'default';
      return;
    }

    const dx = e.clientX - lastX;
    const dy = e.clientY - lastY;
    travelPx += Math.hypot(dx, dy);
    lastX = e.clientX;
    lastY = e.clientY;

    if (dragMode === 'pan') {
      if (downButton === 0 && travelPx < 4) return;
      const right = [Math.cos(camYaw), 0, -Math.sin(camYaw)];
      const isObj = st.previewMode === 'object';
      const activeDist = isObj ? objCamDist : camDist;
      const panSpeed = activeDist * 0.0016;
      const prevT = isObj ? objCamTarget : camTarget;
      const nextT = [
        prevT[0] - right[0] * dx * panSpeed,
        Math.max(-20, Math.min(20, prevT[1] + dy * panSpeed)),
        prevT[2] - right[2] * dx * panSpeed,
      ];
      if (isObj) objCamTarget = nextT;
      else camTarget = nextT;
      return;
    }

    if (dragMode === 'orbit' || dragMode === 'orbit-or-pick') {
      if (dragMode === 'orbit-or-pick' && travelPx < 4) return;
      camYaw -= dx * 0.007;
      camPitch = Math.max(-0.35, Math.min(1.48, camPitch + dy * 0.006));
      return;
    }

    if (dragMode === 'gizmo' && startRay && startRefSnapshot) {
      const info = makeRayFromPointer(e.clientX, e.clientY);
      if (!info) return;
      if (st.gizmoMode === 'translate') {
        const nextPos = computeTranslateDrag({
          startPos: startRefSnapshot.position,
          axis: activeAxis,
          rayOrigin: info.ray.origin,
          rayDir: info.ray.dir,
          startRayOrigin: startRay.origin,
          startRayDir: startRay.dir,
          snapGrid: st.snapGrid,
          gridStep: st.gridStep,
        });
        latestLivePatch = { ...startRefSnapshot, position: nextPos };
      } else if (st.gizmoMode === 'rotate') {
        const nextRot = computeRotateDrag({
          startRotDeg: startRefSnapshot.rotation_deg,
          pivotPos: startRefSnapshot.position,
          axis: activeAxis,
          rayOrigin: info.ray.origin,
          rayDir: info.ray.dir,
          startRayOrigin: startRay.origin,
          startRayDir: startRay.dir,
          snapAngle: st.snapAngle,
          angleStep: st.angleStep,
        });
        latestLivePatch = { ...startRefSnapshot, rotation_deg: nextRot };
      } else if (st.gizmoMode === 'scale') {
        const nextScale = computeScaleDrag({
          startScale: startRefSnapshot.scale,
          pivotPos: startRefSnapshot.position,
          rayOrigin: info.ray.origin,
          rayDir: info.ray.dir,
          startRayOrigin: startRay.origin,
          startRayDir: startRay.dir,
          cameraEye: info.eye,
          snapGrid: st.snapGrid,
        });
        latestLivePatch = { ...startRefSnapshot, scale: nextScale };
      }
      if (latestLivePatch) {
        onPreviewTransform?.(latestLivePatch);
      }
    } else if (dragMode === 'emit-gizmo' && startRay && startRefSnapshot) {
      const info = makeRayFromPointer(e.clientX, e.clientY);
      if (!info) return;
      const nextEmit = computeTranslateDrag({
        startPos: startRefSnapshot.position,
        axis: activeAxis,
        rayOrigin: info.ray.origin,
        rayDir: info.ray.dir,
        startRayOrigin: startRay.origin,
        startRayDir: startRay.dir,
        snapGrid: false,
        gridStep: 0.02,
      });
      latestLivePatch = nextEmit;
      onPreviewEmitOffset?.(nextEmit);
    }
  };

  const onPointerUp = (e) => {
    const mode = dragMode;
    dragMode = null;
    activeAxis = null;
    canvas.style.cursor = hoveredAxis ? 'grab' : 'default';

    if ((mode === 'orbit-or-pick' || (mode === 'pan' && downButton === 0)) && travelPx < 5) {
      const st = getState();
      if (st.previewMode === 'cell') {
        const info = makeRayFromPointer(e.clientX, e.clientY);
        if (info) {
          const activeCellRec = (st.catalog?.records || []).find(
            (r) => r.record_type === 'Cell' && r.editor_id === st.activeCellId
          );
          const cutaway = computeCellCeilingCutaway({
            previewMode: st.previewMode,
            eye: info.eye,
            camPitch,
            camDist,
            cellData: activeCellRec?.data,
            activePlane: st.activePlane,
            hideAbovePlane: st.hideAbovePlane,
          });
          const { draws, effectiveRefs, recordsById } = collectPreviewDraws({
            ...st,
            hideCeiling: cutaway.hideCeiling,
          });
          for (const d of draws) {
            d._meshKey = drawMeshKey(d);
          }
          const hit = pickRenderedDraw(
            info.ray.origin,
            info.ray.dir,
            draws,
            gpuMeshes,
            effectiveRefs,
            recordsById,
            cutaway.ceilingClipY ?? Infinity,
            cutaway.cutawayXz
          );
          onSelectRef?.(hit ? hit.refId : null, hit ? hit.editorId : null, {
            shiftKey: Boolean(e.shiftKey || downShiftKey),
          });
        }
      }
    } else if (mode === 'gizmo' && latestLivePatch) {
      const patch = latestLivePatch;
      latestLivePatch = null;
      startRay = null;
      startRefSnapshot = null;
      onCommitTransform?.(patch);
    } else if (mode === 'emit-gizmo' && latestLivePatch) {
      const nextEmit = latestLivePatch;
      latestLivePatch = null;
      startRay = null;
      startRefSnapshot = null;
      onCommitEmitOffset?.(nextEmit);
    }
  };

  const onWheel = (e) => {
    e.preventDefault();
    const factor = Math.exp(e.deltaY * 0.0014);
    if (getState().previewMode === 'object') {
      objCamDist = Math.max(0.4, Math.min(160.0, objCamDist * factor));
    } else {
      camDist = Math.max(0.8, Math.min(120.0, camDist * factor));
    }
  };

  canvas.addEventListener('contextmenu', onContextMenu);
  canvas.addEventListener('pointerdown', onPointerDown);
  globalThis.addEventListener?.('pointermove', onPointerMove);
  globalThis.addEventListener?.('pointerup', onPointerUp);
  canvas.addEventListener('wheel', onWheel, { passive: false });

  (async () => {
    try {
      const adapter = await globalThis.navigator.gpu.requestAdapter();
      if (!adapter) throw new Error('No WebGPU GPUAdapter found.');
      const device = await adapter.requestDevice();
      if (destroyed) {
        device.destroy?.();
        return;
      }
      device.lost?.then((info) => {
        deviceLost = true;
        if (!destroyed) hud.textContent = `WebGPU Device Lost: ${info?.message || info?.reason || 'reset'}`;
      });

      const ctx = canvas.getContext('webgpu');
      const format = globalThis.navigator.gpu.getPreferredCanvasFormat();
      ctx.configure({ device, format, alphaMode: 'opaque' });

      const pendingMeshes = new Set();
      const uploadMesh = (key, evaluated, morphSig = '') => {
        const prev = gpuMeshes.get(key);
        const vByteLen = evaluated.vertexBuffer.byteLength;
        const iByteLen = evaluated.indices.byteLength;
        if (
          prev &&
          prev.vByteLen === vByteLen &&
          prev.iByteLen === iByteLen &&
          prev.count === evaluated.indices.length
        ) {
          device.queue.writeBuffer(prev.vbuf, 0, evaluated.vertexBuffer);
          prev.morphSig = morphSig;
          prev.bounds = evaluated.bounds;
          prev.positions = evaluated.positions;
          prev.indices = evaluated.indices;
          prev.lastUsedFrame = frameCounter;
        } else {
          const vbuf = device.createBuffer({
            size: vByteLen,
            usage: GPUBufferUsage.VERTEX | GPUBufferUsage.COPY_DST,
          });
          device.queue.writeBuffer(vbuf, 0, evaluated.vertexBuffer);
          const ibuf = device.createBuffer({
            size: iByteLen,
            usage: GPUBufferUsage.INDEX | GPUBufferUsage.COPY_DST,
          });
          device.queue.writeBuffer(ibuf, 0, evaluated.indices);
          if (prev) {
            try { prev.vbuf.destroy?.(); } catch {}
            try { prev.ibuf.destroy?.(); } catch {}
          }
          gpuMeshes.set(key, {
            vbuf,
            ibuf,
            vByteLen,
            iByteLen,
            morphSig,
            lastUsedFrame: frameCounter,
            count: evaluated.indices.length,
            bounds: evaluated.bounds,
            positions: evaluated.positions,
            indices: evaluated.indices,
          });
        }
        if (key !== '__box__' && evaluated?.bounds) {
          const mpKey = String(key)
            .replace(/^dynMorph::[^:]+::/, '')
            .split('::')[0]
            .replace(/\\/g, '/')
            .replace(/^\/+/, '');
          if (mpKey) {
            globalThis.__oasisMeshBounds = globalThis.__oasisMeshBounds || {};
            globalThis.__oasisMeshBounds[mpKey] = evaluated.bounds;
          }
        }
      };
      uploadMesh('__box__', createBoxFallback());

      const MAX_INSTANCES = 1024;
      const uniformBuf = device.createBuffer({ size: 208, usage: GPUBufferUsage.UNIFORM | GPUBufferUsage.COPY_DST });
      const instBuf = device.createBuffer({ size: MAX_INSTANCES * 160, usage: GPUBufferUsage.STORAGE | GPUBufferUsage.COPY_DST });
      const lightBuf = device.createBuffer({ size: 256 * 128, usage: GPUBufferUsage.STORAGE | GPUBufferUsage.COPY_DST });
      const MAX_PALETTE_MATS = 32 * 128;
      const paletteBuf = device.createBuffer({ size: MAX_PALETTE_MATS * 64, usage: GPUBufferUsage.STORAGE | GPUBufferUsage.COPY_DST });
      const paletteStaging = new Float32Array(MAX_PALETTE_MATS * 16);
      const previewJiggleMap = new Map();
      const stepPreviewActorJiggle = (meta, baseOffset, dtSec) => {
        if (!meta || baseOffset < 0 || baseOffset + 127 > MAX_PALETTE_MATS) return;
        const skel = meta.skel;
        const bones = skel?.bones || [];
        let chestIdx = meta.animEval?.nameToIdx?.get('Chest');
        let pelvIdx = meta.animEval?.nameToIdx?.get('Pelvis');
        let headIdx = meta.animEval?.nameToIdx?.get('Head');
        let chestP = [0, 1.24, 0.10];
        let pelvP = [0, 0.94, -0.03];
        let headP = [0, 1.55, -0.08];
        if (meta.animEval?.worldMats && chestIdx !== undefined && meta.animEval.worldMats[chestIdx]) {
          const cm = meta.animEval.worldMats[chestIdx];
          chestP = [
            cm[0] * 0.0 + cm[4] * 0.01 + cm[8] * 0.12 + cm[12],
            cm[1] * 0.0 + cm[5] * 0.01 + cm[9] * 0.12 + cm[13],
            cm[2] * 0.0 + cm[6] * 0.01 + cm[10] * 0.12 + cm[14],
          ];
        }
        if (meta.animEval?.worldMats && pelvIdx !== undefined && meta.animEval.worldMats[pelvIdx]) {
          const pm = meta.animEval.worldMats[pelvIdx];
          pelvP = [
            pm[0] * 0.0 + pm[4] * -0.03 + pm[8] * -0.04 + pm[12],
            pm[1] * 0.0 + pm[5] * -0.03 + pm[9] * -0.04 + pm[13],
            pm[2] * 0.0 + pm[6] * -0.03 + pm[10] * -0.04 + pm[14],
          ];
        }
        if (meta.animEval?.worldMats && headIdx !== undefined && meta.animEval.worldMats[headIdx]) {
          const hm = meta.animEval.worldMats[headIdx];
          headP = [
            hm[0] * 0.0 + hm[4] * -0.04 + hm[8] * -0.08 + hm[12],
            hm[1] * 0.0 + hm[5] * -0.04 + hm[9] * -0.08 + hm[13],
            hm[2] * 0.0 + hm[6] * -0.04 + hm[10] * -0.08 + hm[14],
          ];
        }
        let stJ = previewJiggleMap.get(meta.key);
        const dt = Math.min(0.04, Math.max(0.001, dtSec || 1 / 60));
        if (!stJ) {
          stJ = {
            pc: chestP, vc: [0, 0, 0], oc: [0, 0, 0], vlc: [0, 0, 0],
            pp: pelvP, vp: [0, 0, 0], op: [0, 0, 0], vlp: [0, 0, 0],
            ph: headP, vh: [0, 0, 0], oh: [0, 0, 0], vlh: [0, 0, 0],
          };
          previewJiggleMap.set(meta.key, stJ);
        } else {
          const stepSpring = (prev, pv, off, vl, cur, omega, zeta, maxXz, maxY) => {
            const vx = (cur[0] - prev[0]) / dt, vy = (cur[1] - prev[1]) / dt, vz = (cur[2] - prev[2]) / dt;
            let ax = (vx - pv[0]) / dt, ay = (vy - pv[1]) / dt, az = (vz - pv[2]) / dt;
            prev[0] = cur[0]; prev[1] = cur[1]; prev[2] = cur[2];
            pv[0] = vx; pv[1] = vy; pv[2] = vz;
            const al = Math.hypot(ax, ay, az);
            if (!Number.isFinite(al)) { ax = 0; ay = 0; az = 0; }
            else if (al > 18.0) { const k = 18.0 / al; ax *= k; ay *= k; az *= k; }
            const kS = omega * omega, kD = 2.0 * zeta * omega;
            const h = dt * 0.5;
            const acc = [ax, ay, az];
            for (let s = 0; s < 2; s += 1) {
              for (let a = 0; a < 3; a += 1) {
                const f = -kS * off[a] - kD * vl[a] - acc[a] * 0.52;
                vl[a] += f * h;
                off[a] += vl[a] * h;
                if (!Number.isFinite(off[a]) || !Number.isFinite(vl[a])) { off[a] = 0; vl[a] = 0; }
              }
            }
            off[0] = Math.max(-maxXz, Math.min(maxXz, off[0]));
            off[1] = Math.max(-maxY, Math.min(maxY, off[1]));
            off[2] = Math.max(-maxXz, Math.min(maxXz, off[2]));
          };
          stepSpring(stJ.pc, stJ.vc, stJ.oc, stJ.vlc, chestP, 11.5, 0.28, 0.021, 0.024);
          stepSpring(stJ.pp, stJ.vp, stJ.op, stJ.vlp, pelvP, 10.5, 0.34, 0.019, 0.022);
          if (!stJ.ph) { stJ.ph = headP; stJ.vh = [0, 0, 0]; stJ.oh = [0, 0, 0]; stJ.vlh = [0, 0, 0]; }
          stepSpring(stJ.ph, stJ.vh, stJ.oh, stJ.vlh, headP, 13.5, 0.30, 0.018, 0.015);
        }
        let chestRest = [0.0, 1.20, 0.10];
        let pelvRest = [0.0, 0.90, -0.03];
        let neckPinHi = chestRest[1] + 0.16;
        if (bones.length > 0) {
          const idxMap = new Map(bones.map((b, i) => [b.name, i]));
          const wRest = new Array(bones.length);
          const getW = (i) => {
            if (wRest[i]) return wRest[i];
            const b = bones[i];
            const rp = b.rest_pos || [0, 0, 0];
            const pi = b.parent ? idxMap.get(b.parent) : undefined;
            const pw = pi !== undefined ? getW(pi) : [0, 0, 0];
            wRest[i] = [pw[0] + rp[0], pw[1] + rp[1], pw[2] + rp[2]];
            return wRest[i];
          };
          const ci = idxMap.get('Chest');
          const pi = idxMap.get('Pelvis');
          const ni = idxMap.get('Neck');
          if (ci !== undefined) {
            const c = getW(ci);
            chestRest = [c[0], c[1] + 0.01, c[2] + 0.12];
            neckPinHi = chestRest[1] + 0.16;
          }
          if (pi !== undefined) {
            const p = getW(pi);
            pelvRest = [p[0], p[1] - 0.03, p[2] - 0.04];
          }
          if (ni !== undefined) {
            const n = getW(ni);
            neckPinHi = Math.min(n[1] - 0.10, chestRest[1] + 0.16);
          }
        }
        const wf = Math.max(0, Math.min(1, Number(meta.morphs?.female || 0)));
        const wl = Math.max(0, Math.min(1, Number(meta.morphs?.large || 0)));
        const wm = Math.max(0, Math.min(1, Number(meta.morphs?.muscular || 0)));
        const cAmp = Math.min(1.25, 0.16 + 0.84 * wf + 0.32 * wl + 0.14 * wm);
        const pAmp = Math.min(1.20, 0.22 + 0.52 * wf + 0.42 * wl);
        const oh = stJ.oh || [0, 0, 0];
        const ohBase = (baseOffset + 125) * 16;
        paletteStaging[ohBase + 0] = oh[0]; paletteStaging[ohBase + 1] = oh[1]; paletteStaging[ohBase + 2] = oh[2]; paletteStaging[ohBase + 3] = 1.0;
        paletteStaging[ohBase + 4] = 0.0; paletteStaging[ohBase + 5] = 0.0; paletteStaging[ohBase + 6] = 0.0; paletteStaging[ohBase + 7] = 0.004;
        paletteStaging[ohBase + 8] = 0.035; paletteStaging[ohBase + 9] = -0.15; paletteStaging[ohBase + 10] = 0.045; paletteStaging[ohBase + 11] = 0.0;
        paletteStaging[ohBase + 12] = 0.0; paletteStaging[ohBase + 13] = 0.0; paletteStaging[ohBase + 14] = 0.0; paletteStaging[ohBase + 15] = 1.0;
        const o = (baseOffset + 126) * 16;
        paletteStaging[o + 0] = stJ.oc[0]; paletteStaging[o + 1] = stJ.oc[1]; paletteStaging[o + 2] = stJ.oc[2]; paletteStaging[o + 3] = cAmp;
        paletteStaging[o + 4] = stJ.op[0]; paletteStaging[o + 5] = stJ.op[1]; paletteStaging[o + 6] = stJ.op[2]; paletteStaging[o + 7] = pAmp;
        paletteStaging[o + 8] = chestRest[0]; paletteStaging[o + 9] = chestRest[1]; paletteStaging[o + 10] = chestRest[2]; paletteStaging[o + 11] = neckPinHi;
        paletteStaging[o + 12] = pelvRest[0]; paletteStaging[o + 13] = pelvRest[1]; paletteStaging[o + 14] = pelvRest[2]; paletteStaging[o + 15] = 1.0;
      };
      const capsuleBuf = device.createBuffer({ size: 64 * 32, usage: GPUBufferUsage.STORAGE | GPUBufferUsage.COPY_DST });
      const postUniformBuf = device.createBuffer({ size: 32, usage: GPUBufferUsage.UNIFORM | GPUBufferUsage.COPY_DST });

      const shadowAtlasTex = device.createTexture({
        size: [2048, 2048, 1],
        format: 'depth32float',
        usage: GPUTextureUsage.RENDER_ATTACHMENT | GPUTextureUsage.TEXTURE_BINDING,
      });
      const shadowSampler = device.createSampler({ compare: 'less-equal', magFilter: 'linear', minFilter: 'linear' });
      const texSampler = device.createSampler({ magFilter: 'linear', minFilter: 'linear', addressModeU: 'repeat', addressModeV: 'repeat' });
      const hdrSampler = device.createSampler({ magFilter: 'linear', minFilter: 'linear' });

      const neutralTextures = [];
      const make1x1 = (rgba) => {
        const t = device.createTexture({
          size: [1, 1, 1],
          format: 'rgba8unorm',
          usage: GPUTextureUsage.TEXTURE_BINDING | GPUTextureUsage.COPY_DST,
        });
        neutralTextures.push(t);
        device.queue.writeTexture({ texture: t }, new Uint8Array(rgba), { bytesPerRow: 4 }, [1, 1, 1]);
        return t.createView();
      };
      const neutralAlbedo = make1x1([255, 255, 255, 255]);
      const neutralNorm = make1x1([128, 128, 255, 255]);
      const neutralSss = make1x1([128, 128, 255, 0]);
      const neutralEmissive = make1x1([0, 0, 0, 255]);

      const sceneBgl = device.createBindGroupLayout({
        entries: [
          { binding: 0, visibility: GPUShaderStage.VERTEX | GPUShaderStage.FRAGMENT, buffer: { type: 'uniform' } },
          { binding: 1, visibility: GPUShaderStage.VERTEX | GPUShaderStage.FRAGMENT, buffer: { type: 'read-only-storage' } },
          { binding: 2, visibility: GPUShaderStage.FRAGMENT, buffer: { type: 'read-only-storage' } },
          { binding: 3, visibility: GPUShaderStage.VERTEX, buffer: { type: 'read-only-storage' } },
          { binding: 4, visibility: GPUShaderStage.FRAGMENT, buffer: { type: 'read-only-storage' } },
          { binding: 5, visibility: GPUShaderStage.FRAGMENT, texture: { sampleType: 'depth' } },
          { binding: 6, visibility: GPUShaderStage.FRAGMENT, sampler: { type: 'comparison' } },
        ],
      });
      const skinBgl = device.createBindGroupLayout({
        entries: [
          { binding: 0, visibility: GPUShaderStage.FRAGMENT, texture: { sampleType: 'float' } },
          { binding: 1, visibility: GPUShaderStage.FRAGMENT, texture: { sampleType: 'float' } },
          { binding: 2, visibility: GPUShaderStage.FRAGMENT, texture: { sampleType: 'float' } },
          { binding: 3, visibility: GPUShaderStage.FRAGMENT, texture: { sampleType: 'float' } },
          { binding: 4, visibility: GPUShaderStage.FRAGMENT, sampler: { type: 'filtering' } },
        ],
      });

      const sceneBg = device.createBindGroup({
        layout: sceneBgl,
        entries: [
          { binding: 0, resource: { buffer: uniformBuf } },
          { binding: 1, resource: { buffer: instBuf } },
          { binding: 2, resource: { buffer: lightBuf } },
          { binding: 3, resource: { buffer: paletteBuf } },
          { binding: 4, resource: { buffer: capsuleBuf } },
          { binding: 5, resource: shadowAtlasTex.createView() },
          { binding: 6, resource: shadowSampler },
        ],
      });
      const defaultSkinBg = device.createBindGroup({
        layout: skinBgl,
        entries: [
          { binding: 0, resource: neutralAlbedo },
          { binding: 1, resource: neutralNorm },
          { binding: 2, resource: neutralSss },
          { binding: 3, resource: neutralEmissive },
          { binding: 4, resource: texSampler },
        ],
      });

      const skinBgCache = new Map();
      const pendingSkins = new Set();
      const getSkinBindGroup = (skinPaths) => {
        if (!skinPaths || (!skinPaths.albedo && !skinPaths.normal && !skinPaths.sss && !skinPaths.emissive)) return defaultSkinBg;
        const assetRev = Number(getState().assetRev) || 0;
        const key = `${assetRev}|${skinPaths.albedo || ''}|${skinPaths.normal || ''}|${skinPaths.sss || ''}|${skinPaths.emissive || ''}`;
        if (skinBgCache.has(key)) return skinBgCache.get(key);
        if (!pendingSkins.has(key)) {
          pendingSkins.add(key);
          const texOpts = { isAlive: () => !destroyed && !deviceLost, maxDim: 1024 };
          void Promise.all([
            loadRgbaTextureFromUrl(device, skinPaths.albedo, assetRev, texOpts),
            loadRgbaTextureFromUrl(device, skinPaths.normal, assetRev, texOpts),
            loadRgbaTextureFromUrl(device, skinPaths.sss, assetRev, texOpts),
            loadRgbaTextureFromUrl(device, skinPaths.emissive, assetRev, texOpts),
          ]).then(([a, n, s, e]) => {
            pendingSkins.delete(key);
            if (!destroyed && !deviceLost && (Number(getState().assetRev) || 0) === assetRev) {
              skinBgCache.set(
                key,
                device.createBindGroup({
                  layout: skinBgl,
                  entries: [
                    { binding: 0, resource: a || neutralAlbedo },
                    { binding: 1, resource: n || neutralNorm },
                    { binding: 2, resource: s || neutralSss },
                    { binding: 3, resource: e || neutralEmissive },
                    { binding: 4, resource: texSampler },
                  ],
                })
              );
            }
          });
        }
        return defaultSkinBg;
      };

      const scenePl = device.createPipelineLayout({ bindGroupLayouts: [sceneBgl, skinBgl] });
      const shaderModule = device.createShaderModule({ code: ELEMENTAL_PBR_WGSL });
      const vertexState = {
        module: shaderModule,
        entryPoint: 'vs_main',
        buffers: [
          {
            arrayStride: 72,
            attributes: [
              { shaderLocation: 0, offset: 0, format: 'float32x3' },
              { shaderLocation: 1, offset: 12, format: 'float32x3' },
              { shaderLocation: 2, offset: 24, format: 'float32x4' },
              { shaderLocation: 3, offset: 40, format: 'float32x2' },
              { shaderLocation: 4, offset: 48, format: 'uint16x4' },
              { shaderLocation: 5, offset: 56, format: 'float32x4' },
            ],
          },
        ],
      };
      const opaqueFragmentState = {
        module: shaderModule,
        entryPoint: 'fs_main',
        targets: [{ format: 'rgba16float' }],
      };
      const cutoutFragmentState = {
        module: shaderModule,
        entryPoint: 'fs_cutout',
        targets: [
          {
            format: 'rgba16float',
            blend: {
              color: { srcFactor: 'src-alpha', dstFactor: 'one-minus-src-alpha' },
              alpha: { srcFactor: 'one', dstFactor: 'one-minus-src-alpha' },
            },
          },
        ],
      };
      const hdrFragmentState = {
        module: shaderModule,
        entryPoint: 'fs_main',
        targets: [
          {
            format: 'rgba16float',
            blend: {
              color: { srcFactor: 'src-alpha', dstFactor: 'one-minus-src-alpha' },
              alpha: { srcFactor: 'one', dstFactor: 'one-minus-src-alpha' },
            },
          },
        ],
      };

      const makePipeline = (desc) =>
        typeof device.createRenderPipelineAsync === 'function'
          ? device.createRenderPipelineAsync(desc)
          : Promise.resolve(device.createRenderPipeline(desc));

      const [pipeline, cutoutPipeline, transparentPipeline, gizmoPipeline] = await Promise.all([
        makePipeline({
          layout: scenePl,
          vertex: vertexState,
          fragment: opaqueFragmentState,
          primitive: { topology: 'triangle-list', cullMode: 'back' },
          depthStencil: { format: 'depth32float', depthWriteEnabled: true, depthCompare: 'greater-equal' },
        }),
        makePipeline({
          layout: scenePl,
          vertex: vertexState,
          fragment: cutoutFragmentState,
          primitive: { topology: 'triangle-list', cullMode: 'back' },
          depthStencil: { format: 'depth32float', depthWriteEnabled: true, depthCompare: 'greater-equal' },
        }),
        makePipeline({
          layout: scenePl,
          vertex: vertexState,
          fragment: hdrFragmentState,
          primitive: { topology: 'triangle-list', cullMode: 'none' },
          depthStencil: { format: 'depth32float', depthWriteEnabled: false, depthCompare: 'greater-equal' },
        }),
        makePipeline({
          layout: scenePl,
          vertex: vertexState,
          fragment: hdrFragmentState,
          primitive: { topology: 'triangle-list', cullMode: 'none' },
          depthStencil: { format: 'depth32float', depthWriteEnabled: false, depthCompare: 'always' },
        }),
      ]);
      if (destroyed) {
        device.destroy?.();
        return;
      }

      // Wireframe pipeline for [L] Light Radius / Cone gizmos
      const wireShader = device.createShaderModule({
        code: `
          struct FrameU { vp: mat4x4<f32>, };
          @group(0) @binding(0) var<uniform> frame_u: FrameU;
          struct VertexOut {
            @builtin(position) position: vec4<f32>,
            @location(0) color: vec3<f32>,
          };
          @vertex fn vs_main(
            @location(0) p: vec3<f32>,
            @location(1) color: vec3<f32>
          ) -> VertexOut {
            var out: VertexOut;
            out.position = frame_u.vp * vec4<f32>(p, 1.0);
            out.color = color;
            return out;
          }
          @fragment fn fs_main(in: VertexOut) -> @location(0) vec4<f32> {
            return vec4<f32>(in.color, 0.9);
          }
        `,
      });
      const wirePipeline = await makePipeline({
        layout: 'auto',
        vertex: {
          module: wireShader,
          entryPoint: 'vs_main',
          buffers: [{
            arrayStride: 24,
            attributes: [
              { shaderLocation: 0, offset: 0, format: 'float32x3' },
              { shaderLocation: 1, offset: 12, format: 'float32x3' },
            ],
          }],
        },
        fragment: { module: wireShader, entryPoint: 'fs_main', targets: [{ format: 'rgba16float' }] },
        primitive: { topology: 'line-list' },
        depthStencil: { format: 'depth32float', depthWriteEnabled: false, depthCompare: 'greater-equal' },
      });
      if (destroyed) {
        device.destroy?.();
        return;
      }
      const wireBindGroup = device.createBindGroup({
        layout: wirePipeline.getBindGroupLayout(0),
        entries: [{ binding: 0, resource: { buffer: uniformBuf, size: 64 } }],
      });
      const wireBuf = device.createBuffer({ size: 256 * 1024, usage: GPUBufferUsage.VERTEX | GPUBufferUsage.COPY_DST });

      const postModule = device.createShaderModule({ code: POST_TONEMAP_WGSL });
      const postPipeline = await makePipeline({
        layout: 'auto',
        vertex: { module: postModule, entryPoint: 'vs_main' },
        fragment: { module: postModule, entryPoint: 'fs_main', targets: [{ format }] },
        primitive: { topology: 'triangle-list' },
      });
      if (destroyed) {
        device.destroy?.();
        return;
      }

      let depthTex = null;
      let depthView = null;
      let hdrTex = null;
      let hdrView = null;
      let postBg = null;
      let depthW = 0;
      let depthH = 0;
      const uBuf = new Float32Array(52);
      const postUBuf = new Float32Array(8);
      const instStaging = new Float32Array(MAX_INSTANCES * 40);
      const lightStaging = new Float32Array(256 * 32);
      const paletteScratch = new Float32Array(128 * 16);
      const cellPalettePool = Array.from({ length: 16 }, () => new Float32Array(128 * 16));
      const maxTexDim = Math.min(4096, device.limits?.maxTextureDimension2D || 4096);
      const tStart = performance.now();
      let lastFrameNow = tStart;
      let animPlayClockS = 0.0;

      gpuCleanup = () => {
        for (const [, mesh] of gpuMeshes) {
          try {
            mesh.vbuf?.destroy?.();
            mesh.ibuf?.destroy?.();
          } catch {}
        }
        gpuMeshes.clear();
        dynamicClothStates.clear();
        skinBgCache.clear();
        pendingSkins.clear();
        pendingMeshes.clear();
        clearAssetCaches();
        for (const nt of neutralTextures) {
          try {
            nt?.destroy?.();
          } catch {}
        }
        for (const res of [
          depthTex,
          hdrTex,
          shadowAtlasTex,
          uniformBuf,
          instBuf,
          lightBuf,
          paletteBuf,
          capsuleBuf,
          postUniformBuf,
          wireBuf,
        ]) {
          try {
            res?.destroy?.();
          } catch {}
        }
        try {
          ctx?.unconfigure?.();
        } catch {}
        try {
          device?.destroy?.();
        } catch {}
      };

      const renderFrame = () => {
        if (destroyed || deviceLost) return;
        const visRect = canvas.getBoundingClientRect?.() || wrap.getBoundingClientRect?.();
        if (
          doc?.hidden ||
          hostEl.hidden ||
          wrap.closest?.('[hidden]') ||
          (visRect && (visRect.width < 2 || visRect.height < 2))
        ) {
          lastFrameNow = performance.now();
          rafId = globalThis.requestAnimationFrame?.(renderFrame);
          return;
        }
        try {
        const nowMs = performance.now();
        const frameDt = Math.min(0.05, Math.max(0.0, (nowMs - lastFrameNow) * 0.001));
        lastFrameNow = nowMs;
        const { cssW, cssH } = getViewportCssSize();
        const dpr = globalThis.devicePixelRatio || 1;
        const w = Math.min(maxTexDim, Math.max(2, Math.round(cssW * dpr)));
        const h = Math.min(maxTexDim, Math.max(2, Math.round(cssH * dpr)));
        if (viewportSizeDirty || canvas.width !== w || canvas.height !== h || !depthTex || depthW !== w || depthH !== h) {
          viewportSizeDirty = false;
          canvas.width = w;
          canvas.height = h;
          depthTex?.destroy?.();
          hdrTex?.destroy?.();
          depthTex = device.createTexture({
            size: [w, h],
            format: 'depth32float',
            usage: GPUTextureUsage.RENDER_ATTACHMENT,
          });
          depthView = depthTex.createView();
          hdrTex = device.createTexture({
            size: [w, h],
            format: 'rgba16float',
            usage: GPUTextureUsage.RENDER_ATTACHMENT | GPUTextureUsage.TEXTURE_BINDING,
          });
          hdrView = hdrTex.createView();
          postBg = device.createBindGroup({
            layout: postPipeline.getBindGroupLayout(0),
            entries: [
              { binding: 0, resource: { buffer: postUniformBuf } },
              { binding: 1, resource: hdrView },
              { binding: 2, resource: hdrSampler },
            ],
          });
          depthW = w;
          depthH = h;
        }

        const st = getState();
        const assetRev = Number(st.assetRev) || 0;
        if (assetRev !== lastAssetRev) {
          const fallbackMesh = gpuMeshes.get('__box__');
          for (const [key, mesh] of gpuMeshes) {
            if (key !== '__box__') {
              mesh.vbuf.destroy();
              mesh.ibuf.destroy();
            }
          }
          gpuMeshes.clear();
          dynamicClothStates.clear();
          if (fallbackMesh) gpuMeshes.set('__box__', fallbackMesh);
          pendingMeshes.clear();
          skinBgCache.clear();
          pendingSkins.clear();
          clearAssetCaches();
          lastAssetRev = assetRev;
        }
        let evalAnimT = null;
        if (st.previewMode === 'object') {
          const isoSel = (st.catalog?.records || []).find((r) => r.editor_id === st.selectedObjectId);
          if (isoSel?.record_type === 'Animation' && st.animEditor) {
            const dur = Math.max(0.05, Number(st.animEditor.durationS) || 0.6);
            if (st.animEditor.playing) {
              const cycleSpan = st.animEditor.looping ? dur : dur + 0.18;
              animPlayClockS = (animPlayClockS + frameDt * (Number(st.animEditor.speed) || 1.0)) % cycleSpan;
              evalAnimT = Math.min(dur, animPlayClockS);
            } else {
              animPlayClockS = Number(st.animEditor.timeS || 0);
              evalAnimT = animPlayClockS;
            }
          } else if (isoSel?.record_type === 'Actor' && st.actorPreview?.playing !== false) {
            animPlayClockS = (animPlayClockS + frameDt) % 60.0;
            evalAnimT = animPlayClockS;
          }
        }
        const activeDragId = placementDragEditorId || st.dragObjectEditorId;
        const preCellRec =
          st.previewMode !== 'object'
            ? (st.catalog?.records || []).find((r) => r.record_type === 'Cell' && r.editor_id === st.activeCellId)
            : null;
        const preEye = computeOrbitEye(
          st.previewMode === 'object' ? objCamTarget : camTarget,
          camYaw,
          camPitch,
          st.previewMode === 'object' ? objCamDist : camDist
        );
        const preCutaway = computeCellCeilingCutaway({
          previewMode: st.previewMode,
          eye: preEye,
          camPitch,
          camDist,
          cellData: preCellRec?.data,
          activePlane: st.activePlane,
          hideAbovePlane: st.hideAbovePlane,
        });
        const previewState =
          activeDragId && placementPointerPos && st.previewMode === 'cell'
            ? {
                ...st,
                hideCeiling: preCutaway.hideCeiling,
                nowMs,
                paletteScratch,
                cellPalettePool,
                onNeedAnimTracks,
                placementGhost: {
                  editorId: activeDragId,
                  pos: placementPointerPos,
                  rotDeg: [0, placementYawDeg, 0],
                },
              }
            : { ...st, hideCeiling: preCutaway.hideCeiling, nowMs, paletteScratch, cellPalettePool, onNeedAnimTracks };
        const { draws, lights, selectedRef, dialTop, dialBottom, grade, animPaletteFloats } = collectPreviewDraws(
          previewState,
          evalAnimT
        );
        const timeS = (nowMs - tStart) * 0.001;
        let paletteCursor = 0;
        if (animPaletteFloats && animPaletteFloats.length > 0) {
          const copyLen = Math.min(animPaletteFloats.length, paletteStaging.length);
          paletteStaging.set(animPaletteFloats.subarray(0, copyLen), 0);
          paletteCursor = Math.ceil(copyLen / 16);
        }

        const fitBounds = computeDrawsWorldBounds(draws, gpuMeshes, drawMeshKey);
        if (st.previewMode === 'object' && st.selectedObjectId) {
          const frameKey = `${st.selectedObjectId}:${fitBounds?.loadedCount || 0}`;
          if (frameKey !== lastFramedObjKey && fitBounds?.bounds) {
            const fitted = computeFitCameraForBounds(fitBounds.bounds, (52 * Math.PI) / 180, cssW / Math.max(1, cssH));
            objCamTarget = fitted.target;
            objCamDist = fitted.dist;
            lastFramedObjKey = frameKey;
          }
        } else {
          lastFramedObjKey = '';
        }

        if (st.cameraCommand && st.cameraCommand.nonce !== lastCameraNonce) {
          lastCameraNonce = st.cameraCommand.nonce;
          const cmdType = st.cameraCommand.type;
          const isObj = st.previewMode === 'object';
          if (cmdType === 'zoom-in') {
            if (isObj) objCamDist = Math.max(0.4, Math.min(160.0, objCamDist * 0.78));
            else camDist = Math.max(0.8, Math.min(120.0, camDist * 0.78));
          } else if (cmdType === 'zoom-out') {
            if (isObj) objCamDist = Math.max(0.4, Math.min(160.0, objCamDist * 1.28));
            else camDist = Math.max(0.8, Math.min(120.0, camDist * 1.28));
          } else if (cmdType === 'fit' || (isObj && (cmdType === 'center' || cmdType === 'reset'))) {
            if (fitBounds?.bounds) {
              const fitted = computeFitCameraForBounds(fitBounds.bounds, (52 * Math.PI) / 180, cssW / Math.max(1, cssH));
              if (isObj) {
                objCamTarget = fitted.target;
                objCamDist = fitted.dist;
              } else {
                camTarget = fitted.target;
                camDist = fitted.dist;
              }
            }
          } else if (cmdType === 'center' && selectedRef) {
            const p = selectedRef.position || [0, 0, 0];
            camTarget = [p[0], p[1] + 0.5, p[2]];
            camDist = Math.min(camDist, 5.5);
          } else if (cmdType === 'top') {
            const p = selectedRef?.position || [0, 0, 0];
            camTarget = [p[0], 0, p[2]];
            camYaw = 0;
            camPitch = 1.48;
            camDist = 11.0;
          } else if (cmdType === 'reset') {
            camTarget = [0, 0.7, 0];
            camYaw = 0.45;
            camPitch = 0.44;
            camDist = 9.8;
          }
        }

        const { eye, vp } = getCameraState(cssW / cssH, st.previewMode);

        let gizmoDraws = [];
        if (st.previewMode === 'cell' && selectedRef && st.gizmoMode !== 'select') {
          const pivot = selectedRef.position || [0, 0, 0];
          const gScale = computeGizmoScale(eye, pivot);
          gizmoDraws = buildGizmoDraws(pivot, st.gizmoMode, gScale, activeAxis || hoveredAxis);
        } else if (st.previewMode === 'object' && st.gizmoMode === 'translate') {
          const emitPivot = getIsoLightEmitPivot(st);
          if (emitPivot) {
            const gScale = computeGizmoScale(eye, emitPivot);
            gizmoDraws = buildGizmoDraws(emitPivot, 'translate', gScale, activeAxis || hoveredAxis);
          }
        }

        let instCount = 0;
        const pushInstanceFloats = (
          m,
          a0, a1, a2, met,
          rgh, sss, tmp, flx,
          sr0, sr1, sr2, sr3,
          tf, gl, iw, iwg,
          mc, po, hm, rfl,
          e0, e1, e2, e3
        ) => {
          if (instCount >= MAX_INSTANCES) return;
          const b = instCount * 40;
          instStaging.set(m, b);
          instStaging[b + 16] = a0; instStaging[b + 17] = a1; instStaging[b + 18] = a2; instStaging[b + 19] = met;
          instStaging[b + 20] = rgh; instStaging[b + 21] = sss; instStaging[b + 22] = tmp; instStaging[b + 23] = flx;
          instStaging[b + 24] = sr0; instStaging[b + 25] = sr1; instStaging[b + 26] = sr2; instStaging[b + 27] = sr3;
          instStaging[b + 28] = tf; instStaging[b + 29] = gl; instStaging[b + 30] = iw; instStaging[b + 31] = iwg;
          instStaging[b + 32] = mc; instStaging[b + 33] = po; instStaging[b + 34] = hm; instStaging[b + 35] = rfl;
          instStaging[b + 36] = e0; instStaging[b + 37] = e1; instStaging[b + 38] = e2; instStaging[b + 39] = e3;
          instCount += 1;
        };
        frameCounter += 1;
        const usedMeshKeys = new Set(['__box__']);
        const renderDraws = draws.slice(0, MAX_INSTANCES);
        for (const d of renderDraws) {
          const meshKey = drawMeshKey(d);
          const mSig = morphSignature(d.morphWeights);
          d._meshKey = meshKey;
          let resolvedParsed = null;
          if (d.meshPath) {
            const requestPath = `${d.meshPath}?rev=${assetRev}`;
            usedMeshKeys.add(meshKey);
            const cachedParsed = getCachedParsedGlb(requestPath);
            if (cachedParsed) {
              resolvedParsed = getSkinnedParsed(cachedParsed, d.skeletonDef || st.catalog?.skeleton);
            }
            const activeClothSim = d.yamlClothSim || resolvedParsed?.clothSim;
            if (resolvedParsed && activeClothSim?.enabled && (resolvedParsed.attachSocket || resolvedParsed.joints?.length)) {
              const clothKey = `dynCloth::${d.refId || st.selectedObjectId || 'iso'}::${d.slotName || 'part'}::${d.meshPath}`;
              let cState = dynamicClothStates.get(clothKey);
              if (!cState) {
                cState = createSocketClothState(resolvedParsed, activeClothSim, '');
                dynamicClothStates.set(clothKey, cState);
              } else {
                cState.config = activeClothSim;
              }
              if (!resolvedParsed.attachSocket && cState.morphSig !== mSig) {
                const evalMorphed = mSig ? evaluateMorphedGlb(resolvedParsed, d.morphWeights) : null;
                updateSocketClothMorph(
                  cState,
                  evalMorphed ? evalMorphed.positions : resolvedParsed.positions,
                  mSig,
                  d.animEval || null
                );
              }
              const clothEvaluated = stepSocketClothState(cState, d.skeletonDef || st.catalog?.skeleton, d.animEval || null, frameDt);
              uploadMesh(clothKey, clothEvaluated, 'cloth');
              d._meshKey = clothKey;
              d._isDynamicCloth = true;
              usedMeshKeys.add(clothKey);
            } else {
              const existingGpu = gpuMeshes.get(meshKey);
              if (existingGpu && existingGpu.morphSig === mSig) {
                existingGpu.lastUsedFrame = frameCounter;
              } else if (resolvedParsed) {
                uploadMesh(meshKey, evaluateMorphedGlb(resolvedParsed, mSig ? d.morphWeights : null), mSig);
              } else {
                const pendingKey = `${assetRev}:${d.meshPath}`;
                if (!pendingMeshes.has(pendingKey)) {
                  pendingMeshes.add(pendingKey);
                  void fetchGlbMesh(requestPath).then((parsed) => {
                    pendingMeshes.delete(pendingKey);
                    if (parsed && !destroyed && !deviceLost && (Number(getState().assetRev) || 0) === assetRev) {
                      const skinParsed = getSkinnedParsed(parsed, d.skeletonDef || getState().catalog?.skeleton);
                      const clCfg = d.yamlClothSim || skinParsed?.clothSim;
                      if (clCfg?.enabled && (skinParsed?.attachSocket || skinParsed?.joints?.length)) return;
                      uploadMesh(meshKey, evaluateMorphedGlb(skinParsed, mSig ? d.morphWeights : null), mSig);
                    }
                  });
                }
              }
            }
          }
          if (d.jiggleMeta && d.paletteOffset >= 0) {
            stepPreviewActorJiggle(d.jiggleMeta, d.paletteOffset, frameDt);
          }
          const nj = resolvedParsed?.skinJoints?.length || 0;
          const palSlice =
            nj > 0 && paletteCursor + nj <= MAX_PALETTE_MATS
              ? paletteStaging.subarray(paletteCursor * 16, (paletteCursor + nj) * 16)
              : null;
          const vis = resolveDrawInstanceVisuals(
            d,
            resolvedParsed,
            st.catalog?.skeleton,
            timeS,
            palSlice
          );
          let palOff = vis.paletteOffset;
          if (vis.attachmentPalette && palSlice) {
            palOff = paletteCursor;
            paletteCursor += nj;
          } else if (vis.useHairShaderJiggle) {
            palOff = -(vis.paletteOffset + 2.0);
          } else if (resolvedParsed?.attachSocket) {
            palOff = -1.0;
          }
          const m = vis.modelMatrix;
          const useBodyJiggle = vis.useBodyJiggle;
          const er = vis.elemRatios || [0, 0, 0, 0];
          const sp = vis.skinPaths;
          const hasMaps = Boolean(sp && (sp.albedo || sp.normal || sp.sss || sp.emissive));
          d.skinPaths = sp;
          const rFloorBase = vis.matClass === 1.0 ? 0.24 : 0.04;
          const rFloorSigned = (useBodyJiggle || vis.useHairShaderJiggle) ? -rFloorBase : rFloorBase;
          pushInstanceFloats(
            m,
            vis.albedo[0], vis.albedo[1], vis.albedo[2], vis.metallic,
            vis.roughness, vis.matClass === 1.0 ? 0.65 : 0.25, d.tempK, d.flux,
            0.0, 0.0, 0.0, 0.0,
            d.thinFilm, d.glint ?? 0.0, d.isWater, d.isWing,
            vis.matClass || 0.0, palOff, hasMaps ? 1.0 : 0.0, rFloorSigned,
            er[0], er[1], er[2], er[3]
          );
        }

        const gizmoBudget = Math.max(0, MAX_INSTANCES - renderDraws.length);
        const renderGizmoDraws = gizmoDraws.slice(0, gizmoBudget);
        for (const g of renderGizmoDraws) {
          pushInstanceFloats(
            g.model,
            g.color[0], g.color[1], g.color[2], 0.0,
            1.0, 0.0, 1500.0, 2.0,
            0.0, 0.0, 1.0, 0.0,
            0.0, 0.0, 0.0, 0.0,
            0.0, -1.0, 0.0, 0.04,
            0.0, 0.0, 0.0, 0.0
          );
        }

        if (instCount > 0) {
          device.queue.writeBuffer(instBuf, 0, instStaging.subarray(0, instCount * 40));
        }
        if (paletteCursor > 0) {
          device.queue.writeBuffer(paletteBuf, 0, paletteStaging.subarray(0, paletteCursor * 16));
        }

        const lightSlice = lights.slice(0, 256);
        for (let li = 0; li < lightSlice.length; li += 1) {
          const l = lightSlice[li];
          const b = li * 32;
          lightStaging[b + 0] = l.position[0]; lightStaging[b + 1] = l.position[1]; lightStaging[b + 2] = l.position[2]; lightStaging[b + 3] = l.radiusM;
          lightStaging[b + 4] = l.colorLinear[0]; lightStaging[b + 5] = l.colorLinear[1]; lightStaging[b + 6] = l.colorLinear[2]; lightStaging[b + 7] = l.lumenFade;
          lightStaging[b + 8] = l.direction[0]; lightStaging[b + 9] = l.direction[1]; lightStaging[b + 10] = l.direction[2]; lightStaging[b + 11] = l.innerCos;
          lightStaging[b + 12] = l.isSpot ? 1.0 : 0.0; lightStaging[b + 13] = l.outerCos; lightStaging[b + 14] = -1.0; lightStaging[b + 15] = l.sourceRadiusM;
          lightStaging[b + 16] = 1; lightStaging[b + 17] = 0; lightStaging[b + 18] = 0; lightStaging[b + 19] = 0;
          lightStaging[b + 20] = 0; lightStaging[b + 21] = 1; lightStaging[b + 22] = 0; lightStaging[b + 23] = 0;
          lightStaging[b + 24] = 0; lightStaging[b + 25] = 0; lightStaging[b + 26] = 1; lightStaging[b + 27] = 0;
          lightStaging[b + 28] = 0; lightStaging[b + 29] = 0; lightStaging[b + 30] = 0; lightStaging[b + 31] = 1;
        }
        if (lightSlice.length > 0) {
          device.queue.writeBuffer(lightBuf, 0, lightStaging.subarray(0, lightSlice.length * 32));
        }

        const toonRec = (st.catalog?.records || []).find(
          (r) => !r.deleted && !r.disabled && r.record_type === 'Shader' && r.data?.feature === 'StylizedToon' && r.data?.enabled
        );
        const activeCellRec =
          st.previewMode !== 'object'
            ? (st.catalog?.records || []).find((r) => r.record_type === 'Cell' && r.editor_id === st.activeCellId)
            : null;
        const wpSpec = activeCellRec?.data?.water_pool || null;
        const poolSurfY = wpSpec ? (Number(wpSpec.center?.[1]) || 0) + (Number(wpSpec.size?.[1]) || 0) * 0.5 + 0.02 : -9999.0;
        const poolBoundsXz = wpSpec
          ? [
              (Number(wpSpec.center?.[0]) || 0) - (Number(wpSpec.size?.[0]) || 0) * 0.5,
              (Number(wpSpec.center?.[2]) || 0) - (Number(wpSpec.size?.[2]) || 0) * 0.5,
              (Number(wpSpec.center?.[0]) || 0) + (Number(wpSpec.size?.[0]) || 0) * 0.5,
              (Number(wpSpec.center?.[2]) || 0) + (Number(wpSpec.size?.[2]) || 0) * 0.5,
            ]
          : [0, 0, 0, 0];
        const rimStr = Number(toonRec?.data?.settings?.rim_strength ?? 0.42);
        const waterCausticStr = Number(toonRec?.data?.settings?.water_caustic_strength ?? 0.85);

        const cutaway = computeCellCeilingCutaway({
          previewMode: st.previewMode,
          eye,
          camPitch,
          camDist,
          cellData: activeCellRec?.data,
          activePlane: st.activePlane,
          hideAbovePlane: st.hideAbovePlane,
        });
        uBuf.set(vp, 0);
        uBuf.set([eye[0], eye[1], eye[2], timeS], 16);
        uBuf.set([dialTop[0], dialTop[1], dialTop[2], grade.exposure], 20);
        uBuf.set([dialBottom[0], dialBottom[1], dialBottom[2], Math.min(lights.length, 256)], 24);
        uBuf.set([grade.accentRgb[0], grade.accentRgb[1], grade.accentRgb[2], st.abBypass ? 1.0 : 0.0], 28);
        uBuf.set([0.65, 1.0, cutaway.ceilingClipY != null ? cutaway.ceilingClipY : 0.0, 0.0], 32);
        uBuf.set([
          dialTop[0] * 0.52 + dialBottom[0] * 0.14,
          dialTop[1] * 0.55 + dialBottom[1] * 0.14,
          dialTop[2] * 0.58 + dialBottom[2] * 0.14,
          grade.fogDensity,
        ], 36);
        uBuf.set([toonRec ? 1.0 : 0.0, poolSurfY, rimStr, waterCausticStr], 40);
        uBuf.set(poolBoundsXz, 44);
        uBuf.set(cutaway.cutawayXz || [-1e6, 1e6, -1e6, 1e6], 48);
        device.queue.writeBuffer(uniformBuf, 0, uBuf);

        postUBuf[0] = grade.exposure;
        postUBuf[1] = grade.bloomIntensity;
        postUBuf[2] = grade.bloomThreshold;
        postUBuf[3] = format.endsWith('-srgb') ? 1.0 : 0.0;
        postUBuf[4] = grade.contrast;
        postUBuf[5] = 0.10;
        postUBuf[6] = 0.0;
        postUBuf[7] = 0.0;
        device.queue.writeBuffer(postUniformBuf, 0, postUBuf);

        let wireVertCount = 0;
        const wireArrays = [];
        if (st.showLightRadii !== false && lights.length > 0) {
          wireArrays.push(buildLightWireframeVertices(lights));
        }
        const gridAndGhost = buildGridAndPlacementWireframe(
          st,
          placementDragEditorId,
          placementDragRecord
        );
        if (gridAndGhost.length > 0) {
          wireArrays.push(gridAndGhost);
        }
        if (wireArrays.length > 0) {
          const combined = new Float32Array(
            wireArrays.reduce((sum, arr) => sum + arr.length, 0)
          );
          let offset = 0;
          for (const arr of wireArrays) {
            combined.set(arr, offset);
            offset += arr.length;
          }
          wireVertCount = Math.min(
            combined.length / 6,
            Math.floor(wireBuf.size / 24)
          );
          if (wireVertCount > 0) {
            device.queue.writeBuffer(wireBuf, 0, combined.subarray(0, wireVertCount * 6));
          }
        }

        const enc = device.createCommandEncoder();
        const pass = enc.beginRenderPass({
          colorAttachments: [
            {
              view: hdrView,
              clearValue: { r: 0.008, g: 0.006, b: 0.015, a: 1.0 },
              loadOp: 'clear',
              storeOp: 'store',
            },
          ],
          depthStencilAttachment: {
            view: depthView,
            depthClearValue: 0.0,
            depthLoadOp: 'clear',
            depthStoreOp: 'store',
          },
        });
        pass.setBindGroup(0, sceneBg);
        const emitDraw = (d, idx) => {
          const gm =
            (d._meshKey && gpuMeshes.get(d._meshKey)) ||
            (d.meshPath && gpuMeshes.get(`${d.meshPath}::`)) ||
            gpuMeshes.get('__box__');
          pass.setBindGroup(1, getSkinBindGroup(d.skinPaths));
          pass.setVertexBuffer(0, gm.vbuf);
          pass.setIndexBuffer(gm.ibuf, 'uint32');
          pass.drawIndexed(gm.count, 1, 0, 0, idx);
        };
        const isTransparentDraw = (d) => d.isWater > 0.5 || d.isWing > 0.5;
        const isCutoutDraw = (d) => !isTransparentDraw(d) && Boolean(d.isFaceDecal || (d.isApparel && d.skinPaths?.albedo));

        pass.setPipeline(pipeline);
        renderDraws.forEach((d, idx) => {
          if (!isTransparentDraw(d) && !isCutoutDraw(d)) emitDraw(d, idx);
        });

        pass.setPipeline(cutoutPipeline);
        renderDraws.forEach((d, idx) => {
          if (isCutoutDraw(d)) emitDraw(d, idx);
        });

        const transEntries = renderDraws
          .map((d, idx) => ({ d, idx }))
          .filter(({ d }) => isTransparentDraw(d));
        transEntries.sort((a, b) => {
          const dist2 = (p) => {
            const dx = (p?.[0] || 0) - eye[0];
            const dy = (p?.[1] || 0) - eye[1];
            const dz = (p?.[2] || 0) - eye[2];
            return dx * dx + dy * dy + dz * dz;
          };
          return dist2(b.d.pos) - dist2(a.d.pos);
        });
        pass.setPipeline(transparentPipeline);
        for (const { d, idx } of transEntries) {
          emitDraw(d, idx);
        }

        if (wireVertCount > 0) {
          pass.setPipeline(wirePipeline);
          pass.setBindGroup(0, wireBindGroup);
          pass.setVertexBuffer(0, wireBuf);
          pass.draw(wireVertCount);
        }

        if (renderGizmoDraws.length > 0) {
          const box = gpuMeshes.get('__box__');
          pass.setPipeline(gizmoPipeline);
          pass.setBindGroup(0, sceneBg);
          pass.setBindGroup(1, defaultSkinBg);
          pass.setVertexBuffer(0, box.vbuf);
          pass.setIndexBuffer(box.ibuf, 'uint32');
          const baseIdx = renderDraws.length;
          for (let i = 0; i < renderGizmoDraws.length; i += 1) {
            pass.drawIndexed(box.count, 1, 0, 0, baseIdx + i);
          }
        }

        pass.end();

        const postPass = enc.beginRenderPass({
          colorAttachments: [
            {
              view: ctx.getCurrentTexture().createView(),
              clearValue: { r: 0, g: 0, b: 0, a: 1 },
              loadOp: 'clear',
              storeOp: 'store',
            },
          ],
        });
        postPass.setPipeline(postPipeline);
        postPass.setBindGroup(0, postBg);
        postPass.draw(3);
        postPass.end();

        device.queue.submit([enc.finish()]);
        for (const [key, entry] of gpuMeshes) {
          if (key === '__box__' || usedMeshKeys.has(key)) continue;
          const idleFrames = frameCounter - (entry.lastUsedFrame || 0);
          if (idleFrames > 180 || gpuMeshes.size > 96) {
            entry.vbuf.destroy();
            entry.ibuf.destroy();
            gpuMeshes.delete(key);
          }
        }

        const modeLabel = st.gizmoMode.toUpperCase();
        const selLabel = selectedRef
          ? `${selectedRef.ref_id} [${(selectedRef.position || [0, 0, 0]).map((n) => Number(n).toFixed(2)).join(', ')}]`
          : 'None';
        const hasWallCutaway =
          cutaway.cutawayXz &&
          (cutaway.cutawayXz[0] > -1e5 ||
            cutaway.cutawayXz[1] < 1e5 ||
            cutaway.cutawayXz[2] > -1e5 ||
            cutaway.cutawayXz[3] < 1e5);
        const cutawayHud = cutaway.hideCeiling || hasWallCutaway ? ' | Cutaway' : '';
        hud.hidden = st.showViewportHud === false;
        hud.textContent = `${st.previewMode === 'object' ? st.selectedObjectId : st.activeCellId} | Gizmo: ${modeLabel} | Snap: ${st.snapGrid ? `${st.gridStep}m` : 'Off'} | Plane: ${Number(st.activePlane) || 0}${st.hideAbovePlane ? ' (hide above)' : ''}${cutawayHud} | Lights: ${lights.length}${st.showLightRadii === false ? ' (Hidden)' : ''} | Sel: ${selLabel} | [E] Move [W] Rot [2] Scale [Q] Snap [L] Lights [F] Floor`;
        } catch (err) {
          if (!destroyed) {
            hud.textContent = `WebGPU Error: ${err?.message || String(err)}`;
            deviceLost = true;
          }
        }
        if (!destroyed && !deviceLost) {
          rafId = globalThis.requestAnimationFrame?.(renderFrame);
        }
      };
      rafId = globalThis.requestAnimationFrame?.(renderFrame);
    } catch (err) {
      if (!destroyed) {
        hud.textContent = `WebGPU Error: ${err.message}`;
        deviceLost = true;
      }
    }
  })();

  return {
    isWebGpuActive: true,
    destroy() {
      destroyed = true;
      resizeObserver?.disconnect?.();
      if (rafId != null) globalThis.cancelAnimationFrame?.(rafId);
      rafId = null;
      wrap.removeEventListener('dragover', onDragOver);
      wrap.removeEventListener('dragleave', onDragLeave);
      wrap.removeEventListener('drop', onDrop);
      wrap.removeEventListener('wheel', onWrapWheel);
      canvas.removeEventListener('contextmenu', onContextMenu);
      canvas.removeEventListener('pointerdown', onPointerDown);
      globalThis.removeEventListener?.('pointermove', onPointerMove);
      globalThis.removeEventListener?.('pointerup', onPointerUp);
      canvas.removeEventListener('wheel', onWheel);
      gpuCleanup?.();
      gpuCleanup = null;
      hostEl.replaceChildren();
    },
  };
}
