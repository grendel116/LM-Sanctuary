/* SPDX-License-Identifier: AGPL-3.0-or-later */

/**
 * Pure state helpers for Sanctuary Browser download status notices.
 *
 * Input events come from the Gecko shell host bridge:
 *   { type: 'download-started', key, filename, url }
 *   { type: 'download-updated', key, filename, url, pct, currentBytes, totalBytes, state }
 * where state is 'progress' | 'done' | 'failed' | 'canceled'.
 * Callers: packages/browser/web/app/browser.js (render + timers),
 * tests/browser/downloadNotices.test.js (pins transitions).
 */

const FINISHED_STATES = new Set(['done', 'failed', 'canceled']);
const MAX_TRACKED = 5;

function toCount(value) {
  if (value === null || value === undefined || value === '') return null;
  const n = Number(value);
  return Number.isFinite(n) && n >= 0 ? n : null;
}

export function isFinishedDownloadState(state) {
  return FINISHED_STATES.has(String(state || ''));
}

export function applyDownloadEvent(evt, notices = new Map()) {
  if (!evt || typeof evt !== 'object') return notices;
  const type = String(evt.type || '');
  if (type !== 'download-started' && type !== 'download-updated') return notices;
  const key = String(evt.key || evt.filename || '').trim();
  if (!key) return notices;
  const prev = notices.get(key);
  const pctRaw = Number(evt.pct);
  const pct = Number.isFinite(pctRaw)
    ? Math.max(0, Math.min(100, Math.round(pctRaw)))
    : (prev ? prev.pct : null);
  const state = evt.state ? String(evt.state) : (prev ? prev.state : 'progress');
  const next = {
    key,
    filename: String(evt.filename || (prev ? prev.filename : '') || key),
    url: String(evt.url || (prev ? prev.url : '') || ''),
    pct: state === 'done' ? 100 : pct,
    state,
    totalBytes: toCount(evt.totalBytes) !== null ? toCount(evt.totalBytes) : (prev ? prev.totalBytes : null),
    currentBytes: toCount(evt.currentBytes) !== null ? toCount(evt.currentBytes) : (prev ? prev.currentBytes : null),
  };
  notices.set(key, next);
  if (notices.size > MAX_TRACKED) {
    notices.delete(notices.keys().next().value);
  }
  return notices;
}

export function formatDownloadBytes(bytes) {
  const n = toCount(bytes);
  if (n === null) return '';
  if (n < 1024) return `${n} B`;
  const UNITS = ['KB', 'MB', 'GB', 'TB'];
  let value = n / 1024;
  let unitIndex = 0;
  while (value >= 1024 && unitIndex < UNITS.length - 1) {
    value /= 1024;
    unitIndex += 1;
  }
  return `${value.toFixed(value < 10 ? 1 : 0)} ${UNITS[unitIndex]}`;
}
