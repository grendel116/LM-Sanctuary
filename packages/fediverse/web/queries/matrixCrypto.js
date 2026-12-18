// SPDX-License-Identifier: CC0-1.0
/**
 * Clean-room WebCrypto implementation of Matrix E2EE (`spec.matrix.org`):
 * - Canonical JSON, unpadded Base64 / Base64url, Ed25519 object signing & verification
 * - Vault E2EE state persistence (via Sanctuary vault queries) + device identity & signed OTKs
 * - Megolm (`m.megolm.v1.aes-sha2`) 4-part hash ratchet + session import/export
 * - Olm (`m.olm.v1.curve25519-aes-sha2`) X25519 3DH + Double Ratchet for `to_device` room keys
 * - Encrypted attachments (`m.EncryptedFile` v2, AES-256-CTR + SHA-256 pre-verification)
 * - Short Authentication String (`m.key.verification.sas.v1`) 7-emoji & 3-decimal verification
 */

import {
  deleteMatrixE2eeState,
  fetchMatrixE2eeState,
  saveMatrixE2eeState,
} from '#fediverse/queries/socialVault.js';

const TEXT_ENCODER = new TextEncoder();
const TEXT_DECODER = new TextDecoder('utf-8', { fatal: true });
const ZERO_SALT_32 = new Uint8Array(32);
const INFO_MEGOLM_KEYS = TEXT_ENCODER.encode('MEGOLM_KEYS');
const INFO_OLM_ROOT = TEXT_ENCODER.encode('OLM_ROOT');
const INFO_OLM_RATCHET = TEXT_ENCODER.encode('OLM_RATCHET');
const INFO_OLM_KEYS = TEXT_ENCODER.encode('OLM_KEYS');
const MEGOLM_HASH_SEEDS = [
  new Uint8Array([0x00]),
  new Uint8Array([0x01]),
  new Uint8Array([0x02]),
  new Uint8Array([0x03]),
];
const OLM_MSG_KEY_SEED = new Uint8Array([0x01]);
const OLM_CHAIN_KEY_SEED = new Uint8Array([0x02]);
const MAX_OLM_SKIPPED_KEYS = 40;

const vaultStateMemoryCache = new Map();

function subtle() {
  const s = globalThis.crypto?.subtle;
  if (!s) throw new Error('WebCrypto subtle API is unavailable');
  return s;
}

function toUint8Array(input) {
  if (input instanceof Uint8Array) return input;
  if (input instanceof ArrayBuffer) return new Uint8Array(input);
  if (ArrayBuffer.isView(input)) {
    return new Uint8Array(input.buffer, input.byteOffset, input.byteLength);
  }
  throw new TypeError('Expected Uint8Array or ArrayBuffer');
}

function safeView(bytes) {
  const u8 = toUint8Array(bytes);
  return u8.byteOffset === 0 && u8.byteLength === u8.buffer.byteLength ? u8 : u8.slice();
}

function concatBytes(...arrays) {
  let total = 0;
  for (const a of arrays) total += a.length;
  const out = new Uint8Array(total);
  let offset = 0;
  for (const a of arrays) {
    out.set(a, offset);
    offset += a.length;
  }
  return out;
}

function constantTimeEqual(a, b) {
  if (!(a instanceof Uint8Array) || !(b instanceof Uint8Array) || a.length !== b.length) {
    return false;
  }
  let diff = 0;
  for (let i = 0; i < a.length; i += 1) {
    diff |= a[i] ^ b[i];
  }
  return diff === 0;
}

function isAllZero(bytes) {
  let acc = 0;
  for (let i = 0; i < bytes.length; i += 1) acc |= bytes[i];
  return acc === 0;
}

// ============================================================================
// a) Base64 / Base64url / Canonical Matrix JSON / Ed25519 Signing
// ============================================================================

export function encodeUnpaddedBase64(bytes) {
  const u8 = toUint8Array(bytes);
  let binary = '';
  const chunk = 0x8000;
  for (let i = 0; i < u8.length; i += chunk) {
    binary += String.fromCharCode(...u8.subarray(i, i + chunk));
  }
  return btoa(binary).replace(/=+$/, '');
}

export function decodeUnpaddedBase64(str) {
  if (typeof str !== 'string') throw new TypeError('Base64 input must be a string');
  const clean = str.trim().replace(/=+$/, '');
  if (clean.length === 0) return new Uint8Array(0);
  if (clean.length % 4 === 1 || !/^[A-Za-z0-9+/]+$/.test(clean)) {
    throw new Error('Invalid Base64 string');
  }
  const padded = clean + '='.repeat((4 - (clean.length % 4)) % 4);
  const binary = atob(padded);
  const out = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) {
    out[i] = binary.charCodeAt(i);
  }
  return out;
}

export function encodeBase64Url(bytes) {
  return encodeUnpaddedBase64(bytes).replace(/\+/g, '-').replace(/\//g, '_');
}

export function decodeBase64Url(str) {
  if (typeof str !== 'string') throw new TypeError('Base64url input must be a string');
  const clean = str.trim().replace(/=+$/, '');
  if (clean.length === 0) return new Uint8Array(0);
  if (!/^[A-Za-z0-9\-_]+$/.test(clean)) {
    throw new Error('Invalid Base64url string');
  }
  return decodeUnpaddedBase64(clean.replace(/-/g, '+').replace(/_/g, '/'));
}

function compareCodePointOrder(a, b) {
  if (a === b) return 0;
  let i = 0;
  let j = 0;
  while (i < a.length && j < b.length) {
    const ca = a.codePointAt(i);
    const cb = b.codePointAt(j);
    if (ca !== cb) return ca - cb;
    i += ca > 0xffff ? 2 : 1;
    j += cb > 0xffff ? 2 : 1;
  }
  return a.length - b.length;
}

function serializeCanonicalValue(val, isRootObject) {
  if (val === null) return 'null';
  const t = typeof val;
  if (t === 'boolean') return val ? 'true' : 'false';
  if (t === 'string') return JSON.stringify(val);
  if (t === 'number') {
    if (!Number.isSafeInteger(val)) {
      throw new TypeError('Matrix Canonical JSON numbers must be safe integers within [-2^53+1, 2^53-1]');
    }
    return Object.is(val, -0) ? '0' : String(val);
  }
  if (Array.isArray(val)) {
    const items = val.map((item) => (item === undefined ? 'null' : serializeCanonicalValue(item, false)));
    return `[${items.join(',')}]`;
  }
  if (t === 'object') {
    const keys = Object.keys(val)
      .filter((k) => {
        if (val[k] === undefined) return false;
        if (isRootObject && (k === 'signatures' || k === 'unsigned')) return false;
        return true;
      })
      .sort(compareCodePointOrder);
    const parts = keys.map((k) => `${JSON.stringify(k)}:${serializeCanonicalValue(val[k], false)}`);
    return `{${parts.join(',')}}`;
  }
  throw new TypeError(`Unsupported type in Matrix Canonical JSON: ${t}`);
}

export function canonicalMatrixJson(obj, options = {}) {
  const stripTopLevel = options?.stripSigningFields !== false;
  return serializeCanonicalValue(obj, stripTopLevel && obj !== null && typeof obj === 'object' && !Array.isArray(obj));
}

function normalizeSignatureKeyId(keyId) {
  const clean = String(keyId || '').trim();
  if (!clean) throw new Error('Matrix signature keyId is required');
  return clean.includes(':') ? clean : `ed25519:${clean}`;
}

async function importEd25519PrivateKey(privateKey) {
  if (privateKey && typeof privateKey === 'object' && privateKey.type === 'private' && privateKey.algorithm) {
    return privateKey;
  }
  if (privateKey && typeof privateKey === 'object' && privateKey.kty === 'OKP') {
    return subtle().importKey(
      'jwk',
      { kty: 'OKP', crv: 'Ed25519', d: privateKey.d, x: privateKey.x, ext: true },
      { name: 'Ed25519' },
      false,
      ['sign']
    );
  }
  throw new TypeError('Ed25519 privateKey must be a CryptoKey or OKP JWK');
}

async function importEd25519PublicKey(publicKey) {
  if (publicKey && typeof publicKey === 'object' && publicKey.type === 'public' && publicKey.algorithm) {
    return publicKey;
  }
  if (publicKey && typeof publicKey === 'object' && publicKey.kty === 'OKP') {
    return subtle().importKey(
      'jwk',
      { kty: 'OKP', crv: 'Ed25519', x: publicKey.x, ext: true },
      { name: 'Ed25519' },
      false,
      ['verify']
    );
  }
  const raw = typeof publicKey === 'string' ? decodeUnpaddedBase64(publicKey) : toUint8Array(publicKey);
  if (raw.length !== 32) throw new Error('Ed25519 public key must be 32 bytes');
  return subtle().importKey('raw', safeView(raw), { name: 'Ed25519' }, false, ['verify']);
}

async function importX25519PrivateKey(privateKey) {
  if (privateKey && typeof privateKey === 'object' && privateKey.type === 'private' && privateKey.algorithm) {
    return privateKey;
  }
  if (privateKey && typeof privateKey === 'object' && privateKey.kty === 'OKP') {
    return subtle().importKey(
      'jwk',
      { kty: 'OKP', crv: 'X25519', d: privateKey.d, x: privateKey.x, ext: true },
      { name: 'X25519' },
      false,
      ['deriveBits']
    );
  }
  throw new TypeError('X25519 privateKey must be a CryptoKey or OKP JWK');
}

async function importX25519PublicKey(publicKey) {
  if (publicKey && typeof publicKey === 'object' && publicKey.type === 'public' && publicKey.algorithm) {
    return publicKey;
  }
  const raw = typeof publicKey === 'string' ? decodeUnpaddedBase64(publicKey) : toUint8Array(publicKey);
  if (raw.length !== 32) throw new Error('X25519 public key must be 32 bytes');
  return subtle().importKey('raw', safeView(raw), { name: 'X25519' }, false, []);
}

async function generateEd25519Identity() {
  const kp = await subtle().generateKey({ name: 'Ed25519' }, true, ['sign', 'verify']);
  const pubRaw = new Uint8Array(await subtle().exportKey('raw', kp.publicKey));
  const privJwk = await subtle().exportKey('jwk', kp.privateKey);
  return {
    publicKeyBytes: pubRaw,
    publicKeyBase64: encodeUnpaddedBase64(pubRaw),
    privateJwk: { kty: 'OKP', crv: 'Ed25519', d: privJwk.d, x: privJwk.x },
    privateCryptoKey: kp.privateKey,
  };
}

async function generateX25519KeyPair() {
  const kp = await subtle().generateKey({ name: 'X25519' }, true, ['deriveBits']);
  const pubRaw = new Uint8Array(await subtle().exportKey('raw', kp.publicKey));
  const privJwk = await subtle().exportKey('jwk', kp.privateKey);
  return {
    publicKeyBytes: pubRaw,
    publicKeyBase64: encodeUnpaddedBase64(pubRaw),
    privateJwk: { kty: 'OKP', crv: 'X25519', d: privJwk.d, x: privJwk.x },
    privateCryptoKey: kp.privateKey,
  };
}

async function x25519Ecdh(privateKeyOrJwk, publicKeyB64OrBytes) {
  const priv = await importX25519PrivateKey(privateKeyOrJwk);
  const pub = await importX25519PublicKey(publicKeyB64OrBytes);
  const shared = new Uint8Array(await subtle().deriveBits({ name: 'X25519', public: pub }, priv, 256));
  if (shared.length !== 32 || isAllZero(shared)) {
    throw new Error('Rejected low-order X25519 shared secret');
  }
  return shared;
}

export async function signMatrixJson(obj, optsOrUserId, maybeKeyId, maybePrivateKey) {
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) {
    throw new TypeError('signMatrixJson requires a plain object');
  }
  const opts = typeof optsOrUserId === 'string'
    ? { userId: optsOrUserId, keyId: maybeKeyId, privateKey: maybePrivateKey }
    : (optsOrUserId || {});
  const userId = String(opts.userId || '').trim();
  if (!userId) throw new Error('signMatrixJson requires userId');
  const fullKeyId = normalizeSignatureKeyId(opts.keyId || opts.deviceId);
  const cryptoPriv = await importEd25519PrivateKey(opts.privateKey);

  const canonicalBytes = TEXT_ENCODER.encode(canonicalMatrixJson(obj));
  const sigBuf = await subtle().sign({ name: 'Ed25519' }, cryptoPriv, canonicalBytes);
  const sigBase64 = encodeUnpaddedBase64(new Uint8Array(sigBuf));

  const prevSigs = obj.signatures && typeof obj.signatures === 'object' ? obj.signatures : {};
  const userSigs = prevSigs[userId] && typeof prevSigs[userId] === 'object' ? prevSigs[userId] : {};
  return {
    ...obj,
    signatures: {
      ...prevSigs,
      [userId]: {
        ...userSigs,
        [fullKeyId]: sigBase64,
      },
    },
  };
}

