import { createStore } from '#shell/state/store.js';
import {
  connectionStore,
  emitSanctuaryEvent,
  onSanctuaryEvent,
} from '#shell/state/connectionStore.js';
import {
  nodeUrlFor,
  requestNode,
  requestNodeRaw,
  fetchShellModules,
} from '#shell/queries/nodeTransport.js';
import {
  isKeePassVaultMode,
  isVaultLocked,
  lockShellVaultSession,
  notifyShellVaultUnlocked,
  onVaultLock,
  onVaultUnlock,
  setShellKeePassVaultMode,
  vaultStore,
} from '#shell/state/vaultStore.js';
import * as archiveClient from '#shell/queries/archiveClient.js';

function createInitialRegistryState() {
  return {
    moduleIds: [],
    paneIds: [],
    capabilities: [],
    version: 0,
  };
}

export const moduleRegistryStore = createStore(createInitialRegistryState());

const modulesById = new Map();
const panesById = new Map();
const intentsByName = new Map();
const slotsByName = new Map();
const archiveRenderersByKind = new Map();
const settingsTabsById = new Map();
const accountProvidersById = new Map();
const servicesByName = new Map();
const capabilitiesByName = new Map();

let activeWorkspaceController = null;
let sharedHostApi = null;

function bumpRegistryVersion() {
  moduleRegistryStore.set((prev) => ({
    moduleIds: [...modulesById.keys()],
    paneIds: [...panesById.keys()],
    capabilities: [...capabilitiesByName.keys()],
    version: prev.version + 1,
  }));
}

/**
 * Validate a SanctuaryWebModule manifest before registration. Fails loud on contract violations.
 * @param {any} manifest
 */
export function validateModuleManifest(manifest) {
  if (!manifest || typeof manifest !== 'object') {
    throw new TypeError('Module manifest must be an object.');
  }
  const id = String(manifest.id || '').trim();
  if (!id || id === 'shell') {
    throw new TypeError(`Invalid module id: ${JSON.stringify(manifest.id)}`);
  }
  const title = String(manifest.title || '').trim();
  if (!title) {
    throw new TypeError(`Module "${id}" must declare a non-empty title.`);
  }
  if (manifest.panes !== undefined) {
    if (!Array.isArray(manifest.panes)) {
      throw new TypeError(`Module "${id}" panes must be an array.`);
    }
    for (const pane of manifest.panes) {
      if (!pane || typeof pane !== 'object') {
        throw new TypeError(`Module "${id}" contains an invalid pane definition.`);
      }
      const paneId = String(pane.id || '').trim();
      if (!paneId) {
        throw new TypeError(`Module "${id}" has a pane with an empty id.`);
      }
      if (typeof pane.mount !== 'function') {
        throw new TypeError(`Pane "${paneId}" in module "${id}" must provide a mount(container, host, params) function.`);
      }
    }
  }
  if (manifest.intents !== undefined && (typeof manifest.intents !== 'object' || manifest.intents === null)) {
    throw new TypeError(`Module "${id}" intents must be an object map.`);
  }
  if (manifest.onRegister !== undefined && typeof manifest.onRegister !== 'function') {
    throw new TypeError(`Module "${id}" onRegister must be a function.`);
  }
  return { ...manifest, id, title, version: String(manifest.version || '2.0.0') };
}

export function setWorkspaceController(controller) {
  activeWorkspaceController = controller || null;
}

export function createShellHostApi(workspaceOverride = null) {
  const resolveWorkspace = () => workspaceOverride || activeWorkspaceController;
  return Object.freeze({
    transport: Object.freeze({
      nodeUrlFor,
      request: requestNode,
      requestRaw: requestNodeRaw,
      fetchShellModules,
      connectionStore,
      onEvent: onSanctuaryEvent,
      emitEvent: emitSanctuaryEvent,
    }),
    vault: Object.freeze({
      store: vaultStore,
      isKeePassMode: isKeePassVaultMode,
      isLocked: isVaultLocked,
      setKeePassMode: setShellKeePassVaultMode,
      lockSession: lockShellVaultSession,
      notifyUnlocked: notifyShellVaultUnlocked,
      onLock: onVaultLock,
      onUnlock: onVaultUnlock,
    }),
    archive: Object.freeze({
      client: archiveClient,
      openEntryModal: (entryId, opts) => dispatchIntent('archive.inspectEntry', { entryId, ...opts }),
    }),
    intents: Object.freeze({
      canHandle: canHandleIntent,
      dispatch: dispatchIntent,
      register: registerIntent,
    }),
    slots: Object.freeze({
      getItems: getSlotItems,
      registerItem: registerSlotItem,
    }),
    services: Object.freeze({
      get: getService,
      has: hasService,
      register: registerService,
    }),
    workspace: Object.freeze({
      openPane: (paneId, params = {}, placementHint = null) =>
        resolveWorkspace()?.openPane?.(paneId, params, placementHint) ?? null,
      closePane: (instanceOrPaneId) =>
        resolveWorkspace()?.closePane?.(instanceOrPaneId) ?? false,
      getActivePaneId: () => resolveWorkspace()?.getActivePaneId?.() ?? '',
      resizePane: (instanceId, rect) =>
        resolveWorkspace()?.resizePane?.(instanceId, rect) ?? false,
    }),
  });
}

