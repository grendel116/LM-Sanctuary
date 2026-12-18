import { createStore } from '#shell/state/store.js';
import { emitSanctuaryEvent } from '#shell/state/connectionStore.js';
import { clearAllCachedProgramHistory, clearAllLocalVaultSecrets } from '#shell/storage/nativeStore.js';

function createInitialVaultState() {
  return {
    keepassMode: false,
    vaultLocked: false,
    unlockedAt: 0,
    status: null,
    authStatus: null,
    vaultId: '',
    primaryEmail: '',
    displayName: '',
  };
}

export const vaultStore = createStore(createInitialVaultState());

const lockListeners = new Set();
const unlockListeners = new Set();
const modeListeners = new Set();

export function isKeePassVaultMode() {
  return Boolean(vaultStore.get().keepassMode);
}

export function isVaultLocked() {
  return Boolean(vaultStore.get().vaultLocked);
}

export function onVaultLock(handler) {
  if (typeof handler !== 'function') return () => {};
  lockListeners.add(handler);
  return () => lockListeners.delete(handler);
}

export function onVaultUnlock(handler) {
  if (typeof handler !== 'function') return () => {};
  unlockListeners.add(handler);
  return () => unlockListeners.delete(handler);
}

export function onKeePassVaultModeChange(handler) {
  if (typeof handler !== 'function') return () => {};
  modeListeners.add(handler);
  return () => modeListeners.delete(handler);
}

export async function setShellKeePassVaultMode(enabled) {
  const next = Boolean(enabled);
  const prev = Boolean(vaultStore.get().keepassMode);
  vaultStore.set({ keepassMode: next });
  for (const fn of [...modeListeners]) {
    try {
      await fn(next, prev);
    } catch {
      // Listener errors should not abort mode transition
    }
  }
  if (next && !prev) {
    await clearAllLocalVaultSecrets();
    await clearAllCachedProgramHistory();
  }
}

export async function lockShellVaultSession(detail = {}) {
  vaultStore.set({ vaultLocked: true });
  for (const fn of [...lockListeners]) {
    try {
      await fn(detail);
    } catch {
      // Listener errors should not block vault locking
    }
  }
  await clearAllCachedProgramHistory();
  emitSanctuaryEvent('sanctuary:vault-changed', { locked: true, ...detail });
}

export async function notifyShellVaultUnlocked(detail = {}) {
  vaultStore.set({ vaultLocked: false, unlockedAt: Date.now(), ...(detail?.status ? { status: detail.status } : {}) });
  for (const fn of [...unlockListeners]) {
    try {
      await fn(detail);
    } catch {
      // Keep unlocking other modules
    }
  }
  emitSanctuaryEvent('sanctuary:vault-changed', { locked: false, ...detail });
}

export function setVaultStatusSnapshot(status) {
  if (!status || typeof status !== 'object') return;
  const initialized = Boolean(status.initialized ?? status.configured);
  const unlocked = Boolean(status.database_unlocked ?? status.unlocked);
  const mode = status.vault_mode ?? status.vaultMode ?? '';
  const locked = Boolean(initialized && !unlocked && (!mode || mode === 'keepassxc'));
  const patch = {
    status,
    vaultLocked: locked,
  };
  if (typeof status.signedIn === 'boolean' || 'vaultIdHint' in status || 'emailHint' in status || 'identity' in status) {
    patch.authStatus = status;
    const vaultId = String(status.identity?.vaultId || status.vaultIdHint || '').trim();
    const identityEmail = String(status.identity?.email || status.emailHint || '').trim();
    const identityName = String(status.identity?.displayName || status.displayNameHint || '').trim();
    if (vaultId) patch.vaultId = vaultId;
    if (identityEmail) patch.primaryEmail = identityEmail;
    if (identityName) patch.displayName = identityName;
  }
  vaultStore.set(patch);
}

export function resetVaultStoreForTests() {
  lockListeners.clear();
  unlockListeners.clear();
  modeListeners.clear();
  vaultStore.set(createInitialVaultState());
}