export async function verifyMatrixJsonSignature(obj, optsOrUserId, maybeKeyId, maybePublicKey) {
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return false;
  const opts = typeof optsOrUserId === 'string'
    ? { userId: optsOrUserId, keyId: maybeKeyId, publicKey: maybePublicKey }
    : (optsOrUserId || {});
  const userId = String(opts.userId || '').trim();
  if (!userId) return false;
  const fullKeyId = normalizeSignatureKeyId(opts.keyId || opts.deviceId);
  const sigBase64 = obj.signatures?.[userId]?.[fullKeyId];
  if (typeof sigBase64 !== 'string' || !sigBase64) return false;

  try {
    const sigBytes = decodeUnpaddedBase64(sigBase64);
    if (sigBytes.length !== 64) return false;
    const cryptoPub = await importEd25519PublicKey(opts.publicKey);
    const canonicalBytes = TEXT_ENCODER.encode(canonicalMatrixJson(obj));
    return await subtle().verify({ name: 'Ed25519' }, cryptoPub, safeView(sigBytes), canonicalBytes);
  } catch {
    return false;
  }
}

// ============================================================================
// b) Vault State Persistence & Device Identity / One-Time Keys
// ============================================================================

function normalizeAccountId(accountId) {
  const clean = String(accountId || '').trim();
  if (!clean) throw new Error('Matrix accountId is required');
  return clean;
}

function buildVaultReqOpts(options = {}) {
  const reqOpts = {
    timeoutMs: options.timeoutMs ?? 10000,
  };
  if (options.baseUrl) reqOpts.nodeUrl = String(options.baseUrl).trim().replace(/\/+$/, '');
  if (options.headers) reqOpts.headers = options.headers;
  if (options.fetchImpl) reqOpts.fetchImpl = options.fetchImpl;
  return reqOpts;
}

export function clearMatrixCryptoMemoryCache(accountId) {
  if (accountId === undefined) {
    vaultStateMemoryCache.clear();
  } else {
    vaultStateMemoryCache.delete(String(accountId || '').trim());
  }
}

export async function loadVaultMatrixCryptoState(accountId, options = {}) {
  const id = normalizeAccountId(accountId);
  if (!options.forceRefresh && vaultStateMemoryCache.has(id)) {
    return vaultStateMemoryCache.get(id);
  }
  try {
    const res = await fetchMatrixE2eeState(id, buildVaultReqOpts(options));
    const state = res && typeof res === 'object' && res.state && typeof res.state === 'object'
      ? res.state
      : null;
    if (state) {
      ensureStateCollections(state);
      vaultStateMemoryCache.set(id, state);
    } else {
      vaultStateMemoryCache.delete(id);
    }
    return state;
  } catch (err) {
    if (err?.status === 503 || err?.status === 401 || err?.status === 403) {
      vaultStateMemoryCache.delete(id);
    }
    throw err;
  }
}

export async function saveVaultMatrixCryptoState(accountId, state, options = {}) {
  const id = normalizeAccountId(accountId);
  if (!state || typeof state !== 'object' || Array.isArray(state)) {
    throw new TypeError('Matrix crypto state must be a plain object');
  }
  try {
    await saveMatrixE2eeState(id, state, buildVaultReqOpts(options));
    vaultStateMemoryCache.set(id, state);
    return state;
  } catch (err) {
    if (err?.status === 503 || err?.status === 401 || err?.status === 403) {
      vaultStateMemoryCache.delete(id);
    }
    throw err;
  }
}

export async function deleteVaultMatrixCryptoState(accountId, options = {}) {
  const id = normalizeAccountId(accountId);
  vaultStateMemoryCache.delete(id);
  return deleteMatrixE2eeState(id, buildVaultReqOpts(options));
}

function ensureStateCollections(state) {
  if (!state.oneTimeKeys || typeof state.oneTimeKeys !== 'object') state.oneTimeKeys = {};
  if (!Number.isInteger(state.nextOneTimeKeyCounter) || state.nextOneTimeKeyCounter < 0) {
    state.nextOneTimeKeyCounter = 0;
  }
  if (!state.outboundMegolmSessions || typeof state.outboundMegolmSessions !== 'object') {
    state.outboundMegolmSessions = {};
  }
  if (!state.inboundMegolmSessions || typeof state.inboundMegolmSessions !== 'object') {
    state.inboundMegolmSessions = {};
  }
  if (!state.olmSessions || typeof state.olmSessions !== 'object') {
    state.olmSessions = {};
  }
  return state;
}

function formatOneTimeKeyId(counter) {
  const buf = new Uint8Array(4);
  new DataView(buf.buffer).setUint32(0, counter >>> 0, false);
  return encodeUnpaddedBase64(buf);
}

export async function generateOneTimeKeys(state, count = 10) {
  if (!state?.deviceKeys?.ed25519PrivateJwk || !state.userId || !state.deviceId) {
    throw new Error('Matrix device identity must be initialized before generating one-time keys');
  }
  ensureStateCollections(state);
  const num = Math.max(0, Math.trunc(Number(count) || 0));
  const edPriv = await importEd25519PrivateKey(state.deviceKeys.ed25519PrivateJwk);
  const generated = {};

  for (let i = 0; i < num; i += 1) {
    state.nextOneTimeKeyCounter += 1;
    const keyId = formatOneTimeKeyId(state.nextOneTimeKeyCounter);
    const kp = await generateX25519KeyPair();
    const signedObject = await signMatrixJson(
      { key: kp.publicKeyBase64 },
      { userId: state.userId, keyId: state.deviceId, privateKey: edPriv }
    );
    state.oneTimeKeys[keyId] = {
      keyId,
      publicKey: kp.publicKeyBase64,
      privateJwk: kp.privateJwk,
      signedObject,
      published: false,
    };
    generated[`signed_curve25519:${keyId}`] = signedObject;
  }
  return generated;
}

export function buildKeysUploadPayload(state, options = {}) {
  if (!state?.deviceKeys?.signedDeviceKeys) {
    throw new Error('Matrix device identity is missing signed device_keys');
  }
  ensureStateCollections(state);
  const oneTimeKeys = {};
  for (const [keyId, entry] of Object.entries(state.oneTimeKeys)) {
    if (!entry?.signedObject) continue;
    if (options.onlyUnpublished && entry.published) continue;
    oneTimeKeys[`signed_curve25519:${keyId}`] = entry.signedObject;
  }
  const payload = { one_time_keys: oneTimeKeys };
  if (options.includeDeviceKeys !== false) {
    payload.device_keys = state.deviceKeys.signedDeviceKeys;
  }
  return payload;
}

function isRelativeUrlInNodeWithoutOrigin(err, options) {
  return (
    !options?.baseUrl
    && !options?.fetchImpl
    && !globalThis.location?.origin
    && err?.status === undefined
    && err?.cause instanceof TypeError
  );
}

