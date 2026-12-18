/**
 * Matrix Client-Server v3 + MSC2965 OIDC PKCE client for LM-Sanctuary Direct Messages.
 * Supports Inference Cooperative (`@user:inference.coop` -> `https://matrix.inference.coop` + MAS OIDC)
 * as well as external Matrix homeservers (`matrix.org`, Conduwuit, self-hosted Synapse).
 */

import { FetchError } from '#shell/queries/fetch/FetchError.js';
import { fetchWrapper } from '#shell/queries/fetch/fetchWrapper.js';

const MATRIX_DEVICE_CHARS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789';

const MATRIX_SYNC_FILTER_DEF = {
  presence: { types: [] },
  room: {
    ephemeral: { types: ['m.typing', 'm.receipt'] },
    timeline: { limit: 25 },
    state: { lazy_load_members: true },
  },
};

const matrixSyncStores = new Map();
const roomOpQueues = new Map();

function getOrCreateMatrixSyncStore(homeserverUrl, userId) {
  const cleanHs = cleanBaseUrl(homeserverUrl);
  const cleanUser = String(userId || '').trim();
  const key = `${cleanHs}|${cleanUser}`;
  let store = matrixSyncStores.get(key);
  if (!store) {
    store = {
      key,
      homeserverUrl: cleanHs,
      userId: cleanUser,
      filterId: '',
      filterUnsupported: false,
      nextBatch: '',
      directRoomToPeer: new Map(),
      invitesById: new Map(),
      roomsById: new Map(),
      spacesById: new Map(),
      spaceHierarchyCache: new Map(),
      typingByRoom: new Map(),
      receiptsByRoom: new Map(),
    };
    matrixSyncStores.set(key, store);
  }
  return store;
}

export function resetMatrixSyncState(userId = '') {
  const target = String(userId || '').trim();
  if (!target) {
    matrixSyncStores.clear();
    return;
  }
  for (const [key, store] of matrixSyncStores.entries()) {
    if (store.userId === target || key.endsWith(`|${target}`)) {
      matrixSyncStores.delete(key);
    }
  }
}

export function getMatrixRoomEphemeral(userId, roomId) {
  const cleanUser = String(userId || '').trim();
  const cleanRoom = String(roomId || '').trim();
  if (!cleanUser || !cleanRoom) {
    return { typingUserIds: [], receiptsByEventId: {} };
  }
  for (const store of matrixSyncStores.values()) {
    if (store.userId !== cleanUser) continue;
    const typing = store.typingByRoom.get(cleanRoom);
    const receiptsMap = store.receiptsByRoom.get(cleanRoom);
    if (!typing && !receiptsMap) continue;
    const receiptsByEventId = {};
    if (receiptsMap) {
      for (const [evId, usersSet] of receiptsMap.entries()) {
        if (usersSet.size > 0) receiptsByEventId[evId] = [...usersSet];
      }
    }
    return {
      typingUserIds: Array.isArray(typing) ? [...typing] : [],
      receiptsByEventId,
    };
  }
  return { typingUserIds: [], receiptsByEventId: {} };
}

export function enqueueMatrixRoomOp(roomId, fn) {
  const key = String(roomId || '');
  const prev = roomOpQueues.get(key) || Promise.resolve();
  const run = prev.catch(() => {}).then(() => fn());
  const tail = run.finally(() => {
    if (roomOpQueues.get(key) === tail) {
      roomOpQueues.delete(key);
    }
  });
  roomOpQueues.set(key, tail);
  return run;
}

function cleanBaseUrl(rawUrl) {
  const text = String(rawUrl || '').trim();
  if (!text) return '';
  const withProto = text.includes('://') ? text : `https://${text}`;
  const u = new URL(withProto);
  if ((u.protocol === 'https:' && u.port === '443') || (u.protocol === 'http:' && u.port === '80')) {
    u.port = '';
  }
  return `${u.protocol}//${u.host}${u.pathname.replace(/\/+$/, '')}`;
}

export function isMatrixHandleOrRoom(rawInput) {
  const s = String(rawInput || '').trim();
  if (!s || s.includes('://') || s.includes(' ')) return false;
  const colonIdx = s.indexOf(':');
  if (colonIdx <= 0 || colonIdx === s.length - 1) return false;
  if (s.startsWith('@') || s.startsWith('#') || s.startsWith('!')) {
    return colonIdx > 1;
  }
  // Bare `localpart:domain.tld` (with `@` stripped by UI)
  const domain = s.slice(colonIdx + 1);
  return domain.includes('.') || domain === 'localhost';
}

export function normalizeMatrixId(rawInput, defaultSigil = '@') {
  const s = String(rawInput || '').trim();
  if (!s) return '';
  if (s.startsWith('@') || s.startsWith('#') || s.startsWith('!')) return s;
  if (s.includes(':') && !s.includes('://')) return `${defaultSigil}${s}`;
  return s;
}

export function parseMatrixMxcUri(mxcUri) {
  const s = String(mxcUri || '').trim();
  if (!s.startsWith('mxc://')) return null;
  const rest = s.slice(6);
  const slashIdx = rest.indexOf('/');
  if (slashIdx <= 0 || slashIdx === rest.length - 1) return null;
  return {
    serverName: rest.slice(0, slashIdx),
    mediaId: rest.slice(slashIdx + 1),
  };
}

function randomChars(len, alphabet = MATRIX_DEVICE_CHARS) {
  const bytes = new Uint8Array(len);
  globalThis.crypto.getRandomValues(bytes);
  let out = '';
  for (let i = 0; i < len; i += 1) {
    out += alphabet[bytes[i] % alphabet.length];
  }
  return out;
}

function base64UrlEncode(bytes) {
  let binary = '';
  for (let i = 0; i < bytes.length; i += 1) {
    binary += String.fromCharCode(bytes[i]);
  }
  return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

async function matrixAccountKey(userId) {
  const digest = await globalThis.crypto.subtle.digest(
    'SHA-256',
    new TextEncoder().encode(String(userId || '').toLowerCase())
  );
  const hex = [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, '0')).join('');
  return `matrix:${hex.slice(0, 20)}`;
}

async function generatePkcePair() {
  const raw = new Uint8Array(32);
  globalThis.crypto.getRandomValues(raw);
  const verifier = base64UrlEncode(raw);
  const digest = await globalThis.crypto.subtle.digest('SHA-256', new TextEncoder().encode(verifier));
  const challenge = base64UrlEncode(new Uint8Array(digest));
  return { verifier, challenge };
}

/**
 * Resolve a Matrix ID (`@user:inference.coop`), server domain (`inference.coop`), or URL
 * into a verified Matrix homeserver base URL via `.well-known/matrix/client` + `/versions`.
 */
export async function resolveMatrixHomeserver(rawInput) {
  const trimmed = String(rawInput || '').trim();
  if (!trimmed) {
    throw new Error('Enter a Matrix ID (e.g. @you:inference.coop) or homeserver URL.');
  }

  let domainOrUrl = trimmed;
  let mxidHint = '';
  if ((trimmed.startsWith('@') || !trimmed.includes('://')) && trimmed.includes(':')) {
    const cleanMxid = trimmed.startsWith('@') ? trimmed : `@${trimmed}`;
    const colon = cleanMxid.indexOf(':');
    const serverPart = cleanMxid.slice(colon + 1);
    if (!serverPart.startsWith('//') && !/^\d+$/.test(serverPart)) {
      mxidHint = cleanMxid;
      domainOrUrl = serverPart;
    }
  }

  const candidateOrigin = cleanBaseUrl(domainOrUrl);
  let discoveredBase = '';
  try {
    const wk = await fetchWrapper(`${candidateOrigin}/.well-known/matrix/client`, { timeoutMs: 8000 });
    const hs = wk?.['m.homeserver']?.base_url;
    if (hs) discoveredBase = cleanBaseUrl(hs);
  } catch {
    // Server may not host .well-known; verify candidateOrigin directly below.
  }

  const targetBase = discoveredBase || candidateOrigin;
  const versions = await fetchWrapper(`${targetBase}/_matrix/client/versions`, { timeoutMs: 8000 });
  if (!Array.isArray(versions?.versions)) {
    throw new Error(`${targetBase} did not return a valid Matrix /_matrix/client/versions response.`);
  }
  return { homeserverUrl: targetBase, mxidHint, versions };
}

export async function discoverMatrixAuthMetadata(homeserverUrl) {
  const base = cleanBaseUrl(homeserverUrl);
  for (const path of ['/_matrix/client/v1/auth_metadata', '/_matrix/client/unstable/org.matrix.msc2965/auth_metadata']) {
    try {
      const meta = await fetchWrapper(`${base}${path}`, { timeoutMs: 8000 });
      if (meta?.authorization_endpoint && meta?.token_endpoint) {
        return meta;
      }
    } catch {
      // Probe next path
    }
  }
  return null;
}

const _inflightMatrixRefreshes = new Map();

async function tryBackendMatrixRefresh(accountId = '', { force = true } = {}) {
  try {
    const { refreshMatrixSocialSession } = await import('#fediverse/queries/socialVault.js');
    const data = await refreshMatrixSocialSession({ account_id: accountId || undefined, force });
    if (data?.needs_reconnect) {
      const err = new Error('invalid_grant: Matrix session expired and requires reconnection.');
      err.needsReconnect = true;
      throw err;
    }
    const list = Array.isArray(data?.accounts) ? data.accounts : [];
    const matched = (accountId ? list.find((a) => String(a?.id || '') === String(accountId)) : null) || list[0] || null;
    if (matched?.accessToken) {
      return {
        accessToken: matched.accessToken,
        ...(matched.refreshToken ? { refreshToken: matched.refreshToken } : {}),
        ...(matched.updatedAt ? { updatedAt: Number(matched.updatedAt) } : {}),
        backendManaged: true,
      };
    }
  } catch (err) {
    if (err?.needsReconnect || /invalid_grant/i.test(String(err?.message || ''))) {
      const reErr = new Error('invalid_grant: Matrix session expired and requires reconnection.');
      reErr.needsReconnect = true;
      throw reErr;
    }
  }
  return null;
}

export async function refreshMatrixSession({
  homeserverUrl,
  tokenEndpoint = '',
  clientId = '',
  refreshToken = '',
  accountId = '',
  staleAccessToken = '',
}) {
  const cleanHs = cleanBaseUrl(homeserverUrl);
  const dedupeKey = String(accountId || `${cleanHs}|${clientId || tokenEndpoint || 'matrix'}`);
  if (_inflightMatrixRefreshes.has(dedupeKey)) return _inflightMatrixRefreshes.get(dedupeKey);
  const run = (async () => {
    const cachedBackend = await tryBackendMatrixRefresh(accountId, { force: false });
    if (cachedBackend?.accessToken && (!staleAccessToken || cachedBackend.accessToken !== staleAccessToken)) return cachedBackend;
    const backendRefreshed = await tryBackendMatrixRefresh(accountId, { force: true });
    if (backendRefreshed?.accessToken && (!staleAccessToken || backendRefreshed.accessToken !== staleAccessToken)) {
      return backendRefreshed;
    }
    const activeRefreshToken = String(backendRefreshed?.refreshToken || cachedBackend?.refreshToken || refreshToken || '').trim();
    if (!activeRefreshToken) throw new Error('Matrix session expired and no refresh token is available.');
    if (tokenEndpoint && clientId) {
      const body = new URLSearchParams({
        grant_type: 'refresh_token',
        refresh_token: activeRefreshToken,
        client_id: clientId,
      });
      const tok = await fetchWrapper(tokenEndpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
        body,
        timeoutMs: 10000,
      });
      if (!tok?.access_token) throw new Error('Matrix OIDC token refresh returned no access_token.');
      return {
        accessToken: tok.access_token,
        refreshToken: tok.refresh_token || activeRefreshToken,
      };
    }
    const tok = await fetchWrapper(`${cleanHs}/_matrix/client/v3/refresh`, {
      method: 'POST',
      json: { refresh_token: activeRefreshToken },
      timeoutMs: 10000,
    });
    if (!tok?.access_token) throw new Error('Matrix token refresh returned no access_token.');
    return {
      accessToken: tok.access_token,
      refreshToken: tok.refresh_token || activeRefreshToken,
    };
  })().finally(() => { _inflightMatrixRefreshes.delete(dedupeKey); });
  _inflightMatrixRefreshes.set(dedupeKey, run);
  return run;
}

