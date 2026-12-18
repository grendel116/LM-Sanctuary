import { isSecureSanctuaryNodeUrl, resolveNodeUrl } from '#shell/constants/endpoints.js';
import {
  connectionStore,
  getSanctuaryAuthHeaders,
  getSanctuaryNodeUrl,
} from '#shell/state/connectionStore.js';
import { fetchWrapper } from '#shell/queries/fetch/fetchWrapper.js';

export function nodeUrlFor(path, opts = {}) {
  const base = opts.nodeUrl ?? getSanctuaryNodeUrl();
  const url = resolveNodeUrl(path, base);
  if (!isSecureSanctuaryNodeUrl(url)) {
    throw new Error('HTTPS is required for Sanctuary connections over the network. HTTP is allowed only on localhost.');
  }
  return url;
}

export function requestNode(path, opts = {}) {
  const { nodeUrl, headers = {}, ...rest } = opts;
  return fetchWrapper(nodeUrlFor(path, { nodeUrl }), {
    credentials: 'same-origin',
    ...rest,
    headers: {
      ...getSanctuaryAuthHeaders(),
      ...headers,
    },
  });
}

export function requestNodeRaw(path, opts = {}) {
  return requestNode(path, { responseType: 'raw', ...opts });
}

export function fetchShellModules(opts = {}) {
  return requestNode('/api/shell/modules', { background: true, timeoutMs: 4000, ...opts });
}

export function resolveSanctuaryMediaUrl(mediaPath, opts = {}) {
  if (!mediaPath) return '';
  if (typeof mediaPath === 'string' && (mediaPath.startsWith('data:') || mediaPath.startsWith('blob:'))) {
    return mediaPath;
  }
  if (typeof mediaPath === 'string' && /^https?:\/\//i.test(mediaPath.trim())) {
    return mediaPath.trim();
  }
  const base = opts.nodeUrl ?? getSanctuaryNodeUrl();
  if (!base) return mediaPath;
  const url = resolveNodeUrl(mediaPath, base);
  if (!isSecureSanctuaryNodeUrl(url)) {
    throw new Error('HTTPS is required for Sanctuary connections over the network. HTTP is allowed only on localhost.');
  }
  return url;
}

export function fetchProjectSettings(opts = {}) {
  return requestNode('/api/project_settings', { timeoutMs: 8000, ...opts });
}

export function saveProjectSettings(payload, opts = {}) {
  return requestNode('/api/project_settings', {
    method: 'POST',
    json: payload,
    timeoutMs: 10000,
    ...opts,
  });
}

/**
 * Call a stateless /api/social/* bridge endpoint on the configured node.
 * Returns null when the node is offline/dormant or on any error so callers fall back silently.
 */
export async function requestSocialBridge(path, payload, { timeoutMs = 8000 } = {}) {
  if (connectionStore.get().mode !== 'online') return null;
  try {
    return await requestNode(`/api/social${path}`, {
      method: 'POST',
      json: payload,
      timeoutMs,
    });
  } catch {
    return null;
  }
}

// Unified Email-First Auth & Auto-Vault endpoints (owned by Shell Kernel)

export function fetchAuthStatus(opts = {}) {
  return requestNode('/api/auth/status', { background: true, timeoutMs: 5000, ...opts });
}

export function signInWithEmail(payload = {}, opts = {}) {
  return requestNode('/api/auth/signin', {
    method: 'POST',
    json: payload,
    timeoutMs: 30000,
    ...opts,
  });
}

export function signUpWithEmail(payload = {}, opts = {}) {
  return requestNode('/api/auth/signup', {
    method: 'POST',
    json: payload,
    timeoutMs: 30000,
    ...opts,
  });
}

export function signOutSanctuary(opts = {}) {
  return requestNode('/api/auth/signout', {
    method: 'POST',
    timeoutMs: 8000,
    ...opts,
  });
}

// In-app KDBX 4.0 credential vault & KeePassXC-protocol endpoints (owned by Shell Kernel)

export function fetchKeePassXCStatus(opts = {}) {
  return requestNode('/api/keepassxc/status', { background: true, timeoutMs: 4000, ...opts });
}

export function setupKeePassXCVault(password, opts = {}) {
  return requestNode('/api/keepassxc/setup', {
    method: 'POST',
    json: { password },
    timeoutMs: 30000,
    ...opts,
  });
}