export async function ensureMatrixDeviceIdentity({
  accountId,
  userId,
  deviceId,
  oneTimeKeyCount = 10,
  persist = true,
  ...fetchOptions
} = {}) {
  const cleanUserId = String(userId || '').trim();
  const cleanDeviceId = String(deviceId || '').trim();
  if (!cleanUserId || !cleanDeviceId) {
    throw new Error('userId and deviceId are required for Matrix device identity');
  }
  const cleanAccountId = accountId ? normalizeAccountId(accountId) : `${cleanUserId}|${cleanDeviceId}`;

  let state = null;
  let canPersistHttp = Boolean(persist && accountId);
  if (canPersistHttp) {
    try {
      state = await loadVaultMatrixCryptoState(cleanAccountId, fetchOptions);
    } catch (err) {
      if (isRelativeUrlInNodeWithoutOrigin(err, fetchOptions)) {
        canPersistHttp = false;
        state = vaultStateMemoryCache.get(cleanAccountId) || null;
      } else {
        throw err;
      }
    }
  } else if (vaultStateMemoryCache.has(cleanAccountId)) {
    state = vaultStateMemoryCache.get(cleanAccountId);
  }

  let dirty = false;
  if (
    !state
    || state.userId !== cleanUserId
    || state.deviceId !== cleanDeviceId
    || !state.deviceKeys?.ed25519PrivateJwk
    || !state.deviceKeys?.curve25519PrivateJwk
  ) {
    const preservedInbound = state?.inboundMegolmSessions && typeof state.inboundMegolmSessions === 'object'
      ? state.inboundMegolmSessions
      : {};
    const ed = await generateEd25519Identity();
    const curve = await generateX25519KeyPair();
    const unsignedDeviceKeys = {
      user_id: cleanUserId,
      device_id: cleanDeviceId,
      algorithms: [
        'm.olm.v1.curve25519-aes-sha2',
        'm.megolm.v1.aes-sha2',
      ],
      keys: {
        [`curve25519:${cleanDeviceId}`]: curve.publicKeyBase64,
        [`ed25519:${cleanDeviceId}`]: ed.publicKeyBase64,
      },
    };
    const signedDeviceKeys = await signMatrixJson(unsignedDeviceKeys, {
      userId: cleanUserId,
      keyId: cleanDeviceId,
      privateKey: ed.privateCryptoKey,
    });

    state = ensureStateCollections({
      version: 1,
      accountId: cleanAccountId,
      userId: cleanUserId,
      deviceId: cleanDeviceId,
      deviceKeys: {
        ed25519Public: ed.publicKeyBase64,
        ed25519PrivateJwk: ed.privateJwk,
        curve25519Public: curve.publicKeyBase64,
        curve25519PrivateJwk: curve.privateJwk,
        signedDeviceKeys,
      },
      oneTimeKeys: {},
      nextOneTimeKeyCounter: 0,
      outboundMegolmSessions: {},
      inboundMegolmSessions: preservedInbound,
      olmSessions: {},
    });
    dirty = true;
  } else {
    ensureStateCollections(state);
    if (!state.deviceKeys.signedDeviceKeys) {
      const unsignedDeviceKeys = {
        user_id: cleanUserId,
        device_id: cleanDeviceId,
        algorithms: [
          'm.olm.v1.curve25519-aes-sha2',
          'm.megolm.v1.aes-sha2',
        ],
        keys: {
          [`curve25519:${cleanDeviceId}`]: state.deviceKeys.curve25519Public,
          [`ed25519:${cleanDeviceId}`]: state.deviceKeys.ed25519Public,
        },
      };
      state.deviceKeys.signedDeviceKeys = await signMatrixJson(unsignedDeviceKeys, {
        userId: cleanUserId,
        keyId: cleanDeviceId,
        privateKey: state.deviceKeys.ed25519PrivateJwk,
      });
      dirty = true;
    }
  }

  if (Object.keys(state.oneTimeKeys).length === 0 && oneTimeKeyCount > 0) {
    await generateOneTimeKeys(state, oneTimeKeyCount);
    dirty = true;
  }

  vaultStateMemoryCache.set(cleanAccountId, state);
  if (dirty && canPersistHttp) {
    await saveVaultMatrixCryptoState(cleanAccountId, state, fetchOptions);
  }
  return state;
}

// ============================================================================
// Low-level Crypto Primitives (HKDF, HMAC, AES-256-CBC, Minimal Protobuf)
// ============================================================================

async function hmacSha256(keyBytes, dataBytes) {
  const cryptoKey = await subtle().importKey(
    'raw',
    safeView(keyBytes),
    { name: 'HMAC', hash: 'SHA-256' },
    false,
    ['sign']
  );
  return new Uint8Array(await subtle().sign('HMAC', cryptoKey, safeView(dataBytes)));
}

async function hkdfSha256(ikmBytes, saltBytes, infoBytes, byteLength) {
  const baseKey = await subtle().importKey('raw', safeView(ikmBytes), 'HKDF', false, ['deriveBits']);
  const bits = await subtle().deriveBits(
    {
      name: 'HKDF',
      hash: 'SHA-256',
      salt: safeView(saltBytes),
      info: safeView(infoBytes),
    },
    baseKey,
    byteLength * 8
  );
  return new Uint8Array(bits);
}

async function aes256CbcEncrypt(keyBytes, ivBytes, plaintextBytes) {
  const aesKey = await subtle().importKey('raw', safeView(keyBytes), { name: 'AES-CBC' }, false, ['encrypt']);
  const ct = await subtle().encrypt({ name: 'AES-CBC', iv: safeView(ivBytes) }, aesKey, safeView(plaintextBytes));
  return new Uint8Array(ct);
}

async function aes256CbcDecrypt(keyBytes, ivBytes, ciphertextBytes) {
  const aesKey = await subtle().importKey('raw', safeView(keyBytes), { name: 'AES-CBC' }, false, ['decrypt']);
  const pt = await subtle().decrypt({ name: 'AES-CBC', iv: safeView(ivBytes) }, aesKey, safeView(ciphertextBytes));
  return new Uint8Array(pt);
}

function encodeVarint(value) {
  if (!Number.isInteger(value) || value < 0 || value > 0xffffffff) {
    throw new RangeError('Protobuf varint must be an unsigned 32-bit integer');
  }
  const bytes = [];
  let v = value >>> 0;
  while (v >= 0x80) {
    bytes.push((v & 0x7f) | 0x80);
    v >>>= 7;
  }
  bytes.push(v);
  return new Uint8Array(bytes);
}

function decodeVarint(buf, offset) {
  let result = 0;
  let shift = 0;
  let pos = offset;
  while (pos < buf.length) {
    const byte = buf[pos];
    pos += 1;
    if (shift >= 35 || (shift === 28 && (byte & 0x7f) > 0x0f)) {
      throw new Error('Varint overflow');
    }
    result += (byte & 0x7f) * (2 ** shift);
    if ((byte & 0x80) === 0) {
      return { value: result >>> 0, nextOffset: pos };
    }
    shift += 7;
  }
  throw new Error('Truncated protobuf varint');
}

function encodeProtobufVarintField(fieldNumber, value) {
  const tag = encodeVarint((fieldNumber << 3) | 0);
  const val = encodeVarint(value);
  return concatBytes(tag, val);
}

function encodeProtobufBytesField(fieldNumber, dataBytes) {
  const tag = encodeVarint((fieldNumber << 3) | 2);
  const len = encodeVarint(dataBytes.length);
  return concatBytes(tag, len, dataBytes);
}

function parseProtobufFields(buf) {
  const fields = new Map();
  let offset = 0;
  while (offset < buf.length) {
    const tagRes = decodeVarint(buf, offset);
    offset = tagRes.nextOffset;
    const wireType = tagRes.value & 0x07;
    const fieldNumber = tagRes.value >>> 3;
    if (fieldNumber === 0) throw new Error('Invalid protobuf field number 0');

    if (wireType === 0) {
      const valRes = decodeVarint(buf, offset);
      offset = valRes.nextOffset;
      fields.set(fieldNumber, { wireType: 0, value: valRes.value });
    } else if (wireType === 2) {
      const lenRes = decodeVarint(buf, offset);
      offset = lenRes.nextOffset;
      const end = offset + lenRes.value;
      if (end > buf.length) throw new Error('Truncated protobuf length-delimited field');
      fields.set(fieldNumber, { wireType: 2, value: buf.subarray(offset, end) });
      offset = end;
    } else {
      throw new Error(`Unsupported protobuf wire type: ${wireType}`);
    }
  }
  return fields;
}

// ============================================================================
// c) Clean-Room Megolm (`m.megolm.v1.aes-sha2`)
// ============================================================================

async function megolmHashPart(partBytes, seedIndex) {
  return hmacSha256(partBytes, MEGOLM_HASH_SEEDS[seedIndex]);
}

export async function advanceMegolmRatchet(ratchetBytes, fromIndex, toIndex) {
  if (!Number.isInteger(fromIndex) || !Number.isInteger(toIndex) || fromIndex < 0 || toIndex < fromIndex) {
    throw new RangeError(`Cannot advance Megolm ratchet backwards (${fromIndex} -> ${toIndex})`);
  }
  const raw = toUint8Array(ratchetBytes);
  if (raw.length !== 128) throw new Error('Megolm ratchet must be 128 bytes (4 x 32B)');
  if (fromIndex === toIndex) return raw.slice();

  let r0 = raw.slice(0, 32);
  let r1 = raw.slice(32, 64);
  let r2 = raw.slice(64, 96);
  let r3 = raw.slice(96, 128);
  let current = fromIndex >>> 0;
  const target = toIndex >>> 0;

  // Part 0: steps every 2^24
  const steps0 = (target >>> 24) - (current >>> 24);
  if (steps0 > 0) {
    for (let s = 0; s < steps0 - 1; s += 1) {
      r0 = await megolmHashPart(r0, 0);
    }
    const prevR0 = r0;
    [r0, r1, r2, r3] = await Promise.all([
      megolmHashPart(prevR0, 0),
      megolmHashPart(prevR0, 1),
      megolmHashPart(prevR0, 2),
      megolmHashPart(prevR0, 3),
    ]);
    current = (target & 0xff000000) >>> 0;
  }

  // Part 1: steps every 2^16
  const steps1 = ((target >>> 16) & 0xff) - ((current >>> 16) & 0xff);
  if (steps1 > 0) {
    for (let s = 0; s < steps1 - 1; s += 1) {
      r1 = await megolmHashPart(r1, 1);
    }
    const prevR1 = r1;
    [r1, r2, r3] = await Promise.all([
      megolmHashPart(prevR1, 1),
      megolmHashPart(prevR1, 2),
      megolmHashPart(prevR1, 3),
    ]);
    current = (target & 0xffff0000) >>> 0;
  }

  // Part 2: steps every 2^8
  const steps2 = ((target >>> 8) & 0xff) - ((current >>> 8) & 0xff);
  if (steps2 > 0) {
    for (let s = 0; s < steps2 - 1; s += 1) {
      r2 = await megolmHashPart(r2, 2);
    }
    const prevR2 = r2;
    [r2, r3] = await Promise.all([
      megolmHashPart(prevR2, 2),
      megolmHashPart(prevR2, 3),
    ]);
    current = (target & 0xffffff00) >>> 0;
  }

  // Part 3: steps every 1
  const steps3 = (target & 0xff) - (current & 0xff);
  for (let s = 0; s < steps3; s += 1) {
    r3 = await megolmHashPart(r3, 3);
  }

  return concatBytes(r0, r1, r2, r3);
}