function parseMatrixRetryAfterMs(err) {
  let bodyObj = err?.body;
  if (typeof bodyObj === 'string') {
    try {
      bodyObj = JSON.parse(bodyObj);
    } catch {
      bodyObj = null;
    }
  }
  const bodyMs = Number(bodyObj?.retry_after_ms);
  if (Number.isFinite(bodyMs) && bodyMs >= 0) {
    return Math.min(5000, Math.round(bodyMs));
  }
  const retryHeader = err?.headers?.get?.('retry-after');
  if (retryHeader !== null && retryHeader !== undefined && String(retryHeader).trim() !== '') {
    const secs = Number(retryHeader);
    if (Number.isFinite(secs) && secs >= 0) {
      return Math.min(5000, Math.round(secs * 1000));
    }
  }
  return 500;
}

function isMatrixRateLimitError(err) {
  if (err?.status === 429) return true;
  const code = typeof err?.body === 'object' ? err?.body?.errcode : '';
  return code === 'M_LIMIT_EXCEEDED' || /\bM_LIMIT_EXCEEDED\b/i.test(String(err?.message || ''));
}

const _latestMatrixTokensByOrigin = new Map();

export async function matrixAuthedRequest(path, {
  homeserverUrl,
  accessToken,
  refreshToken = '',
  tokenEndpoint = '',
  clientId = '',
  accountId = '',
  onSessionRefreshed = null,
  method = 'GET',
  json = undefined,
  body = undefined,
  headers = {},
  timeoutMs = 15000,
  rawResponse = false,
} = {}) {
  const base = cleanBaseUrl(homeserverUrl);
  const url = path.startsWith('http') ? path : `${base}${path}`;
  const originKey = String(accountId || `${base}|${clientId || tokenEndpoint || ''}`);
  const cachedPair = _latestMatrixTokensByOrigin.get(originKey);
  const liveAccessToken =
    cachedPair && cachedPair.replacedToken === accessToken && cachedPair.accessToken
      ? cachedPair.accessToken
      : accessToken;
  const liveRefreshToken =
    cachedPair && cachedPair.refreshToken ? cachedPair.refreshToken : refreshToken;

  const attemptOnce = async (token) => {
    const reqHeaders = {
      ...headers,
      Authorization: `Bearer ${token}`,
    };
    if (rawResponse) {
      const res = await globalThis.fetch(url, {
        method,
        headers: reqHeaders,
        body: json !== undefined ? JSON.stringify(json) : body,
        signal: AbortSignal.timeout(timeoutMs),
      });
      if (!res.ok) {
        let errText = '';
        let parsedBody = null;
        try {
          errText = await res.text();
          parsedBody = JSON.parse(errText);
        } catch {}
        throw new FetchError(`HTTP ${res.status}: ${errText.slice(0, 200)}`, {
          status: res.status,
          url,
          body: parsedBody || errText,
          headers: res.headers,
        });
      }
      return res;
    }
    return fetchWrapper(url, {
      method,
      headers: reqHeaders,
      json,
      body,
      timeoutMs,
    });
  };

  const attempt = async (token) => {
    try {
      return await attemptOnce(token);
    } catch (err) {
      if (!isMatrixRateLimitError(err)) throw err;
      const delayMs = parseMatrixRetryAfterMs(err);
      await new Promise((resolve) => setTimeout(resolve, delayMs));
      return attemptOnce(token);
    }
  };

  try {
    return await attempt(liveAccessToken);
  } catch (err) {
    let errCode = typeof err?.body === 'object' ? String(err.body?.errcode || '') : '';
    if (!errCode && typeof err?.body === 'string') {
      errCode = err.body;
    }
    const isExpired =
      err?.status === 401 ||
      /M_UNKNOWN_TOKEN|Token is not active/i.test(`${String(err?.message || '')} ${errCode}`);
    if (!isExpired) throw err;
    const refreshed = await refreshMatrixSession({
      homeserverUrl: base,
      tokenEndpoint,
      clientId,
      refreshToken: liveRefreshToken,
      accountId,
      staleAccessToken: liveAccessToken,
    });
    _latestMatrixTokensByOrigin.set(originKey, {
      replacedToken: accessToken,
      accessToken: refreshed.accessToken,
      refreshToken: refreshed.refreshToken || liveRefreshToken,
    });
    await onSessionRefreshed?.(refreshed);
    return attempt(refreshed.accessToken);
  }
}

export async function fetchMatrixProfile({ homeserverUrl, accessToken }) {
  const base = cleanBaseUrl(homeserverUrl);
  const who = await matrixAuthedRequest('/_matrix/client/v3/account/whoami', {
    homeserverUrl: base,
    accessToken,
  });
  const userId = String(who?.user_id || '').trim();
  if (!userId) throw new Error('Matrix /account/whoami did not return a user_id.');

  let displayName = '';
  let avatarMxc = '';
  try {
    const prof = await matrixAuthedRequest(
      `/_matrix/client/v3/profile/${encodeURIComponent(userId)}`,
      { homeserverUrl: base, accessToken }
    );
    displayName = String(prof?.displayname || '').trim();
    avatarMxc = String(prof?.avatar_url || '').trim();
  } catch {
    // Profile endpoint may be unset for brand-new accounts
  }

  return {
    userId,
    deviceId: String(who?.device_id || ''),
    displayName: displayName || userId,
    avatarMxc,
    homeserverUrl: base,
  };
}

/**
 * Start MSC2965 Matrix OIDC PKCE login (supported by `matrix.inference.coop`, `matrix.org`, etc.).
 */
export async function startMatrixOidcLogin({ homeserverInput, redirectUri }) {
  const { homeserverUrl, mxidHint } = await resolveMatrixHomeserver(homeserverInput);
  const authMeta = await discoverMatrixAuthMetadata(homeserverUrl);
  if (!authMeta?.authorization_endpoint || !authMeta?.token_endpoint || !authMeta?.registration_endpoint) {
    throw new Error(
      `${homeserverUrl} does not advertise Matrix OIDC dynamic registration; enter your password or access token instead.`
    );
  }

  const isHttpsRedirect = String(redirectUri || '').startsWith('https://')
    && !/^https:\/\/(localhost|127\.0\.0\.1)\b/i.test(redirectUri);
  const regPayload = {
    client_name: 'LM-Sanctuary',
    client_uri: isHttpsRedirect ? new URL(redirectUri).origin : 'https://github.com/LM-Sanctuary',
    redirect_uris: [redirectUri],
    grant_types: ['authorization_code', 'refresh_token'],
    response_types: ['code'],
    token_endpoint_auth_method: 'none',
    application_type: isHttpsRedirect ? 'web' : 'native',
    ...(Array.isArray(authMeta.scopes_supported) && authMeta.scopes_supported.includes('offline_access')
      ? { scope: 'openid offline_access urn:matrix:client:api:*' }
      : {}),
  };

  const reg = await fetchWrapper(authMeta.registration_endpoint, {
    method: 'POST',
    json: regPayload,
    timeoutMs: 10000,
  });
  const clientId = String(reg?.client_id || '').trim();
  if (!clientId) {
    throw new Error('Matrix OIDC registration did not return a client_id.');
  }

  const { verifier, challenge } = await generatePkcePair();
  const state = randomChars(24, 'abcdefghijklmnopqrstuvwxyz0123456789');
  const deviceId = randomChars(12, MATRIX_DEVICE_CHARS);
  const supportedScopes = Array.isArray(authMeta.scopes_supported) && authMeta.scopes_supported.length > 0 ? authMeta.scopes_supported : null;
  const wantOffline = !supportedScopes || supportedScopes.includes('offline_access');
  const scope = `openid${wantOffline ? ' offline_access' : ''} urn:matrix:client:api:* urn:matrix:client:device:${deviceId}`;

  const authUrl = new URL(authMeta.authorization_endpoint);
  authUrl.searchParams.set('response_type', 'code');
  authUrl.searchParams.set('client_id', clientId);
  authUrl.searchParams.set('redirect_uri', redirectUri);
  authUrl.searchParams.set('scope', scope);
  authUrl.searchParams.set('state', state);
  authUrl.searchParams.set('code_challenge', challenge);
  authUrl.searchParams.set('code_challenge_method', 'S256');
  if (mxidHint) {
    const supportsMxidHint = Array.isArray(authMeta['org.matrix.msc4198.login_hint_types_supported'])
      && authMeta['org.matrix.msc4198.login_hint_types_supported'].includes('mxid');
    authUrl.searchParams.set('login_hint', supportsMxidHint ? `mxid:${mxidHint}` : mxidHint);
  }

  return {
    authorizeUrl: authUrl.toString(),
    pendingState: {
      homeserverUrl,
      tokenEndpoint: authMeta.token_endpoint,
      clientId,
      codeVerifier: verifier,
      redirectUri,
      state,
      deviceId,
    },
  };
}

export async function completeMatrixOidcFlow({ pending, code }) {
  const body = new URLSearchParams({
    grant_type: 'authorization_code',
    code: String(code || '').trim(),
    redirect_uri: pending.redirectUri,
    client_id: pending.clientId,
    code_verifier: pending.codeVerifier,
  });
  const tok = await fetchWrapper(pending.tokenEndpoint, {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body,
    timeoutMs: 12000,
  });
  const accessToken = String(tok?.access_token || '').trim();
  if (!accessToken) {
    throw new Error('Matrix OIDC token exchange returned no access_token.');
  }
  const profile = await fetchMatrixProfile({
    homeserverUrl: pending.homeserverUrl,
    accessToken,
  });

  const acctKey = await matrixAccountKey(profile.userId);
  return {
    meta: {
      id: acctKey,
      platform: 'matrix',
      instanceUrl: profile.homeserverUrl,
      serviceUrl: profile.homeserverUrl,
      handle: profile.userId,
      acct: profile.userId,
      displayName: profile.displayName || profile.userId,
      avatar: profile.avatarMxc || '',
      userId: profile.userId,
    },
    secrets: {
      accessToken,
      refreshToken: String(tok?.refresh_token || ''),
      tokenEndpoint: pending.tokenEndpoint,
      clientId: pending.clientId,
      deviceId: profile.deviceId || pending.deviceId || '',
    },
  };
}

/**
 * Connect to Matrix using either an existing personal access token or standard `/_matrix/client/v3/login` password.
 */
