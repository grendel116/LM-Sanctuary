import { connectionStore, getSanctuaryNodeUrl } from '#shell/state/connectionStore.js';
import { requestNode, requestSocialBridge } from '#shell/queries/nodeTransport.js';

export { requestSocialBridge };

export function syncMastodonUserProfileToSanctuary(profile, opts = {}) {
  return requestNode('/api/user_profiles/sync_mastodon', {
    method: 'POST',
    json: profile,
    background: true,
    timeoutMs: 4000,
    ...opts,
  });
}

export function fetchSanctuaryFeedProfile(opts = {}) {
  return requestNode('/api/feed_profile', {
    background: true,
    timeoutMs: 3000,
    ...opts,
  });
}

export function saveSanctuaryFeedProfile(profile, opts = {}) {
  return requestNode('/api/feed_profile', {
    method: 'PUT',
    json: profile,
    background: true,
    timeoutMs: 3000,
    ...opts,
  });
}

export function fetchSanctuarySocialAccounts(opts = {}) {
  return requestNode('/api/social/accounts', {
    timeoutMs: 10000,
    ...opts,
  });
}

export function saveSanctuarySocialAccount(accountId, record, opts = {}) {
  return requestNode(`/api/social/accounts/${encodeURIComponent(accountId)}`, {
    method: 'PUT',
    json: record,
    timeoutMs: 10000,
    ...opts,
  });
}

export function deleteSanctuarySocialAccount(accountId, opts = {}) {
  return requestNode(`/api/social/accounts/${encodeURIComponent(accountId)}`, {
    method: 'DELETE',
    timeoutMs: 10000,
    ...opts,
  });
}

export async function fetchSanctuaryKeywordFilters(opts = {}) {
  const nodeUrl = opts.nodeUrl ?? getSanctuaryNodeUrl();
  if (!nodeUrl || (connectionStore.get().mode !== 'online' && !opts.nodeUrl)) return [];
  try {
    const res = await requestNode('/api/social/accounts/filters', {
      timeoutMs: 8000,
      ...opts,
    });
    return Array.isArray(res?.filters) ? res.filters : [];
  } catch {
    return [];
  }
}

export async function saveSanctuaryKeywordFilters(filters = [], opts = {}) {
  const nodeUrl = opts.nodeUrl ?? getSanctuaryNodeUrl();
  if (!nodeUrl || (connectionStore.get().mode !== 'online' && !opts.nodeUrl)) return [];
  try {
    const res = await requestNode('/api/social/accounts/filters', {
      method: 'PUT',
      json: { filters: Array.isArray(filters) ? filters : [] },
      timeoutMs: 8000,
      ...opts,
    });
    return Array.isArray(res?.filters) ? res.filters : [];
  } catch {
    return [];
  }
}

export function fetchSanctuarySocialDrafts(opts = {}) {
  return requestNode('/api/social/drafts', {
    timeoutMs: 20000,
    ...opts,
  });
}

export function saveSanctuarySocialDraft(draftId, draft, opts = {}) {
  return requestNode(`/api/social/drafts/${encodeURIComponent(draftId)}`, {
    method: 'PUT',
    json: { draft },
    timeoutMs: 30000,
    ...opts,
  });
}

export function deleteSanctuarySocialDraft(draftId, opts = {}) {
  return requestNode(`/api/social/drafts/${encodeURIComponent(draftId)}`, {
    method: 'DELETE',
    timeoutMs: 10000,
    ...opts,
  });
}

export function fetchSanctuaryLinkedPosts(opts = {}) {
  return requestNode('/api/social/linked-posts', {
    timeoutMs: 12000,
    ...opts,
  });
}

export function saveSanctuaryLinkedPost(canonicalId, record, opts = {}) {
  return requestNode(`/api/social/linked-posts/${encodeURIComponent(canonicalId)}`, {
    method: 'PUT',
    json: { record },
    timeoutMs: 12000,
    ...opts,
  });
}

export function deleteSanctuaryLinkedPost(canonicalId, opts = {}) {
  return requestNode(`/api/social/linked-posts/${encodeURIComponent(canonicalId)}`, {
    method: 'DELETE',
    timeoutMs: 12000,
    ...opts,
  });
}

export async function requestThreadsProxy({ url, method = 'GET', body = '', timeoutMs = 45000 } = {}) {
  if (connectionStore.get().mode !== 'online') return null;
  try {
    return await requestNode('/api/social/threads-proxy', {
      method: 'POST',
      json: { url, method, body },
      timeoutMs,
    });
  } catch {
    return null;
  }
}

export async function requestThreadsInsightsBatch({ postIds = [], accessToken = '', timeoutMs = 15000 } = {}) {
  if (connectionStore.get().mode !== 'online') return null;
  const ids = Array.isArray(postIds) ? postIds.filter(Boolean) : [];
  if (ids.length === 0 || !accessToken) return null;
  try {
    const res = await requestNode('/api/social/threads-insights-batch', {
      method: 'POST',
      json: { postIds: ids, accessToken },
      timeoutMs,
    });
    if (res && typeof res.results === 'object' && !Array.isArray(res.results)) {
      return res.results;
    }
    return null;
  } catch {
    return null;
  }
}

export function resolveVideoEmbedUrl(embedSrc) {
  const cleanSrc = String(embedSrc || '').trim();
  if (!cleanSrc) return '';
  const loc = globalThis.location;
  const host = String(loc?.hostname || '').toLowerCase();
  if (host === '127.0.0.1' || host === '[::1]') {
    const proto = loc.protocol === 'https:' ? 'https:' : 'http:';
    const port = loc.port ? `:${loc.port}` : '';
    return `${proto}//localhost${port}/api/social/video-embed?src=${encodeURIComponent(cleanSrc)}`;
  }
  return cleanSrc;
}

export function fetchMatrixE2eeState(accountId, opts = {}) {
  const qs = new URLSearchParams({ account_id: String(accountId || '').trim() }).toString();
  return requestNode(`/api/social/matrix/e2ee?${qs}`, {
    nodeUrl: opts.nodeUrl || getSanctuaryNodeUrl() || 'http://127.0.0.1:5000',
    method: 'GET',
    responseType: 'json',
    timeoutMs: 10000,
    ...opts,
  });
}

export function saveMatrixE2eeState(accountId, state, opts = {}) {
  return requestNode('/api/social/matrix/e2ee', {
    nodeUrl: opts.nodeUrl || getSanctuaryNodeUrl() || 'http://127.0.0.1:5000',
    method: 'PUT',
    json: { account_id: String(accountId || '').trim(), state },
    responseType: 'json',
    timeoutMs: 10000,
    ...opts,
  });
}

export function deleteMatrixE2eeState(accountId, opts = {}) {
  const qs = new URLSearchParams({ account_id: String(accountId || '').trim() }).toString();
  return requestNode(`/api/social/matrix/e2ee?${qs}`, {
    nodeUrl: opts.nodeUrl || getSanctuaryNodeUrl() || 'http://127.0.0.1:5000',
    method: 'DELETE',
    responseType: 'json',
    timeoutMs: 10000,
    ...opts,
  });
}

export function refreshMatrixSocialSession(payload = {}, opts = {}) {
  return requestNode('/api/social/matrix/refresh', {
    nodeUrl: opts.nodeUrl || getSanctuaryNodeUrl() || 'http://127.0.0.1:5000',
    method: 'POST',
    json: payload,
    responseType: 'json',
    timeoutMs: 12000,
    ...opts,
  });
}