async function packMegolmSessionSharingKey(messageIndex, ratchetBytes, edPublicBytes, edPrivateKeyOrJwk) {
  const body = new Uint8Array(1 + 4 + 128 + 32);
  body[0] = 0x02;
  new DataView(body.buffer).setUint32(1, messageIndex >>> 0, false);
  body.set(ratchetBytes, 5);
  body.set(edPublicBytes, 133);
  const cryptoPriv = await importEd25519PrivateKey(edPrivateKeyOrJwk);
  const sig = new Uint8Array(await subtle().sign({ name: 'Ed25519' }, cryptoPriv, body));
  return encodeUnpaddedBase64(concatBytes(body, sig));
}

export function packMegolmSessionExportKey(messageIndex, ratchetBytes, edPublicBytes) {
  const ratchet = typeof ratchetBytes === 'string' ? decodeUnpaddedBase64(ratchetBytes) : toUint8Array(ratchetBytes);
  const pub = typeof edPublicBytes === 'string' ? decodeUnpaddedBase64(edPublicBytes) : toUint8Array(edPublicBytes);
  if (ratchet.length !== 128 || pub.length !== 32) {
    throw new Error('Invalid Megolm ratchet or Ed25519 public key length');
  }
  const body = new Uint8Array(1 + 4 + 128 + 32);
  body[0] = 0x01;
  new DataView(body.buffer).setUint32(1, messageIndex >>> 0, false);
  body.set(ratchet, 5);
  body.set(pub, 133);
  return encodeUnpaddedBase64(body);
}

function inboundMegolmMapKey(roomId, senderKey, sessionId) {
  return `${roomId}\0${senderKey}\0${sessionId}`;
}

export async function createOutboundMegolmSession(roomId) {
  const cleanRoomId = String(roomId || '').trim();
  if (!cleanRoomId) throw new Error('roomId is required to create an outbound Megolm session');

  const ratchet = new Uint8Array(128);
  globalThis.crypto.getRandomValues(ratchet);
  const ed = await generateEd25519Identity();
  const sessionKeyBase64 = await packMegolmSessionSharingKey(
    0,
    ratchet,
    ed.publicKeyBytes,
    ed.privateCryptoKey
  );

  return {
    roomId: cleanRoomId,
    sessionId: ed.publicKeyBase64,
    sessionKeyBase64,
    ratchet,
    signingKey: {
      publicKeyBase64: ed.publicKeyBase64,
      publicKeyBytes: ed.publicKeyBytes,
      privateJwk: ed.privateJwk,
    },
    messageIndex: 0,
  };
}

export async function importInboundMegolmSession(
  state,
  { roomId, senderKey, sessionId, sessionKey, forwardingChains = [] } = {}
) {
  if (!state || typeof state !== 'object') throw new TypeError('state object is required');
  ensureStateCollections(state);
  const cleanRoomId = String(roomId || '').trim();
  const cleanSenderKey = String(senderKey || '').trim();
  if (!cleanRoomId || !cleanSenderKey || typeof sessionKey !== 'string') {
    throw new Error('roomId, senderKey, and sessionKey are required for inbound Megolm session');
  }

  const raw = decodeUnpaddedBase64(sessionKey);
  if (raw.length < 165) throw new Error('Truncated Megolm session key');
  const version = raw[0];
  if (version !== 0x02 && version !== 0x01) {
    throw new Error(`Unsupported Megolm session key version: 0x${version.toString(16)}`);
  }

  const firstKnownIndex = new DataView(raw.buffer, raw.byteOffset, raw.byteLength).getUint32(1, false);
  const ratchet = raw.subarray(5, 133);
  const ed25519Pub = raw.subarray(133, 165);
  const derivedSessionId = encodeUnpaddedBase64(ed25519Pub);

  if (sessionId && String(sessionId).trim() !== derivedSessionId) {
    throw new Error('Megolm session_id does not match embedded Ed25519 public key');
  }

  if (version === 0x02) {
    if (raw.length !== 229) throw new Error('Invalid version 0x02 Megolm session key length');
    const sig = raw.subarray(165, 229);
    const pubCrypto = await importEd25519PublicKey(ed25519Pub);
    const ok = await subtle().verify({ name: 'Ed25519' }, pubCrypto, safeView(sig), safeView(raw.subarray(0, 165)));
    if (!ok) throw new Error('Invalid Ed25519 signature on Megolm session key');
  } else if (raw.length !== 165) {
    throw new Error('Invalid version 0x01 Megolm exported session key length');
  }

  const chains = Array.isArray(forwardingChains) ? forwardingChains.map(String) : [];
  const mapKey = inboundMegolmMapKey(cleanRoomId, cleanSenderKey, derivedSessionId);
  const existing = state.inboundMegolmSessions[mapKey];

  if (!existing || firstKnownIndex < existing.firstKnownIndex) {
    state.inboundMegolmSessions[mapKey] = {
      roomId: cleanRoomId,
      senderKey: cleanSenderKey,
      sessionId: derivedSessionId,
      firstKnownIndex,
      ratchetBase64: encodeUnpaddedBase64(ratchet),
      signingPublicBase64: derivedSessionId,
      forwardingChains: chains,
      verified: version === 0x02 && chains.length === 0,
    };
  }
  return state.inboundMegolmSessions[mapKey];
}

async function deriveMegolmCipherKeys(ratchetBytes) {
  const derived = await hkdfSha256(ratchetBytes, ZERO_SALT_32, INFO_MEGOLM_KEYS, 80);
  return {
    aesKey: derived.subarray(0, 32),
    hmacKey: derived.subarray(32, 64),
    iv: derived.subarray(64, 80),
  };
}

export async function encryptMegolmEvent(
  state,
  { roomId, deviceId, plaintextType, plaintextContent } = {}
) {
  if (!state?.deviceKeys?.curve25519Public) {
    throw new Error('Matrix device identity is required to encrypt Megolm events');
  }
  ensureStateCollections(state);
  const cleanRoomId = String(roomId || '').trim();
  const cleanType = String(plaintextType || '').trim();
  const cleanDeviceId = String(deviceId || state.deviceId || '').trim();
  if (!cleanRoomId || !cleanType || !plaintextContent || typeof plaintextContent !== 'object') {
    throw new Error('roomId, plaintextType, and plaintextContent object are required');
  }

  let stored = state.outboundMegolmSessions[cleanRoomId];
  if (!stored) {
    const created = await createOutboundMegolmSession(cleanRoomId);
    stored = {
      roomId: cleanRoomId,
      sessionId: created.sessionId,
      ratchetBase64: encodeUnpaddedBase64(created.ratchet),
      signingPublicBase64: created.signingKey.publicKeyBase64,
      signingPrivateJwk: created.signingKey.privateJwk,
      messageIndex: 0,
    };
    state.outboundMegolmSessions[cleanRoomId] = stored;
    await importInboundMegolmSession(state, {
      roomId: cleanRoomId,
      senderKey: state.deviceKeys.curve25519Public,
      sessionId: created.sessionId,
      sessionKey: created.sessionKeyBase64,
      forwardingChains: [],
    });
  }

  const currentIndex = stored.messageIndex >>> 0;
  const currentRatchet = decodeUnpaddedBase64(stored.ratchetBase64);
  const signingPublicBytes = decodeUnpaddedBase64(stored.signingPublicBase64);

  const sessionKeyForShare = await packMegolmSessionSharingKey(
    currentIndex,
    currentRatchet,
    signingPublicBytes,
    stored.signingPrivateJwk
  );

  const { aesKey, hmacKey, iv } = await deriveMegolmCipherKeys(currentRatchet);
  const innerJson = JSON.stringify({
    type: cleanType,
    content: plaintextContent,
    room_id: cleanRoomId,
  });
  const aesCiphertext = await aes256CbcEncrypt(aesKey, iv, TEXT_ENCODER.encode(innerJson));

  const protoPayload = concatBytes(
    encodeProtobufVarintField(1, currentIndex),
    encodeProtobufBytesField(2, aesCiphertext)
  );
  const versionAndPayload = concatBytes(new Uint8Array([0x03]), protoPayload);
  const fullMac = await hmacSha256(hmacKey, versionAndPayload);
  const mac8 = fullMac.subarray(0, 8);
  const macProtected = concatBytes(versionAndPayload, mac8);

  const signingPriv = await importEd25519PrivateKey(stored.signingPrivateJwk);
  const sig64 = new Uint8Array(await subtle().sign({ name: 'Ed25519' }, signingPriv, macProtected));
  const wireBytes = concatBytes(macProtected, sig64);

  const nextRatchet = await advanceMegolmRatchet(currentRatchet, currentIndex, currentIndex + 1);
  stored.ratchetBase64 = encodeUnpaddedBase64(nextRatchet);
  stored.messageIndex = currentIndex + 1;

  const roomKeyContent = {
    algorithm: 'm.megolm.v1.aes-sha2',
    room_id: cleanRoomId,
    session_id: stored.sessionId,
    session_key: sessionKeyForShare,
  };

  return {
    type: 'm.room.encrypted',
    content: {
      algorithm: 'm.megolm.v1.aes-sha2',
      sender_key: state.deviceKeys.curve25519Public,
      ciphertext: encodeUnpaddedBase64(wireBytes),
      session_id: stored.sessionId,
      device_id: cleanDeviceId,
    },
    roomKeyPayload: {
      type: 'm.room_key',
      content: roomKeyContent,
      ...roomKeyContent,
    },
  };
}

