import { fetchWrapper } from '#shell/queries/fetch/fetchWrapper.js';
import { FetchError } from '#shell/queries/fetch/FetchError.js';
import { onSanctuaryEvent } from '#shell/state/connectionStore.js';

const CLIENT_CACHE_TTL_MS = 10000;
let _entriesListCache = null;
let _entriesListTs = 0;
const _entryDetailCache = new Map();

export function invalidateArchiveClientCache() {
  _entriesListCache = null;
  _entriesListTs = 0;
  _entryDetailCache.clear();
}

onSanctuaryEvent('sanctuary:vault-changed', () => {
  invalidateArchiveClientCache();
});

export class ArchiveVaultLockedError extends Error {
  constructor(message = 'Vault is locked') {
    super(message);
    this.name = 'ArchiveVaultLockedError';
    this.status = 503;
    this.locked = true;
  }
}

export function isVaultLockedError(err) {
  return Boolean(
    err &&
      (err instanceof ArchiveVaultLockedError ||
        err.locked === true ||
        (err.status === 503 && err.body?.locked === true))
  );
}

function buildQuery(params = {}) {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== '') {
      qs.set(k, String(v));
    }
  }
  const s = qs.toString();
  return s ? `?${s}` : '';
}

async function archiveFetch(url, options = {}) {
  try {
    return await fetchWrapper(url, { responseType: 'json', ...options });
  } catch (err) {
    if (err instanceof FetchError && err.status === 503 && err.body?.locked) {
      invalidateArchiveClientCache();
      throw new ArchiveVaultLockedError(err.body.error || err.message || 'Vault is locked');
    }
    throw err;
  }
}

// Memory-only offline CRDT op queue (never persisted to IndexedDB for vault security).
const _pendingOps = new Map();

function opQueueKey(entryId, channel) {
  return `${entryId}::${channel}`;
}

export function queueBlockOp(entryId, channel, op) {
  const key = opQueueKey(entryId, channel);
  const list = _pendingOps.get(key) || [];
  list.push({
    ...op,
    ts: op.ts || Date.now(),
  });
  _pendingOps.set(key, list);
  return list.length;
}

export function getQueuedOps(entryId, channel) {
  return [...(_pendingOps.get(opQueueKey(entryId, channel)) || [])];
}

export function clearQueuedOpsForTests() {
  _pendingOps.clear();
  invalidateArchiveClientCache();
}

export async function listEntries(params = {}) {
  const { force = false, ...queryParams } = params || {};
  const isUnfiltered = Object.keys(queryParams).length === 0;
  if (!force && isUnfiltered && _entriesListCache && Date.now() - _entriesListTs < CLIENT_CACHE_TTL_MS) {
    return _entriesListCache;
  }
  const res = await archiveFetch(`/api/archive/entries${buildQuery(queryParams)}`);
  if (isUnfiltered) {
    _entriesListCache = res;
    _entriesListTs = Date.now();
  }
  return res;
}

export async function getEntry(entryId, params = {}) {
  const { force = false, ...queryParams } = params || {};
  const isDefault = Object.keys(queryParams).length === 0;
  if (!force && isDefault) {
    const cached = _entryDetailCache.get(entryId);
    if (cached && Date.now() - cached.ts < CLIENT_CACHE_TTL_MS) {
      return cached.data;
    }
  }
  const res = await archiveFetch(`/api/archive/entries/${encodeURIComponent(entryId)}${buildQuery(queryParams)}`);
  if (isDefault) {
    _entryDetailCache.set(entryId, { ts: Date.now(), data: res });
  }
  return res;
}

export async function saveEntry(entryId, data) {
  const res = await archiveFetch(`/api/archive/entries/${encodeURIComponent(entryId)}`, {
    method: 'PUT',
    json: data,
  });
  invalidateArchiveClientCache();
  return res;
}

export async function deleteEntry(entryId) {
  const res = await archiveFetch(`/api/archive/entries/${encodeURIComponent(entryId)}`, {
    method: 'DELETE',
  });
  invalidateArchiveClientCache();
  return res;
}

export async function searchArchive(q, params = {}) {
  return archiveFetch(`/api/archive/search${buildQuery({ q, ...params })}`);
}

export async function getArchiveGraph(params = {}) {
  return archiveFetch(`/api/archive/graph${buildQuery(params)}`);
}

export async function uploadAndSliceMap(formDataOrPayload) {
  const isForm = typeof FormData !== 'undefined' && formDataOrPayload instanceof FormData;
  return archiveFetch('/api/archive/maps/upload_and_slice', {
    method: 'POST',
    ...(isForm ? { body: formDataOrPayload } : { json: formDataOrPayload }),
  });
}

export async function bakeCellMap(payload) {
  return archiveFetch('/api/archive/maps/bake_cell', {
    method: 'POST',
    json: payload,
  });
}

/**
 * Sync CRDT block operations for (entryId, channel).
 * Queues ops in memory when offline; never writes private entries to IndexedDB.
 */
export async function syncChannel(entryId, channel = 'private', localOps = [], stateVector = {}) {
  const key = opQueueKey(entryId, channel);
  const queued = _pendingOps.get(key) || [];
  const combined = [...queued, ...localOps];

  try {
    const res = await archiveFetch(
      `/api/archive/sync/${encodeURIComponent(entryId)}/${encodeURIComponent(channel)}`,
      {
        method: 'POST',
        json: { ops: combined, state_vector: stateVector },
      }
    );
    _pendingOps.delete(key);
    return res;
  } catch (err) {
    if (isVaultLockedError(err)) {
      throw err;
    }
    if (combined.length > 0) {
      _pendingOps.set(key, combined);
    }
    return {
      ok: false,
      offline: true,
      queued: combined.length,
      error: err?.message || 'Sync failed',
    };
  }
}
