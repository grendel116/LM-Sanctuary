import { searchArchive } from '#shell/queries/archiveClient.js';
import { archiveIconSvg } from '#shell/constants/archiveIcons.js';

const BLOCK_KINDS = ['paragraph', 'heading', 'callout', 'quote', 'code', 'divider'];

const SLASH_COMMANDS = [
  { kind: 'paragraph', cmd: '/paragraph', aliases: ['/p', '/text'], label: 'Paragraph', hint: 'Plain rich text' },
  { kind: 'heading', cmd: '/heading', aliases: ['/h', '/h1', '/h2', '/h3'], label: 'Heading', hint: 'Section heading' },
  { kind: 'callout', cmd: '/callout', aliases: ['/box', '/note'], label: 'Callout', hint: 'Highlighted callout box' },
  { kind: 'quote', cmd: '/quote', aliases: ['/q'], label: 'Quote', hint: 'Italic quote block' },
  { kind: 'code', cmd: '/code', aliases: ['/pre', '/json'], label: 'Code', hint: 'Monospace code block' },
  { kind: 'divider', cmd: '/divider', aliases: ['/hr', '/line'], label: 'Divider', hint: 'Horizontal divider' },
];

const VISIBILITY_PRESETS = [
  { key: 'public', label: 'Public', value: ['public'] },
  { key: 'private', label: 'Private', value: ['private'] },
];

export function autoFitTextarea(ta) {
  if (!ta || ta.tagName !== 'TEXTAREA') return;
  ta.style.height = 'auto';
  if (ta.scrollHeight > 0) {
    const minH = ta.closest?.('.archive-block--subscript') ? 26 : 38;
    ta.style.height = `${Math.max(minH, ta.scrollHeight + 2)}px`;
  }
}

function edgeAsteriskRun(text, fromStart) {
  let count = 0;
  let index = fromStart ? 0 : text.length - 1;
  while (index >= 0 && index < text.length && text[index] === '*') {
    count += 1;
    index += fromStart ? 1 : -1;
  }
  return count;
}

function toggleInlineMarkup(value, selectionStart, selectionEnd, marker) {
  const text = String(value ?? '');
  const start = Math.max(0, Math.min(text.length, Number(selectionStart) || 0));
  const end = Math.max(start, Math.min(text.length, Number(selectionEnd) || start));
  const selected = text.slice(start, end);
  const markerSize = marker === '**' ? 2 : 1;
  const isActive = (leftRun, rightRun) =>
    markerSize === 2 ? leftRun >= 2 && rightRun >= 2 : leftRun % 2 === 1 && rightRun % 2 === 1;

  if (selected && isActive(edgeAsteriskRun(selected, true), edgeAsteriskRun(selected, false))) {
    const replacement = selected.slice(markerSize, -markerSize);
    return {
      value: text.slice(0, start) + replacement + text.slice(end),
      selectionStart: start,
      selectionEnd: start + replacement.length,
    };
  }

  const before = text.slice(0, start);
  const after = text.slice(end);
  if (isActive(edgeAsteriskRun(before, false), edgeAsteriskRun(after, true))) {
    return {
      value: before.slice(0, -markerSize) + selected + after.slice(markerSize),
      selectionStart: start - markerSize,
      selectionEnd: end - markerSize,
    };
  }

  const replacement = `${marker}${selected}${marker}`;
  return {
    value: text.slice(0, start) + replacement + text.slice(end),
    selectionStart: start + markerSize,
    selectionEnd: start + markerSize + selected.length,
  };
}

function isIdentChar(ch) {
  const code = ch.charCodeAt(0);
  return (
    (code >= 48 && code <= 57) || // 0-9
    (code >= 65 && code <= 90) || // A-Z
    (code >= 97 && code <= 122) || // a-z
    ch === '_' ||
    ch === '-' ||
    ch === ':' ||
    ch === '.'
  );
}

/**
 * Zero-regex parser extracting [[target_id|label]], [[target_id]], and @target_id mentions.
 * @param {string} text
 * @returns {Array<{ target_id: string, label: string, syntax: 'wiki' | 'at' }>}
 */
export function extractMentions(text) {
  const src = String(text || '');
  const out = [];
  const seen = new Set();
  let i = 0;

  while (i < src.length) {
    if (src[i] === '[' && src[i + 1] === '[') {
      const end = src.indexOf(']]', i + 2);
      if (end !== -1) {
        const inner = src.slice(i + 2, end).trim();
        if (inner) {
          const pipe = inner.indexOf('|');
          const targetId = (pipe === -1 ? inner : inner.slice(0, pipe)).trim();
          const label = (pipe === -1 ? inner : inner.slice(pipe + 1)).trim() || targetId;
          if (targetId && !seen.has(targetId)) {
            seen.add(targetId);
            out.push({ target_id: targetId, label, syntax: 'wiki' });
          }
        }
        i = end + 2;
        continue;
      }
    }

    if (src[i] === '@') {
      const prev = i > 0 ? src[i - 1] : ' ';
      if (!isIdentChar(prev)) {
        let j = i + 1;
        while (j < src.length && isIdentChar(src[j])) {
          j += 1;
        }
        while (j > i + 1 && src[j - 1] === '.') {
          j -= 1;
        }
        if (j > i + 1) {
          const targetId = src.slice(i + 1, j);
          if (!seen.has(targetId)) {
            seen.add(targetId);
            out.push({ target_id: targetId, label: targetId, syntax: 'at' });
          }
          i = j;
          continue;
        }
      }
    }

    i += 1;
  }

  return out;
}

function visibilityKey(vis) {
  const first = Array.isArray(vis) && vis.length > 0 ? String(vis[0]) : 'private';
  return first === 'public' ? 'public' : 'private';
}