export async function decryptMegolmEvent(state, event, roomId) {
  if (!state || typeof state !== 'object') throw new TypeError('state object is required');
  ensureStateCollections(state);
  const expectedRoomId = String(roomId || event?.room_id || '').trim();
  if (!expectedRoomId) throw new Error('roomId is required for Megolm decryption');
  if (event?.type && event.type !== 'm.room.encrypted') {
    throw new Error(`Expected m.room.encrypted event, got ${event.type}`);
  }
  const content = event?.content && typeof event.content === 'object' ? event.content : event;
  if (content?.algorithm !== 'm.megolm.v1.aes-sha2') {
    throw new Error(`Unsupported Megolm algorithm: ${content?.algorithm}`);
  }
  const senderKey = String(content.sender_key || '').trim();
  const sessionId = String(content.session_id || '').trim();
  const ciphertextB64 = content.ciphertext;
  if (!senderKey || !sessionId || typeof ciphertextB64 !== 'string') {
    throw new Error('Megolm event is missing sender_key, session_id, or ciphertext');
  }

  const session = state.inboundMegolmSessions[inboundMegolmMapKey(expectedRoomId, senderKey, sessionId)];
  if (!session) {
    throw new Error(`Unknown Megolm session ${sessionId} for room ${expectedRoomId}`);
  }

  const raw = decodeUnpaddedBase64(ciphertextB64);
  if (raw.length < 1 + 4 + 16 + 8 + 64) {
    throw new Error('Truncated Megolm ciphertext');
  }
  if (raw[0] !== 0x03) {
    throw new Error(`Unsupported Megolm protocol version: 0x${raw[0].toString(16)}`);
  }

  const signedBody = raw.subarray(0, raw.length - 64);
  const sig64 = raw.subarray(raw.length - 64);
  const pubKey = await importEd25519PublicKey(session.signingPublicBase64);
  const sigValid = await subtle().verify({ name: 'Ed25519' }, pubKey, safeView(sig64), safeView(signedBody));
  if (!sigValid) {
    throw new Error('Invalid Ed25519 signature on Megolm message');
  }

  const macBody = raw.subarray(0, raw.length - 72);
  const mac8 = raw.subarray(raw.length - 72, raw.length - 64);
  const protoFields = parseProtobufFields(raw.subarray(1, raw.length - 72));
  const idxField = protoFields.get(1);
  const ctField = protoFields.get(2);
  if (!idxField || idxField.wireType !== 0 || !ctField || ctField.wireType !== 2) {
    throw new Error('Malformed Megolm protobuf payload');
  }

  const messageIndex = idxField.value;
  if (messageIndex < session.firstKnownIndex) {
    throw new Error(`Megolm message index ${messageIndex} precedes session firstKnownIndex ${session.firstKnownIndex}`);
  }

  const baseRatchet = decodeUnpaddedBase64(session.ratchetBase64);
  const messageRatchet = await advanceMegolmRatchet(baseRatchet, session.firstKnownIndex, messageIndex);
  const { aesKey, hmacKey, iv } = await deriveMegolmCipherKeys(messageRatchet);

  const expectedMac = (await hmacSha256(hmacKey, macBody)).subarray(0, 8);
  if (!constantTimeEqual(mac8, expectedMac)) {
    throw new Error('Megolm HMAC-SHA256 verification failed');
  }

  const plainBytes = await aes256CbcDecrypt(aesKey, iv, ctField.value);
  let parsed;
  try {
    parsed = JSON.parse(TEXT_DECODER.decode(plainBytes));
  } catch {
    throw new Error('Invalid JSON inside decrypted Megolm payload');
  }

  if (!parsed || typeof parsed !== 'object' || parsed.room_id !== expectedRoomId) {
    throw new Error('Megolm cross-room replay detected: inner room_id mismatch');
  }
  if (typeof parsed.type !== 'string' || !parsed.content || typeof parsed.content !== 'object') {
    throw new Error('Decrypted Megolm payload is missing event type or content');
  }

  return {
    type: parsed.type,
    content: parsed.content,
    senderKey,
    sessionId,
    verified: !Array.isArray(session.forwardingChains) || session.forwardingChains.length === 0,
  };
}

// ============================================================================
// d) Clean-Room Olm (`m.olm.v1.curve25519-aes-sha2`) for `to_device` Exchange
// ============================================================================

async function deriveOlmMessageAndNextChainKey(chainKeyBytes) {
  const [messageKey, nextChainKey] = await Promise.all([
    hmacSha256(chainKeyBytes, OLM_MSG_KEY_SEED),
    hmacSha256(chainKeyBytes, OLM_CHAIN_KEY_SEED),
  ]);
  return { messageKey, nextChainKey };
}

async function deriveOlmCipherKeys(messageKeyBytes) {
  const derived = await hkdfSha256(messageKeyBytes, ZERO_SALT_32, INFO_OLM_KEYS, 80);
  return {
    aesKey: derived.subarray(0, 32),
    hmacKey: derived.subarray(32, 64),
    iv: derived.subarray(64, 80),
  };
}

async function packOlmNormalMessage(ratchetPublicBytes, chainIndex, messageKeyBytes, plaintextBytes) {
  const { aesKey, hmacKey, iv } = await deriveOlmCipherKeys(messageKeyBytes);
  const aesCt = await aes256CbcEncrypt(aesKey, iv, plaintextBytes);
  const proto = concatBytes(
    encodeProtobufBytesField(1, ratchetPublicBytes),
    encodeProtobufVarintField(2, chainIndex),
    encodeProtobufBytesField(4, aesCt)
  );
  const versionAndProto = concatBytes(new Uint8Array([0x03]), proto);
  const mac8 = (await hmacSha256(hmacKey, versionAndProto)).subarray(0, 8);
  return concatBytes(versionAndProto, mac8);
}

function parseOlmNormalMessage(rawBytes) {
  const raw = toUint8Array(rawBytes);
  if (raw.length < 1 + 34 + 2 + 18 + 8) throw new Error('Truncated Olm normal message');
  if (raw[0] !== 0x03) throw new Error(`Unsupported Olm protocol version: 0x${raw[0].toString(16)}`);
  const macBody = raw.subarray(0, raw.length - 8);
  const mac8 = raw.subarray(raw.length - 8);
  const fields = parseProtobufFields(raw.subarray(1, raw.length - 8));
  const ratchetField = fields.get(1);
  const indexField = fields.get(2);
  const ctField = fields.get(4);
  if (
    !ratchetField || ratchetField.wireType !== 2 || ratchetField.value.length !== 32
    || !indexField || indexField.wireType !== 0
    || !ctField || ctField.wireType !== 2
  ) {
    throw new Error('Malformed Olm normal message protobuf');
  }
  return {
    ratchetKeyBytes: ratchetField.value,
    ratchetKeyBase64: encodeUnpaddedBase64(ratchetField.value),
    chainIndex: indexField.value,
    ciphertextBytes: ctField.value,
    macBody,
    mac8,
  };
}

function packOlmPreKeyMessage({ oneTimeKeyBytes, baseKeyBytes, identityKeyBytes, normalMessageBytes }) {
  const proto = concatBytes(
    encodeProtobufBytesField(1, oneTimeKeyBytes),
    encodeProtobufBytesField(2, baseKeyBytes),
    encodeProtobufBytesField(3, identityKeyBytes),
    encodeProtobufBytesField(4, normalMessageBytes)
  );
  return concatBytes(new Uint8Array([0x03]), proto);
}

function parseOlmPreKeyMessage(rawBytes) {
  const raw = toUint8Array(rawBytes);
  if (raw.length < 1 + 34 * 3 + 20) throw new Error('Truncated Olm pre-key message');
  if (raw[0] !== 0x03) throw new Error(`Unsupported Olm pre-key protocol version: 0x${raw[0].toString(16)}`);
  const fields = parseProtobufFields(raw.subarray(1));
  const otk = fields.get(1);
  const base = fields.get(2);
  const id = fields.get(3);
  const msg = fields.get(4);
  if (
    !otk || otk.wireType !== 2 || otk.value.length !== 32
    || !base || base.wireType !== 2 || base.value.length !== 32
    || !id || id.wireType !== 2 || id.value.length !== 32
    || !msg || msg.wireType !== 2
  ) {
    throw new Error('Malformed Olm pre-key message protobuf');
  }
  return {
    oneTimeKeyBytes: otk.value,
    oneTimeKeyBase64: encodeUnpaddedBase64(otk.value),
    baseKeyBytes: base.value,
    baseKeyBase64: encodeUnpaddedBase64(base.value),
    identityKeyBytes: id.value,
    identityKeyBase64: encodeUnpaddedBase64(id.value),
    normalMessageBytes: msg.value,
  };
}

async function verifyAndDecryptOlmNormalPayload(normalMsg, messageKeyBytes) {
  const { aesKey, hmacKey, iv } = await deriveOlmCipherKeys(messageKeyBytes);
  const expectedMac = (await hmacSha256(hmacKey, normalMsg.macBody)).subarray(0, 8);
  if (!constantTimeEqual(normalMsg.mac8, expectedMac)) {
    throw new Error('Olm HMAC-SHA256 verification failed');
  }
  return aes256CbcDecrypt(aesKey, iv, normalMsg.ciphertextBytes);
}

function normalizeOlmInnerPayload(options) {
  const p = options?.payload;
  if (p && typeof p === 'object') {
    if (typeof p.type === 'string' && p.content && typeof p.content === 'object') {
      return { type: p.type, content: p.content };
    }
    if (p.algorithm === 'm.megolm.v1.aes-sha2' && p.session_key) {
      return {
        type: 'm.room_key',
        content: {
          algorithm: p.algorithm,
          room_id: p.room_id,
          session_id: p.session_id,
          session_key: p.session_key,
        },
      };
    }
  }
  if (typeof options?.type === 'string' && options?.content && typeof options.content === 'object') {
    return { type: options.type, content: options.content };
  }
  throw new Error('Olm payload requires { type, content }');
}

