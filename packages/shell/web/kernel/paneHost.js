import { getPane as defaultGetPane, getShellHostApi } from '#shell/kernel/moduleRegistry.js';

let instanceSeq = 0;

/**
 * Normalize a raw mount return value into a strict PaneInstance lifecycle handle.
 * Accepts either a PaneInstance object (`{ destroy, suspend?, resume?, resize?, navigate?, serializeState? }`),
 * a bare cleanup function (legacy screen adapters), or null/undefined.
 */
function normalizePaneInstance(raw, container) {
  if (typeof raw === 'function') {
    return {
      destroy() {
        raw();
        container?.replaceChildren?.();
      },
    };
  }
  if (raw && typeof raw === 'object') {
    return {
      destroy: typeof raw.destroy === 'function'
        ? () => raw.destroy()
        : () => container?.replaceChildren?.(),
      suspend: typeof raw.suspend === 'function' ? () => raw.suspend() : undefined,
      resume: typeof raw.resume === 'function' ? () => raw.resume() : undefined,
      resize: typeof raw.resize === 'function' ? (rect) => raw.resize(rect) : undefined,
      navigate: typeof raw.navigate === 'function' ? (params) => raw.navigate(params) : undefined,
      serializeState: typeof raw.serializeState === 'function' ? () => raw.serializeState() : undefined,
    };
  }
  return {
    destroy() {
      container?.replaceChildren?.();
    },
  };
}

/**
 * Pane lifecycle host socket. Drives both today's rail + Sanctuary dock and the future
 * drag/split/stack modular workspace without changing module code.
 */
export function createPaneHost({
  getPane = defaultGetPane,
  getHostApi = getShellHostApi,
} = {}) {
  const instances = new Map();
  const singletonIndex = new Map();
  const activeBySlot = new Map();

  function getInstance(instanceId) {
    return instances.get(instanceId) || null;
  }

  function findByPaneId(paneId) {
    const id = singletonIndex.get(paneId);
    return id ? instances.get(id) || null : null;
  }

  function mountPane(paneId, container, { initParams = {}, slot = null, hostApi = null } = {}) {
    const def = getPane(paneId);
    if (!def) {
      throw new Error(`Cannot mount unregistered pane: "${paneId}"`);
    }
    if (!container) {
      throw new TypeError(`Cannot mount pane "${paneId}" without a container element.`);
    }

    const effectiveSlot = slot || def.defaultPlacement || 'primary';
    if (def.singleton !== false && singletonIndex.has(paneId)) {
      const existing = instances.get(singletonIndex.get(paneId));
      if (existing) {
        if (existing.container !== container) {
          destroyPane(existing.instanceId);
        } else {
          if (initParams && Object.keys(initParams).length > 0) {
            existing.instance.navigate?.(initParams);
          }
          activatePane(existing.instanceId);
          return existing;
        }
      }
    }

    const instanceId = `${paneId}#${++instanceSeq}`;
    const api = hostApi || getHostApi();
    const rawInstance = def.mount(container, api, initParams);
    const instance = normalizePaneInstance(rawInstance, container);

    const record = {
      instanceId,
      paneId,
      moduleId: def.moduleId,
      slot: effectiveSlot,
      keepAlive: Boolean(def.keepAlive),
      singleton: def.singleton !== false,
      container,
      instance,
      suspended: false,
      destroyed: false,
    };

    instances.set(instanceId, record);
    if (record.singleton) {
      singletonIndex.set(paneId, instanceId);
    }
    activatePane(instanceId);
    return record;
  }

  function activatePane(instanceId) {
    const next = instances.get(instanceId);
    if (!next || next.destroyed) return false;

    const prevId = activeBySlot.get(next.slot);
    if (prevId && prevId !== instanceId) {
      const prev = instances.get(prevId);
      if (prev && !prev.destroyed) {
        if (prev.keepAlive) {
          prev.suspended = true;
          prev.instance.suspend?.();
        } else {
          destroyPane(prev.instanceId);
        }
      }
    }

    activeBySlot.set(next.slot, instanceId);
    if (next.suspended) {
      next.suspended = false;
      next.instance.resume?.();
    }
    return true;
  }

  function suspendPane(instanceId) {
    const rec = instances.get(instanceId);
    if (!rec || rec.destroyed || rec.suspended) return false;
    rec.suspended = true;
    rec.instance.suspend?.();
    return true;
  }

  function resumePane(instanceId) {
    const rec = instances.get(instanceId);
    if (!rec || rec.destroyed) return false;
    if (rec.suspended) {
      rec.suspended = false;
      rec.instance.resume?.();
    }
    activeBySlot.set(rec.slot, instanceId);
    return true;
  }

  function resizePane(instanceId, rect) {
    const rec = instances.get(instanceId);
    if (!rec || rec.destroyed) return false;
    rec.instance.resize?.(rect);
    return true;
  }

  function navigatePane(instanceId, params) {
    const rec = instances.get(instanceId);
    if (!rec || rec.destroyed) return false;
    rec.instance.navigate?.(params);
    return true;
  }

  function destroyPane(instanceId) {
    const rec = instances.get(instanceId);
    if (!rec) return false;
    if (!rec.destroyed) {
      rec.destroyed = true;
      try {
        rec.instance.destroy();
      } finally {
        instances.delete(instanceId);
        if (singletonIndex.get(rec.paneId) === instanceId) {
          singletonIndex.delete(rec.paneId);
        }
        if (activeBySlot.get(rec.slot) === instanceId) {
          activeBySlot.delete(rec.slot);
        }
      }
    }
    return true;
  }

  function destroyAll() {
    for (const id of [...instances.keys()]) {
      destroyPane(id);
    }
    instances.clear();
    singletonIndex.clear();
    activeBySlot.clear();
  }

  function getActiveInstance(slot = 'primary') {
    const id = activeBySlot.get(slot);
    return id ? instances.get(id) || null : null;
  }

  function listInstances() {
    return [...instances.values()];
  }

  function serializeLayout() {
    return listInstances().map((rec) => ({
      instanceId: rec.instanceId,
      paneId: rec.paneId,
      slot: rec.slot,
      suspended: rec.suspended,
      state: rec.instance.serializeState?.() ?? null,
    }));
  }

  return {
    mountPane,
    activatePane,
    suspendPane,
    resumePane,
    resizePane,
    navigatePane,
    destroyPane,
    destroyAll,
    getInstance,
    findByPaneId,
    getActiveInstance,
    listInstances,
    serializeLayout,
  };
}
