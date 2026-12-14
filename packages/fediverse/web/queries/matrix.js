/**
 * Matrix Client-Server v3 + MSC2965 OIDC PKCE client for LM-Sanctuary Direct Messages.
 * Supports Inference Cooperative (`@user:inference.coop` -> `https://matrix.inference.coop` + MAS OIDC)
 * as well as external Matrix homeservers (`matrix.org`, Conduwuit, self-hosted Synapse).
 */

import { FetchError } from '#shell/queries/fetch/FetchError.js';
import { fetchWrapper } from '#shell/queries/fetch/fetchWrapper.js';

const MATRIX_DEVICE_CHARS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789';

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

export async function refreshMatrixSession({
  homeserverUrl,
  tokenEndpoint = '',
  clientId = '',
  refreshToken = '',
}) {
  if (!refreshToken) throw new Error('Matrix session expired and no refresh token is available.');
  if (tokenEndpoint && clientId) {
    const body = new URLSearchParams({
      grant_type: 'refresh_token',
      refresh_token: refreshToken,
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
      refreshToken: tok.refresh_token || refreshToken,
    };
  }
  const base = cleanBaseUrl(homeserverUrl);
  const tok = await fetchWrapper(`${base}/_matrix/client/v3/refresh`, {
    method: 'POST',
    json: { refresh_token: refreshToken },
    timeoutMs: 10000,
  });
  if (!tok?.access_token) throw new Error('Matrix token refresh returned no access_token.');
  return {
    accessToken: tok.access_token,
    refreshToken: tok.refresh_token || refreshToken,
  };
}

async function matrixAuthedRequest(path, {
  homeserverUrl,
  accessToken,
  refreshToken = '',
  tokenEndpoint = '',
  clientId = '',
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

  const attempt = async (token) => {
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
        let errBody = '';
        try { errBody = await res.text(); } catch {}
        throw new FetchError(`HTTP ${res.status}: ${errBody.slice(0, 200)}`, { status: res.status, url });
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

  try {
    return await attempt(accessToken);
  } catch (err) {
    const isExpired = err?.status === 401 || /M_UNKNOWN_TOKEN/i.test(String(err?.message || ''));
    if (!isExpired || !refreshToken) throw err;
    const refreshed = await refreshMatrixSession({
      homeserverUrl: base,
      tokenEndpoint,
      clientId,
      refreshToken,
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
  const scope = `openid urn:matrix:client:api:* urn:matrix:client:device:${deviceId}`;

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
    const loginRes = await fetchWrapper(`${homeserverUrl}/_matrix/client/v3/login`, {
      method: 'POST',
      json: {
        type: 'm.login.password',
        identifier: { type: 'm.id.user', user: mxidHint || String(homeserverInput).trim() },
        password: cleanSecret,
        initial_device_display_name: 'LM-Sanctuary',
      },
      timeoutMs: 12000,
    });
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

function summarizeTimelineSnippet(events = [], ownUserId = '') {
  for (let i = events.length - 1; i >= 0; i -= 1) {
    const ev = events[i];
    if (!ev) continue;
    if (ev.type === 'm.room.encrypted') {
      return { snippet: 'Encrypted message', ts: Number(ev.origin_server_ts || 0) };
    }
    if (ev.type === 'm.room.message') {
      const body = String(ev.content?.body || '').trim();
      if (!body) continue;
      const prefix = ev.sender && ev.sender === ownUserId ? 'You: ' : '';
      return { snippet: `${prefix}${body}`, ts: Number(ev.origin_server_ts || 0) };
    }
  }
  return { snippet: '', ts: 0 };
}

/**
 * Sync joined Matrix 1:1 DMs, collaboration rooms (skipping `m.space` containers), and pending invites.
 */
export async function listMatrixConversations({
  homeserverUrl,
  userId,
  accessToken,
  refreshToken = '',
  tokenEndpoint = '',
  clientId = '',
  onSessionRefreshed = null,
}) {
  const filter = JSON.stringify({
    presence: { types: [] },
    room: {
      ephemeral: { types: [] },
      timeline: { limit: 15 },
      state: { lazy_load_members: true },
    },
  });
  const syncData = await matrixAuthedRequest(
    `/_matrix/client/v3/sync?timeout=0&filter=${encodeURIComponent(filter)}`,
    {
      homeserverUrl,
      accessToken,
      refreshToken,
      tokenEndpoint,
      clientId,
      onSessionRefreshed,
      timeoutMs: 20000,
    }
  );

  const directRoomToPeer = new Map();
  for (const ev of syncData?.account_data?.events || []) {
    if (ev?.type === 'm.direct' && ev.content && typeof ev.content === 'object') {
      for (const [peerMxid, roomIds] of Object.entries(ev.content)) {
        if (!Array.isArray(roomIds)) continue;
        for (const rid of roomIds) {
          if (typeof rid === 'string' && rid) directRoomToPeer.set(rid, peerMxid);
        }
      }
    }
  }

  const convos = [];

  // 1. Pending invitations (`rooms.invite`)
  for (const [roomId, invObj] of Object.entries(syncData?.rooms?.invite || {})) {
    const stateEvents = invObj?.invite_state?.events || [];
    const createEv = stateEvents.find((e) => e?.type === 'm.room.create');
    const isSpace = createEv?.content?.type === 'm.space';
    const nameEv = stateEvents.find((e) => e?.type === 'm.room.name');
    const aliasEv = stateEvents.find((e) => e?.type === 'm.room.canonical_alias');
    const roomAvatarEv = stateEvents.find((e) => e?.type === 'm.room.avatar' && e.content?.url);
    const memberEv = stateEvents.find(
      (e) => e?.type === 'm.room.member' && e.state_key === userId && e.sender && e.sender !== userId
    );
    const inviter = memberEv?.sender || directRoomToPeer.get(roomId) || '';
    const inviterMemberEv = inviter
      ? stateEvents.find((e) => e?.type === 'm.room.member' && e.state_key === inviter && e.content?.avatar_url)
      : null;
    const roomName = String(nameEv?.content?.name || '').trim();
    const alias = String(aliasEv?.content?.alias || '').trim();
    const label = roomName || alias || inviter || roomId;
    const avatar = String(
      roomAvatarEv?.content?.url || memberEv?.content?.avatar_url || inviterMemberEv?.content?.avatar_url || ''
    ).trim();

    convos.push({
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
      isRoom: !directRoomToPeer.has(roomId),
      encrypted: stateEvents.some((e) => e?.type === 'm.room.encryption'),
      updatedAtMs: Number(memberEv?.origin_server_ts || Date.now()),
    });
  }

  // 2. Joined rooms, DMs, and Space containers (`rooms.join`)
  const joinedSpaces = [];
  const knownRoomIds = new Set(convos.map((c) => c.id));
  const joinedRoomIds = [];
  for (const [roomId, joinObj] of Object.entries(syncData?.rooms?.join || {})) {
    const stateEvents = [
      ...(joinObj?.state?.events || []),
      ...(joinObj?.timeline?.events || []).filter((e) => e?.state_key !== undefined),
    ];
    const createEv = stateEvents.find((e) => e?.type === 'm.room.create');
    if (createEv?.content?.type === 'm.space') {
      const spaceNameEv = stateEvents.find((e) => e?.type === 'm.room.name' && e.content?.name);
      joinedSpaces.push({
        id: roomId,
        name: String(spaceNameEv?.content?.name || '').trim(),
        viaByChild: new Map(
          stateEvents
            .filter((e) => e?.type === 'm.space.child' && e.state_key && Array.isArray(e.content?.via) && e.content.via.length > 0)
            .map((e) => [String(e.state_key), e.content.via.map(String).filter(Boolean)])
        ),
      });
      continue;
    }
    knownRoomIds.add(roomId);
    joinedRoomIds.push(roomId);

    const encrypted = stateEvents.some((e) => e?.type === 'm.room.encryption')
      || (joinObj?.timeline?.events || []).some((e) => e?.type === 'm.room.encrypted');
    const nameEv = stateEvents.find((e) => e?.type === 'm.room.name' && e.content?.name);
    const aliasEv = stateEvents.find((e) => e?.type === 'm.room.canonical_alias' && e.content?.alias);
    const roomAvatarEv = stateEvents.find((e) => e?.type === 'm.room.avatar' && e.content?.url);

    let peerMxid = directRoomToPeer.get(roomId) || '';
    const memberEvents = stateEvents.filter(
      (e) => e?.type === 'm.room.member' && e.content?.membership === 'join'
    );
    const otherMembers = memberEvents.filter((e) => e.state_key && e.state_key !== userId);
    const joinedCount = Number(joinObj?.summary?.['m.joined_member_count'] || 0);
    if (!peerMxid && !nameEv?.content?.name && (joinedCount === 2 || otherMembers.length === 1)) {
      peerMxid = otherMembers[0]?.state_key || (joinObj?.summary?.['m.heroes'] || [])[0] || '';
    }
    const peerEvent = peerMxid ? memberEvents.find((e) => e.state_key === peerMxid) : null;
    const peerDisplayName = String(peerEvent?.content?.displayname || '').trim();
    const peerAvatar = String(peerEvent?.content?.avatar_url || '').trim();
    const roomAvatar = String(roomAvatarEv?.content?.url || '').trim();

    const roomName = String(nameEv?.content?.name || '').trim();
    const roomAlias = String(aliasEv?.content?.alias || '').trim();
    const isDirect = Boolean(peerMxid && !roomName);
    const displayName = roomName || peerDisplayName || roomAlias || peerMxid || roomId;
    const handle = isDirect ? peerMxid : (roomAlias || roomId);
    const avatar = isDirect ? (peerAvatar || roomAvatar) : (roomAvatar || peerAvatar);

    const { snippet, ts } = summarizeTimelineSnippet(joinObj?.timeline?.events || [], userId);
    const unreadCount = Number(joinObj?.unread_notifications?.notification_count || 0);

    convos.push({
      id: roomId,
      network: 'matrix',
      displayName,
      handle,
      avatar,
      snippet: snippet || (encrypted ? 'Encrypted room' : (isDirect ? 'Direct Matrix chat' : 'Matrix room')),
      unread: unreadCount > 0,
      unreadCount,
      status: 'accepted',
      isInvite: false,
      isRoom: !isDirect,
      encrypted,
      updatedAtMs: ts,
    });
  }

  // 3. Discover available channels inside joined Matrix Spaces (`/_matrix/client/v1/rooms/{spaceId}/hierarchy`)
  if (joinedSpaces.length > 0) {
    const hierarchies = await Promise.all(
      joinedSpaces.slice(0, 6).map((sp) =>
        matrixAuthedRequest(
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
        )
          .then((res) => ({ space: sp, rooms: Array.isArray(res?.rooms) ? res.rooms : [] }))
          .catch(() => ({ space: sp, rooms: [] }))
      )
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
    nextBatch: String(syncData?.next_batch || ''),
    conversations: convos,
    spaceIds: joinedSpaces.map((s) => s.id),
    joinedRoomIds,
  };
}

export async function fetchMatrixMediaBlobUrl({
  homeserverUrl,
  mxcUri,
  accessToken,
  refreshToken = '',
  tokenEndpoint = '',
  clientId = '',
  onSessionRefreshed = null,
}) {
  const parsed = parseMatrixMxcUri(mxcUri);
  if (!parsed) return '';
  const encServer = encodeURIComponent(parsed.serverName);
  const encMedia = encodeURIComponent(parsed.mediaId);

  for (const path of [
    `/_matrix/client/v1/media/download/${encServer}/${encMedia}`,
    `/_matrix/media/v3/download/${encServer}/${encMedia}`,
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
      // Try legacy media route if v1.11 authenticated media is unsupported on older homeserver
    }
  }
  return '';
}

export async function getMatrixRoomMessages({
  homeserverUrl,
  roomId,
  ownUserId = '',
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
  const [res, membersRes] = await Promise.all([
    matrixAuthedRequest(
      `/_matrix/client/v3/rooms/${encRoom}/messages?dir=b&limit=${Number(limit) || 50}`,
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

  const chunk = Array.isArray(res?.chunk) ? [...res.chunk].reverse() : [];
  for (const ev of [...(Array.isArray(res?.state) ? res.state : []), ...chunk]) {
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
  for (const ev of chunk) {
    if (ev?.type === 'm.room.redaction') {
      const targetId = String(ev.redacts || ev.content?.redacts || '').trim();
      if (targetId) redactedEventIds.add(targetId);
    }
  }

  const reactionsByTarget = new Map();
  for (const ev of chunk) {
    if (!ev || ev.type !== 'm.reaction' || !ev.content) continue;
    if (ev.event_id && redactedEventIds.has(ev.event_id)) continue;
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
  let hasEncryptedEvents = false;
  let lastEventId = '';

  for (const ev of chunk) {
    if (!ev) continue;
    if (ev.event_id) lastEventId = ev.event_id;
    if (ev.type === 'm.room.encrypted') {
      hasEncryptedEvents = true;
      continue;
    }
    if (ev.type !== 'm.room.message' || !ev.content) continue;
    const msgtype = String(ev.content.msgtype || 'm.text');
    const body = String(ev.content.body || '');
    const formattedHtml = ev.content.format === 'org.matrix.custom.html'
      ? String(ev.content.formatted_body || '')
      : '';
    const mxcUrl = typeof ev.content.url === 'string' && ev.content.url.startsWith('mxc://')
      ? ev.content.url
      : '';
    const sender = String(ev.sender || '');
    const profile = memberProfiles.get(sender);
    const msgReactionMap = new Map(reactionsByTarget.get(ev.event_id || '') || []);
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
    messages.push({
      id: ev.event_id || '',
      sender,
      senderDisplayName: profile?.displayName || '',
      senderAvatar: profile?.avatarMxc || '',
      msgtype,
      text: msgtype === 'm.emote' ? `* ${ev.sender} ${body}` : body,
      html: formattedHtml,
      mxcUrl,
      timestamp: Number(ev.origin_server_ts || 0),
      reactions: [...msgReactionMap.values()],
    });
  }

  if (lastEventId) {
    void matrixAuthedRequest(`/_matrix/client/v3/rooms/${encRoom}/read_markers`, {
      ...authOpts,
      method: 'POST',
      json: {
        'm.fully_read': lastEventId,
        'm.read': lastEventId,
      },
    }).catch(() => {});
  }

  return { messages, hasEncryptedEvents };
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

export async function uploadMatrixMedia({
  homeserverUrl,
  accessToken,
  refreshToken = '',
  tokenEndpoint = '',
  clientId = '',
  onSessionRefreshed = null,
  file,
}) {
  const filename = encodeURIComponent(file?.name || 'attachment');
  const contentType = file?.type || 'application/octet-stream';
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
        headers: { 'Content-Type': contentType },
        body: file,
        timeoutMs: 45000,
      });
      if (res?.content_uri) {
        return { contentUri: String(res.content_uri), mimeType: contentType, name: file?.name || 'attachment', size: Number(file?.size || 0) };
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
}) {
  const encRoom = encodeURIComponent(roomId);
  const sendEvent = async (content) => {
    const txnId = `m${Date.now()}.${randomChars(8)}`;
    return matrixAuthedRequest(
      `/_matrix/client/v3/rooms/${encRoom}/send/m.room.message/${encodeURIComponent(txnId)}`,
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
  };

  if (attachment?.contentUri) {
    const isImage = String(attachment.mimeType || '').startsWith('image/');
    await sendEvent({
      msgtype: isImage ? 'm.image' : 'm.file',
      body: attachment.name || 'attachment',
      url: attachment.contentUri,
      info: {
        mimetype: attachment.mimeType || 'application/octet-stream',
        size: attachment.size || undefined,
      },
    });
  }
  if (text) {
    return sendEvent({
      msgtype: 'm.text',
      body: text,
    });
  }
  return { event_id: '' };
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