async function resolveClaimedOneTimeKey(oneTimeKey, recipientUserId, recipientDeviceId, recipientEd25519Key) {
  if (typeof oneTimeKey === 'string') {
    const clean = oneTimeKey.trim();
    if (decodeUnpaddedBase64(clean).length !== 32) {
      throw new Error('Recipient one-time key must be 32 bytes');
    }
    return clean;
  }
  if (oneTimeKey && typeof oneTimeKey === 'object' && typeof oneTimeKey.key === 'string') {
    if (oneTimeKey.signatures && recipientUserId && recipientEd25519Key) {
      let keyId = recipientDeviceId;
      if (!keyId) {
        const userSigs = oneTimeKey.signatures[recipientUserId];
        keyId = userSigs ? Object.keys(userSigs)[0] : '';
      }
      if (!keyId) throw new Error('Signed one-time key is missing signature for recipient user');
      const ok = await verifyMatrixJsonSignature(oneTimeKey, {
        userId: recipientUserId,
        keyId,
        publicKey: recipientEd25519Key,
      });
      if (!ok) throw new Error('Invalid Ed25519 signature on claimed one-time key');
    }
    if (decodeUnpaddedBase64(oneTimeKey.key).length !== 32) {
      throw new Error('Recipient signed one-time key must be 32 bytes');
    }
    return oneTimeKey.key;
  }
  throw new Error('oneTimeKey is required for Olm PreKey encryption');
}

export async function encryptOlmPreKeyToDevice(state, options = {}) {
  if (!state?.deviceKeys?.curve25519PrivateJwk || !state?.deviceKeys?.ed25519Public) {
    throw new Error('Matrix device identity is required for Olm encryption');
  }
  ensureStateCollections(state);

  const recipientUserId = String(options.recipientUserId || options.theirUserId || options.userId || '').trim();
  const recipientDeviceId = String(options.recipientDeviceId || options.theirDeviceId || options.deviceId || '').trim();
  const recipientCurveKey = String(
    options.recipientCurve25519Key
    || options.theirCurve25519Key
    || options.recipientIdentityKey
    || options.theirIdentityKey
    || ''
  ).trim();
  const recipientEdKey = String(options.recipientEd25519Key || options.theirEd25519Key || '').trim();
  const rawOtk = options.oneTimeKey ?? options.theirOneTimeKey ?? options.recipientOneTimeKey;

  if (!recipientUserId || !recipientCurveKey || !recipientEdKey) {
    throw new Error('recipientUserId, recipientCurve25519Key, and recipientEd25519Key are required for Olm encryption');
  }

  const recipientOtkBase64 = await resolveClaimedOneTimeKey(
    rawOtk,
    recipientUserId,
    recipientDeviceId,
    recipientEdKey
  );
  const { type, content } = normalizeOlmInnerPayload(options);

  const baseKp = await generateX25519KeyPair();
  const ratchetKp = await generateX25519KeyPair();

  // Olm 3DH: S = ECDH(I_A, O_B) || ECDH(E_A, I_B) || ECDH(E_A, O_B)
  const [dh1, dh2, dh3] = await Promise.all([
    x25519Ecdh(state.deviceKeys.curve25519PrivateJwk, recipientOtkBase64),
    x25519Ecdh(baseKp.privateCryptoKey, recipientCurveKey),
    x25519Ecdh(baseKp.privateCryptoKey, recipientOtkBase64),
  ]);
  const shared3dh = concatBytes(dh1, dh2, dh3);
  const rootAndChain = await hkdfSha256(shared3dh, ZERO_SALT_32, INFO_OLM_ROOT, 64);
  const rootKey = rootAndChain.subarray(0, 32);
  const chainKey0 = rootAndChain.subarray(32, 64);

  const { messageKey, nextChainKey } = await deriveOlmMessageAndNextChainKey(chainKey0);
  const innerEnvelope = {
    sender: state.userId,
    sender_device: state.deviceId,
    keys: { ed25519: state.deviceKeys.ed25519Public },
    recipient: recipientUserId,
    recipient_keys: { ed25519: recipientEdKey },
    type,
    content,
  };

  const normalMsgBytes = await packOlmNormalMessage(
    ratchetKp.publicKeyBytes,
    0,
    messageKey,
    TEXT_ENCODER.encode(JSON.stringify(innerEnvelope))
  );
  const preKeyBytes = packOlmPreKeyMessage({
    oneTimeKeyBytes: decodeUnpaddedBase64(recipientOtkBase64),
    baseKeyBytes: baseKp.publicKeyBytes,
    identityKeyBytes: decodeUnpaddedBase64(state.deviceKeys.curve25519Public),
    normalMessageBytes: normalMsgBytes,
  });

  if (!Array.isArray(state.olmSessions[recipientCurveKey])) {
    state.olmSessions[recipientCurveKey] = [];
  }
  state.olmSessions[recipientCurveKey].unshift({
    peerCurve25519Key: recipientCurveKey,
    baseKeyPublic: baseKp.publicKeyBase64,
    oneTimeKeyPublic: recipientOtkBase64,
    hasReceivedMessage: false,
    rootKeyBase64: encodeUnpaddedBase64(rootKey),
    sendingChain: {
      ratchetPublicBase64: ratchetKp.publicKeyBase64,
      ratchetPrivateJwk: ratchetKp.privateJwk,
      chainKeyBase64: encodeUnpaddedBase64(nextChainKey),
      nextIndex: 1,
    },
    receivingChains: [],
    skippedMessageKeys: {},
  });

  return {
    type: 'm.room.encrypted',
    content: {
      algorithm: 'm.olm.v1.curve25519-aes-sha2',
      sender_key: state.deviceKeys.curve25519Public,
      ciphertext: {
        [recipientCurveKey]: {
          type: 0,
          body: encodeUnpaddedBase64(preKeyBytes),
        },
      },
    },
  };
}

export async function encryptOlmNormalToDevice(state, options = {}) {
  if (!state?.deviceKeys?.curve25519Public || !state?.deviceKeys?.ed25519Public) {
    throw new Error('Matrix device identity is required for Olm encryption');
  }
  ensureStateCollections(state);
  const recipientUserId = String(options.recipientUserId || options.theirUserId || options.userId || '').trim();
  const recipientCurveKey = String(
    options.recipientCurve25519Key || options.theirCurve25519Key || ''
  ).trim();
  const recipientEdKey = String(options.recipientEd25519Key || options.theirEd25519Key || '').trim();
  if (!recipientUserId || !recipientCurveKey || !recipientEdKey) {
    throw new Error('recipientUserId, recipientCurve25519Key, and recipientEd25519Key are required');
  }
  const sessions = state.olmSessions[recipientCurveKey];
  const session = Array.isArray(sessions) ? sessions[0] : null;
  if (!session) throw new Error(`No established Olm session for ${recipientCurveKey}`);

  const { type, content } = normalizeOlmInnerPayload(options);

  if (!session.sendingChain) {
    const latestRecv = session.receivingChains[0];
    if (!latestRecv) throw new Error('Olm session has neither sending nor receiving chain');
    const newRatchet = await generateX25519KeyPair();
    const dh = await x25519Ecdh(newRatchet.privateCryptoKey, latestRecv.ratchetPublicBase64);
    const prevRoot = decodeUnpaddedBase64(session.rootKeyBase64);
    const derived = await hkdfSha256(dh, prevRoot, INFO_OLM_RATCHET, 64);
    session.rootKeyBase64 = encodeUnpaddedBase64(derived.subarray(0, 32));
    session.sendingChain = {
      ratchetPublicBase64: newRatchet.publicKeyBase64,
      ratchetPrivateJwk: newRatchet.privateJwk,
      chainKeyBase64: encodeUnpaddedBase64(derived.subarray(32, 64)),
      nextIndex: 0,
    };
  }

  const chainIdx = session.sendingChain.nextIndex;
  const chainKey = decodeUnpaddedBase64(session.sendingChain.chainKeyBase64);
  const { messageKey, nextChainKey } = await deriveOlmMessageAndNextChainKey(chainKey);

  const innerEnvelope = {
    sender: state.userId,
    sender_device: state.deviceId,
    keys: { ed25519: state.deviceKeys.ed25519Public },
    recipient: recipientUserId,
    recipient_keys: { ed25519: recipientEdKey },
    type,
    content,
  };
  const normalBytes = await packOlmNormalMessage(
    decodeUnpaddedBase64(session.sendingChain.ratchetPublicBase64),
    chainIdx,
    messageKey,
    TEXT_ENCODER.encode(JSON.stringify(innerEnvelope))
  );

  session.sendingChain.chainKeyBase64 = encodeUnpaddedBase64(nextChainKey);
  session.sendingChain.nextIndex = chainIdx + 1;

  if (!session.hasReceivedMessage && session.baseKeyPublic && session.oneTimeKeyPublic) {
    const preKeyBytes = packOlmPreKeyMessage({
      oneTimeKeyBytes: decodeUnpaddedBase64(session.oneTimeKeyPublic),
      baseKeyBytes: decodeUnpaddedBase64(session.baseKeyPublic),
      identityKeyBytes: decodeUnpaddedBase64(state.deviceKeys.curve25519Public),
      normalMessageBytes: normalBytes,
    });
    return {
      type: 'm.room.encrypted',
      content: {
        algorithm: 'm.olm.v1.curve25519-aes-sha2',
        sender_key: state.deviceKeys.curve25519Public,
        ciphertext: {
          [recipientCurveKey]: { type: 0, body: encodeUnpaddedBase64(preKeyBytes) },
        },
      },
    };
  }

  return {
    type: 'm.room.encrypted',
    content: {
      algorithm: 'm.olm.v1.curve25519-aes-sha2',
      sender_key: state.deviceKeys.curve25519Public,
      ciphertext: {
        [recipientCurveKey]: { type: 1, body: encodeUnpaddedBase64(normalBytes) },
      },
    },
  };
}

