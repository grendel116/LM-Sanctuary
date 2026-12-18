import { SpatialIndex } from '#shell/core/spatialIndex.js';
import { searchArchive } from '#shell/queries/archiveClient.js';

const CARD_TYPES = ['note', 'article', 'bookmark', 'saved_post', 'program_card', 'oasis_form', 'image'];
const DEFAULT_W = 200;
const DEFAULT_H = 96;

function normalizeNode(raw, idx = 0) {
  return {
    id: raw.id || `node_${Date.now().toString(36)}_${idx}`,
    type: CARD_TYPES.includes(raw.type) ? raw.type : 'note',
    target_id: raw.target_id || null,
    title: raw.title || 'Card',
    subtitle: raw.subtitle || '',
    x: Number(raw.x ?? 40 + idx * 32),
    y: Number(raw.y ?? 40 + idx * 24),
    w: Number(raw.w ?? DEFAULT_W),
    h: Number(raw.h ?? DEFAULT_H),
  };
}

/**
 * Mount HTML5 <canvas> infinite board canvas with spatial-index viewport culling.
 * @param {HTMLElement} container
 * @param {object} [opts]
 */
export function mountArchiveBoardCanvas(container, opts = {}) {
  const doc = container.ownerDocument || globalThis.document;
  let entry = opts.entry ? structuredClone(opts.entry) : { id: 'archive:board:default', title: 'Board', payload: {} };
  let readOnly = Boolean(opts.readOnly);
  const searchFn = opts.searchFn || ((q) => searchArchive(q));
  const onChange = opts.onChange;
  const onOpenEntry = opts.onOpenEntry;

  const payload = entry.payload && typeof entry.payload === 'object' ? entry.payload : (entry.payload = {});
  let nodes = (Array.isArray(payload.nodes) ? payload.nodes : []).map(normalizeNode);
  let edges = Array.isArray(payload.edges) ? payload.edges.map((e) => ({ ...e })) : [];

  const index = new SpatialIndex(256);
  const selected = new Set();

  let camX = 0;
  let camY = 0;
  let zoom = 1;
  let mode = 'idle'; // 'idle' | 'pan' | 'drag' | 'marquee'
  let startPtr = { x: 0, y: 0 };
  let lastPtr = { x: 0, y: 0 };
  let marqueeRect = null;
  let pickerEl = null;

  function rebuildIndex() {
    index.clear();
    for (const n of nodes) {
      index.insert(n, n.x, n.y, n.x + n.w, n.y + n.h);
    }
  }
  rebuildIndex();

  const root = doc.createElement('div');
  root.className = 'archive-board-viewport';
  container.replaceChildren(root);

  const toolbar = doc.createElement('div');
  toolbar.className = 'archive-board-toolbar';

  const addNoteBtn = doc.createElement('button');
  addNoteBtn.type = 'button';
  addNoteBtn.className = 'edit-btn edit-cancel-btn archive-btn-sm';
  addNoteBtn.textContent = '+ Note';
  addNoteBtn.disabled = readOnly;

  const addCardBtn = doc.createElement('button');
  addCardBtn.type = 'button';
  addCardBtn.className = 'edit-btn edit-save-btn archive-btn-sm archive-add-card-btn';
  addCardBtn.textContent = '+ Add Archive Card';
  addCardBtn.disabled = readOnly;

  const connectBtn = doc.createElement('button');
  connectBtn.type = 'button';
  connectBtn.className = 'edit-btn edit-cancel-btn archive-btn-sm';
  connectBtn.textContent = 'Connect Selected';
  connectBtn.disabled = readOnly;

  const zoomResetBtn = doc.createElement('button');
  zoomResetBtn.type = 'button';
  zoomResetBtn.className = 'edit-btn edit-cancel-btn archive-btn-sm';
  zoomResetBtn.textContent = '100%';

  toolbar.append(addNoteBtn, addCardBtn, connectBtn, zoomResetBtn);

  const canvasWrap = doc.createElement('div');
  canvasWrap.className = 'archive-canvas-wrap';
  const canvas = doc.createElement('canvas');
  canvas.className = 'archive-board-canvas';
  canvas.width = 900;
  canvas.height = 540;
  canvasWrap.appendChild(canvas);
  root.append(toolbar, canvasWrap);

  function commitBoard() {
    entry.payload = {
      ...entry.payload,
      nodes: nodes.map((n) => ({ ...n })),
      edges: edges.map((e) => ({ ...e })),
    };
    onChange?.(entry);
  }

  function screenToWorld(sx, sy) {
    return [(sx - camX) / zoom, (sy - camY) / zoom];
  }

  function worldToScreen(wx, wy) {
    return [camX + wx * zoom, camY + wy * zoom];
  }

  function visibleNodes() {
    const [minX, minY] = screenToWorld(0, 0);
    const [maxX, maxY] = screenToWorld(canvas.width, canvas.height);
    return index.queryRect(minX, minY, maxX, maxY);
  }

  function getAccentColor() {
    return (typeof globalThis.getComputedStyle === 'function'
      ? globalThis.getComputedStyle(root).getPropertyValue('--primary-accent').trim()
      : '') || '#9370db';
  }

  function drawArrow(ctx, fromNode, toNode, label, accent) {
    const [x1, y1] = worldToScreen(fromNode.x + fromNode.w / 2, fromNode.y + fromNode.h / 2);
    const [x2, y2] = worldToScreen(toNode.x + toNode.w / 2, toNode.y + toNode.h / 2);
    ctx.beginPath();
    ctx.moveTo(x1, y1);
    ctx.lineTo(x2, y2);
    ctx.strokeStyle = accent;
    ctx.lineWidth = 2;
    ctx.stroke();

    const ang = Math.atan2(y2 - y1, x2 - x1);
    ctx.beginPath();
    ctx.moveTo(x2, y2);
    ctx.lineTo(x2 - 10 * Math.cos(ang - 0.35), y2 - 10 * Math.sin(ang - 0.35));
    ctx.lineTo(x2 - 10 * Math.cos(ang + 0.35), y2 - 10 * Math.sin(ang + 0.35));
    ctx.closePath();
    ctx.fillStyle = accent;
    ctx.fill();

    if (label) {
      const mx = (x1 + x2) / 2;
      const my = (y1 + y2) / 2;
      ctx.font = '11px sans-serif';
      ctx.fillStyle = '#d4cef0';
      ctx.fillText(String(label), mx + 4, my - 4);
    }
  }

  function draw() {
    const accent = getAccentColor();
    zoomResetBtn.textContent = `${Math.round(zoom * 100)}%`;
    const ctx = canvas.getContext?.('2d');
    if (!ctx) return;

    const w = canvas.width;
    const h = canvas.height;
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = '#121214';
    ctx.fillRect(0, 0, w, h);

    const nodeById = new Map(nodes.map((n) => [n.id, n]));
    for (const edge of edges) {
      const a = nodeById.get(edge.from);
      const b = nodeById.get(edge.to);
      if (a && b) drawArrow(ctx, a, b, edge.label, accent);
    }

    for (const n of visibleNodes()) {
      const [sx, sy] = worldToScreen(n.x, n.y);
      const sw = n.w * zoom;
      const sh = n.h * zoom;
      ctx.fillStyle = selected.has(n.id) ? '#1f1b2c' : '#18181d';
      ctx.strokeStyle = selected.has(n.id) ? accent : 'rgba(255, 255, 255, 0.14)';
      ctx.lineWidth = selected.has(n.id) ? 2 : 1;
      ctx.fillRect(sx, sy, sw, sh);
      ctx.strokeRect(sx, sy, sw, sh);

      ctx.font = '10px sans-serif';
      ctx.fillStyle = accent;
      ctx.fillText(String(n.type).toUpperCase(), sx + 10, sy + 18);

      ctx.font = '13px sans-serif';
      ctx.fillStyle = '#f3effa';
      ctx.fillText(String(n.title || 'Card').slice(0, 26), sx + 10, sy + 40);

      if (n.subtitle) {
        ctx.font = '11px sans-serif';
        ctx.fillStyle = '#9ca3af';
        ctx.fillText(String(n.subtitle).slice(0, 30), sx + 10, sy + 60);
      }
    }

    if (marqueeRect) {
      const [mx, my] = worldToScreen(marqueeRect.x, marqueeRect.y);
      ctx.strokeStyle = accent;
      ctx.fillStyle = 'rgba(147, 112, 219, 0.12)';
      ctx.fillRect(mx, my, marqueeRect.w * zoom, marqueeRect.h * zoom);
      ctx.strokeRect(mx, my, marqueeRect.w * zoom, marqueeRect.h * zoom);
    }
  }

  function closePicker() {
    if (pickerEl) {
      pickerEl.remove();
      pickerEl = null;
    }
  }

  async function openCardPicker() {
    if (pickerEl) {
      closePicker();
      return;
    }
    pickerEl = doc.createElement('div');
    pickerEl.className = 'archive-card-picker';
    const input = doc.createElement('input');
    input.type = 'text';
    input.className = 'archive-input';
    input.placeholder = 'Search Archive to add card...';
    const list = doc.createElement('div');
    list.className = 'archive-card-picker-list';
    pickerEl.append(input, list);
    root.appendChild(pickerEl);

    async function refresh(q) {
      let items = [];
      try {
        const res = await searchFn(q);
        items = Array.isArray(res?.results) ? res.results : Array.isArray(res) ? res : [];
      } catch {
        items = [];
      }
      list.replaceChildren();
      for (const item of items.slice(0, 8)) {
        const btn = doc.createElement('button');
        btn.type = 'button';
        btn.className = 'archive-autocomplete-item';
        btn.textContent = `${item.title || item.id} (${item.kind || 'article'})`;
        btn.addEventListener('click', () => {
          const [wx, wy] = screenToWorld(120 + nodes.length * 20, 100 + nodes.length * 16);
          const node = normalizeNode({
            type: CARD_TYPES.includes(item.kind) ? item.kind : 'article',
            target_id: item.id,
            title: item.title || item.id,
            subtitle: item.subtitle || item.kind || '',
            x: wx,
            y: wy,
          });
          nodes.push(node);
          index.insert(node, node.x, node.y, node.x + node.w, node.y + node.h);
          closePicker();
          commitBoard();
          draw();
        });
        list.appendChild(btn);
      }
    }

    input.addEventListener('input', () => refresh(input.value));
    refresh('');
  }

  addNoteBtn.addEventListener('click', () => {
    if (readOnly) return;
    const [wx, wy] = screenToWorld(80 + nodes.length * 18, 80 + nodes.length * 18);
    const node = normalizeNode({ type: 'note', title: `Note ${nodes.length + 1}`, x: wx, y: wy });
    nodes.push(node);
    index.insert(node, node.x, node.y, node.x + node.w, node.y + node.h);
    commitBoard();
    draw();
  });

  addCardBtn.addEventListener('click', () => {
    if (!readOnly) openCardPicker();
  });

  connectBtn.addEventListener('click', () => {
    if (readOnly || selected.size < 2) return;
    const [from, to] = [...selected];
    edges.push({ id: `edge_${Date.now().toString(36)}`, from, to, label: 'links' });
    commitBoard();
    draw();
  });

  zoomResetBtn.addEventListener('click', () => {
    zoom = 1;
    camX = 0;
    camY = 0;
    draw();
  });

  function pointerCoords(e) {
    const rect = canvas.getBoundingClientRect?.() || { left: 0, top: 0 };
    return [(e.clientX ?? 0) - rect.left, (e.clientY ?? 0) - rect.top];
  }

  function hitTestNode(wx, wy) {
    const candidates = index.queryRect(wx, wy, wx, wy);
    return candidates[candidates.length - 1] || null;
  }

  canvas.addEventListener('pointerdown', (e) => {
    const [sx, sy] = pointerCoords(e);
    const [wx, wy] = screenToWorld(sx, sy);
    const hit = hitTestNode(wx, wy);

    if (hit) {
      if (!e.shiftKey) selected.clear();
      selected.add(hit.id);
      mode = readOnly ? 'idle' : 'drag';
      lastPtr = { x: wx, y: wy };
      draw();
      return;
    }

    if (e.shiftKey) {
      selected.clear();
      mode = 'marquee';
      startPtr = { x: wx, y: wy };
      marqueeRect = { x: wx, y: wy, w: 0, h: 0 };
    } else {
      selected.clear();
      mode = 'pan';
      lastPtr = { x: sx, y: sy };
    }
    draw();
  });

  canvas.addEventListener('pointermove', (e) => {
    const [sx, sy] = pointerCoords(e);
    if (mode === 'pan') {
      camX += sx - lastPtr.x;
      camY += sy - lastPtr.y;
      lastPtr = { x: sx, y: sy };
      draw();
    } else if (mode === 'drag') {
      const [wx, wy] = screenToWorld(sx, sy);
      const dx = wx - lastPtr.x;
      const dy = wy - lastPtr.y;
      lastPtr = { x: wx, y: wy };
      for (const n of nodes) {
        if (selected.has(n.id)) {
          n.x += dx;
          n.y += dy;
          index.update(n, n.x, n.y, n.x + n.w, n.y + n.h);
        }
      }
      draw();
    } else if (mode === 'marquee') {
      const [wx, wy] = screenToWorld(sx, sy);
      marqueeRect = {
        x: Math.min(startPtr.x, wx),
        y: Math.min(startPtr.y, wy),
        w: Math.abs(wx - startPtr.x),
        h: Math.abs(wy - startPtr.y),
      };
      draw();
    }
  });

  canvas.addEventListener('pointerup', () => {
    if (mode === 'drag') {
      commitBoard();
    } else if (mode === 'marquee' && marqueeRect) {
      const hits = index.queryRect(
        marqueeRect.x,
        marqueeRect.y,
        marqueeRect.x + marqueeRect.w,
        marqueeRect.y + marqueeRect.h
      );
      for (const h of hits) selected.add(h.id);
      marqueeRect = null;
    }
    mode = 'idle';
    draw();
  });

  canvas.addEventListener('dblclick', (e) => {
    const [sx, sy] = pointerCoords(e);
    const [wx, wy] = screenToWorld(sx, sy);
    const hit = hitTestNode(wx, wy);
    if (hit?.target_id) {
      onOpenEntry?.(hit.target_id, hit);
    }
  });

  canvas.addEventListener('wheel', (e) => {
    e.preventDefault?.();
    const factor = (e.deltaY ?? 0) < 0 ? 1.1 : 0.9;
    zoom = Math.max(0.25, Math.min(3, zoom * factor));
    draw();
  });

  draw();

  return {
    getVisibleNodes: () => visibleNodes(),
    getNodes: () => nodes.map((n) => ({ ...n })),
    getSelectedIds: () => [...selected],
    setEntry(nextEntry) {
      entry = structuredClone(nextEntry);
      nodes = (Array.isArray(entry.payload?.nodes) ? entry.payload.nodes : []).map(normalizeNode);
      edges = Array.isArray(entry.payload?.edges) ? entry.payload.edges.map((e) => ({ ...e })) : [];
      rebuildIndex();
      draw();
    },
    destroy() {
      closePicker();
      index.clear();
      root.remove();
    },
  };
}