export function associateKeePassXC(password = '', opts = {}) {
  return requestNode('/api/keepassxc/associate', {
    method: 'POST',
    json: password ? { password } : {},
    timeoutMs: 30000,
    ...opts,
  });
}

export function unlockKeePassXC(password = '', opts = {}) {
  const { previousPassword = '', ...rest } = opts || {};
  return requestNode('/api/keepassxc/unlock', {
    method: 'POST',
    json: {
      ...(password ? { password } : {}),
      ...(previousPassword ? { previousPassword } : {}),
    },
    timeoutMs: 30000,
    ...rest,
  });
}

export function recoverStaleEncryptedFiles(previousPassword, opts = {}) {
  return requestNode('/api/keepassxc/recover-encrypted', {
    method: 'POST',
    json: { previousPassword },
    timeoutMs: 30000,
    ...opts,
  });
}

export function lockKeePassXC(opts = {}) {
  return requestNode('/api/keepassxc/lock', { method: 'POST', timeoutMs: 5000, ...opts });
}

export function disconnectKeePassXC(password = '', opts = {}) {
  return requestNode('/api/keepassxc/disconnect', {
    method: 'POST',
    json: password ? { password } : {},
    timeoutMs: 15000,
    ...opts,
  });
}

export function changeKeePassXCPassword(currentPassword, newPassword, opts = {}) {
  return requestNode('/api/keepassxc/change-password', {
    method: 'POST',
    json: { currentPassword, newPassword },
    timeoutMs: 30000,
    ...opts,
  });
}

export function fetchKeePassXCLogins(url, submitUrl = '', opts = {}) {
  return requestNode('/api/keepassxc/logins', {
    method: 'POST',
    json: { url, ...(submitUrl ? { submitUrl } : {}) },
    timeoutMs: 20000,
    ...opts,
  });
}

export function saveKeePassXCLogin({ url, login, password, name = '', uuid = '' }, opts = {}) {
  return requestNode('/api/keepassxc/save-login', {
    method: 'POST',
    json: { url, login, password, ...(name ? { name } : {}), ...(uuid ? { uuid } : {}) },
    timeoutMs: 10000,
    ...opts,
  });
}

export function fetchKeePassXCEntries(opts = {}) {
  return requestNode('/api/keepassxc/entries', { background: true, timeoutMs: 10000, ...opts });
}

export function fetchKeePassXCEntry(uuid, opts = {}) {
  return requestNode('/api/keepassxc/entry', {
    method: 'POST',
    json: { uuid },
    timeoutMs: 10000,
    ...opts,
  });
}

export function saveKeePassXCEntry(payload, opts = {}) {
  return requestNode('/api/keepassxc/save-entry', {
    method: 'POST',
    json: payload,
    timeoutMs: 10000,
    ...opts,
  });
}

export function deleteKeePassXCEntry(uuid, opts = {}) {
  return requestNode('/api/keepassxc/delete-entry', {
    method: 'POST',
    json: { uuid },
    timeoutMs: 10000,
    ...opts,
  });
}

export function saveKeePassXCApiKey({ keyName, secret, title = '' }, opts = {}) {
  return requestNode('/api/keepassxc/api-keys', {
    method: 'POST',
    json: { key_name: keyName, secret, ...(title ? { title } : {}) },
    timeoutMs: 10000,
    ...opts,
  });
}

export function importKeePassXCVault({ kdbxBase64, password, masterPassword = '' }, opts = {}) {
  return requestNode('/api/keepassxc/import', {
    method: 'POST',
    json: {
      kdbxBase64,
      password,
      ...(masterPassword ? { masterPassword } : {}),
    },
    timeoutMs: 60000,
    ...opts,
  });
}

export function browseKeePassXCFile(opts = {}) {
  return requestNode('/api/keepassxc/browse-file', {
    method: 'POST',
    json: {},
    timeoutMs: 120000,
    ...opts,
  });
}

export function openKeePassXCFile({ path, password, previousPassword = '' }, opts = {}) {
  return requestNode('/api/keepassxc/open-file', {
    method: 'POST',
    json: { path, password, ...(previousPassword ? { previousPassword } : {}) },
    timeoutMs: 60000,
    ...opts,
  });
}

export function exportKeePassXCVaultUrl(opts = {}) {
  return nodeUrlFor('/api/keepassxc/export', opts);
}