async function tryDecryptWithOlmSession(session, normalMsg) {
  const skippedId = `${normalMsg.ratchetKeyBase64}:${normalMsg.chainIndex}`;
  if (session.skippedMessageKeys?.[skippedId]) {
    const mk = decodeUnpaddedBase64(session.skippedMessageKeys[skippedId]);
    const pt = await verifyAndDecryptOlmNormalPayload(normalMsg, mk);
    delete session.skippedMessageKeys[skippedId];
    session.hasReceivedMessage = true;
    return pt;
  }

  const existingChain = session.receivingChains.find(
    (c) => c.ratchetPublicBase64 === normalMsg.ratchetKeyBase64
  );
  if (existingChain) {
    if (normalMsg.chainIndex < existingChain.nextIndex) {
      throw new Error('Olm message chain index already consumed');
    }
    const gap = normalMsg.chainIndex - existingChain.nextIndex;
    if (gap > MAX_OLM_SKIPPED_KEYS) {
      throw new Error('Olm chain index skip exceeds maximum window');
    }
    let ck = decodeUnpaddedBase64(existingChain.chainKeyBase64);
    const newlySkipped = {};
    for (let idx = existingChain.nextIndex; idx < normalMsg.chainIndex; idx += 1) {
      const step = await deriveOlmMessageAndNextChainKey(ck);
      newlySkipped[`${normalMsg.ratchetKeyBase64}:${idx}`] = encodeUnpaddedBase64(step.messageKey);
      ck = step.nextChainKey;
    }
    const finalStep = await deriveOlmMessageAndNextChainKey(ck);
    const pt = await verifyAndDecryptOlmNormalPayload(normalMsg, finalStep.messageKey);
    existingChain.chainKeyBase64 = encodeUnpaddedBase64(finalStep.nextChainKey);
    existingChain.nextIndex = normalMsg.chainIndex + 1;
    session.skippedMessageKeys = { ...(session.skippedMessageKeys || {}), ...newlySkipped };
    session.hasReceivedMessage = true;
    return pt;
  }

  // Advance root ratchet using our current sendingChain private key and remote's new ratchet key
  if (!session.sendingChain?.ratchetPrivateJwk) {
    throw new Error('Cannot advance Olm receiving ratchet without an active sending ratchet key');
  }
  if (normalMsg.chainIndex > MAX_OLM_SKIPPED_KEYS) {
    throw new Error('Olm new ratchet chain index skip exceeds maximum window');
  }
  const dh = await x25519Ecdh(session.sendingChain.ratchetPrivateJwk, normalMsg.ratchetKeyBytes);
  const prevRoot = decodeUnpaddedBase64(session.rootKeyBase64);
  const derived = await hkdfSha256(dh, prevRoot, INFO_OLM_RATCHET, 64);
  const newRoot = derived.subarray(0, 32);
  let ck = derived.subarray(32, 64);
  const newlySkipped = {};
  for (let idx = 0; idx < normalMsg.chainIndex; idx += 1) {
    const step = await deriveOlmMessageAndNextChainKey(ck);
    newlySkipped[`${normalMsg.ratchetKeyBase64}:${idx}`] = encodeUnpaddedBase64(step.messageKey);
    ck = step.nextChainKey;
  }
  const finalStep = await deriveOlmMessageAndNextChainKey(ck);
  const pt = await verifyAndDecryptOlmNormalPayload(normalMsg, finalStep.messageKey);

  session.rootKeyBase64 = encodeUnpaddedBase64(newRoot);
  session.sendingChain = null;
  session.receivingChains.unshift({
    ratchetPublicBase64: normalMsg.ratchetKeyBase64,
    chainKeyBase64: encodeUnpaddedBase64(finalStep.nextChainKey),
    nextIndex: normalMsg.chainIndex + 1,
  });
  if (session.receivingChains.length > 5) session.receivingChains.length = 5;
  session.skippedMessageKeys = { ...(session.skippedMessageKeys || {}), ...newlySkipped };
  session.hasReceivedMessage = true;
  return pt;
}

export async function decryptOlmToDevice(state, event) {
  if (!state?.deviceKeys?.curve25519PrivateJwk || !state?.deviceKeys?.curve25519Public) {
    throw new Error('Matrix device identity is required for Olm decryption');
  }
  ensureStateCollections(state);
  const content = event?.content && typeof event.content === 'object' ? event.content : event;
  if (content?.algorithm !== 'm.olm.v1.curve25519-aes-sha2') {
    throw new Error(`Unsupported Olm algorithm: ${content?.algorithm}`);
  }
  const senderKey = String(content.sender_key || '').trim();
  if (!senderKey) throw new Error('Olm event is missing sender_key');

  const ourCurveKey = state.deviceKeys.curve25519Public;
  const entry = content.ciphertext?.[ourCurveKey];
  if (!entry || typeof entry !== 'object' || typeof entry.body !== 'string') {
    throw new Error('Olm ciphertext does not contain an entry for this device');
  }

  let plainBytes = null;
  if (entry.type === 0) {
    const preKey = parseOlmPreKeyMessage(decodeUnpaddedBase64(entry.body));
    if (preKey.identityKeyBase64 !== senderKey) {
      throw new Error('Olm PreKey identity_key does not match outer sender_key');
    }
    const normalMsg = parseOlmNormalMessage(preKey.normalMessageBytes);
    const peerSessions = Array.isArray(state.olmSessions[senderKey]) ? state.olmSessions[senderKey] : [];
    const existing = peerSessions.find((s) => s.baseKeyPublic === preKey.baseKeyBase64);

    if (existing) {
      plainBytes = await tryDecryptWithOlmSession(existing, normalMsg);
    } else {
      let matchedOtkId = null;
      let matchedOtk = null;
      for (const [keyId, otkEntry] of Object.entries(state.oneTimeKeys)) {
        if (otkEntry?.publicKey === preKey.oneTimeKeyBase64) {
          matchedOtkId = keyId;
          matchedOtk = otkEntry;
          break;
        }
      }
      if (!matchedOtk?.privateJwk) {
        throw new Error('Unknown or already-consumed one-time key in Olm PreKey message');
      }

      // Bob 3DH: S = ECDH(O_B, I_A) || ECDH(I_B, E_A) || ECDH(O_B, E_A)
      const [dh1, dh2, dh3] = await Promise.all([
        x25519Ecdh(matchedOtk.privateJwk, preKey.identityKeyBytes),
        x25519Ecdh(state.deviceKeys.curve25519PrivateJwk, preKey.baseKeyBytes),
        x25519Ecdh(matchedOtk.privateJwk, preKey.baseKeyBytes),
      ]);
      const shared3dh = concatBytes(dh1, dh2, dh3);
      const rootAndChain = await hkdfSha256(shared3dh, ZERO_SALT_32, INFO_OLM_ROOT, 64);
      const newSession = {
        peerCurve25519Key: senderKey,
        baseKeyPublic: preKey.baseKeyBase64,
        oneTimeKeyPublic: preKey.oneTimeKeyBase64,
        hasReceivedMessage: true,
        rootKeyBase64: encodeUnpaddedBase64(rootAndChain.subarray(0, 32)),
        sendingChain: null,
        receivingChains: [
          {
            ratchetPublicBase64: normalMsg.ratchetKeyBase64,
            chainKeyBase64: encodeUnpaddedBase64(rootAndChain.subarray(32, 64)),
            nextIndex: 0,
          },
        ],
        skippedMessageKeys: {},
      };

      plainBytes = await tryDecryptWithOlmSession(newSession, normalMsg);
      delete state.oneTimeKeys[matchedOtkId];
      if (!Array.isArray(state.olmSessions[senderKey])) {
        state.olmSessions[senderKey] = [];
      }
      state.olmSessions[senderKey].unshift(newSession);
    }
  } else if (entry.type === 1) {
    const normalMsg = parseOlmNormalMessage(decodeUnpaddedBase64(entry.body));
    const peerSessions = Array.isArray(state.olmSessions[senderKey]) ? state.olmSessions[senderKey] : [];
    if (peerSessions.length === 0) {
      throw new Error(`No Olm session found for sender_key ${senderKey}`);
    }
    let lastErr = null;
    for (const candidate of peerSessions) {
      const snapshot = JSON.parse(JSON.stringify(candidate));
      try {
        plainBytes = await tryDecryptWithOlmSession(snapshot, normalMsg);
        Object.assign(candidate, snapshot);
        break;
      } catch (err) {
        lastErr = err;
      }
    }
    if (!plainBytes) throw lastErr || new Error('Failed to decrypt Olm normal message');
  } else {
    throw new Error(`Unsupported Olm message type: ${entry.type}`);
  }

  let inner;
  try {
    inner = JSON.parse(TEXT_DECODER.decode(plainBytes));
  } catch {
    throw new Error('Invalid JSON inside decrypted Olm payload');
  }

  if (!inner || typeof inner !== 'object') {
    throw new Error('Decrypted Olm payload must be a JSON object');
  }
  if (inner.recipient !== state.userId) {
    throw new Error(`Olm inner recipient mismatch: expected ${state.userId}, got ${inner.recipient}`);
  }
  if (inner.recipient_keys?.ed25519 !== state.deviceKeys.ed25519Public) {
    throw new Error('Olm inner recipient Ed25519 key mismatch');
  }
  if (event?.sender && inner.sender !== event.sender) {
    throw new Error('Olm inner sender does not match outer event sender');
  }
  if (typeof inner.type !== 'string' || !inner.content || typeof inner.content !== 'object') {
    throw new Error('Olm inner event is missing type or content');
  }

  let importedSession = null;
  if (inner.type === 'm.room_key' && inner.content.algorithm === 'm.megolm.v1.aes-sha2') {
    importedSession = await importInboundMegolmSession(state, {
      roomId: inner.content.room_id,
      senderKey,
      sessionId: inner.content.session_id,
      sessionKey: inner.content.session_key,
      forwardingChains: [],
    });
  } else if (inner.type === 'm.forwarded_room_key' && inner.content.algorithm === 'm.megolm.v1.aes-sha2') {
    const chain = Array.isArray(inner.content.forwarding_curve25519_key_chain)
      ? [...inner.content.forwarding_curve25519_key_chain, senderKey]
      : [senderKey];
    importedSession = await importInboundMegolmSession(state, {
      roomId: inner.content.room_id,
      senderKey: inner.content.sender_key || senderKey,
      sessionId: inner.content.session_id,
      sessionKey: inner.content.session_key,
      forwardingChains: chain,
    });
  }

  return {
    type: inner.type,
    content: inner.content,
    sender: inner.sender,
    senderDevice: inner.sender_device || null,
    senderKey,
    senderEd25519Key: inner.keys?.ed25519 || null,
    importedSessionId: importedSession?.sessionId || null,
  };
}