export async function loginMatrixWithSecret({ homeserverInput, secret }) {
  const cleanSecret = String(secret || '').trim();
  if (!cleanSecret) {
    throw new Error('Password or access token is required for direct credential login.');
  }
  const { homeserverUrl, mxidHint } = await resolveMatrixHomeserver(homeserverInput);

  // 1. Try verifying `secret` directly as a Matrix access token first if it looks like a token or no username was supplied
  const looksLikeToken = /^(syt_|mat_|mdat_)/i.test(cleanSecret) || (!mxidHint && cleanSecret.length >= 24);
  if (looksLikeToken) {
    try {
      const profile = await fetchMatrixProfile({ homeserverUrl, accessToken: cleanSecret });
      const acctKey = await matrixAccountKey(profile.userId);
      return {
        meta: {
          id: acctKey,
          platform: 'matrix',
          instanceUrl: homeserverUrl,
          serviceUrl: homeserverUrl,
          handle: profile.userId,
          acct: profile.userId,
          displayName: profile.displayName || profile.userId,
          avatar: profile.avatarMxc || '',
          userId: profile.userId,
        },
        secrets: {
          accessToken: cleanSecret,
          deviceId: profile.deviceId || '',
        },
      };
    } catch {
      if (!mxidHint) {
        throw new Error('Access token rejected by Matrix homeserver (or enter full @user:domain to log in with a password).');
      }
    }
  }

  // 2. Standard Matrix password login (`m.login.password`)
  try {
    const loginPayload = {
      type: 'm.login.password',
      identifier: { type: 'm.id.user', user: mxidHint || String(homeserverInput).trim() },
      password: cleanSecret,
      initial_device_display_name: 'LM-Sanctuary',
      refresh_token: true,
    };
    let loginRes;
    try {
      loginRes = await fetchWrapper(`${homeserverUrl}/_matrix/client/v3/login`, {
        method: 'POST',
        json: loginPayload,
        timeoutMs: 12000,
      });
    } catch (firstLoginErr) {
      // Fallback for older homeservers that reject unknown `refresh_token` field with 400
      if (firstLoginErr?.status === 400 && !/M_FORBIDDEN/i.test(String(firstLoginErr?.message || ''))) {
        const { refresh_token: _omit, ...legacyPayload } = loginPayload;
        loginRes = await fetchWrapper(`${homeserverUrl}/_matrix/client/v3/login`, {
          method: 'POST',
          json: legacyPayload,
          timeoutMs: 12000,
        });
      } else {
        throw firstLoginErr;
      }
    }
    const accessToken = String(loginRes?.access_token || '').trim();
    if (!accessToken) throw new Error('Matrix login returned no access_token.');
    const profile = await fetchMatrixProfile({ homeserverUrl, accessToken });
    const acctKey = await matrixAccountKey(profile.userId);
    return {
      meta: {
        id: acctKey,
        platform: 'matrix',
        instanceUrl: homeserverUrl,
        serviceUrl: homeserverUrl,
        handle: profile.userId,
        acct: profile.userId,
        displayName: profile.displayName || profile.userId,
        avatar: profile.avatarMxc || '',
        userId: profile.userId,
      },
      secrets: {
        accessToken,
        refreshToken: String(loginRes?.refresh_token || ''),
        deviceId: String(loginRes?.device_id || profile.deviceId || ''),
      },
    };
  } catch (err) {
    if (err?.status === 404 || /M_UNRECOGNIZED/i.test(String(err?.message || ''))) {
      // Server disables legacy password login in favor of OIDC; check if user pasted a raw access token
      try {
        const profile = await fetchMatrixProfile({ homeserverUrl, accessToken: cleanSecret });
        const acctKey = await matrixAccountKey(profile.userId);
        return {
          meta: {
            id: acctKey,
            platform: 'matrix',
            instanceUrl: homeserverUrl,
            serviceUrl: homeserverUrl,
            handle: profile.userId,
            acct: profile.userId,
            displayName: profile.displayName || profile.userId,
            avatar: profile.avatarMxc || '',
            userId: profile.userId,
          },
          secrets: {
            accessToken: cleanSecret,
            deviceId: profile.deviceId || '',
          },
        };
      } catch {
        throw new Error(
          `${homeserverUrl} uses SSO/OIDC authentication — leave Password/Token blank and click Connect Matrix to sign in via SSO.`
        );
      }
    }
    throw err;
  }
}

async function lazyLoadMatrixCrypto() {
  try {
    return await import('./matrixCrypto.js');
  } catch {
    return null;
  }
}

function isNodeRelativeVaultUrlError(err) {
  if (err?.status) return false;
  return /Failed to parse URL|Invalid URL/i.test(String(err?.cause?.message || err?.message || ''));
}

async function processCryptoToDeviceEvents(cryptoMod, accountId, state, toDeviceEvents) {
  if (!cryptoMod || !state || !Array.isArray(toDeviceEvents) || toDeviceEvents.length === 0) {
    return state;
  }
  if (typeof cryptoMod.decryptOlmToDevice !== 'function') return state;
  let importedNewKeys = false;
  for (const tdEv of toDeviceEvents) {
    if (!tdEv) continue;
    try {
      const dec = await cryptoMod.decryptOlmToDevice(state, tdEv);
      if (dec) importedNewKeys = true;
    } catch {
      // Ignore undecryptable or non-Olm to_device events
    }
  }
  if (importedNewKeys && accountId && typeof cryptoMod.saveVaultMatrixCryptoState === 'function') {
    try {
      await cryptoMod.saveVaultMatrixCryptoState(accountId, state);
    } catch (err) {
      if (!isNodeRelativeVaultUrlError(err)) throw err;
    }
  }
  return state;
}

async function tryDecryptMegolmTimelineEvent(cryptoMod, state, ev, roomId) {
  if (!cryptoMod || !state || typeof cryptoMod.decryptMegolmEvent !== 'function') return null;
  try {
    const dec = await cryptoMod.decryptMegolmEvent(state, ev, roomId);
    if (!dec || typeof dec !== 'object') return null;
    const inner = (dec.event && typeof dec.event === 'object')
      ? dec.event
      : (dec.plaintext && typeof dec.plaintext === 'object')
        ? dec.plaintext
        : dec;
    if (!inner?.type || !inner?.content || typeof inner.content !== 'object') return null;
    return {
      ...ev,
      type: String(inner.type),
      content: inner.content,
      _encrypted: true,
      _verified: dec.verified !== undefined ? Boolean(dec.verified) : true,
    };
  } catch {
    return null;
  }
}

function summarizeTimelineSnippet(events = [], ownUserId = '') {
  for (let i = events.length - 1; i >= 0; i -= 1) {
    const ev = events[i];
    if (!ev) continue;
    if (ev.type === 'm.room.encrypted') {
      return { snippet: 'Encrypted message', ts: Number(ev.origin_server_ts || 0) };
    }
    if (ev.type === 'm.room.message') {
      const rel = ev.content?.['m.relates_to'];
      const srcContent = rel?.rel_type === 'm.replace' && ev.content?.['m.new_content']
        ? ev.content['m.new_content']
        : ev.content;
      const rawBody = String(srcContent?.body || '');
      const body = (rel?.['m.in_reply_to']?.event_id ? stripMatrixReplyFallback(rawBody, '').body : rawBody).trim();
      if (!body) continue;
      const prefix = ev.sender && ev.sender === ownUserId ? 'You: ' : '';
      return { snippet: `${prefix}${body}`, ts: Number(ev.origin_server_ts || 0) };
    }
  }
  return { snippet: '', ts: 0 };
}

function updateRoomEphemeralStore(store, roomId, ephemeralEvents = []) {
  if (!Array.isArray(ephemeralEvents) || ephemeralEvents.length === 0) return;
  for (const ev of ephemeralEvents) {
    if (!ev || typeof ev !== 'object') continue;
    if (ev.type === 'm.typing') {
      const ids = Array.isArray(ev.content?.user_ids)
        ? ev.content.user_ids.map((u) => String(u || '').trim()).filter(Boolean)
        : [];
      store.typingByRoom.set(roomId, ids);
    } else if (ev.type === 'm.receipt' && ev.content && typeof ev.content === 'object') {
      let roomReceipts = store.receiptsByRoom.get(roomId);
      if (!roomReceipts) {
        roomReceipts = new Map();
        store.receiptsByRoom.set(roomId, roomReceipts);
      }
      for (const [eventId, receiptTypes] of Object.entries(ev.content)) {
        if (!eventId || !receiptTypes || typeof receiptTypes !== 'object') continue;
        for (const rType of ['m.read', 'm.read.private']) {
          const usersObj = receiptTypes[rType];
          if (!usersObj || typeof usersObj !== 'object') continue;
          for (const readerId of Object.keys(usersObj)) {
            if (!readerId) continue;
            for (const existingUsers of roomReceipts.values()) {
              existingUsers.delete(readerId);
            }
            let evUsers = roomReceipts.get(eventId);
            if (!evUsers) {
              evUsers = new Set();
              roomReceipts.set(eventId, evUsers);
            }
            evUsers.add(readerId);
          }
        }
      }
    }
  }
}

export async function ensureMatrixSyncFilter({
  homeserverUrl,
  userId,
  accountId = '',
  accessToken,
  refreshToken = '',
  tokenEndpoint = '',
  clientId = '',
  onSessionRefreshed = null,
}) {
  const inlineFilter = JSON.stringify(MATRIX_SYNC_FILTER_DEF);
  const cleanUser = String(userId || '').trim();
  if (!cleanUser) return inlineFilter;
  const store = getOrCreateMatrixSyncStore(homeserverUrl, cleanUser);
  if (store.filterId) return store.filterId;
  if (store.filterUnsupported) return inlineFilter;
  try {
    const res = await matrixAuthedRequest(
      `/_matrix/client/v3/user/${encodeURIComponent(cleanUser)}/filter`,
      {
        homeserverUrl,
        accountId,
        accessToken,
        refreshToken,
        tokenEndpoint,
        clientId,
        onSessionRefreshed,
        method: 'POST',
        json: MATRIX_SYNC_FILTER_DEF,
        timeoutMs: 8000,
      }
    );
    const fid = String(res?.filter_id || '').trim();
    if (fid) {
      store.filterId = fid;
      return fid;
    }
  } catch (err) {
    if (err?.needsReconnect || /invalid_grant|no refresh token is available/i.test(String(err?.message || ''))) {
      throw err;
    }
    // Minimal mock or homeserver without filter registration; fall back to inline JSON filter
  }
  store.filterUnsupported = true;
  return inlineFilter;
}

/**
 * Sync joined Matrix 1:1 DMs, collaboration rooms (skipping `m.space` containers), and pending invites.
 */
