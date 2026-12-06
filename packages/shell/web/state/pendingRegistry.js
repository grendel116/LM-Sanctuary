/* SPDX-License-Identifier: AGPL-3.0-or-later */

/**
 * Read-only registry for independent per-app pending/retry queues ("many doors").
 * Apps keep their own failure domains and storage, while exposing list()/retry()
 * so the shell can render one unified pending activity view.
 */

const _sources = new Map();

export function registerPendingSource({ id, label, list, retry }) {
  const cleanId = String(id || '').trim();
  if (!cleanId) throw new RangeError('Pending source id is required');
  if (typeof list !== 'function') throw new TypeError('Pending source requires list()');
  const entry = {
    id: cleanId,
    label: String(label || cleanId),
    list,
    retry: typeof retry === 'function' ? retry : null,
  };
  _sources.set(cleanId, entry);
  return () => {
    if (_sources.get(cleanId) === entry) {
      _sources.delete(cleanId);
    }
  };
}

export async function listAllPending() {
  const out = [];
  for (const src of _sources.values()) {
    const items = await src.list();
    if (!Array.isArray(items)) continue;
    for (const item of items) {
      out.push({
        sourceId: src.id,
        sourceLabel: src.label,
        ...item,
      });
    }
  }
  return out;
}

export async function retryPendingItem(sourceId, itemId) {
  const src = _sources.get(String(sourceId || '').trim());
  if (!src || !src.retry) return false;
  return src.retry(itemId);
}

export function clearPendingSourcesForTests() {
  _sources.clear();
}