// ============================================================================
// e) Encrypted Attachments (`m.EncryptedFile` v2)
// ============================================================================

async function normalizeBinaryInput(bytesOrBlob) {
  if (typeof Blob !== 'undefined' && bytesOrBlob instanceof Blob) {
    return new Uint8Array(await bytesOrBlob.arrayBuffer());
  }
  return toUint8Array(bytesOrBlob);
}

export async function encryptMatrixAttachment(bytesOrBlob) {
  const plainBytes = await normalizeBinaryInput(bytesOrBlob);
  const rawKey = new Uint8Array(32);
  globalThis.crypto.getRandomValues(rawKey);

  // Matrix EncryptedFile v2 spec: upper 64 bits random nonce, lower 64 bits zero counter
  const iv = new Uint8Array(16);
  globalThis.crypto.getRandomValues(iv.subarray(0, 8));

  const cryptoKey = await subtle().importKey('raw', rawKey, { name: 'AES-CTR' }, false, ['encrypt']);
  const cipherBuf = await subtle().encrypt(
    { name: 'AES-CTR', counter: iv, length: 64 },
    cryptoKey,
    safeView(plainBytes)
  );
  const encryptedBytes = new Uint8Array(cipherBuf);
  const sha256Buf = await subtle().digest('SHA-256', encryptedBytes);

  const fileInfo = {
    v: 'v2',
    key: {
      kty: 'oct',
      key_ops: ['encrypt', 'decrypt'],
      alg: 'A256CTR',
      k: encodeBase64Url(rawKey),
      ext: true,
    },
    iv: encodeUnpaddedBase64(iv),
    hashes: {
      sha256: encodeUnpaddedBase64(new Uint8Array(sha256Buf)),
    },
  };

  return {
    encryptedBytes,
    encryptedBlob: new Blob([encryptedBytes], { type: 'application/octet-stream' }),
    fileInfo,
  };
}

export async function decryptMatrixAttachment(cipherBuffer, fileInfo) {
  if (!fileInfo || typeof fileInfo !== 'object' || fileInfo.v !== 'v2') {
    throw new Error('Unsupported Matrix EncryptedFile version (expected v2)');
  }
  if (
    fileInfo.key?.kty !== 'oct'
    || fileInfo.key?.alg !== 'A256CTR'
    || typeof fileInfo.key?.k !== 'string'
    || typeof fileInfo.iv !== 'string'
    || typeof fileInfo.hashes?.sha256 !== 'string'
  ) {
    throw new Error('Malformed Matrix EncryptedFile metadata');
  }

  const cipherBytes = await normalizeBinaryInput(cipherBuffer);
  const expectedHash = decodeUnpaddedBase64(fileInfo.hashes.sha256);
  if (expectedHash.length !== 32) {
    throw new Error('Invalid Matrix EncryptedFile SHA-256 hash length');
  }

  // MUST verify SHA-256 of ciphertext BEFORE decrypting
  const actualHash = new Uint8Array(await subtle().digest('SHA-256', safeView(cipherBytes)));
  if (!constantTimeEqual(actualHash, expectedHash)) {
    throw new Error('Matrix attachment SHA-256 hash mismatch');
  }

  const rawKey = decodeBase64Url(fileInfo.key.k);
  if (rawKey.length !== 32) throw new Error('Matrix EncryptedFile AES-256 key must be 32 bytes');
  const iv = decodeUnpaddedBase64(fileInfo.iv);
  if (iv.length !== 16) throw new Error('Matrix EncryptedFile IV must be 16 bytes');

  const cryptoKey = await subtle().importKey('raw', safeView(rawKey), { name: 'AES-CTR' }, false, ['decrypt']);
  const plainBuf = await subtle().decrypt(
    { name: 'AES-CTR', counter: safeView(iv), length: 64 },
    cryptoKey,
    safeView(cipherBytes)
  );
  return new Uint8Array(plainBuf);
}

// ============================================================================
// f) 7-Emoji & 3-Decimal SAS Verification (`m.key.verification.sas.v1`)
// ============================================================================

const RAW_SAS_EMOJIS = [
  ['🐶', 'Dog'],
  ['🐱', 'Cat'],
  ['🦁', 'Lion'],
  ['🐎', 'Horse'],
  ['🦄', 'Unicorn'],
  ['🐷', 'Pig'],
  ['🐘', 'Elephant'],
  ['🐰', 'Rabbit'],
  ['🐼', 'Panda'],
  ['🐓', 'Rooster'],
  ['🐧', 'Penguin'],
  ['🐢', 'Turtle'],
  ['🐟', 'Fish'],
  ['🐙', 'Octopus'],
  ['🦋', 'Butterfly'],
  ['🌷', 'Flower'],
  ['🌳', 'Tree'],
  ['🌵', 'Cactus'],
  ['🍄', 'Mushroom'],
  ['🌐', 'Globe'],
  ['🌙', 'Moon'],
  ['☁️', 'Cloud'],
  ['🔥', 'Fire'],
  ['🍌', 'Banana'],
  ['🍎', 'Apple'],
  ['🍓', 'Strawberry'],
  ['🌽', 'Corn'],
  ['🍕', 'Pizza'],
  ['🎂', 'Cake'],
  ['❤️', 'Heart'],
  ['😀', 'Smiley'],
  ['🤖', 'Robot'],
  ['🎩', 'Hat'],
  ['👓', 'Glasses'],
  ['🔧', 'Spanner'],
  ['🎅', 'Santa'],
  ['👍', 'Thumbs Up'],
  ['☂️', 'Umbrella'],
  ['⌛', 'Hourglass'],
  ['⏰', 'Clock'],
  ['🎁', 'Gift'],
  ['💡', 'Light Bulb'],
  ['📕', 'Book'],
  ['✏️', 'Pencil'],
  ['📎', 'Paperclip'],
  ['✂️', 'Scissors'],
  ['🔒', 'Lock'],
  ['🔑', 'Key'],
  ['🔨', 'Hammer'],
  ['☎️', 'Telephone'],
  ['🏁', 'Flag'],
  ['🚂', 'Train'],
  ['🚲', 'Bicycle'],
  ['✈️', 'Aeroplane'],
  ['🚀', 'Rocket'],
  ['🏆', 'Trophy'],
  ['⚽', 'Ball'],
  ['🎸', 'Guitar'],
  ['🎺', 'Trumpet'],
  ['🔔', 'Bell'],
  ['⚓', 'Anchor'],
  ['🎧', 'Headphones'],
  ['📁', 'Folder'],
  ['📌', 'Pin'],
];

export const SAS_EMOJI_TABLE = Object.freeze(
  RAW_SAS_EMOJIS.map(([emoji, name], index) => Object.freeze({ index, emoji, name }))
);

function resolveSasHkdfInputs({ ourPublicKey, theirPublicKey, sharedSecretBytes, sasInfo } = {}) {
  const ikm = typeof sharedSecretBytes === 'string'
    ? decodeUnpaddedBase64(sharedSecretBytes)
    : toUint8Array(sharedSecretBytes);
  if (ikm.length === 0) throw new Error('sharedSecretBytes is required for SAS derivation');

  let infoBytes;
  if (sasInfo instanceof Uint8Array) {
    infoBytes = sasInfo;
  } else if (typeof sasInfo === 'string' && sasInfo.length > 0) {
    infoBytes = TEXT_ENCODER.encode(sasInfo);
  } else {
    const ourB64 = typeof ourPublicKey === 'string'
      ? ourPublicKey.trim()
      : encodeUnpaddedBase64(toUint8Array(ourPublicKey));
    const theirB64 = typeof theirPublicKey === 'string'
      ? theirPublicKey.trim()
      : encodeUnpaddedBase64(toUint8Array(theirPublicKey));
    if (!ourB64 || !theirB64) {
      throw new Error('sasInfo or both ourPublicKey and theirPublicKey are required');
    }
    const ordered = [ourB64, theirB64].sort(compareCodePointOrder);
    infoBytes = TEXT_ENCODER.encode(`MATRIX_KEY_VERIFICATION_SAS|${ordered[0]}|${ordered[1]}`);
  }
  return { ikm, infoBytes };
}

export async function deriveSasEmojis(params = {}) {
  const { ikm, infoBytes } = resolveSasHkdfInputs(params);
  const b = await hkdfSha256(ikm, ZERO_SALT_32, infoBytes, 6);
  const indices = [
    b[0] >> 2,
    ((b[0] & 0x03) << 4) | (b[1] >> 4),
    ((b[1] & 0x0f) << 2) | (b[2] >> 6),
    b[2] & 0x3f,
    b[3] >> 2,
    ((b[3] & 0x03) << 4) | (b[4] >> 4),
    ((b[4] & 0x0f) << 2) | (b[5] >> 6),
  ];
  return indices.map((idx) => SAS_EMOJI_TABLE[idx]);
}

export async function deriveSasDecimals(params = {}) {
  const { ikm, infoBytes } = resolveSasHkdfInputs(params);
  const b = await hkdfSha256(ikm, ZERO_SALT_32, infoBytes, 5);
  return [
    ((b[0] << 5) | (b[1] >> 3)) + 1000,
    (((b[1] & 0x07) << 10) | (b[2] << 2) | (b[3] >> 6)) + 1000,
    (((b[3] & 0x3f) << 7) | (b[4] >> 1)) + 1000,
  ];
}
