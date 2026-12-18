import { bakeCellMap, uploadAndSliceMap } from '#shell/queries/archiveClient.js';

const MAX_TILE_CACHE = 128;
const TILE_SIZE = 256;

function pinVisKey(pin) {
  const first = Array.isArray(pin?.visibility) && pin.visibility.length > 0 ? String(pin.visibility[0]) : 'public';
  return first === 'private' ? 'private' : 'public';
}

/**
 * Mount HTML5 <canvas> XYZ slippy map viewport.
 * @param {HTMLElement} container
 * @param {object} [opts]
 */
export function mountArchiveMapViewport(container, opts = {}) {
  const doc = container.ownerDocument || globalThis.document;
  let entry = opts.entry ? structuredClone(opts.entry) : { id: 'archive:map:default', title: 'Map', payload: {} };
  let readOnly = Boolean(opts.readOnly);
  const onChange = opts.onChange;
  const onOpenEntry = opts.onOpenEntry;

  const payload = entry.payload && typeof entry.payload === 'object' ? entry.payload : (entry.payload = {});
  let pins = Array.isArray(payload.pins) ? payload.pins.map((p) => ({ ...p })) : [];
  let slug = payload.slug || String(entry.id || 'default').split(':').pop();
  let maxZoom = Number(payload.max_zoom ?? 4);

  let zoom = 2;
  let panX = 0;
  let panY = 0;
  let visFilter = 'all';
  let dropMode = false;
  let draggingPin = null;
  let panning = false;
  let lastPtr = { x: 0, y: 0 };

  /** @type {Map<string, { img: HTMLImageElement | null, status: 'loading' | 'ready' | 'error' }>} */
  const tileCache = new Map();

  const root = doc.createElement('div');
  root.className = 'archive-map-viewport';
  container.replaceChildren(root);

  const toolbar = doc.createElement('div');
  toolbar.className = 'archive-map-toolbar';

  const zoomOutBtn = doc.createElement('button');
  zoomOutBtn.type = 'button';
  zoomOutBtn.className = 'edit-btn edit-cancel-btn archive-btn-sm';
  zoomOutBtn.textContent = '−';
  zoomOutBtn.title = 'Zoom out';

  const zoomLabel = doc.createElement('span');
  zoomLabel.className = 'badge-default archive-map-zoom-label';

  const zoomInBtn = doc.createElement('button');
  zoomInBtn.type = 'button';
  zoomInBtn.className = 'edit-btn edit-cancel-btn archive-btn-sm';
  zoomInBtn.textContent = '+';
  zoomInBtn.title = 'Zoom in';

  const dropPinBtn = doc.createElement('button');
  dropPinBtn.type = 'button';
  dropPinBtn.className = 'edit-btn edit-cancel-btn archive-btn-sm';
  dropPinBtn.textContent = '+ Drop Pin';
  dropPinBtn.disabled = readOnly;

  const filterSel = doc.createElement('select');
  filterSel.className = 'glass-select glass-select--sm archive-select';
  filterSel.setAttribute('aria-label', 'Filter pins by visibility');
  for (const [val, lbl] of [
    ['all', 'All Pins'],
    ['public', 'Public'],
    ['private', 'Private'],
  ]) {
    const opt = doc.createElement('option');
    opt.value = val;
    opt.textContent = lbl;
    filterSel.appendChild(opt);
  }

  const uploadInput = doc.createElement('input');
  uploadInput.type = 'file';
  uploadInput.accept = 'image/*';
  uploadInput.hidden = true;

  const uploadBtn = doc.createElement('button');
  uploadBtn.type = 'button';
  uploadBtn.className = 'edit-btn edit-cancel-btn archive-btn-sm';
  uploadBtn.textContent = 'Upload Image';
  uploadBtn.disabled = readOnly;

  const bakeBtn = doc.createElement('button');
  bakeBtn.type = 'button';
  bakeBtn.className = 'edit-btn edit-save-btn archive-btn-sm';
  bakeBtn.textContent = 'Bake Oasis Cell';
  bakeBtn.disabled = readOnly;

  toolbar.append(zoomOutBtn, zoomLabel, zoomInBtn, dropPinBtn, filterSel, uploadBtn, uploadInput, bakeBtn);

  const canvasWrap = doc.createElement('div');
  canvasWrap.className = 'archive-canvas-wrap';
  const canvas = doc.createElement('canvas');
  canvas.className = 'archive-map-canvas';
  canvas.width = 800;
  canvas.height = 520;
  canvasWrap.appendChild(canvas);
  root.append(toolbar, canvasWrap);

  function getTile(z, x, y) {
    const key = `${slug}:${z}/${x}/${y}`;
    const hit = tileCache.get(key);
    if (hit) {
      // Refresh LRU order
      tileCache.delete(key);
      tileCache.set(key, hit);
      return hit;
    }
    if (tileCache.size >= MAX_TILE_CACHE) {
      const oldest = tileCache.keys().next().value;
      if (oldest !== undefined) tileCache.delete(oldest);
    }
    const rec = { img: null, status: 'loading' };
    tileCache.set(key, rec);
    if (typeof globalThis.Image === 'function') {
      const img = new globalThis.Image();
      img.onload = () => {
        rec.img = img;
        rec.status = 'ready';
        draw();
      };
      img.onerror = () => {
        rec.status = 'error';
      };
      img.src = `/api/archive/maps/${encodeURIComponent(slug)}/tiles/${z}/${x}/${y}.png`;
    } else {
      rec.status = 'error';
    }
    return rec;
  }

  function visiblePins() {
    if (visFilter === 'all') return pins;
    return pins.filter((p) => pinVisKey(p) === visFilter);
  }

  function worldSize() {
    return TILE_SIZE * Math.pow(2, zoom);
  }

  function screenToNorm(sx, sy) {
    const size = worldSize();
    return [
      Math.max(0, Math.min(1, (sx - panX) / size)),
      Math.max(0, Math.min(1, (sy - panY) / size)),
    ];
  }

  function normToScreen(nx, ny) {
    const size = worldSize();
    return [panX + nx * size, panY + ny * size];
  }

  function commitPins() {
    entry.payload = { ...entry.payload, slug, max_zoom: maxZoom, pins: pins.map((p) => ({ ...p })) };
    onChange?.(entry);
  }

  function draw() {
    zoomLabel.textContent = `z${zoom}`;
    const ctx = canvas.getContext?.('2d');
    if (!ctx) return;

    const w = canvas.width;
    const h = canvas.height;
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = '#0e0e12';
    ctx.fillRect(0, 0, w, h);

    const gridCount = Math.pow(2, zoom);
    const xStart = Math.max(0, Math.floor(-panX / TILE_SIZE));
    const yStart = Math.max(0, Math.floor(-panY / TILE_SIZE));
    const xEnd = Math.min(gridCount - 1, Math.floor((w - panX) / TILE_SIZE));
    const yEnd = Math.min(gridCount - 1, Math.floor((h - panY) / TILE_SIZE));

    for (let tx = xStart; tx <= xEnd; tx += 1) {
      for (let ty = yStart; ty <= yEnd; ty += 1) {
        const dx = panX + tx * TILE_SIZE;
        const dy = panY + ty * TILE_SIZE;
        const tile = getTile(zoom, tx, ty);
        if (tile.status === 'ready' && tile.img) {
          ctx.drawImage(tile.img, dx, dy, TILE_SIZE, TILE_SIZE);
        } else {
          ctx.strokeStyle = 'rgba(147, 112, 219, 0.16)';
          ctx.strokeRect(dx, dy, TILE_SIZE, TILE_SIZE);
        }
      }
    }

    const accent = (typeof globalThis.getComputedStyle === 'function'
      ? globalThis.getComputedStyle(root).getPropertyValue('--primary-accent').trim()
      : '') || '#9370db';
    for (const pin of visiblePins()) {
      const [nx, ny] = Array.isArray(pin.pos_norm) ? pin.pos_norm : [0.5, 0.5];
      const [px, py] = normToScreen(nx, ny);
      ctx.beginPath();
      ctx.arc(px, py, 7, 0, Math.PI * 2);
      ctx.fillStyle = pinVisKey(pin) === 'private' ? '#f59e0b' : accent;
      ctx.fill();
      ctx.lineWidth = 2;
      ctx.strokeStyle = '#f3effa';
      ctx.stroke();

      if (pin.label) {
        ctx.font = '12px sans-serif';
        ctx.fillStyle = '#f3effa';
        ctx.fillText(String(pin.label), px + 11, py + 4);
      }
    }
  }

  function hitTestPin(sx, sy) {
    for (const pin of visiblePins().reverse()) {
      const [nx, ny] = Array.isArray(pin.pos_norm) ? pin.pos_norm : [0.5, 0.5];
      const [px, py] = normToScreen(nx, ny);
      if (Math.hypot(sx - px, sy - py) <= 10) return pin;
    }
    return null;
  }

  function pointerCoords(e) {
    const rect = canvas.getBoundingClientRect?.() || { left: 0, top: 0 };
    return [(e.clientX ?? 0) - rect.left, (e.clientY ?? 0) - rect.top];
  }

  zoomInBtn.addEventListener('click', () => {
    zoom = Math.min(maxZoom, zoom + 1);
    draw();
  });
  zoomOutBtn.addEventListener('click', () => {
    zoom = Math.max(0, zoom - 1);
    draw();
  });
  dropPinBtn.addEventListener('click', () => {
    if (readOnly) return;
    dropMode = !dropMode;
    dropPinBtn.classList.toggle('is-active', dropMode);
  });
  filterSel.addEventListener('change', () => {
    visFilter = filterSel.value;
    draw();
  });

  uploadBtn.addEventListener('click', () => uploadInput.click());
  uploadInput.addEventListener('change', async () => {
    const file = uploadInput.files?.[0];
    if (!file || readOnly) return;
    const fd = new FormData();
    fd.append('file', file);
    fd.append('slug', slug);
    const res = await uploadAndSliceMap(fd);
    if (res?.slug) slug = res.slug;
    if (res?.max_zoom !== undefined) maxZoom = Number(res.max_zoom);
    tileCache.clear();
    commitPins();
    draw();
  });

  bakeBtn.addEventListener('click', async () => {
    if (readOnly) return;
    const cellId = entry.payload?.cell_id || 'sanctuary:cell_sanctuary_pool';
    const res = await bakeCellMap({ cell_id: cellId, slug });
    if (res?.slug) slug = res.slug;
    if (res?.max_zoom !== undefined) maxZoom = Number(res.max_zoom);
    tileCache.clear();
    commitPins();
    draw();
  });

  canvas.addEventListener('pointerdown', (e) => {
    const [sx, sy] = pointerCoords(e);
    if (dropMode && !readOnly) {
      const pos_norm = screenToNorm(sx, sy);
      const pin = {
        id: `pin_${Date.now().toString(36)}`,
        label: `Pin ${pins.length + 1}`,
        pos_norm,
        target_id: null,
        visibility: ['public'],
      };
      pins.push(pin);
      dropMode = false;
      dropPinBtn.classList.remove('is-active');
      commitPins();
      draw();
      return;
    }

    const hit = hitTestPin(sx, sy);
    if (hit && !readOnly) {
      draggingPin = hit;
      return;
    }
    panning = true;
    lastPtr = { x: sx, y: sy };
  });

  canvas.addEventListener('pointermove', (e) => {
    const [sx, sy] = pointerCoords(e);
    if (draggingPin) {
      draggingPin.pos_norm = screenToNorm(sx, sy);
      draw();
      return;
    }
    if (panning) {
      panX += sx - lastPtr.x;
      panY += sy - lastPtr.y;
      lastPtr = { x: sx, y: sy };
      draw();
    }
  });

  canvas.addEventListener('pointerup', () => {
    if (draggingPin) {
      draggingPin = null;
      commitPins();
    }
    panning = false;
  });

  canvas.addEventListener('dblclick', (e) => {
    const [sx, sy] = pointerCoords(e);
    const hit = hitTestPin(sx, sy);
    if (hit?.target_id) {
      onOpenEntry?.(hit.target_id, hit);
    }
  });

  canvas.addEventListener('wheel', (e) => {
    e.preventDefault?.();
    const next = (e.deltaY ?? 0) < 0 ? Math.min(maxZoom, zoom + 1) : Math.max(0, zoom - 1);
    if (next !== zoom) {
      zoom = next;
      draw();
    }
  });

  draw();

  return {
    getPins: () => pins.map((p) => ({ ...p })),
    setEntry(nextEntry) {
      entry = structuredClone(nextEntry);
      pins = Array.isArray(entry.payload?.pins) ? entry.payload.pins.map((p) => ({ ...p })) : [];
      slug = entry.payload?.slug || String(entry.id || 'default').split(':').pop();
      maxZoom = Number(entry.payload?.max_zoom ?? 4);
      draw();
    },
    destroy() {
      tileCache.clear();
      root.remove();
    },
  };
}