function visibilityLabel(vis) {
  const key = visibilityKey(vis);
  return VISIBILITY_PRESETS.find((p) => p.key === key)?.label || 'Private';
}

function nextVisibility(vis) {
  return visibilityKey(vis) === 'public' ? ['private'] : ['public'];
}

function detectTrigger(text, cursorPos) {
  const upto = String(text || '').slice(0, cursorPos);
  const wikiIdx = upto.lastIndexOf('[[');
  const atIdx = upto.lastIndexOf('@');

  if (wikiIdx >= 0 && wikiIdx > atIdx) {
    const query = upto.slice(wikiIdx + 2);
    if (!query.includes(']]') && !query.includes('\n')) {
      return { syntax: 'wiki', start: wikiIdx, query };
    }
  }
  if (atIdx >= 0) {
    const prev = atIdx > 0 ? upto[atIdx - 1] : ' ';
    const query = upto.slice(atIdx + 1);
    if (!isIdentChar(prev) && !query.includes(' ') && !query.includes('\n')) {
      return { syntax: 'at', start: atIdx, query };
    }
  }
  return null;
}

function makeBlockId() {
  return `blk_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
}

function detectSlashCommand(text, cursorPos, { allowConvert = true } = {}) {
  const upto = String(text || '').slice(0, cursorPos);
  const lastNl = upto.lastIndexOf('\n');
  const lineStart = lastNl + 1;
  const line = upto.slice(lineStart);
  if (!line.startsWith('/') || line.includes(' ') || line.includes('\t')) return null;
  if (lineStart === 0) {
    if (!allowConvert) return null;
    return { mode: 'convert', start: 0, end: cursorPos, query: line.slice(1).toLowerCase() };
  }
  return { mode: 'insert', start: lastNl, end: cursorPos, query: line.slice(1).toLowerCase() };
}

function matchSlashCommands(query) {
  const q = String(query || '').trim().toLowerCase();
  if (!q) return SLASH_COMMANDS;
  return SLASH_COMMANDS.filter(
    (c) =>
      c.kind.includes(q) ||
      c.cmd.slice(1).startsWith(q) ||
      c.label.toLowerCase().includes(q) ||
      c.aliases.some((a) => a.slice(1).startsWith(q))
  );
}

function normalizeBlock(raw) {
  const kind = BLOCK_KINDS.includes(raw?.kind) ? raw.kind : 'paragraph';
  const text = String(raw?.text ?? '');
  const extracted = extractMentions(text).map((m) => m.target_id);
  return {
    id: raw?.id || makeBlockId(),
    kind,
    variant: raw?.variant ? String(raw.variant) : '',
    text,
    locked: Boolean(raw?.locked),
    editable: raw?.editable !== false,
    placeholder: raw?.placeholder ? String(raw.placeholder) : '',
    fieldAttr: raw?.fieldAttr ? String(raw.fieldAttr) : '',
    mentions: Array.isArray(raw?.mentions) && raw.mentions.length > 0 ? [...raw.mentions] : extracted,
    visibility: Array.isArray(raw?.visibility) && raw.visibility.length > 0 ? [...raw.visibility] : ['private'],
  };
}

function appendPlainWithEmDash(doc, parent, text) {
  let cursor = 0;
  while (cursor < text.length) {
    const dashIdx = text.indexOf('\u2014', cursor);
    if (dashIdx === -1) {
      if (cursor < text.length) parent.appendChild(doc.createTextNode(text.slice(cursor)));
      break;
    }
    if (dashIdx > cursor) {
      parent.appendChild(doc.createTextNode(text.slice(cursor, dashIdx)));
    }
    const dash = doc.createElement('span');
    dash.className = 'archive-emdash';
    dash.textContent = '\u2014';
    parent.appendChild(dash);
    cursor = dashIdx + 1;
  }
}

/**
 * Character-by-character inline formatter for Sanctuary prose:
 * [[wiki|label]], @mention, {{user}}/{{char}}, `code`, **bold**, *action*, "dialogue", and spaced em-dashes.
 */
function appendFormattedInline(doc, parent, text, { onNavigate } = {}) {
  const src = String(text || '');
  let i = 0;
  let plainStart = 0;
  const flushPlain = (endIdx) => {
    if (endIdx > plainStart) {
      appendPlainWithEmDash(doc, parent, src.slice(plainStart, endIdx));
    }
  };

  while (i < src.length) {
    // 1. [[target_id|label]] or [[target_id]]
    if (src[i] === '[' && src[i + 1] === '[') {
      const end = src.indexOf(']]', i + 2);
      if (end !== -1 && !src.slice(i + 2, end).includes('\n')) {
        const inner = src.slice(i + 2, end).trim();
        if (inner) {
          flushPlain(i);
          const pipe = inner.indexOf('|');
          const targetId = (pipe === -1 ? inner : inner.slice(0, pipe)).trim();
          const label = (pipe === -1 ? inner : inner.slice(pipe + 1)).trim() || targetId;
          const btn = doc.createElement('button');
          btn.type = 'button';
          btn.className = 'archive-inline-link';
          btn.dataset.targetId = targetId;
          btn.textContent = label;
          btn.addEventListener('click', (ev) => {
            ev.stopPropagation?.();
            onNavigate?.(targetId);
          });
          parent.appendChild(btn);
          i = end + 2;
          plainStart = i;
          continue;
        }
      }
    }

    // 2. @mention
    if (src[i] === '@') {
      const prev = i > 0 ? src[i - 1] : ' ';
      if (!isIdentChar(prev)) {
        let j = i + 1;
        while (j < src.length && isIdentChar(src[j])) j += 1;
        while (j > i + 1 && src[j - 1] === '.') j -= 1;
        if (j > i + 1) {
          flushPlain(i);
          const targetId = src.slice(i + 1, j);
          const btn = doc.createElement('button');
          btn.type = 'button';
          btn.className = 'archive-inline-link archive-inline-at';
          btn.dataset.targetId = targetId;
          btn.textContent = `@${targetId}`;
          btn.addEventListener('click', (ev) => {
            ev.stopPropagation?.();
            onNavigate?.(targetId);
          });
          parent.appendChild(btn);
          i = j;
          plainStart = i;
          continue;
        }
      }
    }

    // 3. {{user}} / {{char}}
    if (src[i] === '{' && src[i + 1] === '{') {
      const end = src.indexOf('}}', i + 2);
      if (end !== -1 && end - i <= 24 && !src.slice(i + 2, end).includes('\n')) {
        flushPlain(i);
        const token = doc.createElement('span');
        token.className = 'archive-placeholder-token';
        token.textContent = src.slice(i, end + 2);
        parent.appendChild(token);
        i = end + 2;
        plainStart = i;
        continue;
      }
    }

    // 4. `inline code`
    if (src[i] === '`') {
      const end = src.indexOf('`', i + 1);
      if (end !== -1 && !src.slice(i + 1, end).includes('\n')) {
        flushPlain(i);
        const code = doc.createElement('code');
        code.className = 'archive-inline-code';
        code.textContent = src.slice(i + 1, end);
        parent.appendChild(code);
        i = end + 1;
        plainStart = i;
        continue;
      }
    }

    // 5. **bold**
    if (src[i] === '*' && src[i + 1] === '*') {
      const end = src.indexOf('**', i + 2);
      if (end !== -1 && end > i + 2 && !src.slice(i + 2, end).includes('\n')) {
        flushPlain(i);
        const strong = doc.createElement('strong');
        appendFormattedInline(doc, strong, src.slice(i + 2, end), { onNavigate });
        parent.appendChild(strong);
        i = end + 2;
        plainStart = i;
        continue;
      }
    }

    // 6. *italic action*
    if (src[i] === '*' && src[i + 1] !== '*' && src[i + 1] !== ' ') {
      const end = src.indexOf('*', i + 1);
      if (end !== -1 && end > i + 1 && src[end - 1] !== ' ' && !src.slice(i + 1, end).includes('\n')) {
        flushPlain(i);
        const em = doc.createElement('em');
        em.className = 'archive-action-em';
        appendPlainWithEmDash(doc, em, src.slice(i + 1, end));
        parent.appendChild(em);
        i = end + 1;
        plainStart = i;
        continue;
      }
    }

    // 7. "quoted dialogue" or “quoted dialogue”
    if (src[i] === '"' || src[i] === '\u201c') {
      const closeChar = src[i] === '"' ? '"' : '\u201d';
      const end = src.indexOf(closeChar, i + 1);
      if (end !== -1 && end > i + 1 && !src.slice(i + 1, end).includes('\n')) {
        flushPlain(i);
        const q = doc.createElement('span');
        q.className = 'dialogue-quote';
        q.appendChild(doc.createTextNode(src[i]));
        appendFormattedInline(doc, q, src.slice(i + 1, end), { onNavigate });
        q.appendChild(doc.createTextNode(closeChar));
        parent.appendChild(q);
        i = end + 1;
        plainStart = i;
        continue;
      }
    }

    i += 1;
  }

  flushPlain(src.length);
}

