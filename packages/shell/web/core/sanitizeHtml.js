import { isAllowedSocialUrl } from '#shell/constants/endpoints.js';

const DROP_CONTENT_TAGS = new Set([
  'script',
  'style',
  'iframe',
  'object',
  'embed',
  'svg',
  'math',
  'noscript',
  'template',
  'form',
]);

const ALLOWED_TAGS = new Set([
  'p',
  'br',
  'a',
  'span',
  'strong',
  'b',
  'em',
  'i',
  'u',
  'del',
  's',
  'code',
  'pre',
  'blockquote',
  'ul',
  'ol',
  'li',
]);

const VOID_TAGS = new Set(['br', 'img']);

export function escapeHtmlText(text) {
  return String(text || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

export function escapeHtmlAttr(value) {
  return escapeHtmlText(value)
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

export const MAX_VISIBLE_URL_CHARS = 26;

/**
 * Split a raw HTTP(S) URL label into hidden scheme/tail and capped visible prefix parts
 * while keeping full text intact in the DOM for accessibility, copy, and search.
 * @param {string} rawLabel
 * @param {string} [safeHref]
 */
export function splitUrlDisplayParts(rawLabel, safeHref = '') {
  const label = String(rawLabel || '');
  if (!label || /\s/.test(label) || label.startsWith('@') || label.startsWith('#') || /(?:\.\.\.|…)$/.test(label)) {
    return null;
  }
  const schemeMatch = /^(https?:\/\/(?:www\.)?)/i.exec(label);
  let matchesHrefHost = false;
  if (!schemeMatch && safeHref) {
    try {
      const parsed = new URL(String(safeHref));
      if (parsed.protocol === 'http:' || parsed.protocol === 'https:') {
        const host = parsed.hostname.toLowerCase().replace(/^www\./, '');
        const cleanLabel = label.toLowerCase().replace(/^www\./, '');
        matchesHrefHost = Boolean(
          host
          && (cleanLabel === host || cleanLabel.startsWith(`${host}/`) || cleanLabel.startsWith(`${host}?`) || cleanLabel.startsWith(`${host}#`))
          && [...label].length > MAX_VISIBLE_URL_CHARS
        );
      }
    } catch {
      matchesHrefHost = false;
    }
  }
  if (!schemeMatch && !matchesHrefHost) {
    return null;
  }

  const prefix = schemeMatch ? schemeMatch[1] : '';
  const rest = label.slice(prefix.length);
  if (!rest) return null;

  const restChars = [...rest];
  if (rest.endsWith('/') && restChars.length - 1 <= MAX_VISIBLE_URL_CHARS && !rest.slice(0, -1).includes('/')) {
    return {
      prefix,
      visible: rest.slice(0, -1),
      ellipsis: false,
      tail: '/',
    };
  }
  if (restChars.length <= MAX_VISIBLE_URL_CHARS) {
    return {
      prefix,
      visible: rest,
      ellipsis: false,
      tail: '',
    };
  }
  return {
    prefix,
    visible: restChars.slice(0, MAX_VISIBLE_URL_CHARS).join(''),
    ellipsis: true,
    tail: restChars.slice(MAX_VISIBLE_URL_CHARS).join(''),
  };
}

/**
 * Format an HTTP(S) anchor label using `.invisible` and `.ellipsis` spans for CSS truncation.
 * @param {string} rawLabel
 * @param {string} [safeHref]
 * @returns {string}
 */
export function formatTruncatedUrlInnerHtml(rawLabel, safeHref = '') {
  const parts = splitUrlDisplayParts(rawLabel, safeHref);
  if (!parts) return escapeHtmlText(String(rawLabel || ''));
  const chunks = [];
  if (parts.prefix) {
    chunks.push(`<span class="invisible">${escapeHtmlText(parts.prefix)}</span>`);
  }
  if (parts.visible) {
    chunks.push(
      parts.ellipsis
        ? `<span class="ellipsis">${escapeHtmlText(parts.visible)}</span>`
        : `<span>${escapeHtmlText(parts.visible)}</span>`
    );
  }
  if (parts.tail) {
    chunks.push(`<span class="invisible">${escapeHtmlText(parts.tail)}</span>`);
  }
  return chunks.join('');
}

export function buildUrlDisplayFragment(doc, parts) {
  const frag = doc.createDocumentFragment();
  if (parts.prefix) {
    const sp = doc.createElement('span');
    sp.className = 'invisible';
    sp.textContent = parts.prefix;
    frag.appendChild(sp);
  }
  if (parts.visible) {
    const sp = doc.createElement('span');
    if (parts.ellipsis) sp.className = 'ellipsis';
    sp.textContent = parts.visible;
    frag.appendChild(sp);
  }
  if (parts.tail) {
    const sp = doc.createElement('span');
    sp.className = 'invisible';
    sp.textContent = parts.tail;
    frag.appendChild(sp);
  }
  return frag;
}

export function decodeHtmlEntities(str) {
  return String(str || '').replace(/&(#x?[0-9a-fA-F]+|[a-zA-Z]+);/g, (full, ent) => {
    const lower = ent.toLowerCase();
    if (lower === 'amp') return '&';
    if (lower === 'lt') return '<';
    if (lower === 'gt') return '>';
    if (lower === 'quot') return '"';
    if (lower === 'apos' || lower === '#39') return "'";
    if (lower.startsWith('#x')) {
      const code = Number.parseInt(lower.slice(2), 16);
      return Number.isFinite(code) && code > 0 && code <= 0x10ffff ? String.fromCodePoint(code) : '';
    }
    if (lower.startsWith('#')) {
      const code = Number.parseInt(lower.slice(1), 10);
      return Number.isFinite(code) && code > 0 && code <= 0x10ffff ? String.fromCodePoint(code) : '';
    }
    return full;
  });
}

export function sanitizeHref(rawHref) {
  const decoded = decodeHtmlEntities(rawHref).replace(/[\u0000-\u0020]+/g, '').trim();
  if (!decoded) return null;
  try {
    const parsed = new URL(decoded);
    if (parsed.protocol === 'https:' || parsed.protocol === 'http:' || parsed.protocol === 'mailto:') {
      return parsed.href;
    }
    return null;
  } catch {
    return null;
  }
}

function sanitizeSafeClass(rawClass) {
  const tokens = decodeHtmlEntities(rawClass)
    .split(/\s+/)
    .map((t) => t.trim())
    .filter((t) => /^[a-zA-Z0-9_-]+$/.test(t));
  return tokens.join(' ');
}

function parseTagAttributes(attrSlice) {
  const attrs = new Map();
  let i = 0;
  const len = attrSlice.length;
  while (i < len) {
    while (i < len && /[\s/]/.test(attrSlice[i])) i += 1;
    if (i >= len) break;
    const nameStart = i;
    while (i < len && !/[\s=/>]/.test(attrSlice[i])) i += 1;
    const name = attrSlice.slice(nameStart, i).toLowerCase();
    while (i < len && /\s/.test(attrSlice[i])) i += 1;

    let value = '';
    if (i < len && attrSlice[i] === '=') {
      i += 1;
      while (i < len && /\s/.test(attrSlice[i])) i += 1;
      if (i < len && (attrSlice[i] === '"' || attrSlice[i] === "'")) {
        const quote = attrSlice[i];
        i += 1;
        const valStart = i;
        while (i < len && attrSlice[i] !== quote) i += 1;
        value = attrSlice.slice(valStart, i);
        if (i < len && attrSlice[i] === quote) i += 1;
      } else {
        const valStart = i;
        while (i < len && !/[\s>]/.test(attrSlice[i])) i += 1;
        value = attrSlice.slice(valStart, i);
      }
    }
    if (name && !attrs.has(name)) {
      attrs.set(name, value);
    }
  }
  return attrs;
}

function formatTextWithCustomEmojis(rawText, emojiMap) {
  const decoded = decodeHtmlEntities(rawText);
  if (!emojiMap || emojiMap.size === 0) {
    return escapeHtmlText(decoded);
  }
  const parts = [];
  let lastIdx = 0;
  for (const match of decoded.matchAll(/:([a-zA-Z0-9_]+):/g)) {
    if (match.index > lastIdx) {
      parts.push(escapeHtmlText(decoded.slice(lastIdx, match.index)));
    }
    const shortcode = match[1];
    const emojiUrl = emojiMap.get(shortcode);
    if (emojiUrl) {
      const label = `:${shortcode}:`;
      parts.push(`<img class="custom-emoji" src="${escapeHtmlAttr(emojiUrl)}" alt="${escapeHtmlAttr(label)}" title="${escapeHtmlAttr(label)}" loading="lazy">`);
    } else {
      parts.push(escapeHtmlText(match[0]));
    }
    lastIdx = match.index + match[0].length;
  }
  if (lastIdx < decoded.length) {
    parts.push(escapeHtmlText(decoded.slice(lastIdx)));
  }
  return parts.join('');
}

function buildSafeEmojiMap(customEmojis = []) {
  const map = new Map();
  if (!Array.isArray(customEmojis)) return map;
  for (const emoji of customEmojis) {
    const code = typeof emoji?.shortcode === 'string' ? emoji.shortcode.trim() : '';
    const url = emoji?.url || emoji?.static_url || '';
    if (/^[a-zA-Z0-9_]+$/.test(code) && isAllowedSocialUrl(url)) {
      map.set(code, new URL(url).href);
    }
  }
  return map;
}

/**
 * Tokenizer-based allowlist sanitizer for untrusted ActivityPub post HTML.
 * Drops active/dangerous tags (<script>, <style>, <iframe>, <svg>, etc.) including
 * their inner content, rejects javascript:/data: hrefs, and substitutes custom emojis.
 * @param {string} html
 * @param {Array<{ shortcode: string, url?: string, static_url?: string }>} [customEmojis]
 * @returns {string}
 */
export function sanitizeFediverseHtmlToString(html, customEmojis = []) {
  const input = String(html || '');
  if (!input) return '';

  const emojiMap = buildSafeEmojiMap(customEmojis);
  const emojiUrlSet = new Set(emojiMap.values());
  const out = [];
  let dropDepth = 0;
  let i = 0;

  while (i < input.length) {
    const lt = input.indexOf('<', i);
    if (lt === -1) {
      if (dropDepth === 0) {
        out.push(formatTextWithCustomEmojis(input.slice(i), emojiMap));
      }
      break;
    }

    if (lt > i && dropDepth === 0) {
      out.push(formatTextWithCustomEmojis(input.slice(i, lt), emojiMap));
    }

    if (input.startsWith('<!--', lt)) {
      const commentEnd = input.indexOf('-->', lt + 4);
      i = commentEnd === -1 ? input.length : commentEnd + 3;
      continue;
    }

    // Find matching closing '>' outside quotes so quoted attributes cannot terminate early.
    let cursor = lt + 1;
    let quoteChar = '';
    while (cursor < input.length) {
      const ch = input[cursor];
      if (quoteChar) {
        if (ch === quoteChar) quoteChar = '';
      } else if (ch === '"' || ch === "'") {
        quoteChar = ch;
      } else if (ch === '>') {
        break;
      }
      cursor += 1;
    }

    if (cursor >= input.length) {
      if (dropDepth === 0) {
        out.push(escapeHtmlText(input.slice(lt)));
      }
      break;
    }

    const rawTagBody = input.slice(lt + 1, cursor).trim();
    i = cursor + 1;

    if (!rawTagBody || rawTagBody.startsWith('!') || rawTagBody.startsWith('?')) {
      continue;
    }

    const isClosing = rawTagBody.startsWith('/');
    const tagContent = isClosing ? rawTagBody.slice(1).trim() : rawTagBody;
    const tagMatch = /^([a-zA-Z][a-zA-Z0-9-]*)/.exec(tagContent);
    if (!tagMatch) {
      continue;
    }
    const tagName = tagMatch[1].toLowerCase();

    if (DROP_CONTENT_TAGS.has(tagName)) {
      if (isClosing) {
        dropDepth = Math.max(0, dropDepth - 1);
      } else if (!rawTagBody.endsWith('/')) {
        dropDepth += 1;
      }
      continue;
    }

    if (dropDepth > 0) {
      continue;
    }

    if (tagName === 'img') {
      if (isClosing) continue;
      const attrs = parseTagAttributes(tagContent.slice(tagMatch[0].length));
      const rawSrc = decodeHtmlEntities(attrs.get('src') || '').trim();
      if (isAllowedSocialUrl(rawSrc)) {
        const canonicalSrc = new URL(rawSrc).href;
        const safeClass = sanitizeSafeClass(attrs.get('class') || '');
        if (emojiUrlSet.has(canonicalSrc) || safeClass.split(' ').includes('custom-emoji')) {
          const alt = decodeHtmlEntities(attrs.get('alt') || '');
          const title = decodeHtmlEntities(attrs.get('title') || alt);
          out.push(`<img class="custom-emoji" src="${escapeHtmlAttr(canonicalSrc)}" alt="${escapeHtmlAttr(alt)}" title="${escapeHtmlAttr(title)}" loading="lazy">`);
        }
      }
      continue;
    }

    if (!ALLOWED_TAGS.has(tagName)) {
      continue;
    }

    if (isClosing) {
      if (!VOID_TAGS.has(tagName)) {
        out.push(`</${tagName}>`);
      }
      continue;
    }

    const attrs = parseTagAttributes(tagContent.slice(tagMatch[0].length));
    const serializedAttrs = [];

    if (tagName === 'a') {
      const safeHref = sanitizeHref(attrs.get('href') || '');
      if (safeHref) {
        serializedAttrs.push(`href="${escapeHtmlAttr(safeHref)}"`);
        serializedAttrs.push('rel="noopener noreferrer"');
        serializedAttrs.push('target="_blank"');
      }
      const cls = sanitizeSafeClass(attrs.get('class') || '');
      if (cls) serializedAttrs.push(`class="${escapeHtmlAttr(cls)}"`);
    } else if (tagName === 'span') {
      const cls = sanitizeSafeClass(attrs.get('class') || '');
      if (cls) serializedAttrs.push(`class="${escapeHtmlAttr(cls)}"`);
    }

    const titleAttr = attrs.get('title');
    if (titleAttr && tagName !== 'img') {
      serializedAttrs.push(`title="${escapeHtmlAttr(decodeHtmlEntities(titleAttr))}"`);
    }

    const attrStr = serializedAttrs.length > 0 ? ` ${serializedAttrs.join(' ')}` : '';
    out.push(`<${tagName}${attrStr}>`);
  }

  return out.join('');
}

const ALLOWED_NODE_ATTRS = new Set(['href', 'rel', 'target', 'class', 'title', 'src', 'alt', 'loading']);

function buildAllowlistedDomNode(doc, sourceNode) {
  if (sourceNode.nodeType === 3) {
    return doc.createTextNode(sourceNode.nodeValue || '');
  }
  if (sourceNode.nodeType !== 1) {
    return null;
  }
  const tag = sourceNode.tagName.toLowerCase();
  if (!ALLOWED_TAGS.has(tag) && tag !== 'img') {
    const frag = doc.createDocumentFragment();
    for (const child of sourceNode.childNodes) {
      const built = buildAllowlistedDomNode(doc, child);
      if (built) frag.appendChild(built);
    }
    return frag;
  }
  const el = doc.createElement(tag);
  for (const attr of sourceNode.attributes) {
    if (ALLOWED_NODE_ATTRS.has(attr.name.toLowerCase())) {
      el.setAttribute(attr.name, attr.value);
    }
  }
  if (tag === 'a' && el.getAttribute('href')) {
    el.setAttribute('rel', 'noopener noreferrer');
    el.setAttribute('target', '_blank');
  }
  for (const child of sourceNode.childNodes) {
    const built = buildAllowlistedDomNode(doc, child);
    if (built) el.appendChild(built);
  }
  return el;
}

function appendCleanHtmlWithoutDomParser(containerEl, cleanHtml) {
  const doc = containerEl.ownerDocument || globalThis.document;
  if (!doc) return;
  const rootNodes = [];
  const stack = [];
  const appendTarget = (node) => {
    const parent = stack[stack.length - 1];
    if (parent) parent.appendChild(node);
    else rootNodes.push(node);
  };

  let cursor = 0;
  while (cursor < cleanHtml.length) {
    const lt = cleanHtml.indexOf('<', cursor);
    if (lt === -1) {
      const tail = decodeHtmlEntities(cleanHtml.slice(cursor));
      if (tail) appendTarget(doc.createTextNode(tail));
      break;
    }
    if (lt > cursor) {
      const text = decodeHtmlEntities(cleanHtml.slice(cursor, lt));
      if (text) appendTarget(doc.createTextNode(text));
    }
    let gt = lt + 1;
    let quote = '';
    while (gt < cleanHtml.length) {
      const ch = cleanHtml[gt];
      if (quote) {
        if (ch === quote) quote = '';
      } else if (ch === '"' || ch === "'") {
        quote = ch;
      } else if (ch === '>') {
        break;
      }
      gt += 1;
    }
    if (gt >= cleanHtml.length) {
      appendTarget(doc.createTextNode(decodeHtmlEntities(cleanHtml.slice(lt))));
      break;
    }
    const rawBody = cleanHtml.slice(lt + 1, gt).trim();
    cursor = gt + 1;
    if (!rawBody) continue;
    const isClosing = rawBody.startsWith('/');
    const tagContent = isClosing ? rawBody.slice(1).trim() : rawBody;
    const m = /^([a-zA-Z][a-zA-Z0-9-]*)/.exec(tagContent);
    if (!m) continue;
    const tagName = m[1].toLowerCase();
    if (!ALLOWED_TAGS.has(tagName) && tagName !== 'img') continue;

    if (isClosing) {
      for (let i = stack.length - 1; i >= 0; i -= 1) {
        if (stack[i].tagName.toLowerCase() === tagName) {
          stack.length = i;
          break;
        }
      }
      continue;
    }

    const el = doc.createElement(tagName);
    const attrs = parseTagAttributes(tagContent.slice(m[0].length));
    for (const [k, v] of attrs.entries()) {
      if (ALLOWED_NODE_ATTRS.has(k)) {
        el.setAttribute(k, decodeHtmlEntities(v));
      }
    }
    if (tagName === 'a' && el.getAttribute('href')) {
      el.setAttribute('rel', 'noopener noreferrer');
      el.setAttribute('target', '_blank');
    }
    appendTarget(el);
    if (!VOID_TAGS.has(tagName) && !rawBody.endsWith('/')) {
      stack.push(el);
    }
  }

  containerEl.replaceChildren(...rootNodes);
}

function appendDomNodesFromCleanHtml(containerEl, cleanHtml) {
  const doc = containerEl.ownerDocument;
  if (!doc) return;

  let parsedDoc = null;
  if (typeof globalThis.Document?.parseHTML === 'function') {
    try {
      parsedDoc = globalThis.Document.parseHTML(cleanHtml);
    } catch {
      parsedDoc = null;
    }
  }
  if (!parsedDoc && typeof DOMParser === 'function') {
    parsedDoc = new DOMParser().parseFromString(cleanHtml, 'text/html');
  }

  if (parsedDoc?.body) {
    const nodes = [];
    for (const child of parsedDoc.body.childNodes) {
      const built = buildAllowlistedDomNode(doc, child);
      if (built) nodes.push(built);
    }
    containerEl.replaceChildren(...nodes);
    return;
  }

  appendCleanHtmlWithoutDomParser(containerEl, cleanHtml);
}

function decorateBareUrlAnchors(containerEl) {
  if (!containerEl || typeof containerEl.querySelectorAll !== 'function') return;
  const doc = containerEl.ownerDocument || globalThis.document;
  if (!doc) return;
  for (const anchor of containerEl.querySelectorAll('a[href]')) {
    const cls = anchor.getAttribute?.('class') || '';
    if (/\b(?:mention|hashtag)\b/.test(cls)) continue;
    if (anchor.childNodes.length !== 1 || anchor.childNodes[0]?.nodeType !== 3) continue;
    const rawText = anchor.childNodes[0].nodeValue || '';
    const parts = splitUrlDisplayParts(rawText, anchor.getAttribute?.('href') || '');
    if (!parts) continue;
    anchor.replaceChildren(buildUrlDisplayFragment(doc, parts));
  }
}

/**
 * Safely mount untrusted Fediverse HTML inside a DOM element without innerHTML assignment.
 * Prefers native Element.prototype.setHTML() when present and falls back to DOMParser allowlist node creation.
 * @param {Element} containerEl
 * @param {string} html
 * @param {Array<{ shortcode: string, url?: string, static_url?: string }>} [customEmojis]
 */
export function renderSanitizedHtml(containerEl, html, customEmojis = []) {
  if (!containerEl) return;
  containerEl.replaceChildren();
  const cleanHtml = sanitizeFediverseHtmlToString(html, customEmojis);
  if (!cleanHtml) return;

  if ('setHTML' in containerEl && typeof containerEl.setHTML === 'function') {
    const sanitizerConfig = {
      elements: [...ALLOWED_TAGS, 'img'],
      attributes: [...ALLOWED_NODE_ATTRS],
    };
    try {
      containerEl.setHTML(cleanHtml, { sanitizer: sanitizerConfig });
    } catch {
      appendDomNodesFromCleanHtml(containerEl, cleanHtml);
    }
    if (typeof containerEl.querySelectorAll === 'function') {
      for (const anchor of containerEl.querySelectorAll('a[href]')) {
        anchor.setAttribute('rel', 'noopener noreferrer');
        anchor.setAttribute('target', '_blank');
      }
    }
    decorateBareUrlAnchors(containerEl);
    return;
  }

  appendDomNodesFromCleanHtml(containerEl, cleanHtml);
  decorateBareUrlAnchors(containerEl);
}

