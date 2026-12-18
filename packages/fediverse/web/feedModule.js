/**
 * FeedModule — modular ActivityPub / FediDB commons client registered with the Shell Module Registry.
 *
 * Talks exclusively to the local Sanctuary backend (/api/fediverse/*) via the ShellHostApi
 * transport injected on `onRegister(host)` (zero direct browser calls to FediDB or third-party CORS walls).
 */

import { toUnifiedItem } from '#fediverse/core/schema/unifiedItem.js';
import { requestNode } from '#shell/queries/nodeTransport.js';

let boundHost = null;

export function bindFeedModuleHost(host) {
  boundHost = host || null;
}

export function getFeedModuleHost() {
  return boundHost;
}

async function callBackendJson(path, options = {}) {
  const { method = 'GET', body, fetchImpl, timeoutMs = 12_000 } = options;
  if (typeof fetchImpl === 'function') {
    const res = await fetchImpl(path, {
      method,
      headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
    const text = await res.text();
    let parsed = {};
    try {
      parsed = text ? JSON.parse(text) : {};
    } catch {
      parsed = {};
    }
    if (!res.ok) {
      throw new Error(parsed?.error || `Request failed (${res.status})`);
    }
    return parsed;
  }

  const requester = boundHost?.transport?.request || requestNode;
  return requester(path, {
    method,
    ...(body !== undefined ? { json: body } : {}),
    timeoutMs,
  });
}

/**
 * Fetch the active FediDB commons instance pool and user overrides from the Sanctuary backend.
 */
export async function fetchCommonsInstances({
  refresh = false,
  includeQuarantined = false,
  fetchImpl,
} = {}) {
  const params = new URLSearchParams();
  if (refresh) params.set('refresh', '1');
  if (includeQuarantined) params.set('include_quarantined', '1');
  const qs = params.toString();
  const data = await callBackendJson(`/api/fediverse/instances${qs ? `?${qs}` : ''}`, { fetchImpl });
  return {
    instances: Array.isArray(data?.instances) ? data.instances : [],
    totalCount: Number(data?.totalCount || 0),
    overrides: {
      include: Array.isArray(data?.overrides?.include) ? data.overrides.include : [],
      exclude: Array.isArray(data?.overrides?.exclude) ? data.overrides.exclude : [],
    },
    cache: data?.cache || { fetchedAt: 0, expiresAt: 0, stale: false, source: 'unknown' },
    warning: data?.warning || '',
  };
}

/**
 * Load user-configured include/exclude domain overrides for the FediDB commons.
 */
export async function fetchCommonsOverrides({ fetchImpl } = {}) {
  const data = await callBackendJson('/api/fediverse/instances/overrides', { fetchImpl });
  return {
    include: Array.isArray(data?.include) ? data.include : [],
    exclude: Array.isArray(data?.exclude) ? data.exclude : [],
  };
}

/**
 * Save user-configured include/exclude domain overrides to data/fediverse/commons_overrides.json.
 */
export async function saveCommonsOverrides({ include, exclude, fetchImpl } = {}) {
  const payload = {};
  if (include !== undefined) payload.include = include;
  if (exclude !== undefined) payload.exclude = exclude;
  const data = await callBackendJson('/api/fediverse/instances/overrides', {
    method: 'PUT',
    body: payload,
    fetchImpl,
  });
  return {
    include: Array.isArray(data?.include) ? data.include : [],
    exclude: Array.isArray(data?.exclude) ? data.exclude : [],
  };
}

/**
 * Pull normalized ActivityPub posts sampled from the backend FediDB commons pool.
 */
export async function fetchCommonsFeed({
  limit = 40,
  sample = 8,
  perInstance = 15,
  media = 'any',
  onlyMedia = false,
  refresh = false,
  fetchImpl,
} = {}) {
  const params = new URLSearchParams();
  params.set('limit', String(Math.max(1, Math.min(120, Number(limit) || 40))));
  params.set('sample', String(Math.max(1, Math.min(12, Number(sample) || 8))));
  params.set('per_instance', String(Math.max(1, Math.min(40, Number(perInstance) || 15))));
  if (media && media !== 'any') params.set('media', String(media));
  if (onlyMedia) params.set('only_media', '1');
  if (refresh) params.set('refresh', '1');

  const data = await callBackendJson(`/api/fediverse/commons?${params.toString()}`, {
    fetchImpl,
    timeoutMs: 18_000,
  });
  const rawItems = Array.isArray(data?.items) ? data.items : [];
  return {
    items: rawItems.map((it) => toUnifiedItem(it)),
    sampledInstances: Array.isArray(data?.sampledInstances) ? data.sampledInstances : [],
    poolSize: Number(data?.poolSize || 0),
    stale: Boolean(data?.stale),
    warnings: Array.isArray(data?.warnings) ? data.warnings : [],
  };
}

export const FeedModule = Object.freeze({
  id: 'fediverse.feed',
  bindHost: bindFeedModuleHost,
  getHost: getFeedModuleHost,
  fetchCommonsInstances,
  fetchCommonsOverrides,
  saveCommonsOverrides,
  fetchCommonsFeed,
});

export default FeedModule;