/**
 * Split dense inline numbered lists like "Common techniques: (1) ... (2) ... Benefits: ..."
 * into structured { type: 'p' | 'ol', text?, items? } segments without regex guesswork.
 */
function splitInlineNumberedSegments(paragraphText) {
  const src = String(paragraphText || '').trim();
  if (!src) return [];
  const firstMarker = src.indexOf('(1) ');
  if (firstMarker === -1 || src.indexOf('(2) ', firstMarker + 4) === -1) {
    return [{ type: 'p', text: src }];
  }

  const segments = [];
  const lead = src.slice(0, firstMarker).trim();
  if (lead) segments.push({ type: 'p', text: lead });

  let pos = firstMarker;
  let num = 1;
  const items = [];
  while (pos < src.length) {
    const marker = `(${num}) `;
    if (!src.startsWith(marker, pos)) break;
    const bodyStart = pos + marker.length;
    const nextMarker = `(${num + 1}) `;
    const nextIdx = src.indexOf(nextMarker, bodyStart);
    if (nextIdx !== -1) {
      items.push(src.slice(bodyStart, nextIdx).trim().replace(/[,\s]+$/, ''));
      pos = nextIdx;
      num += 1;
    } else {
      const rest = src.slice(bodyStart).trim();
      const dotBreak = rest.indexOf('. ');
      if (dotBreak !== -1) {
        const afterDot = rest.slice(dotBreak + 2).trim();
        const colonIdx = afterDot.indexOf(': ');
        const hasLeadLabel = colonIdx > 0 && colonIdx < 36 && !afterDot.slice(0, colonIdx).includes('(');
        if (hasLeadLabel || afterDot.startsWith('Use when') || afterDot.startsWith('Not effective')) {
          items.push(rest.slice(0, dotBreak + 1).trim());
          segments.push({ type: 'ol', items: [...items] });
          segments.push(...splitInlineNumberedSegments(afterDot));
          return segments;
        }
      }
      items.push(rest);
      break;
    }
  }
  if (items.length > 0) segments.push({ type: 'ol', items });
  return segments;
}