export async function listMatrixConversations({
  homeserverUrl,
  userId,
  accountId = '',
  accessToken,
  refreshToken = '',
  tokenEndpoint = '',
  clientId = '',
  onSessionRefreshed = null,
  since = undefined,
  timeout = 0,
  useIncremental = false,
}) {
  const store = getOrCreateMatrixSyncStore(homeserverUrl, userId);
  const filterParam = await ensureMatrixSyncFilter({
    homeserverUrl,
    userId,
    accountId,
    accessToken,
    refreshToken,
    tokenEndpoint,
    clientId,
    onSessionRefreshed,
  });

  const sinceToken = since !== undefined && since !== null && String(since) !== ''
    ? String(since)
    : (useIncremental && store.nextBatch ? store.nextBatch : '');
  const isIncremental = Boolean(sinceToken);
  const syncTimeout = isIncremental ? Math.max(0, Number(timeout) || 0) : 0;
  const syncQs = `timeout=${syncTimeout}${sinceToken ? `&since=${encodeURIComponent(sinceToken)}` : ''}&filter=${encodeURIComponent(filterParam)}`;

  const syncData = await matrixAuthedRequest(`/_matrix/client/v3/sync?${syncQs}`, {
    homeserverUrl,
    accountId,
    accessToken,
    refreshToken,
    tokenEndpoint,
    clientId,
    onSessionRefreshed,
    timeoutMs: Math.max(20000, syncTimeout + 15000),
  });

  if (!isIncremental) {
    store.directRoomToPeer.clear();
    store.invitesById.clear();
    store.roomsById.clear();
    store.spacesById.clear();
    store.typingByRoom.clear();
    store.receiptsByRoom.clear();
  }
  if (syncData?.next_batch) {
    store.nextBatch = String(syncData.next_batch);
  }

  // Lazy Megolm / Olm to_device processing when accountId is provided
  const toDeviceEvents = Array.isArray(syncData?.to_device?.events) ? syncData.to_device.events : [];
  const hasEncryptedTimeline = Object.values(syncData?.rooms?.join || {}).some(
    (j) => (j?.timeline?.events || []).some((e) => e?.type === 'm.room.encrypted')
  );
  let cryptoMod = null;
  let cryptoState = null;
  if (accountId && (toDeviceEvents.length > 0 || hasEncryptedTimeline)) {
    cryptoMod = await lazyLoadMatrixCrypto();
    if (cryptoMod && typeof cryptoMod.loadVaultMatrixCryptoState === 'function') {
      try {
        cryptoState = await cryptoMod.loadVaultMatrixCryptoState(accountId);
      } catch {
        cryptoState = null;
      }
      if (cryptoState && toDeviceEvents.length > 0) {
        cryptoState = await processCryptoToDeviceEvents(cryptoMod, accountId, cryptoState, toDeviceEvents);
      }
    }
  }

  for (const ev of syncData?.account_data?.events || []) {
    if (ev?.type === 'm.direct' && ev.content && typeof ev.content === 'object') {
      store.directRoomToPeer.clear();
      for (const [peerMxid, roomIds] of Object.entries(ev.content)) {
        if (!Array.isArray(roomIds)) continue;
        for (const rid of roomIds) {
          if (typeof rid === 'string' && rid) store.directRoomToPeer.set(rid, peerMxid);
        }
      }
    }
  }

  // Remove rooms in `rooms.leave`
  for (const roomId of Object.keys(syncData?.rooms?.leave || {})) {
    store.invitesById.delete(roomId);
    store.roomsById.delete(roomId);
    store.spacesById.delete(roomId);
    store.spaceHierarchyCache.delete(roomId);
    store.typingByRoom.delete(roomId);
    store.receiptsByRoom.delete(roomId);
  }

  // 1. Pending invitations (`rooms.invite`)
  for (const [roomId, invObj] of Object.entries(syncData?.rooms?.invite || {})) {
    store.roomsById.delete(roomId);
    store.spacesById.delete(roomId);
    const stateEvents = invObj?.invite_state?.events || [];
    const createEv = stateEvents.find((e) => e?.type === 'm.room.create');
    const isSpace = createEv?.content?.type === 'm.space';
    const nameEv = stateEvents.find((e) => e?.type === 'm.room.name');
    const aliasEv = stateEvents.find((e) => e?.type === 'm.room.canonical_alias');
    const roomAvatarEv = stateEvents.find((e) => e?.type === 'm.room.avatar' && e.content?.url);
    const memberEv = stateEvents.find(
      (e) => e?.type === 'm.room.member' && e.state_key === userId && e.sender && e.sender !== userId
    );
    const inviter = memberEv?.sender || store.directRoomToPeer.get(roomId) || '';
    const inviterMemberEv = inviter
      ? stateEvents.find((e) => e?.type === 'm.room.member' && e.state_key === inviter && e.content?.avatar_url)
      : null;
    const roomName = String(nameEv?.content?.name || '').trim();
    const alias = String(aliasEv?.content?.alias || '').trim();
    const label = roomName || alias || inviter || roomId;
    const avatar = String(
      roomAvatarEv?.content?.url || memberEv?.content?.avatar_url || inviterMemberEv?.content?.avatar_url || ''
    ).trim();

    store.invitesById.set(roomId, {
      id: roomId,
      network: 'matrix',
      displayName: isSpace ? `${label} (Space)` : label,
      handle: alias || inviter || roomId,
      avatar,
      snippet: isSpace
        ? 'Space invitation — accept to see cooperative rooms'
        : (inviter ? `Invited by ${inviter}` : 'Room invitation'),
      unread: true,
      unreadCount: 1,
      status: 'request',
      isInvite: true,
      isSpace,
      isRoom: !store.directRoomToPeer.has(roomId),
      encrypted: stateEvents.some((e) => e?.type === 'm.room.encryption'),
      updatedAtMs: Number(memberEv?.origin_server_ts || Date.now()),
    });
  }

  // 2. Joined rooms, DMs, and Space containers (`rooms.join`)
  const dirtySpaceIds = new Set();
  for (const [roomId, joinObj] of Object.entries(syncData?.rooms?.join || {})) {
    store.invitesById.delete(roomId);
    const timelineEvents = Array.isArray(joinObj?.timeline?.events) ? joinObj.timeline.events : [];
    const stateEvents = [
      ...(joinObj?.state?.events || []),
      ...timelineEvents.filter((e) => e?.state_key !== undefined),
    ];
    updateRoomEphemeralStore(store, roomId, joinObj?.ephemeral?.events);

    const createEv = stateEvents.find((e) => e?.type === 'm.room.create');
    const isSpace = createEv?.content?.type === 'm.space' || store.spacesById.has(roomId);
    if (isSpace) {
      const prevSpace = store.spacesById.get(roomId) || {
        id: roomId,
        name: '',
        viaByChild: new Map(),
      };
      const spaceNameEv = stateEvents.find((e) => e?.type === 'm.room.name' && e.content?.name);
      if (spaceNameEv?.content?.name) {
        prevSpace.name = String(spaceNameEv.content.name).trim();
      }
      let sawChildStateChange = false;
      for (const e of stateEvents) {
        if (e?.type === 'm.space.child' && e.state_key) {
          sawChildStateChange = true;
          if (Array.isArray(e.content?.via) && e.content.via.length > 0) {
            prevSpace.viaByChild.set(String(e.state_key), e.content.via.map(String).filter(Boolean));
          } else {
            prevSpace.viaByChild.delete(String(e.state_key));
          }
        }
      }
      if (!store.spaceHierarchyCache.has(roomId) || sawChildStateChange) {
        dirtySpaceIds.add(roomId);
      }
      store.spacesById.set(roomId, prevSpace);
      continue;
    }

    const rec = store.roomsById.get(roomId) || {
      id: roomId,
      encrypted: false,
      roomName: '',
      roomAlias: '',
      roomAvatar: '',
      membersByUserId: new Map(),
      joinedCount: 0,
      heroes: [],
      snippet: '',
      updatedAtMs: 0,
      unreadCount: 0,
    };

    if (
      stateEvents.some((e) => e?.type === 'm.room.encryption')
      || timelineEvents.some((e) => e?.type === 'm.room.encrypted')
    ) {
      rec.encrypted = true;
    }
    const nameEv = stateEvents.find((e) => e?.type === 'm.room.name' && e.content?.name !== undefined);
    if (nameEv) rec.roomName = String(nameEv.content?.name || '').trim();
    const aliasEv = stateEvents.find((e) => e?.type === 'm.room.canonical_alias' && e.content?.alias !== undefined);
    if (aliasEv) rec.roomAlias = String(aliasEv.content?.alias || '').trim();
    const roomAvatarEv = stateEvents.find((e) => e?.type === 'm.room.avatar' && e.content?.url !== undefined);
    if (roomAvatarEv) rec.roomAvatar = String(roomAvatarEv.content?.url || '').trim();

    for (const e of stateEvents) {
      if (e?.type === 'm.room.member' && e.state_key) {
        const uid = String(e.state_key);
        const prevM = rec.membersByUserId.get(uid) || { membership: '', displayName: '', avatarUrl: '' };
        rec.membersByUserId.set(uid, {
          membership: String(e.content?.membership || prevM.membership || ''),
          displayName: e.content?.displayname !== undefined ? String(e.content.displayname || '').trim() : prevM.displayName,
          avatarUrl: e.content?.avatar_url !== undefined ? String(e.content.avatar_url || '').trim() : prevM.avatarUrl,
        });
      }
    }

    if (joinObj?.summary?.['m.joined_member_count'] !== undefined) {
      rec.joinedCount = Number(joinObj.summary['m.joined_member_count'] || 0);
    }
    if (Array.isArray(joinObj?.summary?.['m.heroes'])) {
      rec.heroes = joinObj.summary['m.heroes'].map(String).filter(Boolean);
    }

    if (timelineEvents.length > 0) {
      let resolvedTimeline = timelineEvents;
      if (cryptoMod && cryptoState && timelineEvents.some((e) => e?.type === 'm.room.encrypted')) {
        resolvedTimeline = await Promise.all(
          timelineEvents.map(async (ev) => {
            if (ev?.type !== 'm.room.encrypted') return ev;
            return (await tryDecryptMegolmTimelineEvent(cryptoMod, cryptoState, ev, roomId)) || ev;
          })
        );
      }
      const { snippet, ts } = summarizeTimelineSnippet(resolvedTimeline, userId);
      if (snippet) rec.snippet = snippet;
      if (ts > 0) rec.updatedAtMs = Math.max(rec.updatedAtMs || 0, ts);
    }

    if (joinObj?.unread_notifications?.notification_count !== undefined) {
      rec.unreadCount = Number(joinObj.unread_notifications.notification_count || 0);
    }

    store.roomsById.set(roomId, rec);
  }

  const convos = [];
  for (const [roomId, invConvo] of store.invitesById.entries()) {
    convos.push({
      ...invConvo,
      isRoom: !store.directRoomToPeer.has(roomId),
    });
  }

  const knownRoomIds = new Set(convos.map((c) => c.id));
  const joinedRoomIds = [];
  for (const [roomId, rec] of store.roomsById.entries()) {
    knownRoomIds.add(roomId);
    joinedRoomIds.push(roomId);

    let peerMxid = store.directRoomToPeer.get(roomId) || '';
    const joinedMembers = [...rec.membersByUserId.entries()].filter(([, m]) => m.membership === 'join');
    const otherMembers = joinedMembers.filter(([uid]) => uid && uid !== userId);
    if (!peerMxid && !rec.roomName && (rec.joinedCount === 2 || otherMembers.length === 1)) {
      peerMxid = otherMembers[0]?.[0] || rec.heroes[0] || '';
    }
    const peerInfo = peerMxid ? rec.membersByUserId.get(peerMxid) : null;
    const peerDisplayName = String(peerInfo?.displayName || '').trim();
    const peerAvatar = String(peerInfo?.avatarUrl || '').trim();
    const isDirect = Boolean(peerMxid && !rec.roomName);
    const displayName = rec.roomName || peerDisplayName || rec.roomAlias || peerMxid || roomId;
    const handle = isDirect ? peerMxid : (rec.roomAlias || roomId);
    const avatar = isDirect ? (peerAvatar || rec.roomAvatar) : (rec.roomAvatar || peerAvatar);

    convos.push({
      id: roomId,
      network: 'matrix',
      displayName,
      handle,
      avatar,
      snippet: rec.snippet || (rec.encrypted ? 'Encrypted room' : (isDirect ? 'Direct Matrix chat' : 'Matrix room')),
      unread: rec.unreadCount > 0,
      unreadCount: rec.unreadCount,
      status: 'accepted',
      isInvite: false,
      isRoom: !isDirect,
      encrypted: rec.encrypted,
      updatedAtMs: rec.updatedAtMs,
    });
  }

  // 3. Discover available channels inside joined Matrix Spaces (`/_matrix/client/v1/rooms/{spaceId}/hierarchy`)
  const joinedSpaces = [...store.spacesById.values()];
  if (joinedSpaces.length > 0) {
    const hierarchies = await Promise.all(
      joinedSpaces.slice(0, 6).map(async (sp) => {
        const shouldFetch = !isIncremental || !store.spaceHierarchyCache.has(sp.id) || dirtySpaceIds.has(sp.id);
        if (!shouldFetch) {
          return { space: sp, rooms: store.spaceHierarchyCache.get(sp.id) || [] };
        }
        try {
          const res = await matrixAuthedRequest(
            `/_matrix/client/v1/rooms/${encodeURIComponent(sp.id)}/hierarchy?limit=50&max_depth=2`,
            {
              homeserverUrl,
              accessToken,
              refreshToken,
              tokenEndpoint,
              clientId,
              onSessionRefreshed,
              timeoutMs: 12000,
            }
          );
          const rooms = Array.isArray(res?.rooms) ? res.rooms : [];
          store.spaceHierarchyCache.set(sp.id, rooms);
          return { space: sp, rooms };
        } catch {
          return { space: sp, rooms: store.spaceHierarchyCache.get(sp.id) || [] };
        }
      })
    );
    for (const { space, rooms } of hierarchies) {
      const viaFromParents = new Map(space.viaByChild);
      for (const r of rooms) {
        for (const ch of Array.isArray(r?.children_state) ? r.children_state : []) {
          if (ch?.state_key && Array.isArray(ch?.content?.via) && ch.content.via.length > 0 && !viaFromParents.has(ch.state_key)) {
            viaFromParents.set(String(ch.state_key), ch.content.via.map(String).filter(Boolean));
          }
        }
      }
      for (const r of rooms) {
        const rid = String(r?.room_id || '').trim();
        if (!rid || rid === space.id || r?.room_type === 'm.space' || knownRoomIds.has(rid)) continue;
        knownRoomIds.add(rid);
        const alias = String(r?.canonical_alias || '').trim();
        const name = String(r?.name || alias || rid).trim();
        const topic = String(r?.topic || '').replace(/\s+/g, ' ').trim();
        const members = Number(r?.num_joined_members || 0);
        const viaServers = viaFromParents.get(rid) || [];
        const prefix = space.name ? `${space.name} · ` : '';
        convos.push({
          id: rid,
          network: 'matrix',
          displayName: name,
          handle: alias || rid,
          avatar: String(r?.avatar_url || '').trim(),
          snippet: topic
            ? `${prefix}${topic}`.slice(0, 140)
            : `${prefix}${members > 0 ? `${members} members · ` : ''}Tap to join channel`,
          unread: false,
          unreadCount: 0,
          status: 'space_room',
          isInvite: false,
          isSpaceRoom: true,
          isRoom: true,
          viaServers,
          encrypted: false,
          updatedAtMs: 0,
        });
      }
    }
  }

  convos.sort((a, b) => (b.updatedAtMs || 0) - (a.updatedAtMs || 0));
  return {
    nextBatch: store.nextBatch,
    conversations: convos,
    spaceIds: joinedSpaces.map((s) => s.id),
    joinedRoomIds,
  };
}

