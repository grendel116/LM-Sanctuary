/* SPDX-License-Identifier: AGPL-3.0-or-later */

import { connectionStore } from '#shell/state/connectionStore.js';
import { requestNode } from '#shell/queries/nodeTransport.js';

export function fetchSanctuaryBrowserBookmarks(opts = {}) {
  return requestNode('/api/browser/bookmarks', {
    timeoutMs: 10000,
    ...opts,
  });
}

export function saveSanctuaryBrowserBookmark(bookmarkId, bookmark, opts = {}) {
  return requestNode(`/api/browser/bookmarks/${encodeURIComponent(bookmarkId)}`, {
    method: 'PUT',
    json: { bookmark },
    timeoutMs: 10000,
    ...opts,
  });
}

export function deleteSanctuaryBrowserBookmark(bookmarkId, opts = {}) {
  return requestNode(`/api/browser/bookmarks/${encodeURIComponent(bookmarkId)}`, {
    method: 'DELETE',
    timeoutMs: 10000,
    ...opts,
  });
}

export function fetchSanctuaryBrowserReader(url, { mode = 'reader', ...opts } = {}) {
  return requestNode('/api/browser/reader', {
    method: 'POST',
    json: { url, mode },
    timeoutMs: 15000,
    ...opts,
  });
}

export async function fetchSanctuaryBrowserSuggest(query, engine = 'ecosia', opts = {}) {
  const clean = String(query || '').trim();
  if (!clean || connectionStore.get().mode !== 'online') return [];
  try {
    const qs = new URLSearchParams({ q: clean, engine: String(engine || 'ecosia') }).toString();
    const res = await requestNode(`/api/browser/suggest?${qs}`, {
      background: true,
      timeoutMs: 2500,
      ...opts,
    });
    return Array.isArray(res?.suggestions) ? res.suggestions : [];
  } catch {
    return [];
  }
}

export function submitBrowserCommandResult(cmdId, result, opts = {}) {
  return requestNode('/api/browser/command_result', {
    method: 'POST',
    json: { cmd_id: cmdId, result },
    timeoutMs: 10000,
    ...opts,
  });
}