function appendStructuredParagraph(doc, container, text, { onNavigate } = {}) {
  for (const seg of splitInlineNumberedSegments(text)) {
    if (seg.type === 'ol') {
      const ol = doc.createElement('ol');
      ol.className = 'archive-rendered-list';
      for (const itemText of seg.items) {
        const li = doc.createElement('li');
        appendFormattedInline(doc, li, itemText, { onNavigate });
        ol.appendChild(li);
      }
      container.appendChild(ol);
    } else {
      const p = doc.createElement('p');
      p.className = 'archive-rendered-p';
      const colonIdx = seg.text.indexOf(':');
      if (colonIdx > 0 && colonIdx <= 28 && !seg.text.slice(0, colonIdx).includes('.')) {
        let labelEnd = colonIdx + 1;
        while (seg.text[labelEnd] === '*') labelEnd += 1;
        const label = doc.createElement('strong');
        label.className = 'archive-lead-label';
        appendFormattedInline(doc, label, seg.text.slice(0, labelEnd), { onNavigate });
        p.appendChild(label);
        appendFormattedInline(doc, p, seg.text.slice(labelEnd), { onNavigate });
      } else {
        appendFormattedInline(doc, p, seg.text, { onNavigate });
      }
      container.appendChild(p);
    }
  }
}

export function renderRichBlockContent(doc, container, block, { onNavigate } = {}) {
  container.replaceChildren();
  const text = String(block?.text ?? '');
  if (!text.trim()) {
    const ph = doc.createElement('span');
    ph.className = 'archive-rendered-placeholder';
    ph.textContent = block?.kind === 'heading' ? 'Heading...' : 'Write text, [[link]], or @mention...';
    container.appendChild(ph);
    return;
  }

  if (block.kind === 'code') {
    const pre = doc.createElement('pre');
    pre.className = 'archive-code-pre';
    const code = doc.createElement('code');
    code.textContent = text;
    pre.appendChild(code);
    container.appendChild(pre);
    return;
  }

  if (block.kind === 'heading') {
    const h = doc.createElement('h3');
    h.className = 'archive-rendered-heading';
    appendFormattedInline(doc, h, text, { onNavigate });
    container.appendChild(h);
    return;
  }

  if (block.variant === 'subscript') {
    const p = doc.createElement('p');
    p.className = 'archive-rendered-p';
    p.textContent = text;
    container.appendChild(p);
    return;
  }

  const lines = text.split('\n');
  let paraBuf = [];
  let bulletBuf = [];
  const flushPara = () => {
    if (paraBuf.length === 0) return;
    appendStructuredParagraph(doc, container, paraBuf.join(' '), { onNavigate });
    paraBuf = [];
  };
  const flushBullets = () => {
    if (bulletBuf.length === 0) return;
    const ul = doc.createElement('ul');
    ul.className = 'archive-rendered-list';
    for (const item of bulletBuf) {
      const li = doc.createElement('li');
      appendFormattedInline(doc, li, item, { onNavigate });
      ul.appendChild(li);
    }
    container.appendChild(ul);
    bulletBuf = [];
  };

  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line) {
      flushPara();
      flushBullets();
      continue;
    }
    if (line.startsWith('# ') || line.startsWith('## ') || line.startsWith('### ')) {
      flushPara();
      flushBullets();
      const h = doc.createElement('h4');
      h.className = 'archive-rendered-subheading';
      appendFormattedInline(doc, h, line.replace(/^#{1,3}\s+/, ''), { onNavigate });
      container.appendChild(h);
      continue;
    }
    if (line.startsWith('- ') || line.startsWith('* ')) {
      flushPara();
      bulletBuf.push(line.slice(2).trim());
      continue;
    }
    flushBullets();
    paraBuf.push(line);
  }
  flushPara();
  flushBullets();
}

/**
 * Mount the structured ArchiveBlockEditor into `container`.
 * @param {HTMLElement} container
 * @param {object} [opts]
 */
