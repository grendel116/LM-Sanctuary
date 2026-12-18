import { createStore } from '#shell/state/store.js';

/**
 * Lightweight mock ShellHostApi for testing any feature module in complete isolation
 * without booting peer packages or touching IndexedDB / network.
 */
export function createMockHostApi({
  connection = { mode: 'dormant', nodeUrl: '', programs: [] },
  vault = { keepassMode: false, vaultLocked: false },
  services = {},
  intents = {},
} = {}) {
  const connectionStore = createStore({ ...connection });
  const vaultStore = createStore({ ...vault });
  const eventTarget = new EventTarget();
  const requests = [];
  const dispatchedIntents = [];
  const openedPanes = [];
  const closedPanes = [];
  const registeredIntents = new Map(Object.entries(intents));
  const registeredServices = new Map(Object.entries(services));
  const registeredSlots = new Map();

  const api = Object.freeze({
    spies: {
      requests,
      dispatchedIntents,
      openedPanes,
      closedPanes,
    },
    transport: Object.freeze({
      nodeUrlFor: (p) => `http://127.0.0.1:5000${p}`,
      request: async (p, opts = {}) => {
        requests.push({ path: p, opts });
        return {};
      },
      requestRaw: async (p, opts = {}) => {
        requests.push({ path: p, opts, raw: true });
        return new Response('{}', { status: 200 });
      },
      fetchShellModules: async () => ({ modules: [], capabilities: [] }),
      connectionStore,
      onEvent(name, fn) {
        eventTarget.addEventListener(name, fn);
        return () => eventTarget.removeEventListener(name, fn);
      },
      emitEvent(name, detail) {
        eventTarget.dispatchEvent(new CustomEvent(name, { detail }));
      },
    }),
    vault: Object.freeze({
      store: vaultStore,
      isKeePassMode: () => Boolean(vaultStore.get().keepassMode),
      isLocked: () => Boolean(vaultStore.get().vaultLocked),
      setKeePassMode: async (v) => vaultStore.set({ keepassMode: Boolean(v) }),
      lockSession: async () => vaultStore.set({ vaultLocked: true }),
      notifyUnlocked: async () => vaultStore.set({ vaultLocked: false }),
      onLock: () => () => {},
      onUnlock: () => () => {},
    }),
    archive: Object.freeze({
      client: {
        listEntries: async () => ({ entries: [] }),
        getEntry: async () => null,
        saveEntry: async (e) => e,
        deleteEntry: async () => ({ ok: true }),
      },
      openEntryModal: async (entryId, opts) => api.intents.dispatch('archive.inspectEntry', { entryId, ...opts }),
    }),
    intents: Object.freeze({
      canHandle: (name) => registeredIntents.has(name),
      register: (name, fn) => {
        registeredIntents.set(name, fn);
        return () => registeredIntents.delete(name);
      },
      dispatch: async (name, payload = {}) => {
        dispatchedIntents.push({ name, payload });
        const fn = registeredIntents.get(name);
        if (!fn) return { handled: false, intent: name, result: undefined };
        return { handled: true, intent: name, result: await fn(payload, api) };
      },
    }),
    slots: Object.freeze({
      getItems: (slotName) => [...(registeredSlots.get(slotName) || [])],
      registerItem: (slotName, item) => {
        const list = registeredSlots.get(slotName) || [];
        list.push(item);
        registeredSlots.set(slotName, list);
      },
    }),
    services: Object.freeze({
      get: (name, fallback = null) => (registeredServices.has(name) ? registeredServices.get(name) : fallback),
      has: (name) => registeredServices.has(name),
      register: (name, value) => registeredServices.set(name, value),
    }),
    workspace: Object.freeze({
      openPane: (paneId, params = {}, placementHint = null) => {
        const rec = { paneId, params, placementHint };
        openedPanes.push(rec);
        return rec;
      },
      closePane: (id) => {
        closedPanes.push(id);
        return true;
      },
      getActivePaneId: () => openedPanes[openedPanes.length - 1]?.paneId || '',
      resizePane: () => true,
    }),
  });

  return api;
}