export function getShellHostApi() {
  if (!sharedHostApi) {
    sharedHostApi = createShellHostApi();
  }
  return sharedHostApi;
}

export function registerIntent(name, handler, ownerId = 'shell') {
  const key = String(name || '').trim();
  if (!key || typeof handler !== 'function') {
    throw new TypeError(`Invalid intent registration: ${JSON.stringify(name)}`);
  }
  intentsByName.set(key, { name: key, handler, ownerId });
  bumpRegistryVersion();
  return () => {
    const curr = intentsByName.get(key);
    if (curr && curr.handler === handler) {
      intentsByName.delete(key);
      bumpRegistryVersion();
    }
  };
}

export function canHandleIntent(name) {
  return intentsByName.has(String(name || '').trim());
}

export async function dispatchIntent(name, payload = {}) {
  const key = String(name || '').trim();
  const entry = intentsByName.get(key);
  if (!entry) {
    return { handled: false, intent: key, result: undefined };
  }
  const result = await entry.handler(payload, getShellHostApi());
  return { handled: true, intent: key, result };
}

export function registerSlotItem(slotName, item, ownerId = 'shell') {
  const key = String(slotName || '').trim();
  if (!key || !item || typeof item !== 'object') {
    throw new TypeError(`Invalid slot item registration for "${slotName}"`);
  }
  const list = slotsByName.get(key) || [];
  const normalized = { order: 100, ...item, slot: key, ownerId };
  const idx = normalized.id ? list.findIndex((x) => x.id === normalized.id) : -1;
  if (idx >= 0) list[idx] = normalized;
  else list.push(normalized);
  list.sort((a, b) => (a.order ?? 100) - (b.order ?? 100));
  slotsByName.set(key, list);
  bumpRegistryVersion();
}

export function getSlotItems(slotName) {
  const key = String(slotName || '').trim();
  return [...(slotsByName.get(key) || [])];
}

export function registerArchiveRenderer(def, ownerId = 'shell') {
  if (!def || typeof def !== 'object') {
    throw new TypeError('Archive renderer definition must be an object.');
  }
  const kinds = Array.isArray(def.kinds) ? def.kinds : [def.kind];
  for (const rawKind of kinds) {
    const kind = String(rawKind || '').trim();
    if (!kind) continue;
    archiveRenderersByKind.set(kind, { ...def, kind, ownerId });
  }
  bumpRegistryVersion();
}

export function getArchiveRenderer(kind) {
  return archiveRenderersByKind.get(String(kind || '').trim()) || null;
}

export function getArchiveRenderers() {
  return [...archiveRenderersByKind.values()];
}

export function registerSettingsTab(def, ownerId = 'shell') {
  if (!def || typeof def !== 'object' || !String(def.id || '').trim()) {
    throw new TypeError('Settings tab definition must include an id.');
  }
  const id = String(def.id).trim();
  settingsTabsById.set(id, { order: 100, ...def, id, ownerId });
  bumpRegistryVersion();
}

export function getSettingsTabs() {
  return [...settingsTabsById.values()].sort((a, b) => (a.order ?? 100) - (b.order ?? 100));
}

export function registerAccountProvider(def, ownerId = 'shell') {
  if (!def || typeof def !== 'object' || !String(def.id || '').trim()) {
    throw new TypeError('Account provider definition must include an id.');
  }
  const id = String(def.id).trim();
  accountProvidersById.set(id, { order: 100, ...def, id, ownerId });
  bumpRegistryVersion();
}

export function getAccountProviders() {
  return [...accountProvidersById.values()].sort((a, b) => (a.order ?? 100) - (b.order ?? 100));
}

export function registerService(name, value, ownerId = 'shell') {
  const key = String(name || '').trim();
  if (!key) throw new TypeError('Service name must be non-empty.');
  servicesByName.set(key, { value, ownerId });
  bumpRegistryVersion();
}

export function getService(name, fallback = null) {
  const hit = servicesByName.get(String(name || '').trim());
  return hit ? hit.value : fallback;
}

export function hasService(name) {
  return servicesByName.has(String(name || '').trim());
}

export function hasCapability(name) {
  return capabilitiesByName.has(String(name || '').trim());
}

