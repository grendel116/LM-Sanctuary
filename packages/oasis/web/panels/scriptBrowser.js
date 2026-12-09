import { stripPluginPrefix } from '#oasis/state/oasisStore.js';

const SVG_NS = 'http://www.w3.org/2000/svg';

function makeSvgIcon(doc, pathD) {
  const create = (tag) => (doc.createElementNS ? doc.createElementNS(SVG_NS, tag) : doc.createElement(tag));
  const svg = create('svg');
  svg.setAttribute('viewBox', '0 0 14 14');
  svg.setAttribute('width', '12');
  svg.setAttribute('height', '12');
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '1.6');
  svg.setAttribute('aria-hidden', 'true');
  const p = create('path');
  p.setAttribute('d', pathD);
  p.setAttribute('stroke-linecap', 'round');
  p.setAttribute('stroke-linejoin', 'round');
  svg.appendChild(p);
  return svg;
}

export function renderScriptBrowser(
  hostEl,
  {
    scripts = [],
    selectedScriptId = null,
    searchQuery = '',
    onSearch,
    onSelectScript,
    onOpenScript,
    onCreateScript,
    onSendScriptToProgram,
  }
) {
  const doc = globalThis.document;
  const prevKey = hostEl._scriptRenderKey;
  if (
    prevKey &&
    prevKey.scripts === scripts &&
    prevKey.searchQuery === searchQuery &&
    hostEl.querySelector?.('.oasis-script-list')
  ) {
    for (const el of hostEl.querySelectorAll('.oasis-script-item')) {
      el.classList.toggle('is-selected', el.dataset.scriptId === selectedScriptId);
    }
    return;
  }
  hostEl._scriptRenderKey = { scripts, searchQuery };

  const prevScroll = hostEl.querySelector?.('.oasis-script-list')?.scrollTop ?? 0;
  hostEl.replaceChildren();

  const wrap = doc.createElement('aside');
  wrap.className = 'oasis-script-browser';
  wrap.setAttribute('aria-label', 'Scripts Browser');

  const controls = doc.createElement('div');
  controls.className = 'oasis-obj-filter-bar';

  const searchInput = doc.createElement('input');
  searchInput.type = 'search';
  searchInput.className = 'oasis-shader-search';
  searchInput.placeholder = 'Search scripts...';
  searchInput.value = searchQuery;
  searchInput.addEventListener('input', (e) => onSearch?.(e.target.value));

  const newNameInput = doc.createElement('input');
  newNameInput.type = 'text';
  newNameInput.className = 'oasis-shader-input oasis-mono';
  newNameInput.placeholder = 'new_script';
  newNameInput.dataset.scriptField = 'new-name';
  newNameInput.hidden = true;

  const newBtn = doc.createElement('button');
  newBtn.type = 'button';
  newBtn.className = 'oasis-btn-icon-xs oasis-btn-accent';
  newBtn.dataset.ckAction = 'new-script';
  newBtn.title = 'New Script';
  newBtn.setAttribute('aria-label', 'New Script');
  newBtn.appendChild(makeSvgIcon(doc, 'M7 2.5v9M2.5 7h9'));
  newBtn.addEventListener('click', () => {
    if (newNameInput.hidden) {
      newNameInput.hidden = false;
      newNameInput.focus?.();
      return;
    }
    const name = newNameInput.value.trim();
    if (name) void onCreateScript?.(name);
  });
  newNameInput.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') {
      ev.preventDefault();
      const name = newNameInput.value.trim();
      if (name) void onCreateScript?.(name);
    } else if (ev.key === 'Escape') {
      newNameInput.hidden = true;
    }
  });

  controls.append(searchInput, newNameInput, newBtn);
  wrap.appendChild(controls);

  const q = String(searchQuery || '').trim().toLowerCase();
  const filtered = scripts.filter((sc) => {
    const hdr = sc.header || {};
    if (!q) return true;
    const hay = `${stripPluginPrefix(hdr.id)} ${hdr.id || ''} ${(hdr.events || []).join(' ')} ${sc.rel_path || ''}`.toLowerCase();
    return hay.includes(q);
  });

  const list = doc.createElement('div');
  list.className = 'oasis-script-list';

  for (const sc of filtered) {
    const hdr = sc.header || {};
    const scId = hdr.id || '';
    const row = doc.createElement('div');
    row.className = selectedScriptId === scId ? 'oasis-object-item oasis-script-item is-selected' : 'oasis-object-item oasis-script-item';
    row.dataset.scriptId = scId;
    row.tabIndex = 0;
    const hooksText = (hdr.events || []).join(', ');
    row.title = `${scId}${hooksText ? ` (${hooksText})` : ''} — Double-click to edit`;
    row.addEventListener('click', () => onSelectScript?.(sc));
    row.addEventListener('dblclick', () => onOpenScript?.(sc));
    row.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter') {
        ev.preventDefault();
        onOpenScript?.(sc);
      }
    });

    const info = doc.createElement('div');
    info.className = 'oasis-script-item-main';
    const idSpan = doc.createElement('span');
    idSpan.className = 'oasis-script-item-id';
    idSpan.textContent = stripPluginPrefix(scId);
    info.appendChild(idSpan);

    const sendBtn = doc.createElement('button');
    sendBtn.type = 'button';
    sendBtn.className = 'oasis-btn-icon-xs';
    sendBtn.dataset.ckAction = 'send-script-row-to-program';
    sendBtn.title = 'Send Script to Sanctuary Program';
    sendBtn.setAttribute('aria-label', 'Send Script to Sanctuary Program');
    sendBtn.appendChild(makeSvgIcon(doc, 'M2.5 7h8.5M7.5 3.5L11 7l-3.5 3.5'));
    sendBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      onSendScriptToProgram?.(sc);
    });

    row.append(info, sendBtn);
    list.appendChild(row);
  }

  if (filtered.length === 0) {
    const empty = doc.createElement('p');
    empty.className = 'oasis-muted oasis-script-empty';
    empty.textContent = scripts.length === 0 ? 'No scripts loaded.' : 'No matching scripts.';
    list.appendChild(empty);
  }

  wrap.appendChild(list);
  hostEl.appendChild(wrap);
  list.scrollTop = prevScroll;
}