export function stripMatrixReplyFallback(body = '', formattedHtml = '') {
  const rawBody = String(body ?? '');
  const normalized = rawBody.replace(/\r\n/g, '\n');
  const lines = normalized.split('\n');
  let idx = 0;
  while (idx < lines.length && lines[idx].startsWith('>')) {
    idx += 1;
  }
  if (idx > 0 && idx < lines.length && lines[idx].trim() === '') {
    idx += 1;
  }
  const cleanBody = idx > 0 ? lines.slice(idx).join('\n') : rawBody;
  const cleanHtml = String(formattedHtml ?? '').replace(/^\s*<mx-reply>[\s\S]*?<\/mx-reply>\s*/i, '');
  return { body: cleanBody, formattedHtml: cleanHtml };
}

function parseReplyFallbackHeader(rawBody) {
  const lines = String(rawBody || '').replace(/\r\n/g, '\n').split('\n');
  const quoteLines = [];
  for (const line of lines) {
    if (!line.startsWith('>')) break;
    quoteLines.push(line.replace(/^>\s?/, ''));
  }
  if (quoteLines.length === 0) return { sender: '', text: '' };
  const match = /^(?:\*\s+)?<([^>\s]+)>\s*(.*)$/.exec(quoteLines[0]);
  if (match) {
    const rest = [match[2], ...quoteLines.slice(1)].filter((s, i) => i === 0 || s !== '').join(' ').trim();
    return { sender: match[1], text: rest };
  }
  return { sender: '', text: quoteLines.join(' ').trim() };
}

export async function fetchMatrixMediaBlobUrl({
  homeserverUrl,
  mxcUri,
  encryptedFile = null,
  mimeType = '',
  accessToken,
  refreshToken = '',
  tokenEndpoint = '',
  clientId = '',
  onSessionRefreshed = null,
}) {
  const resolvedMxc = mxcUri || encryptedFile?.url || '';
  const parsed = parseMatrixMxcUri(resolvedMxc);
  if (!parsed) return '';
  const encServer = encodeURIComponent(parsed.serverName);
  const encMedia = encodeURIComponent(parsed.mediaId);

  let mediaRes = null;
  for (const path of [
    `/_matrix/client/v1/media/download/${encServer}/${encMedia}`,
    `/_matrix/media/v3/download/${encServer}/${encMedia}`,
  ]) {
    try {
      mediaRes = await matrixAuthedRequest(path, {
        homeserverUrl,
        accessToken,
        refreshToken,
        tokenEndpoint,
        clientId,
        onSessionRefreshed,
        rawResponse: true,
      });
      break;
    } catch {
      // Try legacy media route if v1.11 authenticated media is unsupported on older homeserver
    }
  }
  if (!mediaRes) return '';

  if (encryptedFile && typeof encryptedFile === 'object') {
    const buf = await mediaRes.arrayBuffer();
    const cryptoMod = await import('./matrixCrypto.js');
    const plainBytes = await cryptoMod.decryptMatrixAttachment(buf, encryptedFile);
    const blob = new Blob([plainBytes], {
      type: mimeType || encryptedFile?.mimetype || 'application/octet-stream',
    });
    return typeof URL?.createObjectURL === 'function' ? URL.createObjectURL(blob) : '';
  }

  const blob = await mediaRes.blob();
  if (typeof URL?.createObjectURL === 'function') {
    return URL.createObjectURL(blob);
  }
  return '';
}

export async function fetchMatrixThumbnailBlobUrl({
  homeserverUrl,
  mxcUri,
  width = 480,
  height = 360,
  method = 'scale',
  encryptedFile = null,
  mimeType = '',
  accessToken,
  refreshToken = '',
  tokenEndpoint = '',
  clientId = '',
  onSessionRefreshed = null,
}) {
  if (encryptedFile && typeof encryptedFile === 'object') {
    return fetchMatrixMediaBlobUrl({
      homeserverUrl,
      mxcUri: mxcUri || encryptedFile.url || '',
      encryptedFile,
      mimeType,
      accessToken,
      refreshToken,
      tokenEndpoint,
      clientId,
      onSessionRefreshed,
    });
  }
  const parsed = parseMatrixMxcUri(mxcUri);
  if (!parsed) return '';
  const encServer = encodeURIComponent(parsed.serverName);
  const encMedia = encodeURIComponent(parsed.mediaId);
  const qs = `width=${Math.max(1, Math.round(Number(width) || 480))}&height=${Math.max(1, Math.round(Number(height) || 360))}&method=${encodeURIComponent(method || 'scale')}`;

  for (const path of [
    `/_matrix/client/v1/media/thumbnail/${encServer}/${encMedia}?${qs}`,
    `/_matrix/media/v3/thumbnail/${encServer}/${encMedia}?${qs}`,
  ]) {
    try {
      const res = await matrixAuthedRequest(path, {
        homeserverUrl,
        accessToken,
        refreshToken,
        tokenEndpoint,
        clientId,
        onSessionRefreshed,
        rawResponse: true,
      });
      const blob = await res.blob();
      if (typeof URL?.createObjectURL === 'function') {
        return URL.createObjectURL(blob);
      }
      return '';
    } catch {
      // Probe next thumbnail endpoint before falling back to full media download
    }
  }

  return fetchMatrixMediaBlobUrl({
    homeserverUrl,
    mxcUri,
    mimeType,
    accessToken,
    refreshToken,
    tokenEndpoint,
    clientId,
    onSessionRefreshed,
  });
}

export async function getMatrixRoomMessages({
  homeserverUrl,
  roomId,
  ownUserId = '',
  accountId = '',
  fromToken = '',
  accessToken,
  refreshToken = '',
  tokenEndpoint = '',
  clientId = '',
  onSessionRefreshed = null,
  limit = 50,
}) {
  const encRoom = encodeURIComponent(roomId);
  const authOpts = {
    homeserverUrl,
    accessToken,
    refreshToken,
    tokenEndpoint,
    clientId,
    onSessionRefreshed,
  };
  const fromParam = fromToken ? `&from=${encodeURIComponent(fromToken)}` : '';
  const [res, membersRes] = await Promise.all([
    matrixAuthedRequest(
      `/_matrix/client/v3/rooms/${encRoom}/messages?dir=b&limit=${Number(limit) || 50}${fromParam}`,
      authOpts
    ),
    matrixAuthedRequest(
      `/_matrix/client/v3/rooms/${encRoom}/joined_members`,
      { ...authOpts, timeoutMs: 10000 }
    ).catch(() => ({ joined: {} })),
  ]);

  const memberProfiles = new Map();
  if (membersRes?.joined && typeof membersRes.joined === 'object') {
    for (const [uid, info] of Object.entries(membersRes.joined)) {
      if (!uid) continue;
      memberProfiles.set(String(uid), {
        displayName: String(info?.display_name || '').trim(),
        avatarMxc: String(info?.avatar_url || '').trim(),
      });
    }
  }

  const rawChunk = Array.isArray(res?.chunk) ? [...res.chunk].reverse() : [];
  for (const ev of [...(Array.isArray(res?.state) ? res.state : []), ...rawChunk]) {
    if (ev?.type === 'm.room.member' && ev.state_key) {
      const uid = String(ev.state_key);
      const prev = memberProfiles.get(uid) || { displayName: '', avatarMxc: '' };
      const dn = String(ev.content?.displayname || '').trim();
      const av = String(ev.content?.avatar_url || '').trim();
      memberProfiles.set(uid, {
        displayName: dn || prev.displayName,
        avatarMxc: av || prev.avatarMxc,
      });
    }
  }

  const redactedEventIds = new Set();
  for (const ev of rawChunk) {
    if (!ev) continue;
    if (ev.type === 'm.room.redaction') {
      const targetId = String(ev.redacts || ev.content?.redacts || '').trim();
      if (targetId) redactedEventIds.add(targetId);
    }
    if (ev.unsigned?.redacted_because && ev.event_id) {
      redactedEventIds.add(String(ev.event_id));
    }
  }
  const isEventRedacted = (ev) => Boolean(
    (ev?.event_id && redactedEventIds.has(String(ev.event_id))) || ev?.unsigned?.redacted_because
  );

  let hasEncryptedEvents = false;
  let hasUndecryptedEvents = false;
  const sawEncrypted = rawChunk.some((ev) => ev?.type === 'm.room.encrypted');
  let cryptoMod = null;
  let cryptoState = null;
  if (sawEncrypted && accountId) {
    cryptoMod = await lazyLoadMatrixCrypto();
    if (cryptoMod && typeof cryptoMod.loadVaultMatrixCryptoState === 'function') {
      try {
        cryptoState = await cryptoMod.loadVaultMatrixCryptoState(accountId);
      } catch {
        cryptoState = null;
      }
    }
  }

  const chunk = [];
  for (const ev of rawChunk) {
    if (!ev) continue;
    if (ev.type === 'm.room.encrypted') {
      hasEncryptedEvents = true;
      if (isEventRedacted(ev)) {
        chunk.push(ev);
        continue;
      }
      const decrypted = await tryDecryptMegolmTimelineEvent(cryptoMod, cryptoState, ev, roomId);
      if (decrypted) {
        chunk.push(decrypted);
      } else {
        hasUndecryptedEvents = true;
        chunk.push(ev);
      }
    } else {
      chunk.push(ev);
    }
  }

  const reactionsByTarget = new Map();
  for (const ev of chunk) {
    if (!ev || ev.type !== 'm.reaction' || !ev.content) continue;
    if (isEventRedacted(ev)) continue;
    const rel = ev.content['m.relates_to'];
    if (!rel || rel.rel_type !== 'm.annotation') continue;
    const targetId = String(rel.event_id || '').trim();
    const emoji = String(rel.key || '').trim();
    if (!targetId || !emoji) continue;
    let byEmoji = reactionsByTarget.get(targetId);
    if (!byEmoji) {
      byEmoji = new Map();
      reactionsByTarget.set(targetId, byEmoji);
    }
    let entry = byEmoji.get(emoji);
    if (!entry) {
      entry = { emoji, count: 0, senders: [], reactedByMe: false, ownReactionEventId: '' };
      byEmoji.set(emoji, entry);
    }
    const sender = String(ev.sender || '');
    if (sender && entry.senders.includes(sender)) continue;
    entry.count += 1;
    if (sender) entry.senders.push(sender);
    if (ownUserId && sender === ownUserId) {
      entry.reactedByMe = true;
      if (ev.event_id) entry.ownReactionEventId = String(ev.event_id);
    }
  }

  const messages = [];
  const messagesById = new Map();
  const replyLookupById = new Map();
  let lastEventId = '';

  for (const ev of chunk) {
    if (!ev) continue;
    const evId = String(ev.event_id || '');
    if (evId) lastEventId = evId;
    const sender = String(ev.sender || '');
    const profile = memberProfiles.get(sender);

    if (isEventRedacted(ev)) {
      if (evId && (ev.type === 'm.room.message' || ev.type === 'm.room.encrypted')) {
        replyLookupById.set(evId, {
          sender,
          senderDisplayName: profile?.displayName || '',
          text: '[Message deleted]',
          redacted: true,
        });
      }
      continue;
    }

    if (ev.type === 'm.room.encrypted') {
      continue;
    }
    if (ev.type !== 'm.room.message' || !ev.content) continue;

    const rel = ev.content['m.relates_to'];
    if (rel?.rel_type === 'm.replace' && rel.event_id) {
      const targetId = String(rel.event_id);
      const targetMsg = messagesById.get(targetId);
      if (targetMsg && sender && sender === targetMsg.sender) {
        const newContent = (ev.content['m.new_content'] && typeof ev.content['m.new_content'] === 'object')
          ? ev.content['m.new_content']
          : ev.content;
        const rawEditBody = String(newContent.body || '');
        const rawEditHtml = newContent.format === 'org.matrix.custom.html' || newContent.formatted_body
          ? String(newContent.formatted_body || '')
          : '';
        const cleanedEdit = (targetMsg.replyTo && (!ev.content['m.new_content'] || /<mx-reply>/i.test(rawEditHtml)))
          ? stripMatrixReplyFallback(rawEditBody, rawEditHtml)
          : { body: rawEditBody, formattedHtml: rawEditHtml };
        const nextMsgtype = String(newContent.msgtype || targetMsg.msgtype || 'm.text');
        targetMsg.msgtype = nextMsgtype;
        targetMsg.text = nextMsgtype === 'm.emote' ? `* ${sender} ${cleanedEdit.body}` : cleanedEdit.body;
        targetMsg.html = cleanedEdit.formattedHtml;
        targetMsg.edited = true;
        targetMsg.editedAt = Number(ev.origin_server_ts || 0);
        const lookup = replyLookupById.get(targetId);
        if (lookup && !lookup.redacted) {
          lookup.text = targetMsg.text;
        }
      }
      continue;
    }

    const replyId = String(rel?.['m.in_reply_to']?.event_id || '').trim();
    const msgtype = String(ev.content.msgtype || 'm.text');
    const rawBody = String(ev.content.body || '');
    const rawHtml = ev.content.format === 'org.matrix.custom.html'
      ? String(ev.content.formatted_body || '')
      : '';
    const { body, formattedHtml } = replyId
      ? stripMatrixReplyFallback(rawBody, rawHtml)
      : { body: rawBody, formattedHtml: rawHtml };

    let replyTo = null;
    if (replyId) {
      const parentMeta = replyLookupById.get(replyId);
      if (parentMeta) {
        replyTo = {
          eventId: replyId,
          sender: parentMeta.sender,
          senderDisplayName: parentMeta.senderDisplayName || memberProfiles.get(parentMeta.sender)?.displayName || '',
          text: parentMeta.redacted ? '[Message deleted]' : String(parentMeta.text || ''),
        };
      } else {
        const quoted = parseReplyFallbackHeader(rawBody);
        replyTo = {
          eventId: replyId,
          sender: quoted.sender,
          senderDisplayName: (quoted.sender && memberProfiles.get(quoted.sender)?.displayName) || '',
          text: quoted.text,
        };
      }
    }

    const encryptedFile = ev.content.file && typeof ev.content.file === 'object' ? ev.content.file : null;
    const directMxc = typeof ev.content.url === 'string' && ev.content.url.startsWith('mxc://')
      ? ev.content.url
      : '';
    const encFileMxc = typeof encryptedFile?.url === 'string' && encryptedFile.url.startsWith('mxc://')
      ? encryptedFile.url
      : '';
    const mxcUrl = directMxc || encFileMxc;
    const mimeType = String(ev.content.info?.mimetype || encryptedFile?.mimetype || '');
    const fileSize = Number(ev.content.info?.size || 0);
    const fileName = body || 'attachment';

    const msgReactionMap = new Map(reactionsByTarget.get(evId) || []);
    const bundledAnnotations = ev.unsigned?.['m.relations']?.['m.annotation']?.chunk;
    if (Array.isArray(bundledAnnotations)) {
      for (const ann of bundledAnnotations) {
        if (!ann || (ann.type && ann.type !== 'm.reaction')) continue;
        const emoji = String(ann.key || '').trim();
        const count = Number(ann.count || 0);
        if (!emoji || count <= 0 || msgReactionMap.has(emoji)) continue;
        msgReactionMap.set(emoji, {
          emoji,
          count,
          senders: [],
          reactedByMe: false,
          ownReactionEventId: '',
        });
      }
    }

    const displayText = msgtype === 'm.emote' ? `* ${ev.sender} ${body}` : body;
    const msgItem = {
      id: evId,
      sender,
      senderDisplayName: profile?.displayName || '',
      senderAvatar: profile?.avatarMxc || '',
      msgtype,
      text: displayText,
      html: formattedHtml,
      mxcUrl,
      encryptedFile,
      mimeType,
      fileSize,
      fileName,
      replyTo,
      edited: false,
      editedAt: 0,
      encrypted: Boolean(ev._encrypted || encryptedFile),
      verified: Boolean(ev._verified),
      timestamp: Number(ev.origin_server_ts || 0),
      reactions: [...msgReactionMap.values()],
    };

    const bundledReplace = ev.unsigned?.['m.relations']?.['m.replace'];
    if (bundledReplace && bundledReplace.sender === sender && !isEventRedacted(bundledReplace)) {
      const bContent = bundledReplace.content?.['m.new_content'] || bundledReplace.content;
      if (bContent && typeof bContent === 'object') {
        const bBody = String(bContent.body || '');
        const bHtml = bContent.format === 'org.matrix.custom.html' || bContent.formatted_body
          ? String(bContent.formatted_body || '')
          : '';
        msgItem.text = msgItem.msgtype === 'm.emote' ? `* ${sender} ${bBody}` : bBody;
        msgItem.html = bHtml;
        msgItem.edited = true;
        msgItem.editedAt = Number(bundledReplace.origin_server_ts || 0);
      }
    }

    messages.push(msgItem);
    if (evId) {
      messagesById.set(evId, msgItem);
      replyLookupById.set(evId, {
        sender,
        senderDisplayName: msgItem.senderDisplayName,
        text: msgItem.text,
        redacted: false,
      });
    }
  }

  if (lastEventId && !fromToken) {
    void matrixAuthedRequest(`/_matrix/client/v3/rooms/${encRoom}/read_markers`, {
      ...authOpts,
      method: 'POST',
      json: {
        'm.fully_read': lastEventId,
        'm.read': lastEventId,
      },
    }).catch(() => {});
  }

  const memberDisplayNames = {};
  for (const [uid, prof] of memberProfiles.entries()) {
    if (prof?.displayName) {
      memberDisplayNames[uid] = prof.displayName;
    }
  }

  return {
    messages,
    memberDisplayNames,
    hasEncryptedEvents,
    hasUndecryptedEvents,
    nextToken: String(res?.end || ''),
    prevToken: String(res?.start || ''),
  };
}