export function getCapabilities() {
  return [...capabilitiesByName.keys()].sort();
}

export function getPane(paneId) {
  return panesById.get(String(paneId || '').trim()) || null;
}

export function getPanes({ placement = null, moduleId = null } = {}) {
  return [...panesById.values()]
    .filter((p) => (!placement || p.defaultPlacement === placement) && (!moduleId || p.moduleId === moduleId))
    .sort((a, b) => (a.order ?? 100) - (b.order ?? 100));
}

export function getModule(id) {
  return modulesById.get(String(id || '').trim()) || null;
}

export function hasModule(id) {
  return modulesById.has(String(id || '').trim());
}

export function listModules() {
  return [...modulesById.values()];
}

/**
 * Register a validated SanctuaryWebModule into the Shell Kernel.
 * Idempotent by module id (re-registering replaces previous contributions cleanly).
 */
export async function registerModule(rawManifest, hostOverride = null) {
  const manifest = validateModuleManifest(rawManifest);
  if (modulesById.has(manifest.id)) {
    unregisterModule(manifest.id);
  }
  modulesById.set(manifest.id, manifest);

  for (const cap of manifest.capabilities || []) {
    const clean = String(cap || '').trim();
    if (clean) capabilitiesByName.set(clean, manifest.id);
  }

  for (const pane of manifest.panes || []) {
    const paneId = String(pane.id).trim();
    if (panesById.has(paneId) && panesById.get(paneId).moduleId !== manifest.id) {
      throw new Error(`Duplicate pane id "${paneId}" (already registered by "${panesById.get(paneId).moduleId}").`);
    }
    panesById.set(paneId, {
      singleton: true,
      keepAlive: false,
      defaultPlacement: 'primary',
      order: 100,
      ...pane,
      id: paneId,
      moduleId: manifest.id,
    });
  }

  if (manifest.intents) {
    for (const [intentName, handler] of Object.entries(manifest.intents)) {
      if (typeof handler === 'function') {
        registerIntent(intentName, handler, manifest.id);
      }
    }
  }

  for (const slotItem of manifest.slots || []) {
    if (slotItem?.slot) {
      registerSlotItem(slotItem.slot, slotItem, manifest.id);
    }
  }

  for (const renderer of manifest.archiveRenderers || []) {
    registerArchiveRenderer(renderer, manifest.id);
  }

  for (const tab of manifest.settingsTabs || []) {
    registerSettingsTab(tab, manifest.id);
  }

  for (const provider of manifest.accountProviders || []) {
    registerAccountProvider(provider, manifest.id);
  }

  if (manifest.services && typeof manifest.services === 'object') {
    for (const [svcName, svcVal] of Object.entries(manifest.services)) {
      registerService(svcName, svcVal, manifest.id);
    }
  }

  bumpRegistryVersion();

  if (typeof manifest.onRegister === 'function') {
    await manifest.onRegister(hostOverride || getShellHostApi());
  }
  return manifest;
}

export function unregisterModule(moduleId) {
  const id = String(moduleId || '').trim();
  if (!modulesById.has(id)) return false;
  modulesById.delete(id);

  for (const [k, v] of [...panesById.entries()]) {
    if (v.moduleId === id) panesById.delete(k);
  }
  for (const [k, v] of [...intentsByName.entries()]) {
    if (v.ownerId === id) intentsByName.delete(k);
  }
  for (const [slotName, items] of [...slotsByName.entries()]) {
    const filtered = items.filter((item) => item.ownerId !== id);
    if (filtered.length > 0) slotsByName.set(slotName, filtered);
    else slotsByName.delete(slotName);
  }
  for (const [k, v] of [...archiveRenderersByKind.entries()]) {
    if (v.ownerId === id) archiveRenderersByKind.delete(k);
  }
  for (const [k, v] of [...settingsTabsById.entries()]) {
    if (v.ownerId === id) settingsTabsById.delete(k);
  }
  for (const [k, v] of [...accountProvidersById.entries()]) {
    if (v.ownerId === id) accountProvidersById.delete(k);
  }
  for (const [k, v] of [...servicesByName.entries()]) {
    if (v.ownerId === id) servicesByName.delete(k);
  }
  for (const [k, owner] of [...capabilitiesByName.entries()]) {
    if (owner === id) capabilitiesByName.delete(k);
  }
  bumpRegistryVersion();
  return true;
}

export function resetModuleRegistryForTests() {
  modulesById.clear();
  panesById.clear();
  intentsByName.clear();
  slotsByName.clear();
  archiveRenderersByKind.clear();
  settingsTabsById.clear();
  accountProvidersById.clear();
  servicesByName.clear();
  capabilitiesByName.clear();
  activeWorkspaceController = null;
  sharedHostApi = null;
  moduleRegistryStore.set(createInitialRegistryState());
}
