/* SPDX-License-Identifier: AGPL-3.0-or-later */

/**
 * Closed-grammar parser and builder for internal `sanctuary://` URIs.
 * Each app owns its own gate to open a parsed URI; this module only defines the shared address format.
 */

export const NEWTAB_URL = 'sanctuary://newtab';

const FORM_ID_RE = /^[a-zA-Z0-9_.:-]{1,160}$/;
const POST_ID_RE = /^[a-zA-Z0-9_.:-]{1,512}$/;
const MEDIA_HASH_RE = /^([a-f0-9]{64})(\.[a-z0-9]{1,8})?$/i;
const THREAD_SEG_RE = /^[a-zA-Z0-9_-]{1,128}$/;

/**
 * Parse a `sanctuary://` URI into a typed descriptor, or return `null` if invalid/unsupported.
 * @param {string} raw
 */
export function parseSanctuaryUri(raw) {
  const input = String(raw || '').trim();
  if (!input || /\s/.test(input)) return null;
  if (!/^sanctuary:\/\//i.test(input)) return null;
  const body = input.slice('sanctuary://'.length);
  if (!body || body.includes('..') || body.includes('\\')) return null;

  const slashIdx = body.indexOf('/');
  const kind = (slashIdx < 0 ? body : body.slice(0, slashIdx)).toLowerCase();
  const rest = slashIdx < 0 ? '' : body.slice(slashIdx + 1);

  if (kind === 'newtab' && !rest) {
    return { kind: 'newtab', uri: NEWTAB_URL };
  }
  if (kind === 'form' && FORM_ID_RE.test(rest)) {
    return { kind: 'form', id: rest, uri: `sanctuary://form/${rest}` };
  }
  if (kind === 'post' && POST_ID_RE.test(rest)) {
    return { kind: 'post', id: rest, uri: `sanctuary://post/${rest}` };
  }
  if (kind === 'media') {
    const m = MEDIA_HASH_RE.exec(rest);
    if (!m) return null;
    const hash = m[1].toLowerCase();
    const ext = (m[2] || '').toLowerCase();
    return { kind: 'media', hash, ext, uri: `sanctuary://media/${hash}${ext}` };
  }
  if (kind === 'thread' && rest) {
    const parts = rest.split('/');
    if (parts.length > 2) return null;
    const programId = parts[0];
    const sessionId = parts[1] || 'default';
    if (!THREAD_SEG_RE.test(programId) || !THREAD_SEG_RE.test(sessionId)) return null;
    return {
      kind: 'thread',
      programId,
      sessionId,
      uri: `sanctuary://thread/${programId}/${sessionId}`,
    };
  }
  return null;
}

export function isSanctuaryUri(raw) {
  return Boolean(parseSanctuaryUri(raw));
}

export function buildSanctuaryUri(kind, target) {
  const k = String(kind || '').trim().toLowerCase();
  if (k === 'newtab') return NEWTAB_URL;
  if (k === 'form' || k === 'post') {
    const parsed = parseSanctuaryUri(`sanctuary://${k}/${String(target || '').trim()}`);
    if (!parsed) throw new RangeError(`Invalid sanctuary://${k} target`);
    return parsed.uri;
  }
  if (k === 'media') {
    const raw = typeof target === 'string'
      ? target.trim()
      : `${String(target?.hash || '').trim()}${String(target?.ext || '').trim()}`;
    const parsed = parseSanctuaryUri(`sanctuary://media/${raw}`);
    if (!parsed) throw new RangeError('Invalid sanctuary://media hash');
    return parsed.uri;
  }
  if (k === 'thread') {
    const prog = typeof target === 'string' ? target.trim() : String(target?.programId || '').trim();
    const sess = typeof target === 'object' && target?.sessionId ? String(target.sessionId).trim() : 'default';
    const parsed = parseSanctuaryUri(`sanctuary://thread/${prog}/${sess}`);
    if (!parsed) throw new RangeError('Invalid sanctuary://thread target');
    return parsed.uri;
  }
  throw new RangeError(`Unsupported sanctuary:// URI kind: ${kind}`);
}