export async function sendMatrixReaction({
  homeserverUrl,
  roomId,
  targetEventId,
  emoji,
  accessToken,
  refreshToken = '',
  tokenEndpoint = '',
  clientId = '',
  onSessionRefreshed = null,
}) {
  if (!roomId || !targetEventId || !emoji) {
    throw new Error('Room ID, target event ID, and reaction emoji are required.');
  }
  const encRoom = encodeURIComponent(roomId);
  const txnId = `r${Date.now()}.${randomChars(8)}`;
  return matrixAuthedRequest(
    `/_matrix/client/v3/rooms/${encRoom}/send/m.reaction/${encodeURIComponent(txnId)}`,
    {
      homeserverUrl,
      accessToken,
      refreshToken,
      tokenEndpoint,
      clientId,
      onSessionRefreshed,
      method: 'PUT',
      json: {
        'm.relates_to': {
          rel_type: 'm.annotation',
          event_id: targetEventId,
          key: emoji,
        },
      },
    }
  );
}

export async function redactMatrixEvent({
  homeserverUrl,
  roomId,
  eventId,
  reason = '',
  accessToken,
  refreshToken = '',
  tokenEndpoint = '',
  clientId = '',
  onSessionRefreshed = null,
}) {
  if (!roomId || !eventId) {
    throw new Error('Room ID and event ID are required to redact.');
  }
  const encRoom = encodeURIComponent(roomId);
  const encEvent = encodeURIComponent(eventId);
  const txnId = `d${Date.now()}.${randomChars(8)}`;
  return matrixAuthedRequest(
    `/_matrix/client/v3/rooms/${encRoom}/redact/${encEvent}/${encodeURIComponent(txnId)}`,
    {
      homeserverUrl,
      accessToken,
      refreshToken,
      tokenEndpoint,
      clientId,
      onSessionRefreshed,
      method: 'PUT',
      json: reason ? { reason } : {},
    }
  );
}

function inferMatrixMediaMsgtype(mimeType = '') {
  const m = String(mimeType || '').toLowerCase();
  if (m.startsWith('image/')) return 'm.image';
  if (m.startsWith('video/')) return 'm.video';
  if (m.startsWith('audio/')) return 'm.audio';
  return 'm.file';
}

function buildMatrixReplyFallbackBody(replyTo, replyText) {
  const sender = String(replyTo?.sender || '').trim();
  const quotedLines = String(replyTo?.text || '').replace(/\r\n/g, '\n').split('\n');
  const firstLine = sender
    ? `> <${sender}> ${quotedLines[0] || ''}`.trimEnd()
    : `> ${quotedLines[0] || ''}`.trimEnd();
  const restLines = quotedLines.slice(1).map((line) => `> ${line}`.trimEnd());
  return `${[firstLine, ...restLines].join('\n')}\n\n${replyText}`;
}

async function sendEncryptedMatrixRoomEvent({
  homeserverUrl,
  roomId,
  accountId,
  ownUserId = '',
  deviceId = '',
  eventType = 'm.room.message',
  content,
  txnId,
  accessToken,
  refreshToken = '',
  tokenEndpoint = '',
  clientId = '',
  onSessionRefreshed = null,
}) {
  const cryptoMod = await import('./matrixCrypto.js');
  const authOpts = {
    homeserverUrl,
    accessToken,
    refreshToken,
    tokenEndpoint,
    clientId,
    onSessionRefreshed,
  };
  const encRoom = encodeURIComponent(roomId);

  let state = null;
  try {
    state = await cryptoMod.loadVaultMatrixCryptoState(accountId);
  } catch (err) {
    if (!isNodeRelativeVaultUrlError(err)) throw err;
  }
  if (!state && ownUserId && deviceId && typeof cryptoMod.ensureMatrixDeviceIdentity === 'function') {
    const ensured = await cryptoMod.ensureMatrixDeviceIdentity({
      accountId,
      userId: ownUserId,
      deviceId,
    });
    state = ensured?.state || ensured;
    const uploadPayload = ensured?.uploadPayload
      || (typeof cryptoMod.buildKeysUploadPayload === 'function' ? cryptoMod.buildKeysUploadPayload(state) : null);
    if (uploadPayload) {
      await matrixAuthedRequest('/_matrix/client/v3/keys/upload', {
        ...authOpts,
        method: 'POST',
        json: uploadPayload,
      }).catch(() => {});
    }
  }
  if (!state) {
    throw new Error('Matrix E2EE device session is not initialized.');
  }

  const ownUid = String(ownUserId || state.userId || '');
  const ownDid = String(deviceId || state.deviceId || '');
  const existingOutSession = state.outboundMegolmSessions?.[roomId];
  const needsKeyShare = !existingOutSession || !existingOutSession.shared;

  const encRes = await cryptoMod.encryptMegolmEvent(state, {
    roomId,
    deviceId: ownDid,
    plaintextType: eventType,
    plaintextContent: content,
  });

  if (needsKeyShare && encRes?.roomKeyPayload) {
    const membersRes = await matrixAuthedRequest(
      `/_matrix/client/v3/rooms/${encRoom}/joined_members`,
      { ...authOpts, timeoutMs: 10000 }
    ).catch(() => ({ joined: {} }));
    const memberSet = new Set(Object.keys(membersRes?.joined || {}).filter(Boolean));
    if (ownUid) memberSet.add(ownUid);

    if (memberSet.size > 0) {
      const keysRes = await matrixAuthedRequest('/_matrix/client/v3/keys/query', {
        ...authOpts,
        method: 'POST',
        json: { device_keys: Object.fromEntries([...memberSet].map((u) => [u, []])) },
      }).catch(() => ({ device_keys: {} }));

      const targets = [];
      const claimReq = {};
      for (const [uid, devs] of Object.entries(keysRes?.device_keys || {})) {
        if (!devs || typeof devs !== 'object') continue;
        for (const [did, devObj] of Object.entries(devs)) {
          if (!did || (uid === ownUid && did === ownDid)) continue;
          const curveKey = String(devObj?.keys?.[`curve25519:${did}`] || '');
          const edKey = String(devObj?.keys?.[`ed25519:${did}`] || '');
          if (!curveKey || !edKey) continue;
          const peerSessions = state.olmSessions?.[curveKey];
          const hasOlm = Array.isArray(peerSessions) && peerSessions.length > 0;
          if (!hasOlm) {
            if (!claimReq[uid]) claimReq[uid] = {};
            claimReq[uid][did] = 'signed_curve25519';
          }
          targets.push({ userId: uid, deviceId: did, curveKey, edKey, hasOlm });
        }
      }

      let claimedOtks = {};
      if (Object.keys(claimReq).length > 0) {
        const claimRes = await matrixAuthedRequest('/_matrix/client/v3/keys/claim', {
          ...authOpts,
          method: 'POST',
          json: { one_time_keys: claimReq, timeout: 10000 },
        }).catch(() => ({ one_time_keys: {} }));
        claimedOtks = claimRes?.one_time_keys || {};
      }

      const toDeviceMessages = {};
      for (const t of targets) {
        try {
          let olmMsg = null;
          if (t.hasOlm && typeof cryptoMod.encryptOlmNormalToDevice === 'function') {
            olmMsg = await cryptoMod.encryptOlmNormalToDevice(state, {
              recipientUserId: t.userId,
              recipientDeviceId: t.deviceId,
              recipientCurve25519Key: t.curveKey,
              recipientEd25519Key: t.edKey,
              type: 'm.room_key',
              content: encRes.roomKeyPayload.content,
            });
          } else if (typeof cryptoMod.encryptOlmPreKeyToDevice === 'function') {
            const otkMap = claimedOtks?.[t.userId]?.[t.deviceId];
            const firstOtkEntry = otkMap && typeof otkMap === 'object' ? Object.values(otkMap)[0] : null;
            if (!firstOtkEntry) continue;
            olmMsg = await cryptoMod.encryptOlmPreKeyToDevice(state, {
              recipientUserId: t.userId,
              recipientDeviceId: t.deviceId,
              recipientCurve25519Key: t.curveKey,
              recipientEd25519Key: t.edKey,
              oneTimeKey: firstOtkEntry,
              type: 'm.room_key',
              content: encRes.roomKeyPayload.content,
            });
          }
          const cipherContent = olmMsg?.content || olmMsg;
          if (cipherContent && typeof cipherContent === 'object') {
            if (!toDeviceMessages[t.userId]) toDeviceMessages[t.userId] = {};
            toDeviceMessages[t.userId][t.deviceId] = cipherContent;
          }
        } catch {
          // Skip device with invalid/unverifiable keys without failing entire room send
        }
      }

      if (Object.keys(toDeviceMessages).length > 0) {
        const tdTxn = `k${Date.now()}.${randomChars(8)}`;
        await matrixAuthedRequest(
          `/_matrix/client/v3/sendToDevice/m.room.encrypted/${encodeURIComponent(tdTxn)}`,
          {
            ...authOpts,
            method: 'PUT',
            json: { messages: toDeviceMessages },
          }
        );
      }
      if (state.outboundMegolmSessions?.[roomId]) {
        state.outboundMegolmSessions[roomId].shared = true;
      }
    }
  }

  let encryptedPayload = encRes?.content || encRes;
  if (content?.['m.relates_to'] && encryptedPayload && !encryptedPayload['m.relates_to']) {
    encryptedPayload = {
      ...encryptedPayload,
      'm.relates_to': content['m.relates_to'],
    };
  }

  if (typeof cryptoMod.saveVaultMatrixCryptoState === 'function') {
    try {
      await cryptoMod.saveVaultMatrixCryptoState(accountId, state);
    } catch (err) {
      if (!isNodeRelativeVaultUrlError(err)) throw err;
    }
  }

  return matrixAuthedRequest(
    `/_matrix/client/v3/rooms/${encRoom}/send/m.room.encrypted/${encodeURIComponent(txnId)}`,
    {
      ...authOpts,
      method: 'PUT',
      json: encryptedPayload,
    }
  );
}

