/**
 * Pure JS 2D uniform-grid spatial index for 60fps viewport culling.
 */
export class SpatialIndex {
  /**
   * @param {number} [cellSize=256]
   */
  constructor(cellSize = 256) {
    this.cellSize = Math.max(16, Number(cellSize) || 256);
    /** @type {Map<string, Set<unknown>>} */
    this.cells = new Map();
    /** @type {Map<unknown, { minX: number, minY: number, maxX: number, maxY: number, keys: string[] }>} */
    this.items = new Map();
  }

  /**
   * @param {number} minX
   * @param {number} minY
   * @param {number} maxX
   * @param {number} maxY
   * @returns {string[]}
   */
  _cellKeys(minX, minY, maxX, maxY) {
    const cs = this.cellSize;
    const x0 = Math.floor(minX / cs);
    const y0 = Math.floor(minY / cs);
    const x1 = Math.floor(maxX / cs);
    const y1 = Math.floor(maxY / cs);
    const keys = [];
    for (let x = x0; x <= x1; x += 1) {
      for (let y = y0; y <= y1; y += 1) {
        keys.push(`${x}:${y}`);
      }
    }
    return keys;
  }

  /**
   * Insert an item with its axis-aligned bounding box.
   * @param {unknown} item
   * @param {number} minX
   * @param {number} minY
   * @param {number} maxX
   * @param {number} maxY
   */
  insert(item, minX, minY, maxX, maxY) {
    if (this.items.has(item)) {
      this.remove(item);
    }
    const loX = Math.min(minX, maxX);
    const loY = Math.min(minY, maxY);
    const hiX = Math.max(minX, maxX);
    const hiY = Math.max(minY, maxY);
    const keys = this._cellKeys(loX, loY, hiX, hiY);
    for (const key of keys) {
      let bucket = this.cells.get(key);
      if (!bucket) {
        bucket = new Set();
        this.cells.set(key, bucket);
      }
      bucket.add(item);
    }
    this.items.set(item, { minX: loX, minY: loY, maxX: hiX, maxY: hiY, keys });
  }

  /**
   * Update an existing item's bounding box (or insert if absent).
   * @param {unknown} item
   * @param {number} minX
   * @param {number} minY
   * @param {number} maxX
   * @param {number} maxY
   */
  update(item, minX, minY, maxX, maxY) {
    this.remove(item);
    this.insert(item, minX, minY, maxX, maxY);
  }

  /**
   * Remove an item from the index.
   * @param {unknown} item
   */
  remove(item) {
    const rec = this.items.get(item);
    if (!rec) return;
    for (const key of rec.keys) {
      const bucket = this.cells.get(key);
      if (bucket) {
        bucket.delete(item);
        if (bucket.size === 0) this.cells.delete(key);
      }
    }
    this.items.delete(item);
  }

  /**
   * Return all items whose bounding box intersects [minX, minY, maxX, maxY].
   * @param {number} minX
   * @param {number} minY
   * @param {number} maxX
   * @param {number} maxY
   * @returns {unknown[]}
   */
  queryRect(minX, minY, maxX, maxY) {
    const loX = Math.min(minX, maxX);
    const loY = Math.min(minY, maxY);
    const hiX = Math.max(minX, maxX);
    const hiY = Math.max(minY, maxY);
    const keys = this._cellKeys(loX, loY, hiX, hiY);
    const seen = new Set();
    const out = [];
    for (const key of keys) {
      const bucket = this.cells.get(key);
      if (!bucket) continue;
      for (const item of bucket) {
        if (seen.has(item)) continue;
        seen.add(item);
        const rec = this.items.get(item);
        if (rec && rec.maxX >= loX && rec.minX <= hiX && rec.maxY >= loY && rec.minY <= hiY) {
          out.push(item);
        }
      }
    }
    return out;
  }

  clear() {
    this.cells.clear();
    this.items.clear();
  }
}