export function mountArchiveBlockEditor(container, opts = {}) {
  const doc = container.ownerDocument || globalThis.document;
  let blocks = (Array.isArray(opts.blocks) ? opts.blocks : []).map(normalizeBlock);
  let readOnly = Boolean(opts.readOnly);
  const allowAppend = opts.allowAppend !== false;
  if (!readOnly && allowAppend && blocks.length === 0) {
    blocks = [normalizeBlock({ kind: 'paragraph', text: '' })];
  }
  const programId = opts.programId || '';
  const searchFn = opts.searchFn || ((q) => searchArchive(q));
  const onChange = opts.onChange;
  const onNavigate = opts.onNavigate;

  const root = doc.createElement('div');
  root.className = 'archive-block-editor';
  container.replaceChildren(root);

  let popoverEl = null;
  let activeTrigger = null;
  let slashPopoverEl = null;
  let slashState = null;
  let editingBlockId = null;
  const collapsedCodeBlocks = new Set();
  const seenCodeBlocks = new Set();

  function closePopover() {
    if (popoverEl) {
      popoverEl.remove();
      popoverEl = null;
    }
    activeTrigger = null;
  }

  function closeSlashPopover() {
    if (slashPopoverEl) {
      slashPopoverEl.remove();
      slashPopoverEl = null;
    }
    slashState = null;
  }

  function emitChange() {
    onChange?.(blocks.map((b) => ({ ...b })));
  }

  function applySlashChoice(cmd) {
    if (!slashState || readOnly) return;
    const { mode, blockIndex, inputEl, trigger } = slashState;
    closeSlashPopover();
    if (mode === 'prompt') {
      const created = normalizeBlock({ kind: cmd.kind, text: '' });
      blocks.push(created);
      editingBlockId = created.kind === 'divider' ? null : created.id;
      render();
      emitChange();
      if (editingBlockId) {
        root.querySelector(`[data-block-id="${created.id}"] .archive-block-input`)?.focus?.();
      }
      return;
    }
    const blk = blocks[blockIndex];
    if (!blk) return;
    const val = String(inputEl?.value ?? blk.text ?? '');
    if (trigger.mode === 'convert' && !blk.locked) {
      const rest = (val.slice(0, trigger.start) + val.slice(trigger.end)).trimStart();
      blk.kind = cmd.kind;
      blk.text = cmd.kind === 'divider' ? '' : rest;
      blk.mentions = extractMentions(blk.text).map((m) => m.target_id);
      editingBlockId = cmd.kind === 'divider' ? null : blk.id;
      render();
      emitChange();
      if (editingBlockId) {
        root.querySelector(`[data-block-id="${blk.id}"] .archive-block-input`)?.focus?.();
      }
      return;
    }
    blk.text = val.slice(0, trigger.start) + val.slice(trigger.end);
    blk.mentions = extractMentions(blk.text).map((m) => m.target_id);
    const created = normalizeBlock({ kind: cmd.kind, text: '' });
    blocks.splice(blockIndex + 1, 0, created);
    editingBlockId = created.kind === 'divider' ? null : created.id;
    render();
    emitChange();
    if (editingBlockId) {
      root.querySelector(`[data-block-id="${created.id}"] .archive-block-input`)?.focus?.();
    }
  }

  function positionSlashPopover(popover, inputEl, mode) {
    if (!popover) return;
    const rootRect = typeof root.getBoundingClientRect === 'function' ? root.getBoundingClientRect() : null;
    const inputRect = typeof inputEl?.getBoundingClientRect === 'function' ? inputEl.getBoundingClientRect() : null;
    const hasRects = Boolean(
      rootRect &&
      inputRect &&
      (rootRect.width > 0 || rootRect.height > 0) &&
      (inputRect.width > 0 || inputRect.height > 0)
    );
    if (hasRects) {
      const viewportH = doc.defaultView?.innerHeight || globalThis.innerHeight || 800;
      const spaceBelow = viewportH - inputRect.bottom;
      const spaceAbove = inputRect.top;
      const openAbove = mode === 'prompt' || (spaceBelow < 220 && spaceAbove > spaceBelow);
      if (openAbove) {
        popover.style.top = 'auto';
        popover.style.bottom = `${Math.max(4, Math.round(rootRect.bottom - inputRect.top + 6))}px`;
      } else {
        popover.style.bottom = 'auto';
        popover.style.top = `${Math.max(0, Math.round(inputRect.bottom - rootRect.top + 4))}px`;
      }
      popover.style.insetInlineStart = `${Math.max(8, Math.round(inputRect.left - rootRect.left))}px`;
      return;
    }
    if (mode === 'prompt') {
      popover.style.top = 'auto';
      popover.style.bottom = '36px';
    } else if (typeof inputEl?.offsetTop === 'number') {
      popover.style.bottom = 'auto';
      popover.style.top = `${Math.max(0, inputEl.offsetTop + (inputEl.offsetHeight || 28) + 4)}px`;
    }
  }

  function openSlashPopover({ mode, blockIndex = -1, inputEl, trigger }) {
    const matches = matchSlashCommands(trigger.query);
    if (matches.length === 0) {
      closeSlashPopover();
      return;
    }
    slashState = { mode, blockIndex, inputEl, trigger, matches, activeIdx: 0 };
    if (!slashPopoverEl) {
      slashPopoverEl = doc.createElement('div');
      slashPopoverEl.className = 'archive-slash-popover';
      slashPopoverEl.setAttribute('role', 'listbox');
      root.appendChild(slashPopoverEl);
    }
    slashPopoverEl.replaceChildren();
    matches.forEach((cmd, idx) => {
      const btn = doc.createElement('button');
      btn.type = 'button';
      btn.className = `archive-slash-item${idx === 0 ? ' is-selected' : ''}`;
      btn.dataset.kind = cmd.kind;
      const lbl = doc.createElement('span');
      lbl.className = 'archive-slash-label';
      lbl.textContent = cmd.label;
      const cmdSpan = doc.createElement('span');
      cmdSpan.className = 'archive-slash-cmd';
      cmdSpan.textContent = cmd.cmd;
      btn.append(lbl, cmdSpan);
      btn.addEventListener('mousedown', (ev) => ev.preventDefault());
      btn.addEventListener('click', () => applySlashChoice(cmd));
      slashPopoverEl.appendChild(btn);
    });
    positionSlashPopover(slashPopoverEl, inputEl, mode);
  }

  function handleSlashKeydown(ev) {
    if (!slashPopoverEl || !slashState) return false;
    const { matches } = slashState;
    if (!matches || matches.length === 0) return false;
    if (ev.key === 'ArrowDown') {
      ev.preventDefault?.();
      slashState.activeIdx = (slashState.activeIdx + 1) % matches.length;
    } else if (ev.key === 'ArrowUp') {
      ev.preventDefault?.();
      slashState.activeIdx = (slashState.activeIdx - 1 + matches.length) % matches.length;
    } else if (ev.key === 'Enter' || ev.key === 'Tab') {
      ev.preventDefault?.();
      applySlashChoice(matches[slashState.activeIdx] || matches[0]);
      return true;
    } else if (ev.key === 'Escape') {
      ev.preventDefault?.();
      closeSlashPopover();
      return true;
    } else {
      return false;
    }
    const items = slashPopoverEl.querySelectorAll('.archive-slash-item');
    items.forEach((el, i) => el.classList.toggle('is-selected', i === slashState.activeIdx));
    return true;
  }

  async function openAutocomplete(block, inputEl, trigger) {
    activeTrigger = { block, inputEl, trigger };
    let results = [];
    try {
      const res = await searchFn(trigger.query);
      results = Array.isArray(res?.results) ? res.results : Array.isArray(res) ? res : [];
    } catch {
      results = [];
    }
    if (!activeTrigger || activeTrigger.inputEl !== inputEl) return;

    if (!popoverEl) {
      popoverEl = doc.createElement('div');
      popoverEl.className = 'archive-autocomplete-popover';
      popoverEl.setAttribute('role', 'listbox');
      root.appendChild(popoverEl);
    }
    popoverEl.replaceChildren();

    if (results.length === 0) {
      const empty = doc.createElement('div');
      empty.className = 'archive-autocomplete-empty';
      empty.textContent = trigger.query ? `No matches for "${trigger.query}"` : 'Type to search Archive...';
      popoverEl.appendChild(empty);
      return;
    }

    for (const item of results.slice(0, 8)) {
      const id = item.id || item.target_id;
      const label = item.title || item.label || id;
      const btn = doc.createElement('button');
      btn.type = 'button';
      btn.className = 'archive-autocomplete-item';
      btn.dataset.targetId = id;
      const titleSpan = doc.createElement('span');
      titleSpan.className = 'archive-autocomplete-title';
      titleSpan.textContent = label;
      const kindSpan = doc.createElement('span');
      kindSpan.className = 'archive-autocomplete-kind';
      kindSpan.textContent = item.kind || 'entry';
      btn.append(titleSpan, kindSpan);

      btn.addEventListener('click', () => {
        const val = String(inputEl.value ?? '');
        const cursor = typeof inputEl.selectionStart === 'number' ? inputEl.selectionStart : val.length;
        const replacement = trigger.syntax === 'wiki' ? `[[${id}|${label}]]` : `@${id}`;
        const nextText = val.slice(0, trigger.start) + replacement + val.slice(cursor);
        block.text = nextText;
        block.mentions = extractMentions(nextText).map((m) => m.target_id);
        closePopover();
        render();
        emitChange();
      });

      popoverEl.appendChild(btn);
    }
  }

  function render() {
    closePopover();
    closeSlashPopover();
    root.replaceChildren();

    const listEl = doc.createElement('div');
    listEl.className = 'archive-blocks-list';

    if (blocks.length === 0) {
      const empty = doc.createElement('div');
      empty.className = 'empty-state archive-blocks-empty';
      empty.textContent = readOnly ? 'No visible blocks.' : "Type '/' for commands...";
      listEl.appendChild(empty);
    }

    blocks.forEach((block, index) => {
      const row = doc.createElement('div');
      row.className = `archive-block archive-block--${block.kind}`;
      if (block.variant) {
        row.classList.add(`archive-block--${block.variant}`);
      }
      if (block.kind === 'quote') {
        row.classList.add('is-italic');
      }
      if (block.locked && !block.editable && block.kind === 'heading') {
        row.classList.add('archive-block--static-label');
      }
      row.dataset.blockId = block.id;
      row.dataset.blockKind = block.kind;

      if (block.locked && !block.editable && block.kind === 'heading') {
        const h = doc.createElement('h3');
        h.className = 'archive-rendered-heading';
        h.textContent = block.text;
        row.appendChild(h);
        listEl.appendChild(row);
        return;
      }

      const isEditing =
        block.kind !== 'divider' && !readOnly && block.editable && editingBlockId === block.id;
      if (isEditing) row.classList.add('is-editing');

      const meta = doc.createElement('div');
      meta.className = 'archive-block-meta';

      let editBtn = null;
      if (!readOnly && block.editable && block.kind !== 'divider') {
        editBtn = doc.createElement('button');
        editBtn.type = 'button';
        editBtn.className = `action-icon-btn archive-block-edit${isEditing ? ' is-active' : ''}`;
        editBtn.setAttribute('aria-pressed', isEditing ? 'true' : 'false');
        editBtn.setAttribute('aria-label', isEditing ? 'Done editing block' : 'Edit block');
        editBtn.title = isEditing ? 'Done editing' : 'Edit block';
        editBtn.innerHTML = archiveIconSvg(isEditing ? 'check' : 'edit', { size: 14 });
        editBtn.addEventListener('mousedown', (ev) => ev.preventDefault());
        meta.appendChild(editBtn);
      }

      const visBtn = doc.createElement('button');
      visBtn.type = 'button';
      const vKey = visibilityKey(block.visibility);
      const visLabel = visibilityLabel(block.visibility);
      visBtn.className = `action-icon-btn archive-vis-btn archive-vis-btn--${vKey}`;
      visBtn.dataset.visibility = vKey;
      visBtn.disabled = readOnly;
      visBtn.setAttribute('aria-label', `Visibility: ${visLabel}`);
      visBtn.title = `${visLabel} — click to toggle visibility`;
      visBtn.innerHTML = archiveIconSvg(vKey === 'public' ? 'eye' : 'eyeOff', { size: 14 });
      visBtn.addEventListener('mousedown', (ev) => ev.preventDefault());
      visBtn.addEventListener('click', () => {
        if (readOnly) return;
        block.visibility = nextVisibility(block.visibility, programId);
        render();
        emitChange();
      });
      meta.appendChild(visBtn);

      if (!readOnly && !block.locked) {
        const delBtn = doc.createElement('button');
        delBtn.type = 'button';
        delBtn.className = 'action-icon-btn danger archive-block-delete';
        delBtn.setAttribute('aria-label', 'Remove block');
        delBtn.title = 'Remove block';
        delBtn.innerHTML = archiveIconSvg('trash', { size: 14 });
        delBtn.addEventListener('mousedown', (ev) => ev.preventDefault());
        delBtn.addEventListener('click', () => {
          blocks.splice(index, 1);
          if (editingBlockId === block.id) editingBlockId = null;
          render();
          emitChange();
        });
        meta.appendChild(delBtn);
      }

      row.appendChild(meta);

      if (block.kind === 'divider') {
        const hr = doc.createElement('hr');
        hr.className = 'archive-block-divider';
        row.appendChild(hr);
      } else {
        const isCode = block.kind === 'code';
        const lineCount = isCode && block.text ? block.text.split('\n').length : 0;
        if (isCode && !seenCodeBlocks.has(block.id)) {
          seenCodeBlocks.add(block.id);
          if (lineCount > 12) collapsedCodeBlocks.add(block.id);
        }
        const isCodeCollapsed = isCode && collapsedCodeBlocks.has(block.id);
        if (isCodeCollapsed) row.classList.add('is-collapsed');

        if (isCode) {
          const codeToggle = doc.createElement('button');
          codeToggle.type = 'button';
          codeToggle.className = 'archive-code-toggle';
          codeToggle.setAttribute('aria-expanded', isCodeCollapsed ? 'false' : 'true');
          const iconSpan = doc.createElement('span');
          iconSpan.className = 'archive-code-toggle-icon';
          iconSpan.innerHTML = archiveIconSvg(isCodeCollapsed ? 'chevronRight' : 'chevronDown', { size: 12 });
          const lblSpan = doc.createElement('span');
          lblSpan.textContent = 'Code';
          const countSpan = doc.createElement('span');
          countSpan.className = 'archive-code-toggle-count';
          countSpan.textContent = lineCount === 0 ? 'Empty' : `${lineCount} line${lineCount === 1 ? '' : 's'}`;
          codeToggle.append(iconSpan, lblSpan, countSpan);
          codeToggle.addEventListener('click', (ev) => {
            ev.stopPropagation?.();
            const nextCollapsed = !collapsedCodeBlocks.has(block.id);
            if (nextCollapsed) collapsedCodeBlocks.add(block.id);
            else collapsedCodeBlocks.delete(block.id);
            row.classList.toggle('is-collapsed', nextCollapsed);
            codeToggle.setAttribute('aria-expanded', nextCollapsed ? 'false' : 'true');
            iconSpan.innerHTML = archiveIconSvg(nextCollapsed ? 'chevronRight' : 'chevronDown', { size: 12 });
          });
          row.appendChild(codeToggle);
        }

        const renderedEl = doc.createElement('div');
        renderedEl.className = `archive-block-rendered archive-block-rendered--${block.kind}`;
        renderRichBlockContent(doc, renderedEl, block, { onNavigate });
        if (!block.text.trim() && block.placeholder) {
          const ph = renderedEl.querySelector('.archive-rendered-placeholder');
          if (ph) ph.textContent = block.placeholder;
        }

        const input = doc.createElement(block.kind === 'heading' ? 'input' : 'textarea');
        if (block.kind === 'heading') {
          input.type = 'text';
        } else {
          input.rows = block.kind === 'code' ? 4 : block.variant === 'subscript' ? 1 : 2;
        }
        input.className = `archive-block-input archive-block-input--${block.kind}`;
        input.id = `archive-block-input-${block.id.replace(/[^a-zA-Z0-9_-]/g, '-')}`;
        input.setAttribute('aria-label', `${block.kind === 'paragraph' ? 'Paragraph' : block.kind} block`);
        if (block.fieldAttr) input.dataset.formField = block.fieldAttr;
        input.value = block.text;
        input.disabled = readOnly || !block.editable;
        if (isEditing) autoFitTextarea(input);
        input.placeholder =
          block.placeholder ||
          (block.kind === 'heading'
            ? 'Heading...'
            : block.kind === 'code'
              ? 'Code...'
              : block.kind === 'callout'
                ? 'Callout note...'
                : "Write text, '/' for commands, [[link]], or @mention...");

        const syncEditBtnState = (editingNow) => {
          if (!editBtn) return;
          editBtn.classList.toggle('is-active', editingNow);
          editBtn.setAttribute('aria-pressed', editingNow ? 'true' : 'false');
          editBtn.setAttribute('aria-label', editingNow ? 'Done editing block' : 'Edit block');
          editBtn.title = editingNow ? 'Done editing' : 'Edit block';
          editBtn.innerHTML = archiveIconSvg(editingNow ? 'check' : 'edit', { size: 14 });
        };

        const exitBlockEdit = () => {
          if (editingBlockId === block.id) editingBlockId = null;
          row.classList.remove('is-editing');
          syncEditBtnState(false);
          renderRichBlockContent(doc, renderedEl, block, { onNavigate });
          if (!block.text.trim() && block.placeholder) {
            const ph = renderedEl.querySelector('.archive-rendered-placeholder');
            if (ph) ph.textContent = block.placeholder;
          }
        };

        if (!readOnly && block.editable) {
          editBtn?.addEventListener('click', (ev) => {
            ev.stopPropagation?.();
            if (editingBlockId === block.id) {
              exitBlockEdit();
              return;
            }
            if (editingBlockId && editingBlockId !== block.id) {
              editingBlockId = block.id;
              render();
              const nextInput = root.querySelector(`[data-block-id="${block.id}"] .archive-block-input`);
              if (nextInput) {
                autoFitTextarea(nextInput);
                nextInput.focus?.();
              }
              return;
            }
            editingBlockId = block.id;
            if (isCode && collapsedCodeBlocks.has(block.id)) {
              collapsedCodeBlocks.delete(block.id);
              row.classList.remove('is-collapsed');
            }
            row.classList.add('is-editing');
            syncEditBtnState(true);
            autoFitTextarea(input);
            input.focus?.();
          });
          input.addEventListener('blur', () => {
            setTimeout(() => {
              if (!popoverEl && !slashPopoverEl && editingBlockId === block.id) {
                exitBlockEdit();
              }
            }, 140);
          });
        }

        const chipsWrap = doc.createElement('div');
        chipsWrap.className = 'archive-mention-chips';
        const syncChips = () => {
          chipsWrap.replaceChildren();
          const mentions = extractMentions(block.text);
          chipsWrap.hidden = mentions.length === 0;
          for (const m of mentions) {
            const chip = doc.createElement('button');
            chip.type = 'button';
            chip.className = 'archive-mention-chip';
            chip.dataset.targetId = m.target_id;
            chip.textContent = m.syntax === 'wiki' ? `[[${m.label}]]` : `@${m.label}`;
            chip.addEventListener('click', (ev) => {
              ev.stopPropagation?.();
              onNavigate?.(m.target_id);
            });
            chipsWrap.appendChild(chip);
          }
        };
        syncChips();

        const applyInlineFormat = (marker) => {
          const result = toggleInlineMarkup(input.value, input.selectionStart, input.selectionEnd, marker);
          input.value = result.value;
          block.text = result.value;
          block.mentions = extractMentions(block.text).map((m) => m.target_id);
          autoFitTextarea(input);
          renderRichBlockContent(doc, renderedEl, block, { onNavigate });
          syncChips();
          input.focus?.();
          input.setSelectionRange?.(result.selectionStart, result.selectionEnd);
          emitChange();
        };

        input.addEventListener('keydown', (ev) => {
          if (handleSlashKeydown(ev)) return;
          if (ev.key === 'Escape') {
            ev.preventDefault?.();
            if (popoverEl) {
              closePopover();
              return;
            }
            exitBlockEdit();
            input.blur?.();
            return;
          }
          const shortcut = String(ev.key || '').toLowerCase();
          const marker =
            (ev.ctrlKey || ev.metaKey) && ((shortcut === 'b' && block.kind === 'paragraph') || shortcut === 'i')
              ? shortcut === 'b'
                ? '**'
                : '*'
              : null;
          if (marker) {
            ev.preventDefault?.();
            applyInlineFormat(marker);
            return;
          }
          if (ev.key === 'Backspace' && !block.locked && !input.value && blocks.length > 1) {
            ev.preventDefault?.();
            blocks.splice(index, 1);
            const prev = blocks[Math.max(0, index - 1)];
            editingBlockId = prev?.editable ? prev.id : null;
            render();
            emitChange();
            if (editingBlockId) {
              root.querySelector(`[data-block-id="${editingBlockId}"] .archive-block-input`)?.focus?.();
            }
          }
        });

        input.addEventListener('input', () => {
          block.text = input.value;
          block.mentions = extractMentions(block.text).map((m) => m.target_id);
          autoFitTextarea(input);
          renderRichBlockContent(doc, renderedEl, block, { onNavigate });
          syncChips();
          emitChange();

          const cursor = typeof input.selectionStart === 'number' ? input.selectionStart : input.value.length;
          const slashTrig = detectSlashCommand(input.value, cursor, { allowConvert: !block.locked });
          if (slashTrig) {
            closePopover();
            openSlashPopover({ mode: 'block', blockIndex: index, inputEl: input, trigger: slashTrig });
            return;
          }
          closeSlashPopover();

          const trigger = detectTrigger(input.value, cursor);
          if (trigger) {
            openAutocomplete(block, input, trigger);
          } else {
            closePopover();
          }
        });

        row.append(renderedEl, input, chipsWrap);
      }

      listEl.appendChild(row);
    });

    root.appendChild(listEl);

    const lastBlock = blocks[blocks.length - 1];
    const needsSlashPrompt =
      !readOnly &&
      allowAppend &&
      (!lastBlock || lastBlock.locked || lastBlock.kind === 'divider' || Boolean(lastBlock.text.trim()));
    if (needsSlashPrompt) {
      const promptInput = doc.createElement('input');
      promptInput.type = 'text';
      promptInput.className = 'archive-slash-prompt';
      promptInput.placeholder = "Type '/' for commands...";
      promptInput.setAttribute('aria-label', 'Add block command');
      promptInput.addEventListener('keydown', (ev) => {
        if (handleSlashKeydown(ev)) return;
      });
      promptInput.addEventListener('input', () => {
        const val = String(promptInput.value || '');
        if (!val) {
          closeSlashPopover();
          return;
        }
        if (val.startsWith('/')) {
          openSlashPopover({
            mode: 'prompt',
            inputEl: promptInput,
            trigger: { mode: 'insert', start: 0, end: val.length, query: val.slice(1).toLowerCase() },
          });
          return;
        }
        const created = normalizeBlock({ kind: 'paragraph', text: val });
        blocks.push(created);
        editingBlockId = created.id;
        render();
        emitChange();
        const ta = root.querySelector(`[data-block-id="${created.id}"] .archive-block-input`);
        if (ta) {
          ta.focus?.();
          ta.setSelectionRange?.(val.length, val.length);
        }
      });
      promptInput.addEventListener('blur', () => {
        setTimeout(() => {
          if (!slashPopoverEl) promptInput.value = '';
        }, 140);
      });
      root.appendChild(promptInput);
    }
  }

  render();

  return {
    getBlocks() {
      return blocks.map((b) => ({ ...b }));
    },
    setBlocks(nextBlocks) {
      blocks = (Array.isArray(nextBlocks) ? nextBlocks : []).map(normalizeBlock);
      render();
    },
    setReadOnly(nextReadOnly) {
      readOnly = Boolean(nextReadOnly);
      render();
    },
    destroy() {
      closePopover();
      closeSlashPopover();
      root.remove();
    },
  };
}