export async function uploadMatrixMedia({
  homeserverUrl,
  accessToken,
  refreshToken = '',
  tokenEndpoint = '',
  clientId = '',
  onSessionRefreshed = null,
  file,
  encrypt = false,
}) {
  const rawName = file?.name || 'attachment';
  const filename = encodeURIComponent(rawName);
  const originalType = file?.type || 'application/octet-stream';
  let uploadBody = file;
  let uploadContentType = originalType;
  let encryptedMeta = null;
  let originalSize = Number(file?.size || file?.byteLength || 0);

  if (encrypt) {
    const cryptoMod = await import('./matrixCrypto.js');
    const plainBuf = typeof file?.arrayBuffer === 'function'
      ? await file.arrayBuffer()
      : (file instanceof ArrayBuffer || ArrayBuffer.isView(file)
        ? file
        : new TextEncoder().encode(String(file ?? '')));
    if (!originalSize) originalSize = Number(plainBuf?.byteLength || 0);
    const encRes = await cryptoMod.encryptMatrixAttachment(plainBuf);
    const cipherBytes = encRes?.encryptedBytes || encRes?.ciphertext || encRes?.bytes || encRes?.data;
    encryptedMeta = encRes?.fileInfo || encRes?.file || encRes?.encryptedFile || null;
    uploadBody = encRes?.encryptedBlob || new Blob([cipherBytes], { type: 'application/octet-stream' });
    uploadContentType = 'application/octet-stream';
  }

  for (const basePath of ['/_matrix/media/v3/upload', '/_matrix/client/v1/media/upload']) {
    try {
      const res = await matrixAuthedRequest(`${basePath}?filename=${filename}`, {
        homeserverUrl,
        accessToken,
        refreshToken,
        tokenEndpoint,
        clientId,
        onSessionRefreshed,
        method: 'POST',
        headers: { 'Content-Type': uploadContentType },
        body: uploadBody,
        timeoutMs: 45000,
      });
      if (res?.content_uri) {
        const contentUri = String(res.content_uri);
        const out = {
          contentUri,
          mimeType: originalType,
          name: rawName,
          size: originalSize,
        };
        if (encryptedMeta) {
          out.encryptedFile = { ...encryptedMeta, url: contentUri, mimetype: originalType };
        }
        return out;
      }
    } catch {
      // Try alternate Matrix media upload path
    }
  }
  throw new Error('Matrix media upload failed.');
}

export async function sendMatrixRoomMessage({
  homeserverUrl,
  roomId,
  accessToken,
  refreshToken = '',
  tokenEndpoint = '',
  clientId = '',
  onSessionRefreshed = null,
  text = '',
  attachment = null,
  txnId = '',
  replyTo = null,
  msgtype = 'm.text',
  encrypted = false,
  accountId = '',
  ownUserId = '',
  deviceId = '',
}) {
  return enqueueMatrixRoomOp(roomId, async () => {
    const encRoom = encodeURIComponent(roomId);
    const authOpts = {
      homeserverUrl,
      accessToken,
      refreshToken,
      tokenEndpoint,
      clientId,
      onSessionRefreshed,
    };

    const dispatchRoomEvent = async (content, eventTxnId) => {
      const resolvedTxn = eventTxnId || `m${Date.now()}.${randomChars(8)}`;
      if (encrypted && accountId) {
        return sendEncryptedMatrixRoomEvent({
          ...authOpts,
          roomId,
          accountId,
          ownUserId,
          deviceId,
          eventType: 'm.room.message',
          content,
          txnId: resolvedTxn,
        });
      }
      return matrixAuthedRequest(
        `/_matrix/client/v3/rooms/${encRoom}/send/m.room.message/${encodeURIComponent(resolvedTxn)}`,
        {
          ...authOpts,
          method: 'PUT',
          json: content,
        }
      );
    };

    let lastRes = { event_id: '' };
    if (attachment) {
      let resolvedAttachment = attachment;
      const existingEncFile = attachment.encryptedFile
        || (attachment.file && typeof attachment.file === 'object' && attachment.file.key ? attachment.file : null);
      const rawUploadSource = attachment.rawFile
        || attachment.blob
        || (attachment.bytes && typeof attachment.bytes !== 'function' ? attachment.bytes : null)
        || (typeof attachment.arrayBuffer === 'function' ? attachment : null);

      if (encrypted && accountId && !existingEncFile && rawUploadSource) {
        resolvedAttachment = await uploadMatrixMedia({
          ...authOpts,
          file: rawUploadSource,
          encrypt: true,
        });
      }

      const finalEncFile = resolvedAttachment.encryptedFile
        || (resolvedAttachment.file && typeof resolvedAttachment.file === 'object' && resolvedAttachment.file.key
          ? resolvedAttachment.file
          : null);
      const mediaMime = resolvedAttachment.mimeType || resolvedAttachment.type || 'application/octet-stream';
      const attMsgtype = inferMatrixMediaMsgtype(mediaMime);
      const attTxn = text
        ? (txnId ? `${txnId}.att` : `m${Date.now()}.${randomChars(8)}`)
        : (txnId || `m${Date.now()}.${randomChars(8)}`);

      if (finalEncFile) {
        lastRes = await dispatchRoomEvent(
          {
            msgtype: attMsgtype,
            body: resolvedAttachment.name || 'attachment',
            file: {
              ...finalEncFile,
              url: finalEncFile.url || resolvedAttachment.contentUri || '',
            },
            info: {
              mimetype: mediaMime,
              size: resolvedAttachment.size || undefined,
            },
          },
          attTxn
        );
      } else if (resolvedAttachment.contentUri) {
        lastRes = await dispatchRoomEvent(
          {
            msgtype: attMsgtype,
            body: resolvedAttachment.name || 'attachment',
            url: resolvedAttachment.contentUri,
            info: {
              mimetype: mediaMime,
              size: resolvedAttachment.size || undefined,
            },
          },
          attTxn
        );
      }
    }

    if (text) {
      const resolvedMsgtype = msgtype || 'm.text';
      const content = replyTo?.eventId
        ? {
            msgtype: resolvedMsgtype,
            body: buildMatrixReplyFallbackBody(replyTo, text),
            'm.relates_to': {
              'm.in_reply_to': {
                event_id: String(replyTo.eventId),
              },
            },
          }
        : {
            msgtype: resolvedMsgtype,
            body: text,
          };
      return dispatchRoomEvent(content, txnId);
    }

    return lastRes;
  });
}

export async function editMatrixRoomMessage({
  homeserverUrl,
  roomId,
  targetEventId,
  newText,
  msgtype = 'm.text',
  txnId = '',
  encrypted = false,
  accountId = '',
  ownUserId = '',
  deviceId = '',
  accessToken,
  refreshToken = '',
  tokenEndpoint = '',
  clientId = '',
  onSessionRefreshed = null,
}) {
  if (!roomId || !targetEventId) {
    throw new Error('Room ID and target event ID are required to edit.');
  }
  const cleanText = String(newText ?? '');
  const content = {
    msgtype,
    body: `* ${cleanText}`,
    'm.new_content': {
      msgtype,
      body: cleanText,
    },
    'm.relates_to': {
      rel_type: 'm.replace',
      event_id: String(targetEventId),
    },
  };
  return enqueueMatrixRoomOp(roomId, async () => {
    const resolvedTxn = txnId || `e${Date.now()}.${randomChars(8)}`;
    if (encrypted && accountId) {
      return sendEncryptedMatrixRoomEvent({
        homeserverUrl,
        roomId,
        accountId,
        ownUserId,
        deviceId,
        eventType: 'm.room.message',
        content,
        txnId: resolvedTxn,
        accessToken,
        refreshToken,
        tokenEndpoint,
        clientId,
        onSessionRefreshed,
      });
    }
    const encRoom = encodeURIComponent(roomId);
    return matrixAuthedRequest(
      `/_matrix/client/v3/rooms/${encRoom}/send/m.room.message/${encodeURIComponent(resolvedTxn)}`,
      {
        homeserverUrl,
        accessToken,
        refreshToken,
        tokenEndpoint,
        clientId,
        onSessionRefreshed,
        method: 'PUT',
        json: content,
      }
    );
  });
}

export async function sendMatrixTyping({
  homeserverUrl,
  roomId,
  userId,
  typing = true,
  timeoutMs = 20000,
  accessToken,
  refreshToken = '',
  tokenEndpoint = '',
  clientId = '',
  onSessionRefreshed = null,
}) {
  if (!roomId || !userId) {
    throw new Error('Room ID and user ID are required for typing indicator.');
  }
  const encRoom = encodeURIComponent(roomId);
  const encUser = encodeURIComponent(userId);
  const body = typing
    ? { typing: true, timeout: Math.max(1000, Number(timeoutMs) || 20000) }
    : { typing: false };
  return matrixAuthedRequest(`/_matrix/client/v3/rooms/${encRoom}/typing/${encUser}`, {
    homeserverUrl,
    accessToken,
    refreshToken,
    tokenEndpoint,
    clientId,
    onSessionRefreshed,
    method: 'PUT',
    json: body,
  });
}

export async function setMatrixRoomTopic({
  homeserverUrl,
  roomId,
  topic,
  accessToken,
  refreshToken = '',
  tokenEndpoint = '',
  clientId = '',
  onSessionRefreshed = null,
}) {
  if (!roomId) throw new Error('Room ID is required to set topic.');
  const encRoom = encodeURIComponent(roomId);
  return matrixAuthedRequest(`/_matrix/client/v3/rooms/${encRoom}/state/m.room.topic/`, {
    homeserverUrl,
    accessToken,
    refreshToken,
    tokenEndpoint,
    clientId,
    onSessionRefreshed,
    method: 'PUT',
    json: { topic: String(topic ?? '') },
  });
}

export async function inviteMatrixUser({
  homeserverUrl,
  roomId,
  userId,
  accessToken,
  refreshToken = '',
  tokenEndpoint = '',
  clientId = '',
  onSessionRefreshed = null,
}) {
  const normUser = normalizeMatrixId(userId, '@');
  if (!roomId || !normUser) {
    throw new Error('Room ID and target user ID are required to invite.');
  }
  const encRoom = encodeURIComponent(roomId);
  return matrixAuthedRequest(`/_matrix/client/v3/rooms/${encRoom}/invite`, {
    homeserverUrl,
    accessToken,
    refreshToken,
    tokenEndpoint,
    clientId,
    onSessionRefreshed,
    method: 'POST',
    json: { user_id: normUser },
  });
}

export async function leaveMatrixRoom({
  homeserverUrl,
  roomId,
  accessToken,
  refreshToken = '',
  tokenEndpoint = '',
  clientId = '',
  onSessionRefreshed = null,
}) {
  if (!roomId) throw new Error('Room ID is required to leave.');
  const encRoom = encodeURIComponent(roomId);
  return matrixAuthedRequest(`/_matrix/client/v3/rooms/${encRoom}/leave`, {
    homeserverUrl,
    accessToken,
    refreshToken,
    tokenEndpoint,
    clientId,
    onSessionRefreshed,
    method: 'POST',
    json: {},
  });
}

export function parseMatrixSlashCommand(rawText) {
  if (typeof rawText !== 'string') return null;
  const trimmed = rawText.trim();
  if (!trimmed.startsWith('/') || trimmed.startsWith('//')) return null;
  const match = /^\/([a-zA-Z]+)(?:\s+([\s\S]*))?$/.exec(trimmed);
  if (!match) return null;
  const cmd = match[1].toLowerCase();
  const arg = String(match[2] || '').trim();
  switch (cmd) {
    case 'me':
      return arg ? { kind: 'emote', text: arg } : null;
    case 'shrug':
      return { kind: 'text', text: arg ? `${arg} ¯\\_(ツ)_/¯` : '¯\\_(ツ)_/¯' };
    case 'topic':
      return arg ? { kind: 'topic', topic: arg } : null;
    case 'invite':
      return arg ? { kind: 'invite', userId: normalizeMatrixId(arg, '@') } : null;
    case 'join':
      return arg ? { kind: 'join', target: normalizeMatrixId(arg, '#') } : null;
    case 'leave':
    case 'part':
      return { kind: 'leave' };
    case 'verify':
      return { kind: 'verify', userId: arg ? normalizeMatrixId(arg, '@') : '' };
    default:
      return null;
  }
}

export async function acceptMatrixInvite({
  homeserverUrl,
  roomIdOrAlias,
  viaServers = [],
  accessToken,
  refreshToken = '',
  tokenEndpoint = '',
  clientId = '',
  onSessionRefreshed = null,
}) {
  const viaParams = (Array.isArray(viaServers) ? viaServers : [])
    .map((s) => String(s || '').trim())
    .filter(Boolean)
    .slice(0, 4)
    .map((s) => `server_name=${encodeURIComponent(s)}`)
    .join('&');
  const qs = viaParams ? `?${viaParams}` : '';
  const res = await matrixAuthedRequest(
    `/_matrix/client/v3/join/${encodeURIComponent(roomIdOrAlias)}${qs}`,
    {
      homeserverUrl,
      accessToken,
      refreshToken,
      tokenEndpoint,
      clientId,
      onSessionRefreshed,
      method: 'POST',
      json: {},
    }
  );
  return String(res?.room_id || roomIdOrAlias);
}

export async function startOrJoinMatrixTarget({
  homeserverUrl,
  ownUserId,
  targetInput,
  existingConvos = [],
  accessToken,
  refreshToken = '',
  tokenEndpoint = '',
  clientId = '',
  onSessionRefreshed = null,
}) {
  const norm = normalizeMatrixId(targetInput);
  if (!norm) throw new Error('Enter a Matrix user ID (@user:server) or room alias (#room:server).');

  // Room alias (`#room:server`) or room ID (`!id:server`) -> join directly
  if (norm.startsWith('#') || norm.startsWith('!')) {
    const existingRoom = existingConvos.find(
      (c) => c.id === norm || String(c.handle || '').toLowerCase() === norm.toLowerCase()
    );
    if (existingRoom && !existingRoom.isSpaceRoom && !existingRoom.isInvite) return existingRoom;
    const joinedRoomId = await acceptMatrixInvite({
      homeserverUrl,
      roomIdOrAlias: norm,
      viaServers: existingRoom?.viaServers || [],
      accessToken,
      refreshToken,
      tokenEndpoint,
      clientId,
      onSessionRefreshed,
    });
    if (existingRoom) {
      return {
        ...existingRoom,
        id: joinedRoomId,
        status: 'accepted',
        isInvite: false,
        isSpaceRoom: false,
      };
    }
    return {
      id: joinedRoomId,
      network: 'matrix',
      displayName: norm,
      handle: norm,
      avatar: '',
      snippet: 'Matrix room',
      unread: false,
      status: 'accepted',
      isRoom: true,
      encrypted: false,
    };
  }

  // 1:1 Direct Message (`@user:server`)
  const peerMxid = norm.startsWith('@') ? norm : `@${norm}`;
  const existingDm = existingConvos.find(
    (c) => !c.isRoom && String(c.handle || '').toLowerCase() === peerMxid.toLowerCase()
  );
  if (existingDm) return existingDm;

  const created = await matrixAuthedRequest('/_matrix/client/v3/createRoom', {
    homeserverUrl,
    accessToken,
    refreshToken,
    tokenEndpoint,
    clientId,
    onSessionRefreshed,
    method: 'POST',
    json: {
      is_direct: true,
      invite: [peerMxid],
      preset: 'trusted_private_chat',
    },
  });
  const roomId = String(created?.room_id || '').trim();
  if (!roomId) throw new Error('Matrix createRoom returned no room_id.');

  if (ownUserId) {
    try {
      const encUser = encodeURIComponent(ownUserId);
      const currentDirect = await matrixAuthedRequest(
        `/_matrix/client/v3/user/${encUser}/account_data/m.direct`,
        { homeserverUrl, accessToken, refreshToken, tokenEndpoint, clientId, onSessionRefreshed }
      ).catch(() => ({}));
      const nextDirect = { ...(currentDirect && typeof currentDirect === 'object' ? currentDirect : {}) };
      const list = Array.isArray(nextDirect[peerMxid]) ? [...nextDirect[peerMxid]] : [];
      if (!list.includes(roomId)) list.push(roomId);
      nextDirect[peerMxid] = list;
      await matrixAuthedRequest(
        `/_matrix/client/v3/user/${encUser}/account_data/m.direct`,
        {
          homeserverUrl,
          accessToken,
          refreshToken,
          tokenEndpoint,
          clientId,
          onSessionRefreshed,
          method: 'PUT',
          json: nextDirect,
        }
      );
    } catch {
      // Non-fatal if m.direct account_data update fails
    }
  }

  return {
    id: roomId,
    network: 'matrix',
    displayName: peerMxid,
    handle: peerMxid,
    avatar: '',
    snippet: 'Direct Matrix chat',
    unread: false,
    status: 'accepted',
    isRoom: false,
    encrypted: false,
  };
}

export async function listMatrixPeerUsers({
  homeserverUrl,
  ownUserId = '',
  roomIds = [],
  accessToken,
  refreshToken = '',
  tokenEndpoint = '',
  clientId = '',
  onSessionRefreshed = null,
}) {
  const uniqueRooms = [...new Set((Array.isArray(roomIds) ? roomIds : []).map((r) => String(r || '').trim()).filter(Boolean))].slice(0, 8);
  if (uniqueRooms.length === 0) return [];
  const lists = await Promise.all(
    uniqueRooms.map((rid) =>
      matrixAuthedRequest(`/_matrix/client/v3/rooms/${encodeURIComponent(rid)}/joined_members`, {
        homeserverUrl,
        accessToken,
        refreshToken,
        tokenEndpoint,
        clientId,
        onSessionRefreshed,
        timeoutMs: 10000,
      })
        .then((res) => (res?.joined && typeof res.joined === 'object' ? Object.entries(res.joined) : []))
        .catch(() => [])
    )
  );
  const byId = new Map();
  for (const entries of lists) {
    for (const [uid, info] of entries) {
      if (!uid || uid === ownUserId || byId.has(uid)) continue;
      byId.set(uid, {
        userId: String(uid),
        displayName: String(info?.display_name || uid).trim() || String(uid),
      });
    }
  }
  return [...byId.values()];
}

export async function searchMatrixRooms({
  homeserverUrl,
  query,
  limit = 4,
  accessToken,
  refreshToken = '',
  tokenEndpoint = '',
  clientId = '',
  onSessionRefreshed = null,
}) {
  const cleanQ = String(query || '').trim().replace(/^#/, '');
  if (!cleanQ) return [];
  const res = await matrixAuthedRequest('/_matrix/client/v3/publicRooms', {
    homeserverUrl,
    accessToken,
    refreshToken,
    tokenEndpoint,
    clientId,
    onSessionRefreshed,
    method: 'POST',
    json: { limit, filter: { generic_search_term: cleanQ } },
  });
  return (Array.isArray(res?.chunk) ? res.chunk : [])
    .map((r) => {
      const alias = String(r?.canonical_alias || '').trim();
      const roomId = String(r?.room_id || '').trim();
      return {
        target: alias || roomId,
        name: String(r?.name || alias || roomId),
        members: Number(r?.num_joined_members || 0),
      };
    })
    .filter((r) => r.target);
}

export async function searchMatrixUsers({
  homeserverUrl,
  query,
  limit = 4,
  ownUserId = '',
  fallbackRoomIds = [],
  accessToken,
  refreshToken = '',
  tokenEndpoint = '',
  clientId = '',
  onSessionRefreshed = null,
}) {
  const cleanQ = String(query || '').trim().replace(/^@/, '');
  if (!cleanQ) return [];
  const res = await matrixAuthedRequest('/_matrix/client/v3/user_directory/search', {
    homeserverUrl,
    accessToken,
    refreshToken,
    tokenEndpoint,
    clientId,
    onSessionRefreshed,
    method: 'POST',
    json: { search_term: cleanQ, limit },
  }).catch(() => ({ results: [] }));
  const directoryMatches = Array.isArray(res?.results)
    ? res.results
        .map((u) => ({
          userId: String(u?.user_id || ''),
          displayName: String(u?.display_name || u?.user_id || ''),
        }))
        .filter((u) => u.userId && u.userId !== ownUserId)
    : [];
  if (directoryMatches.length >= limit || !Array.isArray(fallbackRoomIds) || fallbackRoomIds.length === 0) {
    return directoryMatches.slice(0, limit);
  }
  const seen = new Set(directoryMatches.map((u) => u.userId.toLowerCase()));
  const qLow = cleanQ.toLowerCase();
  const peers = await listMatrixPeerUsers({
    homeserverUrl,
    ownUserId,
    roomIds: fallbackRoomIds,
    accessToken,
    refreshToken,
    tokenEndpoint,
    clientId,
    onSessionRefreshed,
  });
  for (const p of peers) {
    if (seen.has(p.userId.toLowerCase())) continue;
    if (p.userId.toLowerCase().includes(qLow) || p.displayName.toLowerCase().includes(qLow)) {
      seen.add(p.userId.toLowerCase());
      directoryMatches.push(p);
      if (directoryMatches.length >= limit) break;
    }
  }
  return directoryMatches;
}
