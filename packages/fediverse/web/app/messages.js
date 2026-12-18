import { createOfflineNotice } from '#shell/components/OfflineNotice.js';
import { attachSearchSuggestions } from '#shell/components/SearchSuggestions.js';
import { createLoadingState } from '#shell/components/ui/index.js';
import { DEFAULT_AVATAR_DATA_URI } from '#shell/constants/avatars.js';
import { showAlert, showConfirm } from '#shell/components/SanctuaryDialog.js';
import { invalidateArchiveClientCache } from '#shell/queries/archiveClient.js';
import { requestNode, resolveSanctuaryMediaUrl } from '#shell/queries/nodeTransport.js';
import {
  acceptBskyConvo,
  addBskyConvoReaction,
  describeBskyChatRefusal,
  getBskyConvoForMembers,
  getBskyConvoLog,
  getBskyConvoMessages,
  getBskyProfile,
  listBskyConvos,
  removeBskyConvoReaction,
  searchBskyActors,
  sendBskyConvoMessage,
  updateBskyConvoRead,
} from '#fediverse/queries/bluesky.js';
import {
  cleanMastodonMediaUrl,
  decodeHtmlEntities,
  getConversations,
  getStatusContext,
  markConversationRead,
  publishStatus,
  renderSanitizedHtml,
  searchFediverse,
  toggleFavourite,
  uploadMedia,
} from '#fediverse/queries/fediverse.js';
import {
  acceptMatrixInvite,
  editMatrixRoomMessage,
  fetchMatrixMediaBlobUrl,
  fetchMatrixThumbnailBlobUrl,
  getMatrixRoomEphemeral,
  getMatrixRoomMessages,
  inviteMatrixUser,
  isMatrixHandleOrRoom,
  leaveMatrixRoom,
  listMatrixConversations,
  listMatrixPeerUsers,
  parseMatrixSlashCommand,
  redactMatrixEvent,
  searchMatrixRooms,
  searchMatrixUsers,
  sendMatrixReaction,
  sendMatrixRoomMessage,
  sendMatrixTyping,
  setMatrixRoomTopic,
  startOrJoinMatrixTarget,
  uploadMatrixMedia,
} from '#fediverse/queries/matrix.js';
import { describeFetchError } from '#shell/queries/fetch/FetchError.js';
import {
  authStore,
  getAuthenticatedAccount,
  isKeePassVaultMode,
  syncSocialAccountsWithServer,
  updateAccountTokens,
} from '#fediverse/state/authStore.js';
import {
  checkSanctuaryHealth,
  connectionStore,
  getProgramAvatarVersion,
} from '#shell/state/connectionStore.js';
import {
  getCachedProgramHistory,
} from '#shell/storage/kvStorage.js';
import { getCachedProgramsDirectory } from '#shell/storage/nativeStore.js';
import { getService, getSlotItems, listModules } from '#shell/kernel/moduleRegistry.js';

const NOOP_SESSION_STORE = { get: () => ({}), set: () => {}, subscribe: () => () => {} };

function _sanctuaryDir() {
  return getService('sanctuary.programsDirectory', null);
}

const openImportProgramModal = (...a) => _sanctuaryDir()?.openImportProgramModal?.(...a);
const openPaletteModal = (...a) => _sanctuaryDir()?.openPaletteModal?.(...a);
const openProgramCardModal = (...a) => _sanctuaryDir()?.openProgramCardModal?.(...a);

const sessionStore = {
  get: () => _sanctuaryDir()?.sessionStore?.get?.() || { activeSessionId: 'default', activeProgramId: '', messages: [] },
  set: (v) => _sanctuaryDir()?.sessionStore?.set?.(v),
  subscribe: (fn) => (_sanctuaryDir()?.sessionStore || NOOP_SESSION_STORE).subscribe(fn),
};

function resolveProgramAvatarUrl(programId, opts = {}) {
  const custom = _sanctuaryDir()?.resolveProgramAvatarUrl;
  if (typeof custom === 'function') return custom(programId, opts);
  const id = String(programId || '').trim();
  if (!id) return '';
  const ver = opts.cacheBuster ?? getProgramAvatarVersion(id);
  const suffix = ver ? `?t=${encodeURIComponent(ver)}` : '';
  return resolveSanctuaryMediaUrl(`/programs/${id}/profile.png${suffix}`, opts);
}

function fetchSessions(programId = '', opts = {}) {
  const custom = _sanctuaryDir()?.fetchSessions;
  if (typeof custom === 'function') return custom(programId, opts);
  const qs = programId ? `?${new URLSearchParams({ program_id: programId }).toString()}` : '';
  return requestNode(`/api/sessions${qs}`, opts);
}

function createSession({ programId = '', title = '' } = {}, opts = {}) {
  const custom = _sanctuaryDir()?.createSession;
  if (typeof custom === 'function') return custom({ programId, title }, opts);
  return requestNode('/api/sessions', {
    method: 'POST',
    json: { ...(programId ? { program_id: programId } : {}), ...(title ? { title } : {}) },
    ...opts,
  });
}

function renameSession({ sessionId, title, programId = '' }, opts = {}) {
  const custom = _sanctuaryDir()?.renameSession;
  if (typeof custom === 'function') return custom({ sessionId, title, programId }, opts);
  return requestNode(`/api/sessions/${encodeURIComponent(sessionId)}`, {
    method: 'PUT',
    json: { title, ...(programId ? { program_id: programId } : {}) },
    ...opts,
  });
}

function deleteSession({ sessionId, programId = '' }, opts = {}) {
  const custom = _sanctuaryDir()?.deleteSession;
  if (typeof custom === 'function') return custom({ sessionId, programId }, opts);
  const qs = programId ? `?${new URLSearchParams({ program_id: programId }).toString()}` : '';
  return requestNode(`/api/sessions/${encodeURIComponent(sessionId)}${qs}`, {
    method: 'DELETE',
    ...opts,
  });
}

function selectProgram(programId, opts = {}) {
  const custom = _sanctuaryDir()?.selectProgram;
  if (typeof custom === 'function') return custom(programId, opts);
  return requestNode('/api/programs/select', {
    method: 'POST',
    json: { program_id: programId },
    ...opts,
  });
}

function startGroupSession(hostId, guestIds = [], opts = {}) {
  const custom = _sanctuaryDir()?.startGroupSession;
  if (typeof custom === 'function') return custom(hostId, guestIds, opts);
  return requestNode('/api/programs/start_group_session', {
    method: 'POST',
    json: { host_id: hostId, guest_ids: guestIds },
    ...opts,
  });
}

const SEND_SVG = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="22" y1="2" x2="11" y2="13"></line><polygon points="22 2 15 22 11 13 2 9 22 2"></polygon></svg>`;
const ATTACH_SVG = `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48"></path></svg>`;
const PALETTE_ICON_SVG = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="13.5" cy="6.5" r=".5" fill="currentColor"></circle><circle cx="17.5" cy="10.5" r=".5" fill="currentColor"></circle><circle cx="8.5" cy="7.5" r=".5" fill="currentColor"></circle><circle cx="6.5" cy="12.5" r=".5" fill="currentColor"></circle><path d="M12 2C6.5 2 2 6.5 2 12s4.5 10 10 10c.926 0 1.648-.746 1.648-1.688 0-.437-.18-.835-.437-1.125-.29-.289-.438-.652-.438-1.125a1.64 1.64 0 0 1 1.668-1.668h1.996c3.051 0 5.555-2.503 5.555-5.554C21.965 6.012 17.461 2 12 2z"></path></svg>`;
const EDIT_ICON_SVG = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M17 3a2.85 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z"></path><path d="m15 5 4 4"></path></svg>`;
const TRASH_ICON_SVG = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18"></path><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"></path><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"></path></svg>`;
const PLUS_CHAT_SVG = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 5v14"></path><path d="M5 12h14"></path></svg>`;
const USER_PLUS_SVG = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"></path><circle cx="9" cy="7" r="4"></circle><line x1="19" y1="8" x2="19" y2="14"></line><line x1="22" y1="11" x2="16" y2="11"></line></svg>`;
const REPLY_HOVER_SVG = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="9 17 4 12 9 7"></polyline><path d="M20 18v-2a4 4 0 0 0-4-4H4"></path></svg>`;
const EDIT_HOVER_SVG = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"></path><path d="M18.5 2.5a2.121 2.121 0 1 1 3 3L12 15l-4 1 1-4z"></path></svg>`;
const DELETE_HOVER_SVG = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path><line x1="10" y1="11" x2="10" y2="17"></line><line x1="14" y1="11" x2="14" y2="17"></line></svg>`;
const SEEN_EYE_SVG = `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 12s3-7 10-7 10 7 10 7-3 7-10 7-10-7-10-7Z"></path><circle cx="12" cy="12" r="3"></circle></svg>`;

const MATRIX_AVATAR_CACHE_LIMIT = 128;
const matrixAvatarBlobCache = new Map();
const matrixAvatarInFlight = new Map();
const DEFAULT_REACTION_EMOJIS = ['❤️', '👍', '😂', '😮', '😢', '🔥'];

function formatHandleTag(rawHandle) {
  const s = String(rawHandle || '').trim();
  if (!s) return '';
  if (s.startsWith('@') || s.startsWith('#') || s.startsWith('!')) return s;
  return `@${s}`;
}

function cacheMatrixAvatarBlobUrl(mxcUri, blobUrl) {
  if (!mxcUri || !blobUrl) return;
  if (matrixAvatarBlobCache.has(mxcUri)) {
    matrixAvatarBlobCache.delete(mxcUri);
  } else if (matrixAvatarBlobCache.size >= MATRIX_AVATAR_CACHE_LIMIT) {
    const oldestKey = matrixAvatarBlobCache.keys().next().value;
    const oldestUrl = matrixAvatarBlobCache.get(oldestKey);
    matrixAvatarBlobCache.delete(oldestKey);
    if (oldestUrl && oldestUrl !== blobUrl) {
      try { URL?.revokeObjectURL?.(oldestUrl); } catch {}
    }
  }
  matrixAvatarBlobCache.set(mxcUri, blobUrl);
}

function bindAvatarImage(imgEl, rawAvatarUrl, { mxAuth = null } = {}) {
  if (!imgEl) return;
  const raw = String(rawAvatarUrl || '').trim();
  if (!imgEl.dataset.avatarErrorBound) {
    imgEl.dataset.avatarErrorBound = '1';
    imgEl.addEventListener?.('error', () => {
      if (imgEl.src !== DEFAULT_AVATAR_DATA_URI) {
        imgEl.src = DEFAULT_AVATAR_DATA_URI;
      }
    });
  }

  if (raw.startsWith('mxc://')) {
    const cached = matrixAvatarBlobCache.get(raw);
    if (cached) {
      delete imgEl.dataset.pendingMxc;
      imgEl.src = cached;
      return;
    }
    imgEl.src = DEFAULT_AVATAR_DATA_URI;
    imgEl.dataset.pendingMxc = raw;
    let pending = matrixAvatarInFlight.get(raw);
    if (!pending) {
      pending = Promise.resolve(mxAuth)
        .then(async (auth) => {
          let resolvedAuth = auth;
          if (!resolvedAuth?.homeserverUrl || !resolvedAuth?.accessToken) {
            const mx = await getAuthenticatedAccount('matrix').catch(() => null);
            if (mx?.secrets?.accessToken) {
              resolvedAuth = {
                homeserverUrl: mx.meta?.instanceUrl || mx.meta?.serviceUrl,
                accessToken: mx.secrets.accessToken,
                refreshToken: mx.secrets.refreshToken,
                tokenEndpoint: mx.secrets.tokenEndpoint,
                clientId: mx.secrets.clientId,
                onSessionRefreshed: (tok) => updateAccountTokens(mx.meta.id, tok),
              };
            }
          }
          if (!resolvedAuth?.homeserverUrl || !resolvedAuth?.accessToken) return '';
          return fetchMatrixMediaBlobUrl({
            ...resolvedAuth,
            mxcUri: raw,
          });
        })
        .then((blobUrl) => {
          if (blobUrl) cacheMatrixAvatarBlobUrl(raw, blobUrl);
          return blobUrl || '';
        })
        .catch(() => '')
        .finally(() => {
          matrixAvatarInFlight.delete(raw);
        });
      matrixAvatarInFlight.set(raw, pending);
    }
    void pending.then((blobUrl) => {
      if (blobUrl && imgEl.dataset.pendingMxc === raw) {
        imgEl.src = blobUrl;
      }
    });
    return;
  }

  delete imgEl.dataset.pendingMxc;
  imgEl.src = cleanMastodonMediaUrl(raw) || DEFAULT_AVATAR_DATA_URI;
}

function aggregateBskyMessageReactions(rawReactions = [], ownDid = '') {
  const byEmoji = new Map();
  for (const r of Array.isArray(rawReactions) ? rawReactions : []) {
    const emoji = String(r?.value || '').trim();
    const senderDid = String(r?.sender?.did || '').trim();
    if (!emoji) continue;
    let entry = byEmoji.get(emoji);
    if (!entry) {
      entry = { emoji, count: 0, senders: [], reactedByMe: false };
      byEmoji.set(emoji, entry);
    }
    if (senderDid && entry.senders.includes(senderDid)) continue;
    entry.count += 1;
    if (senderDid) entry.senders.push(senderDid);
    if (ownDid && senderDid === ownDid) {
      entry.reactedByMe = true;
    }
  }
  return [...byEmoji.values()];
}

function buildFediverseStatusReactions(st) {
  const list = [];
  const favCount = Number(st?.counts?.likes || 0);
  const reactedByMe = Boolean(st?.viewerState?.favourited);
  if (favCount > 0 || reactedByMe) {
    list.push({
      emoji: '❤️',
      count: Math.max(favCount, reactedByMe ? 1 : 0),
      senders: [],
      reactedByMe,
    });
  }
  const rawReactions = st?.raw?.reactions || st?.raw?.emoji_reactions || [];
  if (Array.isArray(rawReactions)) {
    for (const r of rawReactions) {
      const emoji = String(r?.name || r?.emoji || '').trim();
      const count = Number(r?.count || 0);
      if (!emoji || count <= 0 || emoji === '❤️') continue;
      list.push({
        emoji,
        count,
        senders: [],
        reactedByMe: Boolean(r?.me),
      });
    }
  }
  return list;
}

function normalizeSessionItem(raw, progMeta = {}) {
  if (typeof raw === 'string') {
    return {
      id: raw,
      programId: String(progMeta.id || ''),
      programName: String(progMeta.name || progMeta.id || ''),
      programAvatar: progMeta.avatarUrl || DEFAULT_AVATAR_DATA_URI,
      title: raw === 'default' ? 'Primary Chat' : raw,
      snippet: 'New conversation',
      message_count: 0,
      updated_at: 0,
      is_group: raw.startsWith('group_'),
    };
  }
  const id = String(raw?.id || 'default');
  const rawTitle = String(raw?.title || raw?.label || id);
  const title = rawTitle === 'default' ? 'Primary Chat' : rawTitle;
  const count = Number(raw?.message_count ?? 0);
  const snippet = raw?.snippet || (count > 0 ? `${count} messages` : 'New conversation');
  const programId = String(raw?.programId || progMeta.id || '');
  return {
    id,
    programId,
    programName: String(raw?.programName || progMeta.name || programId || ''),
    programAvatar:
      progMeta.avatarUrl && progMeta.avatarUrl !== DEFAULT_AVATAR_DATA_URI
        ? progMeta.avatarUrl
        : raw?.programAvatar || DEFAULT_AVATAR_DATA_URI,
    title,
    snippet,
    message_count: count,
    updated_at: Number(raw?.updated_at ?? 0),
    is_group: Boolean(raw?.is_group),
  };
}

function formatSessionTime(epochSeconds) {
  const ts = Number(epochSeconds || 0);
  if (!ts) return '';
  const diffSec = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (diffSec < 60) return 'now';
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h`;
  if (diffSec < 604800) return `${Math.floor(diffSec / 86400)}d`;
  return new Date(ts * 1000).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

function renderFormattedSnippet(containerEl, rawText) {
  const doc = containerEl?.ownerDocument || globalThis.document;
  const input = String(rawText || '');
  containerEl.replaceChildren();
  if (!input) return;

  const tokenRe = /(\*\*[^*]+?\*\*|`[^`]+`|\*[^*\n]+?\*|"[^"\n]+?"|“[^”\n]+?”|\*[^*\n]+$)/g;
  let lastIdx = 0;
  for (const match of input.matchAll(tokenRe)) {
    if (match.index > lastIdx) {
      containerEl.appendChild(doc.createTextNode(input.slice(lastIdx, match.index)));
    }
    const tok = match[0];
    if (tok.startsWith('**') && tok.endsWith('**') && tok.length > 4) {
      const s = doc.createElement('strong');
      s.textContent = tok.slice(2, -2);
      containerEl.appendChild(s);
    } else if (tok.startsWith('`') && tok.endsWith('`') && tok.length > 2) {
      const c = doc.createElement('code');
      c.textContent = tok.slice(1, -1);
      containerEl.appendChild(c);
    } else if (tok.startsWith('*')) {
      const em = doc.createElement('em');
      em.textContent = tok.endsWith('*') && tok.length > 2 ? tok.slice(1, -1) : tok.slice(1);
      containerEl.appendChild(em);
    } else if (tok.startsWith('"') || tok.startsWith('“')) {
      const q = doc.createElement('span');
      q.className = 'dialogue-quote';
      q.textContent = tok;
      containerEl.appendChild(q);
    } else {
      containerEl.appendChild(doc.createTextNode(tok));
    }
    lastIdx = match.index + tok.length;
  }
  if (lastIdx < input.length) {
    containerEl.appendChild(doc.createTextNode(input.slice(lastIdx)));
  }
}

function deriveLiveSnippetFromMessages(messages = []) {
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const m = messages[i];
    if (!m || (m.role !== 'user' && m.role !== 'program' && m.role !== 'model')) continue;
    const msgId = String(m.id || '');
    if (/^(tool_|port_|quest_|sys_|itm_)/.test(msgId)) continue;
    const raw = m.shared_post
      ? (String(m.user_note || '').trim() || `Shared post from ${m.shared_post.authorHandle || m.shared_post.authorName || 'feed'}`)
      : String(m.text || '').trim();
    if (raw.startsWith('[Tool Response') || raw.toLowerCase().startsWith('[system:')) continue;
    const text = raw ? raw.replace(/!\[[^\]]*\]\([^)]+\)/g, '[Image]').replace(/\s+/g, ' ').trim() : (m.image_url ? '[Image]' : '');
    if (!text) continue;
    const clipped = text.length > 260 ? `${text.slice(0, 259).trimEnd()}…` : text;
    return m.role === 'user' ? `You: ${clipped}` : clipped;
  }
  return '';
}

function formatDmTimestamp(raw) {
  if (!raw) return '';
  const ms = typeof raw === 'number' ? (raw > 1e12 ? raw : raw * 1000) : Date.parse(String(raw));
  if (!Number.isFinite(ms)) return '';
  return new Date(ms).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

function formatHumanFileSize(bytes) {
  const n = Number(bytes || 0);
  if (!Number.isFinite(n) || n <= 0) return '';
  if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  return `${Math.max(1, Math.round(n / 1024))} KB`;
}

export function getDirectConvoKey(convo) {
  if (!convo || typeof convo !== 'object') return '';
  const network = convo.network === 'bluesky'
    ? 'bluesky'
    : (convo.network === 'matrix' ? 'matrix' : 'fediverse');
  const idPart = String(convo.id || '').trim();
  const handlePart = String(convo.handle || '').trim().replace(/^@/, '').toLowerCase();
  return `${network}:${idPart || (handlePart ? `new:${handlePart}` : '')}`;
}

async function withBskyChatRefusal(peerHandle, call) {
  try {
    return await call();
  } catch (err) {
    const friendly = describeBskyChatRefusal(err, peerHandle);
    if (friendly) throw new Error(friendly, { cause: err });
    throw err;
  }
}

/**
 * Resolve a DM recipient handle, DID, or author object into a normalized conversation descriptor.
 */
export async function resolveDirectConversationTarget(
  recipient,
  { fediConvos = [], bskyConvos = [], matrixConvos = [] } = {}
) {
  const isObj = Boolean(recipient && typeof recipient === 'object');
  const rawFull = String(isObj ? (recipient.handle || recipient.did || '') : (recipient || '')).trim();
  const rawHandle = rawFull.replace(/^@/, '');
  const explicitProto = isObj ? String(recipient.protocol || recipient.network || '').toLowerCase() : '';
  const rawDid = isObj ? String(recipient.did || '').trim() : '';
  if (!rawHandle && !rawDid) return null;

  const authState = authStore.get();
  const looksMatrix = explicitProto === 'matrix' || (!explicitProto && isMatrixHandleOrRoom(rawFull));
  if (looksMatrix) {
    const mx = await getAuthenticatedAccount('matrix');
    if (!mx) throw new Error('Connect Matrix under Profile → Accounts & Bridges.');
    const resolved = await startOrJoinMatrixTarget({
      homeserverUrl: mx.meta.instanceUrl || mx.meta.serviceUrl,
      ownUserId: mx.meta.userId || mx.meta.acct || '',
      targetInput: rawFull,
      existingConvos: matrixConvos,
      accessToken: mx.secrets.accessToken,
      refreshToken: mx.secrets.refreshToken,
      tokenEndpoint: mx.secrets.tokenEndpoint,
      clientId: mx.secrets.clientId,
      onSessionRefreshed: (tok) => updateAccountTokens(mx.meta.id, tok),
    });
    return {
      kind: 'human',
      ...resolved,
    };
  }
  const looksBluesky = explicitProto === 'bluesky'
    || (
      !explicitProto
      && authState.isBlueskyConnected
      && (rawHandle.startsWith('did:') || (!rawHandle.includes('@') && (rawHandle.includes('.') || !authState.isMastodonConnected)))
    );

  if (looksBluesky) {
    const cleanHandle = rawHandle.toLowerCase();
    const targetDid = rawDid || (rawHandle.startsWith('did:') ? rawHandle : '');
    const existingBsky = bskyConvos.find((c) => {
      const peerDidMatch = targetDid && (c.rawConvo?.members || []).some((m) => m.did === targetDid);
      const peerHandleMatch = cleanHandle && String(c.handle || '').replace(/^@/, '').toLowerCase() === cleanHandle;
      return Boolean(peerDidMatch || peerHandleMatch);
    });
    if (existingBsky) return existingBsky;

    const bsky = await getAuthenticatedAccount('bluesky');
    if (!bsky) throw new Error('Connect Bluesky under Profile → Accounts & Bridges.');
    let peerDid = targetDid;
    let peerDisplay = isObj ? (recipient.displayName || rawHandle) : rawHandle;
    let peerAvatar = isObj ? (recipient.avatar || '') : '';
    if (!peerDid) {
      const prof = await getBskyProfile({
        serviceUrl: bsky.meta.serviceUrl,
        accessJwt: bsky.secrets.accessJwt,
        refreshJwt: bsky.secrets.refreshJwt,
        onSessionRefreshed: (tok) => updateAccountTokens(bsky.meta.id, tok),
        actor: rawHandle,
      });
      peerDid = prof?.did || '';
      peerDisplay = prof?.displayName || prof?.handle || peerDisplay;
      peerAvatar = prof?.avatar || peerAvatar;
    }
    if (!peerDid) throw new Error(`Could not find Bluesky account @${rawHandle}.`);
    const res = await withBskyChatRefusal(rawHandle, () => getBskyConvoForMembers({
      serviceUrl: bsky.meta.serviceUrl,
      accessJwt: bsky.secrets.accessJwt,
      refreshJwt: bsky.secrets.refreshJwt,
      onSessionRefreshed: (tok) => updateAccountTokens(bsky.meta.id, tok),
      members: bsky.meta.did ? [bsky.meta.did, peerDid] : [peerDid],
    }));
    const convo = res?.convo;
    const peer = (convo?.members || []).find((m) => m.did !== bsky.meta.did) || convo?.members?.[0];
    return {
      kind: 'human',
      network: 'bluesky',
      id: convo?.id || '',
      displayName: peer?.displayName || peerDisplay || rawHandle,
      handle: peer?.handle || rawHandle,
      avatar: peer?.avatar || peerAvatar || '',
      status: convo?.status || 'accepted',
      rawConvo: convo || null,
    };
  }

  const cleanFedi = rawHandle.replace(/^@/, '');
  const existingFedi = fediConvos.find(
    (c) => String(c.handle || '').replace(/^@/, '').toLowerCase() === cleanFedi.toLowerCase()
  );
  return existingFedi || {
    kind: 'human',
    network: 'fediverse',
    id: `new:${cleanFedi}`,
    displayName: (isObj && recipient.displayName) ? recipient.displayName : `@${cleanFedi}`,
    handle: cleanFedi,
    avatar: (isObj && recipient.avatar) ? recipient.avatar : '',
    status: 'accepted',
    rawConvo: null,
  };
}

/**
 * Mount a Sanctuary-styled 1:1 Direct Message conversation into a container (right dock or standalone).
 */
export function mountDirectMessageThread(containerEl, { convo, onBack, onMessageSent } = {}) {
  const doc = containerEl?.ownerDocument || globalThis.document;
  let threadDestroyed = false;
  let lastReplyStatusId = convo?.rawConvo?.lastStatus?.id || null;
  const allocatedBlobUrls = [];
  let olderFromToken = '';
  let olderHistoryMessages = [];
  let accumulatedMatrixMessages = [];
  let matrixMemberNames = {};
  let hasLoadedOlderPages = false;
  let trackedMatrixRoomId = convo?.id || '';
  let activeReplyTarget = null;
  let activeEditTarget = null;
  let lastMatrixTypingSentAt = 0;

  containerEl.replaceChildren();
  const wrap = doc.createElement('section');
  wrap.className = 'sanctuary-thread-view human-dm-thread';

  const header = doc.createElement('header');
  const titleArea = doc.createElement('div');
  titleArea.className = 'header-title-area';

  const backBtn = doc.createElement('button');
  backBtn.type = 'button';
  backBtn.className = 'back-nav-btn dm-dock-back-btn';
  backBtn.setAttribute('aria-label', 'Back to Sanctuary chat');
  backBtn.title = 'Back to Sanctuary chat';
  backBtn.textContent = '←';
  backBtn.addEventListener('click', () => onBack?.());

  const avatarImg = doc.createElement('img');
  avatarImg.className = 'convo-avatar dm-header-avatar';
  avatarImg.alt = convo?.displayName || convo?.handle || 'Peer avatar';
  bindAvatarImage(avatarImg, convo?.avatar || '');

  const metaCol = doc.createElement('div');
  metaCol.className = 'dm-header-meta';
  const peerTitle = doc.createElement('strong');
  peerTitle.className = 'human-dm-peer-name';
  peerTitle.textContent = convo?.displayName || convo?.handle || 'Direct Message';

  const peerHandle = doc.createElement('span');
  peerHandle.className = 'post-author-handle';
  const rawConvoHandle = String(convo?.handle || '').trim();
  peerHandle.textContent = formatHandleTag(rawConvoHandle);
  metaCol.append(peerTitle, peerHandle);
  titleArea.append(backBtn, avatarImg, metaCol);

  const headerActions = doc.createElement('div');
  headerActions.className = 'header-actions';
  const netPill = doc.createElement('span');
  netPill.className = 'badge-default dm-network-pill';
  const syncNetPill = () => {
    netPill.textContent = convo?.network === 'bluesky'
      ? 'Bluesky'
      : (convo?.network === 'matrix'
        ? (convo?.encrypted ? 'Matrix · E2EE' : 'Matrix')
        : 'Fediverse');
  };
  syncNetPill();
  headerActions.appendChild(netPill);

  header.append(titleArea, headerActions);

  const streamEl = doc.createElement('div');
  streamEl.className = 'sanctuary-chat-container human-dm-messages';
  if (convo?.rawConvo || convo?.network === 'bluesky' || convo?.network === 'matrix') {
    streamEl.appendChild(createLoadingState('Loading messages…', { doc, compact: true }));
  } else {
    const promptEl = doc.createElement('p');
    promptEl.className = 'empty-state';
    promptEl.textContent = `Send a direct Fediverse mention to @${String(convo?.handle || '').replace(/^@/, '')}.`;
    streamEl.appendChild(promptEl);
  }

  function buildDmBubbleRow({
    isMe,
    senderName = '',
    senderHandle = '',
    senderLabel = '',
    avatarUrl = '',
    mxAuth = null,
    text = '',
    html = '',
    emojis = [],
    media = [],
    mxcLoader = null,
    timestamp = '',
    reactions = [],
    reactionOptions = DEFAULT_REACTION_EMOJIS,
    onToggleReaction = null,
    edited = false,
    replyTo = null,
    mediaKind = 'image',
    fileName = '',
    fileSize = 0,
    readBy = [],
    onReply = null,
    onEdit = null,
    onDelete = null,
  }) {
    const row = doc.createElement('div');
    row.className = `message-row ${isMe ? 'user-row' : 'program-row'}`;

    const displayName = String(
      senderName || senderLabel || (isMe ? 'You' : (convo?.displayName || convo?.handle || 'Peer'))
    ).trim();
    const resolvedAvatar = avatarUrl || (!isMe ? convo?.avatar : '') || '';
    let avatarContainer = null;
    if (!isMe || resolvedAvatar) {
      avatarContainer = doc.createElement('div');
      avatarContainer.className = 'avatar-container';
      const pImg = doc.createElement('img');
      pImg.className = 'avatar';
      pImg.alt = displayName || 'User';
      bindAvatarImage(pImg, resolvedAvatar, { mxAuth });
      avatarContainer.appendChild(pImg);
    }
    if (!isMe && avatarContainer) {
      row.appendChild(avatarContainer);
    }

    const bubblesContainer = doc.createElement('div');
    bubblesContainer.className = 'message-bubbles-container';

    const bubble = doc.createElement('div');
    bubble.className = `message ${isMe ? 'user' : 'program'}`;

    const formattedTime = formatDmTimestamp(timestamp);
    const cleanHandle = String(senderHandle || '').trim();
    const normDisplay = displayName.replace(/^@/, '').toLowerCase();
    const normHandle = cleanHandle.replace(/^@/, '').toLowerCase();
    const headerBar = doc.createElement('div');
    headerBar.className = 'dm-message-header';

    const identity = doc.createElement('div');
    identity.className = 'dm-sender-identity';
    const senderEl = doc.createElement('strong');
    senderEl.className = 'dm-sender-label';
    senderEl.textContent = displayName;
    identity.appendChild(senderEl);

    if (cleanHandle && normHandle !== normDisplay) {
      const handleEl = doc.createElement('span');
      handleEl.className = 'dm-sender-handle post-author-handle';
      handleEl.textContent = formatHandleTag(cleanHandle);
      identity.appendChild(handleEl);
    }
    headerBar.appendChild(identity);

    if (formattedTime) {
      const timeEl = doc.createElement('span');
      timeEl.className = 'message-timestamp';
      timeEl.textContent = formattedTime;
      headerBar.appendChild(timeEl);
    }
    if (edited) {
      const editedEl = doc.createElement('span');
      editedEl.className = 'dm-edited-tag';
      editedEl.textContent = '✎';
      editedEl.title = 'Edited';
      editedEl.setAttribute('aria-label', 'Edited');
      headerBar.appendChild(editedEl);
    }
    bubble.appendChild(headerBar);

    if (replyTo && (replyTo.text || replyTo.senderDisplayName || replyTo.sender)) {
      const quoteEl = doc.createElement('div');
      quoteEl.className = 'dm-reply-quote';
      const quoteAuthor = String(replyTo.senderDisplayName || replyTo.sender || '').trim();
      const rawQuote = String(replyTo.text || '').replace(/\s+/g, ' ').trim();
      const snippet = rawQuote.length > 100 ? `${rawQuote.slice(0, 99).trimEnd()}…` : rawQuote;
      quoteEl.textContent = quoteAuthor ? `> ${quoteAuthor}: ${snippet}` : `> ${snippet}`;
      bubble.appendChild(quoteEl);
    }

    const textDiv = doc.createElement('div');
    textDiv.className = 'message-text';
    if (html) {
      renderSanitizedHtml(textDiv, html, emojis);
    } else {
      const p = doc.createElement('p');
      p.textContent = String(text || '');
      textDiv.appendChild(p);
    }
    bubble.appendChild(textDiv);

    if (Array.isArray(media) && media.length > 0) {
      const mediaWrap = doc.createElement('div');
      mediaWrap.className = 'dm-message-media';
      for (const m of media) {
        const safeSrc = cleanMastodonMediaUrl(m?.url || m?.previewUrl);
        if (!safeSrc) continue;
        const mImg = doc.createElement('img');
        mImg.src = safeSrc;
        mImg.alt = m?.description || 'Attachment';
        mImg.loading = 'lazy';
        mediaWrap.appendChild(mImg);
      }
      if (mediaWrap.childNodes.length > 0) {
        bubble.appendChild(mediaWrap);
      }
    }

    if (typeof mxcLoader === 'function') {
      const mediaWrap = doc.createElement('div');
      mediaWrap.className = 'dm-message-media';
      bubble.appendChild(mediaWrap);
      if (mediaKind === 'file') {
        const resolvedName = String(fileName || text || 'attachment').trim() || 'attachment';
        const sizeLabel = fileSize > 0 ? formatHumanFileSize(fileSize) : '';
        const dlBtn = doc.createElement('button');
        dlBtn.type = 'button';
        dlBtn.className = 'dm-file-download-btn';
        dlBtn.textContent = sizeLabel ? `📎 ${resolvedName} (${sizeLabel})` : `📎 ${resolvedName}`;
        let dlBusy = false;
        dlBtn.addEventListener('click', async () => {
          if (dlBusy || threadDestroyed) return;
          dlBusy = true;
          dlBtn.disabled = true;
          try {
            const blobUrl = await mxcLoader();
            if (threadDestroyed || !blobUrl) return;
            allocatedBlobUrls.push(blobUrl);
            const link = doc.createElement('a');
            link.href = blobUrl;
            link.download = resolvedName;
            link.style.display = 'none';
            doc.body?.appendChild(link);
            link.click?.();
            link.remove?.();
          } catch (err) {
            showAlert('Download Failed', describeFetchError(err, 'Unable to download attachment.'));
          } finally {
            if (!threadDestroyed) {
              dlBusy = false;
              dlBtn.disabled = false;
            }
          }
        });
        mediaWrap.appendChild(dlBtn);
      } else {
        void mxcLoader().then((blobUrl) => {
          if (threadDestroyed || !blobUrl) return;
          allocatedBlobUrls.push(blobUrl);
          if (mediaKind === 'audio') {
            const audioEl = doc.createElement('audio');
            audioEl.controls = true;
            audioEl.preload = 'metadata';
            audioEl.src = blobUrl;
            mediaWrap.appendChild(audioEl);
          } else if (mediaKind === 'video') {
            const videoEl = doc.createElement('video');
            videoEl.controls = true;
            videoEl.preload = 'metadata';
            videoEl.src = blobUrl;
            mediaWrap.appendChild(videoEl);
          } else {
            const mImg = doc.createElement('img');
            mImg.src = blobUrl;
            mImg.alt = text || 'Matrix attachment';
            mImg.loading = 'lazy';
            mediaWrap.appendChild(mImg);
          }
        }).catch(() => {});
      }
    }

    const normalizedReactions = (Array.isArray(reactions) ? reactions : []).filter(
      (r) => r?.emoji && Number(r?.count || 0) > 0
    );
    const canReact = typeof onToggleReaction === 'function';
    const seenList = Array.isArray(readBy) ? readBy.filter(Boolean) : [];
    if (normalizedReactions.length > 0 || canReact || seenList.length > 0) {
      const reactionsRow = doc.createElement('div');
      reactionsRow.className = 'dm-reactions-row';

      let reactionBusy = false;
      const runReactionToggle = async (emoji, existing) => {
        if (!canReact || reactionBusy || threadDestroyed) return;
        reactionBusy = true;
        const btns = Array.from(reactionsRow.querySelectorAll('button'));
        for (const b of btns) b.disabled = true;
        try {
          await onToggleReaction(emoji, existing);
        } finally {
          if (!threadDestroyed) {
            reactionBusy = false;
            for (const b of btns) b.disabled = false;
          }
        }
      };

      for (const r of normalizedReactions) {
        const chip = doc.createElement('button');
        chip.type = 'button';
        chip.className = `dm-reaction-chip${r.reactedByMe ? ' is-active' : ''}`;
        chip.setAttribute('aria-pressed', r.reactedByMe ? 'true' : 'false');
        chip.setAttribute('aria-label', `${r.emoji} reaction (${r.count})`);
        if (Array.isArray(r.senders) && r.senders.length > 0) {
          chip.title = `${r.emoji} ${r.senders.join(', ')}`;
        }
        const emojiSpan = doc.createElement('span');
        emojiSpan.className = 'dm-reaction-emoji';
        emojiSpan.textContent = r.emoji;
        const countSpan = doc.createElement('span');
        countSpan.className = 'dm-reaction-count';
        countSpan.textContent = String(r.count);
        chip.append(emojiSpan, countSpan);
        if (canReact) {
          chip.addEventListener('click', () => {
            void runReactionToggle(r.emoji, r);
          });
        } else {
          chip.disabled = true;
        }
        reactionsRow.appendChild(chip);
      }

      if (canReact) {
        const addBtn = doc.createElement('button');
        addBtn.type = 'button';
        addBtn.className = 'dm-reaction-add-btn';
        addBtn.setAttribute('aria-label', 'Add reaction');
        addBtn.setAttribute('aria-expanded', 'false');
        addBtn.title = 'React';
        addBtn.textContent = '☺+';

        const picker = doc.createElement('div');
        picker.className = 'dm-reaction-picker';
        picker.hidden = true;
        const options = Array.isArray(reactionOptions) && reactionOptions.length > 0
          ? reactionOptions
          : DEFAULT_REACTION_EMOJIS;
        for (const emoji of options) {
          const existingMatch = normalizedReactions.find((r) => r.emoji === emoji) || null;
          const pBtn = doc.createElement('button');
          pBtn.type = 'button';
          pBtn.className = `dm-reaction-picker-btn${existingMatch?.reactedByMe ? ' is-active' : ''}`;
          pBtn.setAttribute('aria-label', `React with ${emoji}`);
          pBtn.textContent = emoji;
          pBtn.addEventListener('click', () => {
            picker.hidden = true;
            addBtn.setAttribute('aria-expanded', 'false');
            void runReactionToggle(emoji, existingMatch);
          });
          picker.appendChild(pBtn);
        }

        addBtn.addEventListener('click', () => {
          const nextHidden = !picker.hidden;
          picker.hidden = nextHidden;
          addBtn.setAttribute('aria-expanded', nextHidden ? 'false' : 'true');
        });

        reactionsRow.append(addBtn, picker);
      }

      if (seenList.length > 0) {
        const hoverNames = `Seen by ${seenList.join(', ')}`;
        const receiptEl = doc.createElement('span');
        receiptEl.className = 'dm-read-receipt';
        receiptEl.title = hoverNames;
        receiptEl.setAttribute('aria-label', hoverNames);
        const eyeSpan = doc.createElement('span');
        eyeSpan.className = 'dm-read-receipt-icon';
        eyeSpan.innerHTML = SEEN_EYE_SVG;
        const countSpan = doc.createElement('span');
        countSpan.className = 'dm-read-receipt-count';
        countSpan.textContent = `+ ${seenList.length}`;
        receiptEl.append(eyeSpan, countSpan);
        reactionsRow.appendChild(receiptEl);
      }

      bubble.appendChild(reactionsRow);
    }

    if (typeof onReply === 'function' || typeof onEdit === 'function' || typeof onDelete === 'function') {
      const actionsRow = doc.createElement('div');
      actionsRow.className = 'message-actions dm-msg-actions';
      const makeHoverBtn = (label, actionName, svg, handler) => {
        const btn = doc.createElement('button');
        btn.type = 'button';
        btn.className = 'action-icon-btn dm-msg-action-btn';
        btn.dataset.action = actionName;
        btn.setAttribute('aria-label', label);
        btn.title = label;
        btn.innerHTML = svg;
        btn.addEventListener('click', (e) => {
          e.stopPropagation();
          handler();
        });
        return btn;
      };
      if (typeof onReply === 'function') {
        actionsRow.appendChild(makeHoverBtn('Reply to message', 'reply', REPLY_HOVER_SVG, onReply));
      }
      if (typeof onEdit === 'function') {
        actionsRow.appendChild(makeHoverBtn('Edit message', 'edit', EDIT_HOVER_SVG, onEdit));
      }
      if (typeof onDelete === 'function') {
        actionsRow.appendChild(makeHoverBtn('Delete message', 'delete', DELETE_HOVER_SVG, onDelete));
      }
      bubble.appendChild(actionsRow);
    }

    bubblesContainer.appendChild(bubble);
    row.appendChild(bubblesContainer);
    if (isMe && avatarContainer) {
      row.appendChild(avatarContainer);
    }
    return row;
  }

  function scrollStreamToBottom() {
    streamEl.scrollTop = streamEl.scrollHeight || 0;
  }

  const dmTypingBar = doc.createElement('div');
  dmTypingBar.className = 'dm-typing-bar';
  dmTypingBar.hidden = true;

  const dmComposeContextBar = doc.createElement('div');
  dmComposeContextBar.className = 'dm-compose-context-bar';
  dmComposeContextBar.hidden = true;
  let syncComposeContextUi = () => {};

  function syncMatrixTypingUi(ownUserId = '') {
    if (convo?.network !== 'matrix' || !ownUserId || !convo?.id) {
      dmTypingBar.textContent = '';
      dmTypingBar.hidden = true;
      return;
    }
    const eph = getMatrixRoomEphemeral(ownUserId, convo.id);
    const peers = (eph.typingUserIds || []).filter((uid) => uid && uid !== ownUserId);
    if (peers.length === 0) {
      dmTypingBar.textContent = '';
      dmTypingBar.hidden = true;
      return;
    }
    dmTypingBar.hidden = false;
    dmTypingBar.textContent = peers.length === 1
      ? `${peers[0]} is typing…`
      : `${peers.slice(0, 3).join(', ')} are typing…`;
  }

  function renderMatrixTimeline({
    mx,
    mxAuth,
    ownUserId,
    hasEncryptedOrUndecrypted = false,
    scrollToBottom = true,
  }) {
    if (threadDestroyed) return;
    syncMatrixTypingUi(ownUserId);
    const ephemeral = getMatrixRoomEphemeral(ownUserId, convo.id);

    let loadOlderBtn = null;
    if (olderFromToken) {
      loadOlderBtn = doc.createElement('button');
      loadOlderBtn.type = 'button';
      loadOlderBtn.className = 'dm-load-older-btn edit-btn';
      loadOlderBtn.textContent = 'Load earlier messages';
      loadOlderBtn.addEventListener('click', async () => {
        if (threadDestroyed || !olderFromToken) return;
        loadOlderBtn.disabled = true;
        const tokenToFetch = olderFromToken;
        try {
          const olderData = await getMatrixRoomMessages({
            ...mxAuth,
            roomId: convo.id,
            ownUserId,
            accountId: mx.meta.id,
            deviceId: mx.secrets?.deviceId || '',
            fromToken: tokenToFetch,
          });
          if (threadDestroyed) return;
          hasLoadedOlderPages = true;
          if (olderData.memberDisplayNames) {
            matrixMemberNames = { ...matrixMemberNames, ...olderData.memberDisplayNames };
          }
          if (olderData.hasEncryptedEvents && !convo.encrypted) {
            convo.encrypted = true;
            syncNetPill();
          }
          const seenOlder = new Set();
          const nextOlderHistory = [];
          for (const item of [...(olderData.messages || []), ...olderHistoryMessages]) {
            const id = item?.id || '';
            if (id && seenOlder.has(id)) continue;
            if (id) seenOlder.add(id);
            nextOlderHistory.push(item);
          }
          olderHistoryMessages = nextOlderHistory;

          const seenAll = new Set();
          const merged = [];
          for (const item of [...(olderData.messages || []), ...accumulatedMatrixMessages]) {
            const id = item?.id || '';
            if (id && seenAll.has(id)) continue;
            if (id) seenAll.add(id);
            merged.push(item);
          }
          accumulatedMatrixMessages = merged;
          olderFromToken = (olderData.nextToken && olderData.nextToken !== tokenToFetch)
            ? olderData.nextToken
            : '';
          renderMatrixTimeline({
            mx,
            mxAuth,
            ownUserId,
            hasEncryptedOrUndecrypted: Boolean(
              hasEncryptedOrUndecrypted || olderData.hasUndecryptedEvents || olderData.hasEncryptedEvents
            ),
            scrollToBottom: false,
          });
        } catch (err) {
          showAlert('History Load Failed', describeFetchError(err, 'Unable to load earlier messages.'));
          if (!threadDestroyed) loadOlderBtn.disabled = false;
        }
      });
    }

    if (accumulatedMatrixMessages.length === 0) {
      const emptyEl = doc.createElement('p');
      emptyEl.className = 'empty-state';
      emptyEl.textContent = hasEncryptedOrUndecrypted
        ? 'Encrypted Matrix room — new messages use Megolm E2EE. Waiting for room keys for older history.'
        : `Start a Matrix conversation in ${convo.displayName || convo.handle || 'this room'}.`;
      streamEl.replaceChildren(...(loadOlderBtn ? [loadOlderBtn, emptyEl] : [emptyEl]));
      return;
    }

    const rows = accumulatedMatrixMessages.map((m) => {
      const isMe = Boolean(ownUserId && m.sender === ownUserId);
      const mediaKind = m.msgtype === 'm.audio'
        ? 'audio'
        : (m.msgtype === 'm.video'
          ? 'video'
          : (m.msgtype === 'm.file' ? 'file' : 'image'));
      const isMediaMsg = Boolean(
        m.mxcUrl && (
          m.msgtype === 'm.image'
          || m.msgtype === 'm.audio'
          || m.msgtype === 'm.video'
          || m.msgtype === 'm.file'
        )
      );
      const senderName = m.senderDisplayName
        || (isMe ? (mx.meta?.displayName || '') : (!convo.isRoom ? (convo.displayName || '') : ''))
        || m.sender;
      const avatarUrl = m.senderAvatar
        || (isMe ? (mx.meta?.avatar || '') : (!convo.isRoom ? (convo.avatar || '') : ''));
      const readBy = m.id
        ? (ephemeral.receiptsByEventId?.[m.id] || [])
            .filter((uid) => uid && uid !== ownUserId)
            .map((uid) => matrixMemberNames[uid] || uid)
        : [];
      return buildDmBubbleRow({
        isMe,
        senderName,
        senderHandle: m.sender || '',
        avatarUrl,
        mxAuth,
        text: m.text || '',
        html: m.html || '',
        edited: Boolean(m.edited),
        replyTo: m.replyTo || null,
        mediaKind,
        fileName: m.fileName || m.text || '',
        fileSize: Number(m.fileSize || 0),
        readBy,
        mxcLoader: isMediaMsg
          ? () => (
              m.msgtype === 'm.image' && !m.encryptedFile
                ? fetchMatrixThumbnailBlobUrl({
                    ...mxAuth,
                    mxcUri: m.mxcUrl,
                    mimeType: m.mimeType || '',
                  })
                : fetchMatrixMediaBlobUrl({
                    ...mxAuth,
                    mxcUri: m.mxcUrl,
                    encryptedFile: m.encryptedFile || null,
                    mimeType: m.mimeType || '',
                  })
            )
          : null,
        timestamp: m.timestamp || '',
        reactions: m.reactions || [],
        reactionOptions: DEFAULT_REACTION_EMOJIS,
        onToggleReaction: m.id
          ? async (emoji, existing) => {
              try {
                if (existing?.reactedByMe && existing?.ownReactionEventId) {
                  await redactMatrixEvent({
                    ...mxAuth,
                    roomId: convo.id,
                    eventId: existing.ownReactionEventId,
                  });
                } else {
                  await sendMatrixReaction({
                    ...mxAuth,
                    roomId: convo.id,
                    targetEventId: m.id,
                    emoji,
                  });
                }
                await loadMessages();
              } catch (err) {
                showAlert('Reaction Failed', describeFetchError(err, 'Unable to update reaction.'));
              }
            }
          : null,
        onReply: m.id
          ? () => {
              activeEditTarget = null;
              activeReplyTarget = { ...m, eventId: m.id, senderDisplayName: senderName };
              syncComposeContextUi();
              input.focus?.();
            }
          : null,
        onEdit: (isMe && m.id && (m.msgtype === 'm.text' || m.msgtype === 'm.emote'))
          ? () => {
              activeReplyTarget = null;
              activeEditTarget = m;
              input.value = m.text || '';
              syncComposeContextUi();
              syncInputState();
              input.focus?.();
            }
          : null,
        onDelete: (isMe && m.id)
          ? async () => {
              try {
                await redactMatrixEvent({
                  ...mxAuth,
                  roomId: convo.id,
                  eventId: m.id,
                });
                olderHistoryMessages = olderHistoryMessages.filter((item) => item?.id !== m.id);
                await loadMessages();
              } catch (err) {
                showAlert('Delete Failed', describeFetchError(err, 'Unable to delete message.'));
              }
            }
          : null,
      });
    });

    streamEl.replaceChildren(...(loadOlderBtn ? [loadOlderBtn, ...rows] : rows));
    if (scrollToBottom) scrollStreamToBottom();
  }

  async function loadMessages() {
    if (threadDestroyed || !convo) return;
    if (convo.network === 'matrix') {
      const mx = await getAuthenticatedAccount('matrix');
      if (!mx || threadDestroyed) return;
      if (convo.isInvite || convo.isSpaceRoom || convo.status === 'request' || convo.status === 'space_room') {
        const isSpaceChannel = Boolean(convo.isSpaceRoom || convo.status === 'space_room');
        const invCard = doc.createElement('div');
        invCard.className = 'empty-state';
        const invText = doc.createElement('p');
        invText.textContent = convo.snippet || (isSpaceChannel
          ? `Join ${convo.displayName || convo.handle || convo.id} to read and post messages.`
          : `Invitation to join ${convo.displayName || convo.id}`);
        const acceptBtn = doc.createElement('button');
        acceptBtn.type = 'button';
        acceptBtn.className = 'edit-btn edit-save-btn';
        acceptBtn.style.marginTop = '8px';
        acceptBtn.textContent = isSpaceChannel ? 'Join Matrix Channel' : 'Accept Matrix Invitation';
        acceptBtn.addEventListener('click', async () => {
          acceptBtn.disabled = true;
          try {
            const joinTarget = isSpaceChannel && convo.handle?.startsWith('#') ? convo.handle : convo.id;
            const joinedId = await acceptMatrixInvite({
              homeserverUrl: mx.meta.instanceUrl || mx.meta.serviceUrl,
              roomIdOrAlias: joinTarget,
              viaServers: convo.viaServers || [],
              accessToken: mx.secrets.accessToken,
              refreshToken: mx.secrets.refreshToken,
              tokenEndpoint: mx.secrets.tokenEndpoint,
              clientId: mx.secrets.clientId,
              onSessionRefreshed: (tok) => updateAccountTokens(mx.meta.id, tok),
            });
            if (joinedId) convo.id = joinedId;
            convo.status = 'accepted';
            convo.isInvite = false;
            convo.isSpaceRoom = false;
            convo.unread = false;
            onMessageSent?.(convo);
            if (!convo.isSpace) await loadMessages();
            else onBack?.();
          } catch (err) {
            showAlert('Matrix Join Failed', describeFetchError(err, 'Unable to join room.'));
            acceptBtn.disabled = false;
          }
        });
        invCard.append(invText, acceptBtn);
        streamEl.replaceChildren(invCard);
        return;
      }

      const mxAuth = {
        homeserverUrl: mx.meta.instanceUrl || mx.meta.serviceUrl,
        accessToken: mx.secrets.accessToken,
        refreshToken: mx.secrets.refreshToken,
        tokenEndpoint: mx.secrets.tokenEndpoint,
        clientId: mx.secrets.clientId,
        onSessionRefreshed: (tok) => updateAccountTokens(mx.meta.id, tok),
      };
      if (convo?.avatar) {
        bindAvatarImage(avatarImg, convo.avatar, { mxAuth });
      }
      if (trackedMatrixRoomId !== convo.id) {
        trackedMatrixRoomId = convo.id;
        olderFromToken = '';
        olderHistoryMessages = [];
        accumulatedMatrixMessages = [];
        matrixMemberNames = {};
        hasLoadedOlderPages = false;
      }
      const ownUserId = String(mx.meta?.userId || mx.meta?.acct || '');
      const data = await getMatrixRoomMessages({
        ...mxAuth,
        roomId: convo.id,
        ownUserId,
        accountId: mx.meta.id,
        deviceId: mx.secrets?.deviceId || '',
      });
      if (threadDestroyed) return;
      if (data.memberDisplayNames) {
        matrixMemberNames = { ...matrixMemberNames, ...data.memberDisplayNames };
      }
      if (data.hasEncryptedEvents && !convo.encrypted) {
        convo.encrypted = true;
      }
      syncNetPill();
      if (!hasLoadedOlderPages) {
        olderFromToken = data.nextToken || '';
        accumulatedMatrixMessages = [...(data.messages || [])];
      } else {
        const latestIds = new Set((data.messages || []).map((item) => item?.id).filter(Boolean));
        const preservedOlder = olderHistoryMessages.filter((item) => !item?.id || !latestIds.has(item.id));
        accumulatedMatrixMessages = [...preservedOlder, ...(data.messages || [])];
      }
      renderMatrixTimeline({
        mx,
        mxAuth,
        ownUserId,
        hasEncryptedOrUndecrypted: Boolean(data.hasUndecryptedEvents || data.hasEncryptedEvents),
        scrollToBottom: true,
      });
      return;
    }

    if (convo.network === 'bluesky') {
      const bsky = await getAuthenticatedAccount('bluesky');
      if (!bsky || threadDestroyed) return;
      const bskyAuth = {
        serviceUrl: bsky.meta.serviceUrl,
        accessJwt: bsky.secrets.accessJwt,
        refreshJwt: bsky.secrets.refreshJwt,
        onSessionRefreshed: (tok) => updateAccountTokens(bsky.meta.id, tok),
      };
      const data = await getBskyConvoMessages({
        ...bskyAuth,
        convoId: convo.id,
      });
      if (threadDestroyed) return;
      const msgs = [...(data?.messages || [])].reverse();
      if (msgs.length === 0) {
        const emptyEl = doc.createElement('p');
        emptyEl.className = 'empty-state';
        emptyEl.textContent = `Start a conversation with ${convo.displayName || convo.handle || 'this user'}.`;
        streamEl.replaceChildren(emptyEl);
        return;
      }
      const membersByDid = new Map();
      for (const member of convo.rawConvo?.members || []) {
        if (member?.did) membersByDid.set(member.did, member);
      }
      const ownDid = String(bsky.meta?.did || '');
      streamEl.replaceChildren(
        ...msgs.map((m) => {
          const senderDid = String(m.sender?.did || '');
          const isMe = Boolean(ownDid && senderDid === ownDid);
          const member = senderDid ? membersByDid.get(senderDid) : null;
          const senderName = member?.displayName
            || (isMe ? (bsky.meta?.displayName || bsky.meta?.handle || 'You') : (convo.displayName || convo.handle || 'Peer'));
          const senderHandle = member?.handle || (isMe ? (bsky.meta?.handle || '') : (convo.handle || ''));
          const avatarUrl = member?.avatar || (isMe ? (bsky.meta?.avatar || '') : (convo.avatar || ''));
          const reactions = aggregateBskyMessageReactions(m.reactions, ownDid);
          return buildDmBubbleRow({
            isMe,
            senderName,
            senderHandle,
            avatarUrl,
            text: m.text || '',
            timestamp: m.sentAt || '',
            reactions,
            reactionOptions: DEFAULT_REACTION_EMOJIS,
            onToggleReaction: m.id
              ? async (emoji, existing) => {
                  try {
                    if (existing?.reactedByMe) {
                      await removeBskyConvoReaction({
                        ...bskyAuth,
                        convoId: convo.id,
                        messageId: m.id,
                        value: emoji,
                      });
                    } else {
                      await addBskyConvoReaction({
                        ...bskyAuth,
                        convoId: convo.id,
                        messageId: m.id,
                        value: emoji,
                      });
                    }
                    await loadMessages();
                  } catch (err) {
                    showAlert(
                      'Reaction Failed',
                      describeBskyChatRefusal(err, convo.handle) || describeFetchError(err, 'Unable to update reaction.')
                    );
                  }
                }
              : null,
          });
        })
      );
      scrollStreamToBottom();
      return;
    }

    if (convo.rawConvo?.lastStatus) {
      const fedi = await getAuthenticatedAccount('fediverse');
      if (threadDestroyed) return;
      const lastSt = convo.rawConvo.lastStatus;
      let threadStatuses = [lastSt];
      if (fedi?.meta?.instanceUrl && lastSt.id) {
        try {
          const ctx = await getStatusContext({
            instanceUrl: fedi.meta.instanceUrl,
            accessToken: fedi.secrets?.accessToken || '',
            statusId: lastSt.id,
          });
          if (threadDestroyed) return;
          const combined = [...(ctx.ancestors || []), ctx.status || lastSt, ...(ctx.descendants || [])];
          const byId = new Map();
          for (const st of combined) {
            if (st?.id && !byId.has(st.id)) byId.set(st.id, st);
          }
          if (byId.size > 0) {
            threadStatuses = [...byId.values()].sort(
              (a, b) => (a.createdAtMs || Date.parse(a.createdAt || '') || 0) - (b.createdAtMs || Date.parse(b.createdAt || '') || 0)
            );
          }
        } catch {
          // Fall back to lastStatus cleanly if context endpoint is unavailable
        }
      }
      if (threadStatuses.length > 0) {
        lastReplyStatusId = threadStatuses[threadStatuses.length - 1]?.id || lastReplyStatusId;
      }
      const ownId = String(fedi?.meta?.userId || '');
      const ownAcct = String(fedi?.meta?.acct || fedi?.meta?.handle || '').replace(/^@/, '').toLowerCase();
      const renderFediverseThread = () => {
        if (threadDestroyed) return;
        streamEl.replaceChildren(
          ...threadStatuses.map((st) => {
            const stId = String(st?.author?.id || '');
            const stAcct = String(st?.author?.acct || st?.author?.username || '').replace(/^@/, '').toLowerCase();
            const isMe = Boolean(
              (ownId && stId && stId === ownId)
              || (ownAcct && stAcct && stAcct === ownAcct)
            );
            const senderName = st?.author?.displayName
              || st?.author?.username
              || (isMe ? (fedi?.meta?.displayName || 'You') : (convo.displayName || convo.handle || 'Peer'));
            const senderHandle = st?.author?.acct
              || (isMe ? (fedi?.meta?.acct || fedi?.meta?.handle || '') : (convo.handle || ''));
            const avatarUrl = st?.author?.avatar
              || (isMe ? (fedi?.meta?.avatar || '') : (convo.avatar || ''));
            return buildDmBubbleRow({
              isMe,
              senderName,
              senderHandle,
              avatarUrl,
              html: st.contentHtml || '',
              emojis: st.emojis || [],
              media: st.media || [],
              timestamp: st.createdAt || '',
              reactions: buildFediverseStatusReactions(st),
              reactionOptions: ['❤️'],
              onToggleReaction: (st?.id && fedi?.meta?.instanceUrl && fedi?.secrets?.accessToken)
                ? async () => {
                    try {
                      const updated = await toggleFavourite({
                        instanceUrl: fedi.meta.instanceUrl,
                        accessToken: fedi.secrets.accessToken,
                        statusId: st.id,
                        favourited: Boolean(st.viewerState?.favourited),
                      });
                      const idx = threadStatuses.findIndex((item) => item?.id === st.id);
                      if (idx >= 0 && updated) {
                        threadStatuses[idx] = updated;
                      }
                      renderFediverseThread();
                    } catch (err) {
                      showAlert('Reaction Failed', describeFetchError(err, 'Unable to update reaction.'));
                    }
                  }
                : null,
            });
          })
        );
      };
      renderFediverseThread();
      scrollStreamToBottom();
    }
  }

  const replyForm = doc.createElement('form');
  replyForm.className = 'sanctuary-input-area human-dm-reply-form';
  const allowMedia = convo?.network !== 'bluesky';
  let stagedFile = null;

  const dmAttachmentBar = doc.createElement('div');
  dmAttachmentBar.className = 'dm-attachment-bar';
  dmAttachmentBar.hidden = true;

  const wrapper = doc.createElement('div');
  wrapper.className = 'input-wrapper';

  const lbl = doc.createElement('label');
  lbl.setAttribute('for', 'human-dm-input');
  lbl.className = 'sr-only';
  lbl.textContent = 'Direct message';

  const input = doc.createElement('textarea');
  input.id = 'human-dm-input';
  input.className = 'sanctuary-user-input human-dm-input';
  input.rows = 1;
  input.placeholder = `Message ${convo?.displayName || convo?.handle || 'peer'}...`;

  const syncInputState = () => {
    wrapper.classList.toggle('has-unsent-text', input.value.trim().length > 0 || Boolean(stagedFile));
  };

  syncComposeContextUi = () => {
    dmComposeContextBar.replaceChildren();
    if (!activeReplyTarget && !activeEditTarget) {
      dmComposeContextBar.hidden = true;
      return;
    }
    dmComposeContextBar.hidden = false;
    const labelEl = doc.createElement('span');
    labelEl.className = 'dm-compose-context-label';
    if (activeEditTarget) {
      labelEl.textContent = 'Editing message';
    } else {
      const targetSender = activeReplyTarget.senderDisplayName || activeReplyTarget.sender || 'peer';
      const rawSnippet = String(activeReplyTarget.text || '').replace(/\s+/g, ' ').trim();
      const snippet = rawSnippet.length > 80 ? `${rawSnippet.slice(0, 79).trimEnd()}…` : rawSnippet;
      labelEl.textContent = `Replying to ${targetSender}: ${snippet}`;
    }
    const cancelBtn = doc.createElement('button');
    cancelBtn.type = 'button';
    cancelBtn.className = 'dm-compose-context-cancel';
    cancelBtn.setAttribute('aria-label', 'Cancel');
    cancelBtn.textContent = '×';
    cancelBtn.addEventListener('click', () => {
      const wasEditing = Boolean(activeEditTarget);
      activeReplyTarget = null;
      activeEditTarget = null;
      if (wasEditing) {
        input.value = '';
        syncInputState();
      }
      syncComposeContextUi();
    });
    dmComposeContextBar.append(labelEl, cancelBtn);
  };

  let fileInput = null;
  const syncAttachmentUi = () => {
    dmAttachmentBar.replaceChildren();
    dmAttachmentBar.hidden = !stagedFile;
    if (!stagedFile) return;
    const nameEl = doc.createElement('span');
    nameEl.className = 'dm-attachment-name';
    nameEl.textContent = stagedFile.name || 'Attachment';
    const removeBtn = doc.createElement('button');
    removeBtn.type = 'button';
    removeBtn.className = 'dm-attachment-remove';
    removeBtn.setAttribute('aria-label', 'Remove attachment');
    removeBtn.textContent = '×';
    removeBtn.addEventListener('click', () => {
      stagedFile = null;
      if (fileInput) fileInput.value = '';
      syncAttachmentUi();
      syncInputState();
    });
    dmAttachmentBar.append(nameEl, removeBtn);
  };

  if (allowMedia) {
    fileInput = doc.createElement('input');
    fileInput.type = 'file';
    if (convo?.network !== 'matrix') {
      fileInput.accept = 'image/*,video/*,audio/*';
    }
    fileInput.hidden = true;
    fileInput.addEventListener('change', () => {
      stagedFile = fileInput.files?.[0] || null;
      syncAttachmentUi();
      syncInputState();
    });

    const attachBtn = doc.createElement('button');
    attachBtn.type = 'button';
    attachBtn.className = 'attach-btn dm-attach-btn';
    attachBtn.setAttribute('aria-label', 'Attach media');
    attachBtn.title = 'Attach media';
    attachBtn.innerHTML = ATTACH_SVG;
    attachBtn.addEventListener('click', () => fileInput.click());
    wrapper.append(fileInput, attachBtn);
  }

  input.addEventListener('input', () => {
    syncInputState();
    if (
      convo?.network === 'matrix'
      && convo?.id
      && !convo.isInvite
      && !convo.isSpaceRoom
      && convo.status !== 'request'
      && convo.status !== 'space_room'
    ) {
      const trimmedVal = input.value.trim();
      if (trimmedVal.length > 0 && !trimmedVal.startsWith('/')) {
        const now = Date.now();
        if (now - lastMatrixTypingSentAt >= 4000) {
          lastMatrixTypingSentAt = now;
          void getAuthenticatedAccount('matrix')
            .then((mx) => {
              if (threadDestroyed || !mx?.secrets?.accessToken) return;
              const ownUid = String(mx.meta?.userId || mx.meta?.acct || '');
              if (!ownUid) return;
              return sendMatrixTyping({
                homeserverUrl: mx.meta.instanceUrl || mx.meta.serviceUrl,
                roomId: convo.id,
                userId: ownUid,
                typing: true,
                accessToken: mx.secrets.accessToken,
                refreshToken: mx.secrets.refreshToken,
                tokenEndpoint: mx.secrets.tokenEndpoint,
                clientId: mx.secrets.clientId,
                onSessionRefreshed: (tok) => updateAccountTokens(mx.meta.id, tok),
              });
            })
            .catch(() => {});
        }
      }
    }
  });
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      if (typeof replyForm.requestSubmit === 'function') replyForm.requestSubmit();
      else replyForm.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    }
  });

  const controls = doc.createElement('div');
  controls.className = 'input-controls';
  const sendBtn = doc.createElement('button');
  sendBtn.type = 'submit';
  sendBtn.className = 'send-btn';
  sendBtn.setAttribute('aria-label', 'Send');
  sendBtn.title = 'Send';
  sendBtn.innerHTML = SEND_SVG;
  controls.appendChild(sendBtn);

  wrapper.append(lbl, input, controls);
  replyForm.append(dmComposeContextBar, dmAttachmentBar, wrapper);
  wrap.append(header, streamEl, dmTypingBar, replyForm);
  containerEl.appendChild(wrap);

  replyForm.addEventListener('submit', async (e) => {
    e.preventDefault();
    const text = input.value.trim();
    if ((!text && !(allowMedia && stagedFile)) || threadDestroyed) return;
    sendBtn.disabled = true;
    try {
      if (convo.network === 'matrix') {
        const mx = await getAuthenticatedAccount('matrix');
        if (!mx) throw new Error('Connect Matrix under Profile → Accounts & Bridges.');
        const hs = mx.meta.instanceUrl || mx.meta.serviceUrl;
        const refreshCb = (tok) => updateAccountTokens(mx.meta.id, tok);
        const mxAuth = {
          homeserverUrl: hs,
          accessToken: mx.secrets.accessToken,
          refreshToken: mx.secrets.refreshToken,
          tokenEndpoint: mx.secrets.tokenEndpoint,
          clientId: mx.secrets.clientId,
          onSessionRefreshed: refreshCb,
        };
        const ownUserId = String(mx.meta?.userId || mx.meta?.acct || '');
        const deviceId = String(mx.secrets?.deviceId || '');
        lastMatrixTypingSentAt = 0;

        if (activeEditTarget) {
          const editTarget = activeEditTarget;
          activeEditTarget = null;
          input.value = '';
          syncComposeContextUi();
          syncInputState();
          try {
            await editMatrixRoomMessage({
              ...mxAuth,
              roomId: convo.id,
              targetEventId: editTarget.id,
              newText: text,
              encrypted: Boolean(convo.encrypted),
              accountId: mx.meta.id,
              ownUserId,
              deviceId,
            });
          } catch (editErr) {
            activeEditTarget = editTarget;
            input.value = text;
            syncComposeContextUi();
            syncInputState();
            throw editErr;
          }
          await loadMessages();
          onMessageSent?.(convo);
          return;
        }

        const slash = !stagedFile ? parseMatrixSlashCommand(text) : null;
        if (slash?.kind === 'topic') {
          await setMatrixRoomTopic({ ...mxAuth, roomId: convo.id, topic: slash.topic });
          input.value = '';
          syncInputState();
          await loadMessages();
          onMessageSent?.(convo);
          return;
        }
        if (slash?.kind === 'invite') {
          await inviteMatrixUser({ ...mxAuth, roomId: convo.id, userId: slash.userId });
          input.value = '';
          syncInputState();
          return;
        }
        if (slash?.kind === 'leave') {
          await leaveMatrixRoom({ ...mxAuth, roomId: convo.id });
          input.value = '';
          syncInputState();
          onMessageSent?.(convo);
          onBack?.();
          return;
        }
        if (slash?.kind === 'join') {
          const joinedConvo = await startOrJoinMatrixTarget({
            ...mxAuth,
            ownUserId,
            targetInput: slash.target,
            existingConvos: [],
          });
          Object.assign(convo, joinedConvo);
          peerTitle.textContent = convo?.displayName || convo?.handle || 'Direct Message';
          peerHandle.textContent = formatHandleTag(String(convo?.handle || '').trim());
          syncNetPill();
          olderFromToken = '';
          olderHistoryMessages = [];
          accumulatedMatrixMessages = [];
          hasLoadedOlderPages = false;
          input.value = '';
          syncInputState();
          await loadMessages();
          onMessageSent?.(convo);
          return;
        }
        if (slash?.kind === 'verify') {
          const cryptoMod = await import('#fediverse/queries/matrixCrypto.js');
          const state = await cryptoMod.ensureMatrixDeviceIdentity({
            accountId: mx.meta.id,
            userId: ownUserId,
            deviceId: deviceId || 'SANCTUARY01',
          });
          const edPub = state?.deviceKeys?.ed25519Public || '';
          const curvePub = state?.deviceKeys?.curve25519Public || '';
          const peerCurve = Object.keys(state?.olmSessions || {})[0] || '';
          let sasLine = '';
          if (curvePub && (peerCurve || edPub) && typeof cryptoMod.deriveSasEmojis === 'function') {
            try {
              const sasEmojis = await cryptoMod.deriveSasEmojis({
                ourPublicKey: curvePub,
                theirPublicKey: peerCurve || edPub,
                sharedSecretBytes: curvePub,
              });
              if (Array.isArray(sasEmojis) && sasEmojis.length > 0) {
                sasLine = `\nSAS Preview: ${sasEmojis.map((item) => `${item.emoji} ${item.name}`).join('  ')}`;
              }
            } catch {
              // Fall back to fingerprint display only
            }
          }
          input.value = '';
          syncInputState();
          showAlert(
            'Matrix E2EE Device Verification',
            `User: ${ownUserId}\nDevice ID: ${state?.deviceId || deviceId || 'SANCTUARY01'}\nEd25519 Fingerprint: ${edPub}\nCurve25519 Key: ${curvePub}${sasLine}`
          );
          return;
        }

        if (convo.isInvite || convo.isSpaceRoom || convo.status === 'request' || convo.status === 'space_room') {
          const isSpaceChannel = Boolean(convo.isSpaceRoom || convo.status === 'space_room');
          const joinTarget = isSpaceChannel && convo.handle?.startsWith('#') ? convo.handle : convo.id;
          const joinedId = await acceptMatrixInvite({
            ...mxAuth,
            roomIdOrAlias: joinTarget,
            viaServers: convo.viaServers || [],
          });
          if (joinedId) convo.id = joinedId;
          convo.status = 'accepted';
          convo.isInvite = false;
          convo.isSpaceRoom = false;
        }

        const msgtype = slash?.kind === 'emote' ? 'm.emote' : 'm.text';
        const outgoingText = (slash?.kind === 'emote' || slash?.kind === 'text') ? slash.text : text;
        const txnId = 'm' + Date.now() + '.' + Math.random().toString(36).slice(2, 10);
        const pendingReply = activeReplyTarget;
        const fileToSend = allowMedia ? stagedFile : null;

        input.value = '';
        activeReplyTarget = null;
        stagedFile = null;
        if (fileInput) fileInput.value = '';
        syncComposeContextUi();
        syncAttachmentUi();
        syncInputState();

        const echoText = msgtype === 'm.emote'
          ? `* ${ownUserId} ${outgoingText}`
          : (outgoingText || (fileToSend?.name ? `📎 ${fileToSend.name}` : ''));
        const optimisticRow = buildDmBubbleRow({
          isMe: true,
          senderName: mx.meta?.displayName || ownUserId || 'You',
          senderHandle: ownUserId,
          avatarUrl: mx.meta?.avatar || '',
          mxAuth,
          text: echoText,
          replyTo: pendingReply,
          timestamp: Date.now(),
        });
        optimisticRow.classList.add('is-pending-echo');
        optimisticRow.dataset.txnId = txnId;
        for (const placeholder of streamEl.querySelectorAll('.empty-state, .loading-state-card')) {
          placeholder.remove();
        }
        streamEl.appendChild(optimisticRow);
        scrollStreamToBottom();

        try {
          const uploaded = fileToSend
            ? await uploadMatrixMedia({
                ...mxAuth,
                file: fileToSend,
                encrypt: Boolean(convo.encrypted),
              })
            : null;
          await sendMatrixRoomMessage({
            ...mxAuth,
            roomId: convo.id,
            text: outgoingText,
            attachment: uploaded,
            txnId,
            replyTo: pendingReply,
            msgtype,
            encrypted: Boolean(convo.encrypted),
            accountId: mx.meta.id,
            ownUserId,
            deviceId,
          });
        } catch (sendErr) {
          optimisticRow.remove();
          input.value = text;
          activeReplyTarget = pendingReply;
          stagedFile = fileToSend;
          syncComposeContextUi();
          syncAttachmentUi();
          syncInputState();
          throw sendErr;
        }
        await loadMessages();
      } else if (convo.network === 'bluesky') {
        const bsky = await getAuthenticatedAccount('bluesky');
        if (!bsky) throw new Error('Connect Bluesky under Profile → Accounts & Bridges.');
        if (convo.status === 'request') {
          await acceptBskyConvo({
            serviceUrl: bsky.meta.serviceUrl,
            accessJwt: bsky.secrets.accessJwt,
            refreshJwt: bsky.secrets.refreshJwt,
            onSessionRefreshed: (tok) => updateAccountTokens(bsky.meta.id, tok),
            convoId: convo.id,
          });
          convo.status = 'accepted';
        }
        await withBskyChatRefusal(convo.handle, () => sendBskyConvoMessage({
          serviceUrl: bsky.meta.serviceUrl,
          accessJwt: bsky.secrets.accessJwt,
          refreshJwt: bsky.secrets.refreshJwt,
          onSessionRefreshed: (tok) => updateAccountTokens(bsky.meta.id, tok),
          convoId: convo.id,
          text,
        }));
        input.value = '';
        syncInputState();
        await loadMessages();
      } else {
        const fedi = await getAuthenticatedAccount('fediverse');
        if (!fedi) throw new Error('Connect Fediverse under Profile → Accounts & Bridges.');
        const uploaded = stagedFile
          ? await uploadMedia({
              instanceUrl: fedi.meta.instanceUrl,
              accessToken: fedi.secrets.accessToken,
              file: stagedFile,
            })
          : null;
        const prefix = convo.handle ? `@${String(convo.handle).replace(/^@/, '')} ` : '';
        const statusText = text ? (text.startsWith('@') ? text : `${prefix}${text}`) : prefix.trim();
        const created = await publishStatus({
          instanceUrl: fedi.meta.instanceUrl,
          accessToken: fedi.secrets.accessToken,
          status: statusText,
          visibility: 'direct',
          mediaIds: uploaded?.id ? [uploaded.id] : [],
          inReplyToId: lastReplyStatusId || null,
        });
        if (created?.id) lastReplyStatusId = created.id;
        stagedFile = null;
        if (fileInput) fileInput.value = '';
        syncAttachmentUi();
        input.value = '';
        syncInputState();
        if (streamEl.querySelector('.empty-state, .loading-state-card')) streamEl.replaceChildren();
        let liveStatus = created || null;
        const appendOwnFediRow = () => {
          const nextRow = buildDmBubbleRow({
            isMe: true,
            senderName: liveStatus?.author?.displayName || fedi.meta?.displayName || 'You',
            senderHandle: liveStatus?.author?.acct || fedi.meta?.acct || fedi.meta?.handle || '',
            avatarUrl: liveStatus?.author?.avatar || fedi.meta?.avatar || '',
            text,
            media: liveStatus?.media?.length ? liveStatus.media : (uploaded ? [uploaded] : []),
            timestamp: liveStatus?.createdAt || Date.now(),
            reactions: buildFediverseStatusReactions(liveStatus),
            reactionOptions: ['❤️'],
            onToggleReaction: liveStatus?.id
              ? async () => {
                  try {
                    const updated = await toggleFavourite({
                      instanceUrl: fedi.meta.instanceUrl,
                      accessToken: fedi.secrets.accessToken,
                      statusId: liveStatus.id,
                      favourited: Boolean(liveStatus.viewerState?.favourited),
                    });
                    if (updated) liveStatus = updated;
                    const replacement = appendOwnFediRow();
                    rowEl.replaceWith(replacement);
                    rowEl = replacement;
                  } catch (err) {
                    showAlert('Reaction Failed', describeFetchError(err, 'Unable to update reaction.'));
                  }
                }
              : null,
          });
          return nextRow;
        };
        let rowEl = appendOwnFediRow();
        streamEl.appendChild(rowEl);
        scrollStreamToBottom();
      }
      onMessageSent?.(convo);
    } catch (err) {
      showAlert('Message Failed', describeFetchError(err, 'Unable to send direct message.'));
    } finally {
      if (!threadDestroyed) sendBtn.disabled = false;
    }
  });

  if (convo?.rawConvo || convo?.network === 'bluesky' || convo?.network === 'matrix') {
    void loadMessages();
  }

  return {
    focusInput: () => input.focus?.(),
    refresh: loadMessages,
    destroy() {
      threadDestroyed = true;
      for (const u of allocatedBlobUrls) {
        try { URL.revokeObjectURL(u); } catch {}
      }
      allocatedBlobUrls.length = 0;
    },
  };
}

/**
 * Messages screen: `Direct` holds human DMs alongside all Programs' chat
 * sessions under `Program Chats`, while `Programs` manages Program entries.
 */
export function mountMessagesScreen(containerEl, {
  initialTab = 'direct',
  initialProgramId = '',
  initialDirectRecipient = null,
  activeUser = 'User',
  currentProgramId = '',
  currentSessionId = 'default',
  activeDirectConvoKey = '',
  onSwitchProgram,
  onOpenDirectConvo = null,
  onOpenCompose,
  onOpenAccounts,
  onProgramChanged,
} = {}) {
  const doc = globalThis.document;
  containerEl.replaceChildren();

  let destroyed = false;
  let activeTab = initialProgramId ? 'programs' : (initialTab === 'programs' ? 'programs' : 'direct');
  let activeDirectConvo = null;
  let inlineDmHandle = null;
  let selectedDirectKey = activeDirectConvoKey || '';
  let fediConvos = [];
  let bskyConvos = [];
  let matrixConvos = [];
  let matrixDiscoverableChannels = [];
  let matrixPeerUsers = [];
  let matrixMemberRoomIds = [];
  let matrixNeedsReconnect = false;
  let matrixLoadError = '';
  let matrixAuthOpts = null;
  let matrixHasInitialSync = false;
  let lastMatrixAccountId = '';
  let newDmDraft = '';
  let dmSearchForm = null;
  let dmLoading = false;
  let bskyLogCursor = '';
  let dmPollInFlight = false;
  let cachedPrograms = [];
  const sessionsByProgram = new Map();
  let activeProgId = currentProgramId || connectionStore.get().activeProgram || 'sebile';
  let newChatProgId = initialProgramId || activeProgId;
  let activeSessId = currentSessionId || 'default';
  let renamingSessionKey = null;
  const selectedGroupIds = new Set();

  function destroyInlineDm() {
    inlineDmHandle?.destroy?.();
    inlineDmHandle = null;
  }

  function hasConnectedDmAccount(authState = authStore.get()) {
    if (!authState) return false;
    if (authState.isMastodonConnected || authState.isBlueskyConnected || authState.isMatrixConnected) return true;
    return Array.isArray(authState.accounts)
      && authState.accounts.some(
        (a) => a.platform === 'fediverse' || a.platform === 'mastodon' || a.platform === 'bluesky' || a.platform === 'matrix'
      );
  }

  const root = doc.createElement('section');
  root.className = 'messages-screen';

  const stageHeader = doc.createElement('div');
  stageHeader.className = 'stage-header messages-stage-header';
  const titleEl = doc.createElement('h1');
  titleEl.className = 'stage-title';
  titleEl.textContent = 'Messages';

  const tabsRow = doc.createElement('div');
  tabsRow.className = 'stage-tabs';
  const directTabBtn = doc.createElement('button');
  directTabBtn.type = 'button';
  directTabBtn.className = 'stage-tab-btn';
  directTabBtn.dataset.messagesTab = 'direct';
  const directTabLabel = doc.createElement('span');
  directTabLabel.className = 'stage-tab-label';
  directTabLabel.textContent = 'Direct';
  directTabBtn.appendChild(directTabLabel);

  const hasProgramsSlot = () => {
    const installed = listModules();
    if (installed.length === 0) return true;
    return getSlotItems('messageDirectoryTab').some((item) => item.id === 'sanctuary.programs');
  };

  const programsTabBtn = doc.createElement('button');
  programsTabBtn.type = 'button';
  programsTabBtn.className = 'stage-tab-btn';
  programsTabBtn.dataset.messagesTab = 'programs';
  const programsTabLabel = doc.createElement('span');
  programsTabLabel.className = 'stage-tab-label';
  programsTabLabel.textContent = 'Programs';
  programsTabBtn.appendChild(programsTabLabel);
  programsTabBtn.hidden = !hasProgramsSlot();

  tabsRow.append(directTabBtn, programsTabBtn);
  stageHeader.append(titleEl, tabsRow);

  const bodyHost = doc.createElement('div');
  bodyHost.className = 'messages-body-host';

  root.append(stageHeader, bodyHost);
  containerEl.appendChild(root);

  function getProgramsDirectory() {
    const connProgs = connectionStore.get().programs;
    return Array.isArray(connProgs) && connProgs.length > 0 ? connProgs : cachedPrograms;
  }

  function resolveProgramMeta(prog, conn = connectionStore.get()) {
    const id = typeof prog === 'string' ? prog : String(prog?.id || '');
    const name = (typeof prog === 'object' && prog?.name) ? String(prog.name) : id;
    const avatarVer = Number((id && conn?.avatarVersions?.[id]) || conn?.avatarVersions?.__default || 0);
    const hasProfile = Boolean(conn?.nodeUrl && ((typeof prog === 'object' && prog?.has_profile) || avatarVer > 0));
    return {
      id,
      name,
      avatarUrl: hasProfile
        ? resolveProgramAvatarUrl(id, { nodeUrl: conn.nodeUrl, cacheBuster: avatarVer })
        : DEFAULT_AVATAR_DATA_URI,
    };
  }

  directTabBtn.addEventListener('click', () => {
    activeTab = 'direct';
    destroyInlineDm();
    activeDirectConvo = null;
    void loadAllProgramSessions();
    renderView();
  });

  programsTabBtn.addEventListener('click', () => {
    activeTab = 'programs';
    destroyInlineDm();
    activeDirectConvo = null;
    renamingSessionKey = null;
    renderView();
  });

  async function loadSessionsForProgram(progOrId, { renderOnFinish = true } = {}) {
    const conn = connectionStore.get();
    const programs = getProgramsDirectory();
    const progObj = typeof progOrId === 'string'
      ? (programs.find((p) => p.id === progOrId) || { id: progOrId })
      : progOrId;
    if (!progObj?.id) return;

    const meta = resolveProgramMeta(progObj, conn);
    const liveSess = sessionStore.get();
    const fallbackSessId = meta.id === activeProgId ? (activeSessId || 'default') : 'default';
    const liveSnippet = liveSess.activeProgramId === meta.id
      ? deriveLiveSnippetFromMessages(liveSess.messages)
      : '';

    if (conn.mode !== 'online') {
      const cached = await getCachedProgramHistory(meta.id, fallbackSessId).catch(() => null);
      if (destroyed) return;
      const offlineMsgs = liveSess.activeProgramId === meta.id && Array.isArray(liveSess.messages) && liveSess.messages.length > 0
        ? liveSess.messages
        : (Array.isArray(cached?.history) ? cached.history : []);
      const offlineSnippet = liveSnippet || deriveLiveSnippetFromMessages(offlineMsgs);
      sessionsByProgram.set(meta.id, [
        normalizeSessionItem(
          {
            id: fallbackSessId,
            title: fallbackSessId === 'default' ? 'Primary Chat' : fallbackSessId,
            snippet: offlineSnippet || 'Cached conversation',
            message_count: offlineMsgs.length,
          },
          meta
        ),
      ]);
      if (renderOnFinish && activeTab === 'direct' && !activeDirectConvo && !destroyed) renderView();
      return;
    }

    try {
      const data = await fetchSessions(meta.id);
      if (destroyed) return;
      const rawList = Array.isArray(data?.sessions) && data.sessions.length > 0
        ? data.sessions
        : [{ id: 'default', title: 'Primary Chat' }];
      const liveTargetSessId = liveSess.activeSessionId || 'default';
      sessionsByProgram.set(
        meta.id,
        rawList.map((item) => {
          const norm = normalizeSessionItem(item, meta);
          if (liveSnippet && liveSess.activeProgramId === meta.id && norm.id === liveTargetSessId) {
            return {
              ...norm,
              snippet: liveSnippet,
              message_count: liveSess.messages?.length || norm.message_count,
            };
          }
          return norm;
        })
      );
      if (meta.id === activeProgId && data?.active_session && !activeSessId) {
        activeSessId = data.active_session;
      }
      if (renderOnFinish && activeTab === 'direct' && !activeDirectConvo && !destroyed) renderView();
    } catch {
      if (destroyed) return;
      sessionsByProgram.set(meta.id, [
        normalizeSessionItem(
          {
            id: fallbackSessId,
            title: fallbackSessId === 'default' ? 'Primary Chat' : fallbackSessId,
            snippet: liveSnippet || 'No messages yet',
          },
          meta
        ),
      ]);
      if (renderOnFinish && activeTab === 'direct' && !activeDirectConvo && !destroyed) renderView();
    }
  }

  async function loadAllProgramSessions() {
    const programs = getProgramsDirectory();
    const validIds = new Set(programs.map((p) => p.id));
    for (const key of sessionsByProgram.keys()) {
      if (!validIds.has(key)) sessionsByProgram.delete(key);
    }
    if (!Array.isArray(programs) || programs.length === 0) return;
    await Promise.all(programs.map((prog) => loadSessionsForProgram(prog, { renderOnFinish: false })));
    if (activeTab === 'direct' && !activeDirectConvo && !destroyed) renderView();
  }

  async function refreshLists({ silent = false, skipBskyConvos = false } = {}) {
    if (!silent) dmLoading = true;
    try {
      let [progsFromStore, fediAuth, bskyAuth, matrixAuth] = await Promise.all([
        getCachedProgramsDirectory().catch(() => []),
        getAuthenticatedAccount('fediverse'),
        getAuthenticatedAccount('bluesky'),
        getAuthenticatedAccount('matrix'),
      ]);
      if (!matrixAuth && !destroyed) {
        const synced = await syncSocialAccountsWithServer().catch(() => false);
        if (synced && !destroyed) {
          [fediAuth, bskyAuth, matrixAuth] = await Promise.all([
            getAuthenticatedAccount('fediverse'),
            getAuthenticatedAccount('bluesky'),
            getAuthenticatedAccount('matrix'),
          ]);
        }
      }
      if (destroyed) return;
      cachedPrograms = progsFromStore;

      const tasks = [];
      if (fediAuth) {
        tasks.push(
          getConversations({
            instanceUrl: fediAuth.meta.instanceUrl,
            accessToken: fediAuth.secrets.accessToken,
          })
            .then((list) => {
              fediConvos = list.map((c) => ({
                kind: 'human',
                network: 'fediverse',
                id: c.id,
                displayName: c.accounts[0]?.displayName || c.accounts[0]?.acct || 'Direct Message',
                handle: c.accounts[0]?.acct || '',
                avatar: c.accounts[0]?.avatar || '',
                snippet: decodeHtmlEntities(
                  String(c.lastStatus?.contentHtml || '')
                    .replace(/<br\s*\/?>/gi, ' ')
                    .replace(/<\/p\s*>/gi, ' ')
                    .replace(/<[^>]*>/g, '')
                ).replace(/\s+/g, ' ').trim().slice(0, 120),
                unread: c.unread,
                status: 'accepted',
                rawConvo: c,
              }));
            })
            .catch(() => {})
        );
      } else {
        fediConvos = [];
      }

      if (bskyAuth) {
        if (!skipBskyConvos) {
          tasks.push(
            listBskyConvos({
              serviceUrl: bskyAuth.meta.serviceUrl,
              accessJwt: bskyAuth.secrets.accessJwt,
              refreshJwt: bskyAuth.secrets.refreshJwt,
              onSessionRefreshed: (tok) => updateAccountTokens(bskyAuth.meta.id, tok),
            })
              .then((data) => {
                bskyConvos = (data?.convos || []).map((c) => {
                  const peer = (c.members || []).find((m) => m.did !== bskyAuth.meta.did) || c.members?.[0];
                  return {
                    kind: 'human',
                    network: 'bluesky',
                    id: c.id,
                    displayName: peer?.displayName || peer?.handle || 'Bluesky DM',
                    handle: peer?.handle || '',
                    avatar: peer?.avatar || '',
                    snippet: c.lastMessage?.text || '',
                    unread: (c.unreadCount || 0) > 0,
                    status: c.status || 'accepted',
                    rawConvo: c,
                  };
                });
              })
              .catch(() => {})
          );
        }
        if (!bskyLogCursor) {
          tasks.push(
            getBskyConvoLog({
              serviceUrl: bskyAuth.meta.serviceUrl,
              accessJwt: bskyAuth.secrets.accessJwt,
              refreshJwt: bskyAuth.secrets.refreshJwt,
              onSessionRefreshed: (tok) => updateAccountTokens(bskyAuth.meta.id, tok),
            })
              .then((res) => {
                if (res?.cursor) bskyLogCursor = String(res.cursor);
              })
              .catch(() => {})
          );
        }
      } else {
        bskyConvos = [];
        bskyLogCursor = '';
      }

      if (matrixAuth) {
        matrixNeedsReconnect = false;
        const mxAccountId = String(matrixAuth.meta?.id || '');
        if (mxAccountId !== lastMatrixAccountId) {
          matrixHasInitialSync = false;
          lastMatrixAccountId = mxAccountId;
        }
        const mxHs = matrixAuth.meta.instanceUrl || matrixAuth.meta.serviceUrl;
        const mxOwnUid = matrixAuth.meta.userId || matrixAuth.meta.acct || '';
        const mxRefresh = (tok) => updateAccountTokens(matrixAuth.meta.id, tok);
        matrixAuthOpts = {
          homeserverUrl: mxHs,
          accessToken: matrixAuth.secrets.accessToken,
          refreshToken: matrixAuth.secrets.refreshToken,
          tokenEndpoint: matrixAuth.secrets.tokenEndpoint,
          clientId: matrixAuth.secrets.clientId,
          onSessionRefreshed: mxRefresh,
        };
        tasks.push(
          listMatrixConversations({
            homeserverUrl: mxHs,
            userId: mxOwnUid,
            accountId: matrixAuth.meta.id,
            useIncremental: Boolean(silent && matrixHasInitialSync),
            accessToken: matrixAuth.secrets.accessToken,
            refreshToken: matrixAuth.secrets.refreshToken,
            tokenEndpoint: matrixAuth.secrets.tokenEndpoint,
            clientId: matrixAuth.secrets.clientId,
            onSessionRefreshed: mxRefresh,
          })
            .then(async (res) => {
              matrixHasInitialSync = true;
              matrixLoadError = '';
              const allMatrix = (res?.conversations || []).map((c) => ({
                kind: 'human',
                ...c,
              }));
              matrixConvos = allMatrix.filter(
                (c) => !(c.isRoom && (c.isInvite || c.isSpaceRoom || c.status === 'request' || c.status === 'space_room'))
              );
              matrixDiscoverableChannels = allMatrix.filter(
                (c) => c.isRoom && (c.isInvite || c.isSpaceRoom || c.status === 'request' || c.status === 'space_room')
              );
              matrixMemberRoomIds = [
                ...(Array.isArray(res?.spaceIds) ? res.spaceIds : []),
                ...(Array.isArray(res?.joinedRoomIds) ? res.joinedRoomIds : []),
              ];
              if (matrixMemberRoomIds.length > 0) {
                matrixPeerUsers = await listMatrixPeerUsers({
                  homeserverUrl: mxHs,
                  ownUserId: mxOwnUid,
                  roomIds: matrixMemberRoomIds,
                  accessToken: matrixAuth.secrets.accessToken,
                  refreshToken: matrixAuth.secrets.refreshToken,
                  tokenEndpoint: matrixAuth.secrets.tokenEndpoint,
                  clientId: matrixAuth.secrets.clientId,
                  onSessionRefreshed: mxRefresh,
                }).catch(() => []);
              } else {
                matrixPeerUsers = [];
              }
            })
            .catch(async (err) => {
              const rawMsg = String(err?.message || err || 'unknown error');
              if (err?.needsReconnect || /invalid_grant|no refresh token is available/i.test(rawMsg)) {
                await syncSocialAccountsWithServer().catch(() => false);
                const latestMatrix = await getAuthenticatedAccount('matrix').catch(() => null);
                if (
                  latestMatrix?.secrets?.accessToken &&
                  latestMatrix.secrets.accessToken !== matrixAuth.secrets.accessToken
                ) {
                  matrixNeedsReconnect = false;
                  matrixLoadError = '';
                  setTimeout(() => {
                    if (!destroyed) void refreshLists({ silent: true });
                  }, 50);
                } else {
                  const curAuth = authStore.get();
                  matrixNeedsReconnect = !curAuth?.vaultLocked;
                  matrixLoadError = '';
                }
              } else {
                matrixLoadError = rawMsg.slice(0, 160);
              }
              console.warn('[messages] Matrix sync failed', err);
            })
        );
      } else {
        matrixHasInitialSync = false;
        lastMatrixAccountId = '';
        matrixAuthOpts = null;
        matrixConvos = [];
        matrixDiscoverableChannels = [];
        matrixPeerUsers = [];
        matrixMemberRoomIds = [];
        const curAuth = authStore.get();
        const connMode = connectionStore.get().mode;
        const waitingOnServerVault =
          Boolean(curAuth?.vaultLocked) ||
          (isKeePassVaultMode() && connMode !== 'online');
        matrixNeedsReconnect = Boolean(curAuth?.isMatrixConnected && !waitingOnServerVault);
      }

      if (getProgramsDirectory().length > 0 && sessionsByProgram.size === 0) {
        tasks.push(loadAllProgramSessions());
      }
      await Promise.all(tasks);
    } finally {
      dmLoading = false;
      if (
        !destroyed
        && (!silent || (!renamingSessionKey && !(activeDirectConvo && typeof onOpenDirectConvo !== 'function')))
      ) {
        renderView();
      }
    }
  }

  async function pollDirectMessages() {
    if (destroyed || dmPollInFlight || doc.visibilityState === 'hidden') return;
    dmPollInFlight = true;
    try {
      const [fediAuth, bskyAuth, matrixAuth] = await Promise.all([
        getAuthenticatedAccount('fediverse').catch(() => null),
        getAuthenticatedAccount('bluesky').catch(() => null),
        getAuthenticatedAccount('matrix').catch(() => null),
      ]);
      if (destroyed || (!fediAuth && !bskyAuth && !matrixAuth)) return;
      let bskyChanged = Boolean(bskyAuth);
      if (bskyAuth && bskyLogCursor) {
        const logRes = await getBskyConvoLog({
          serviceUrl: bskyAuth.meta.serviceUrl,
          accessJwt: bskyAuth.secrets.accessJwt,
          refreshJwt: bskyAuth.secrets.refreshJwt,
          onSessionRefreshed: (tok) => updateAccountTokens(bskyAuth.meta.id, tok),
          cursor: bskyLogCursor,
        }).catch(() => null);
        if (logRes && Array.isArray(logRes.logs)) {
          if (logRes.cursor) bskyLogCursor = String(logRes.cursor);
          bskyChanged = logRes.logs.length > 0;
        }
      }
      if (!fediAuth && !bskyChanged && !matrixAuth) return;
      await refreshLists({ silent: true, skipBskyConvos: Boolean(bskyAuth && !bskyChanged) });
      if (!destroyed && inlineDmHandle?.refresh && (fediAuth || bskyChanged || matrixAuth)) {
        await inlineDmHandle.refresh().catch?.(() => {});
      }
    } finally {
      dmPollInFlight = false;
    }
  }

  function renderHumanThread(convo) {
    destroyInlineDm();
    inlineDmHandle = mountDirectMessageThread(bodyHost, {
      convo,
      onBack: () => {
        destroyInlineDm();
        activeDirectConvo = null;
        renderView();
      },
      onMessageSent: () => {
        void refreshLists({ silent: true });
      },
    });
  }

  function appendAllProgramSessionsSection(parentEl) {
    const conn = connectionStore.get();
    const programs = getProgramsDirectory();
    if (!Array.isArray(programs) || programs.length === 0) return null;

    const isOnline = conn.mode === 'online';
    const progById = new Map(
      programs.map((p, idx) => [p.id, { prog: p, meta: resolveProgramMeta(p, conn), order: idx }])
    );
    const targetNewProgId = progById.has(newChatProgId)
      ? newChatProgId
      : (progById.has(activeProgId) ? activeProgId : programs[0].id);
    newChatProgId = targetNewProgId;

    const convHeader = doc.createElement('div');
    convHeader.className = 'messages-section-header conversations-header';

    const convLabel = doc.createElement('span');
    convLabel.className = 'messages-section-label';
    convLabel.textContent = 'Program Chats';

    const convActions = doc.createElement('div');
    convActions.className = 'messages-header-actions';

    let progPicker = null;
    if (programs.length >= 2) {
      progPicker = doc.createElement('select');
      progPicker.className = 'glass-select messages-program-picker';
      progPicker.setAttribute('aria-label', 'Program for new chat');
      for (const prog of programs) {
        const opt = doc.createElement('option');
        opt.value = prog.id;
        opt.textContent = prog.name || prog.id;
        opt.selected = prog.id === targetNewProgId;
        progPicker.appendChild(opt);
      }
      progPicker.value = targetNewProgId;
      progPicker.addEventListener('change', () => {
        newChatProgId = progPicker.value || targetNewProgId;
      });
      convActions.appendChild(progPicker);
    }

    const newSessBtn = doc.createElement('button');
    newSessBtn.type = 'button';
    newSessBtn.className = 'messages-header-pill is-accent';
    newSessBtn.dataset.action = 'new-session';
    newSessBtn.innerHTML = `${PLUS_CHAT_SVG}<span>New Chat</span>`;
    newSessBtn.addEventListener('click', async () => {
      const chosenProgId = progPicker?.value || newChatProgId || targetNewProgId;
      const chosenMeta = progById.get(chosenProgId)?.meta || resolveProgramMeta(chosenProgId, conn);
      if (isOnline) {
        newSessBtn.disabled = true;
        try {
          const res = await createSession({ programId: chosenProgId });
          if (destroyed) return;
          const created = res?.session ? normalizeSessionItem(res.session, chosenMeta) : null;
          const nextSid = res?.active_session || created?.id || `chat_${Date.now()}`;
          activeProgId = chosenProgId;
          newChatProgId = chosenProgId;
          activeSessId = nextSid;
          renamingSessionKey = null;
          selectedDirectKey = '';
          if (created) {
            const prevList = sessionsByProgram.get(chosenProgId) || [];
            sessionsByProgram.set(chosenProgId, [created, ...prevList.filter((s) => s.id !== created.id)]);
          }
          onSwitchProgram?.(chosenProgId, nextSid);
          renderView();
          void loadSessionsForProgram(chosenProgId);
        } catch (err) {
          showAlert('New Chat Failed', err?.message || 'Unable to start conversation.');
        } finally {
          newSessBtn.disabled = false;
        }
        return;
      }
      const nextSid = `chat_${Date.now()}`;
      activeProgId = chosenProgId;
      newChatProgId = chosenProgId;
      activeSessId = nextSid;
      renamingSessionKey = null;
      selectedDirectKey = '';
      const prevList = sessionsByProgram.get(chosenProgId) || [];
      sessionsByProgram.set(chosenProgId, [
        normalizeSessionItem(
          { id: nextSid, title: 'New Chat', snippet: 'New conversation', updated_at: Math.floor(Date.now() / 1000) },
          chosenMeta
        ),
        ...prevList,
      ]);
      onSwitchProgram?.(chosenProgId, nextSid);
      renderView();
    });

    convActions.appendChild(newSessBtn);
    convHeader.append(convLabel, convActions);
    parentEl.appendChild(convHeader);

    const sessionsHost = doc.createElement('div');
    sessionsHost.className = 'messages-rows-list session-chats-list';

    const allSessions = [];
    for (const [pid, { meta, order }] of progById.entries()) {
      const rawBucket = sessionsByProgram.get(pid);
      const list = Array.isArray(rawBucket) && rawBucket.length > 0
        ? rawBucket.map((item) => normalizeSessionItem(item, meta))
        : [normalizeSessionItem({ id: 'default', title: 'Primary Chat' }, meta)];
      if (pid === activeProgId && activeSessId && !list.some((s) => s.id === activeSessId)) {
        list.unshift(
          normalizeSessionItem(
            { id: activeSessId, title: activeSessId === 'default' ? 'Primary Chat' : activeSessId },
            meta
          )
        );
      }
      for (const sess of list) {
        allSessions.push({ ...sess, progOrder: order });
      }
    }

    allSessions.sort((a, b) => {
      if (b.updated_at !== a.updated_at) return b.updated_at - a.updated_at;
      const aActive = a.programId === activeProgId && a.id === activeSessId ? 1 : 0;
      const bActive = b.programId === activeProgId && b.id === activeSessId ? 1 : 0;
      if (bActive !== aActive) return bActive - aActive;
      return a.progOrder - b.progOrder;
    });

    let focusRenameEl = null;

    for (const sess of allSessions) {
      const sessionKey = `${sess.programId}:${sess.id}`;
      const isCurrent = !selectedDirectKey && sess.programId === activeProgId && sess.id === activeSessId;
      const isRenaming = renamingSessionKey === sessionKey;

      const row = doc.createElement('div');
      row.className = `convo-row convo-row--session${isCurrent ? ' is-selected' : ''}`;
      row.dataset.programId = sess.programId;
      row.dataset.sessionId = sess.id;

      const rowMain = doc.createElement('div');
      rowMain.className = 'convo-row-main';
      if (!isRenaming) {
        rowMain.setAttribute('role', 'button');
        rowMain.tabIndex = 0;
        rowMain.addEventListener('keydown', (e) => {
          if (e.target === rowMain && (e.key === 'Enter' || e.key === ' ')) {
            e.preventDefault();
            rowMain.click();
          }
        });
      }

      const avatarWrap = doc.createElement('div');
      avatarWrap.className = 'convo-avatar-wrap';
      const img = doc.createElement('img');
      img.className = 'convo-avatar';
      img.src = sess.programAvatar || DEFAULT_AVATAR_DATA_URI;
      img.alt = sess.programName || sess.title;
      avatarWrap.appendChild(img);
      if (isCurrent) {
        const dot = doc.createElement('span');
        dot.className = 'convo-active-dot';
        dot.setAttribute('aria-hidden', 'true');
        avatarWrap.appendChild(dot);
      }

      const bodyCol = doc.createElement('div');
      bodyCol.className = 'convo-body';

      const topLine = doc.createElement('div');
      topLine.className = 'convo-top-line';

      if (isRenaming) {
        const progTitleEl = doc.createElement('strong');
        progTitleEl.className = 'convo-title';
        progTitleEl.textContent = sess.programName;

        const renameInput = doc.createElement('input');
        renameInput.type = 'text';
        renameInput.className = 'session-rename-input';
        renameInput.value = sess.title;
        renameInput.setAttribute('aria-label', `Conversation title for ${sess.programName}`);
        let finished = false;
        const finishRename = async (save) => {
          if (finished) return;
          finished = true;
          renamingSessionKey = null;
          const nextTitle = renameInput.value.trim();
          if (save && isOnline && nextTitle !== sess.title) {
            try {
              await renameSession({ sessionId: sess.id, title: nextTitle, programId: sess.programId });
              await loadSessionsForProgram(sess.programId);
              return;
            } catch (err) {
              showAlert('Rename Failed', err?.message || 'Unable to rename conversation.');
            }
          }
          renderView();
        };
        renameInput.addEventListener('keydown', (e) => {
          if (e.key === 'Enter') {
            e.preventDefault();
            void finishRename(true);
          } else if (e.key === 'Escape') {
            e.preventDefault();
            void finishRename(false);
          }
        });
        renameInput.addEventListener('blur', () => {
          void finishRename(true);
        });
        topLine.append(progTitleEl, renameInput);
        focusRenameEl = renameInput;
      } else {
        const titleEl = doc.createElement('strong');
        titleEl.className = 'convo-title';
        titleEl.textContent = sess.is_group ? sess.title : (sess.programName || sess.title);

        const subtitleEl = doc.createElement('span');
        subtitleEl.className = 'post-author-handle convo-session-subtitle';
        subtitleEl.textContent = sess.is_group ? 'Group' : sess.title;

        const renameBtn = doc.createElement('button');
        renameBtn.type = 'button';
        renameBtn.className = 'row-icon-btn convo-rename-btn';
        renameBtn.title = 'Rename chat';
        renameBtn.setAttribute('aria-label', `Rename ${sess.programName} — ${sess.title}`);
        renameBtn.disabled = !isOnline;
        renameBtn.innerHTML = EDIT_ICON_SVG;
        renameBtn.addEventListener('click', (e) => {
          e.stopPropagation();
          renamingSessionKey = sessionKey;
          renderView();
        });

        const timeEl = doc.createElement('span');
        timeEl.className = 'convo-time';
        timeEl.textContent = formatSessionTime(sess.updated_at);
        topLine.append(titleEl, subtitleEl, renameBtn, timeEl);

        rowMain.addEventListener('click', () => {
          activeProgId = sess.programId;
          newChatProgId = sess.programId;
          activeSessId = sess.id;
          selectedDirectKey = '';
          onSwitchProgram?.(sess.programId, sess.id);
          renderView();
        });
      }

      const snippetEl = doc.createElement('p');
      snippetEl.className = 'convo-snippet';
      renderFormattedSnippet(snippetEl, sess.snippet || 'No messages yet');

      bodyCol.append(topLine, snippetEl);
      rowMain.append(avatarWrap, bodyCol);

      const rowActions = doc.createElement('div');
      rowActions.className = 'row-icon-actions';

      const isDefault = sess.id === 'default';
      const delSessBtn = doc.createElement('button');
      delSessBtn.type = 'button';
      delSessBtn.className = 'row-icon-btn danger';
      delSessBtn.title = isDefault ? 'Clear conversation' : 'Delete conversation';
      delSessBtn.setAttribute(
        'aria-label',
        isDefault ? `Clear ${sess.programName} — ${sess.title}` : `Delete ${sess.programName} — ${sess.title}`
      );
      delSessBtn.disabled = !isOnline;
      delSessBtn.innerHTML = TRASH_ICON_SVG;
      delSessBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        const heading = isDefault ? 'Clear Conversation' : 'Delete Conversation';
        const promptMsg = isDefault
          ? `Clear all messages in ${sess.programName}'s Primary Chat?`
          : `Delete "${sess.title}" from ${sess.programName}?`;
        showConfirm(heading, promptMsg, async () => {
          try {
            await deleteSession({ sessionId: sess.id, programId: sess.programId });
            if (isCurrent) {
              activeSessId = 'default';
              onSwitchProgram?.(sess.programId, 'default');
            }
            await loadSessionsForProgram(sess.programId);
          } catch (err) {
            showAlert('Delete Failed', err?.message || 'Unable to update conversation.');
          }
        });
      });

      rowActions.append(delSessBtn);
      row.append(rowMain, rowActions);
      sessionsHost.appendChild(row);
    }

    parentEl.appendChild(sessionsHost);
    return focusRenameEl;
  }

  async function markDirectConvoRead(convo) {
    if (!convo) return;
    const wasUnread = Boolean(convo.unread || (convo.unreadCount && convo.unreadCount > 0));
    convo.unread = false;
    convo.unreadCount = 0;
    const list = convo.network === 'bluesky'
      ? bskyConvos
      : (convo.network === 'matrix' ? matrixConvos : fediConvos);
    for (const item of list) {
      if (item.id === convo.id) {
        item.unread = false;
        item.unreadCount = 0;
      }
    }
    if (!wasUnread || !convo.id || convo.network === 'matrix') return;
    try {
      if (convo.network === 'bluesky') {
        const bsky = await getAuthenticatedAccount('bluesky');
        if (bsky?.secrets?.accessJwt) {
          await updateBskyConvoRead({
            serviceUrl: bsky.meta.serviceUrl,
            accessJwt: bsky.secrets.accessJwt,
            refreshJwt: bsky.secrets.refreshJwt,
            onSessionRefreshed: (tok) => updateAccountTokens(bsky.meta.id, tok),
            convoId: convo.id,
          });
        }
      } else if (convo.network === 'fediverse') {
        const fedi = await getAuthenticatedAccount('fediverse');
        if (fedi?.secrets?.accessToken) {
          await markConversationRead({
            instanceUrl: fedi.meta.instanceUrl,
            accessToken: fedi.secrets.accessToken,
            conversationId: convo.id,
          });
        }
      }
    } catch {
      // Non-blocking read receipt
    }
  }

  function activateDirectConversation(convo) {
    if (!convo) return;
    void markDirectConvoRead(convo);
    selectedDirectKey = getDirectConvoKey(convo);
    if (typeof onOpenDirectConvo === 'function') {
      activeDirectConvo = null;
      onOpenDirectConvo(convo);
      renderView();
      return;
    }
    activeDirectConvo = convo;
    renderView();
    bodyHost.querySelector('#human-dm-input')?.focus?.();
  }

  async function startDirectConversation(recipient) {
    const convo = await resolveDirectConversationTarget(recipient, {
      fediConvos,
      bskyConvos,
      matrixConvos: [...matrixConvos, ...matrixDiscoverableChannels],
    });
    if (!convo || destroyed) return;
    if (convo.network === 'matrix' && convo.isRoom && !matrixConvos.some((c) => c.id === convo.id)) {
      matrixDiscoverableChannels = matrixDiscoverableChannels.filter(
        (c) => c.id !== convo.id && String(c.handle || '').toLowerCase() !== String(convo.handle || '').toLowerCase()
      );
      matrixConvos = [{ kind: 'human', ...convo }, ...matrixConvos];
    }
    activeTab = 'direct';
    activateDirectConversation(convo);
  }

  function renderDirectTab() {
    if (activeDirectConvo && typeof onOpenDirectConvo !== 'function') {
      renderHumanThread(activeDirectConvo);
      return;
    }

    const authState = authStore.get();
    const wrap = doc.createElement('div');
    wrap.className = 'messages-direct-pane';

    let newDmForm = dmSearchForm;
    if (!newDmForm) {
    newDmForm = doc.createElement('form');
    newDmForm.className = 'messages-new-dm-form';
    dmSearchForm = newDmForm;

    const handleInput = doc.createElement('input');
    handleInput.type = 'search';
    handleInput.className = 'onboarding-input';
    handleInput.setAttribute('aria-label', 'Recipient handle');
    handleInput.setAttribute('autocomplete', 'off');
    handleInput.setAttribute('autocorrect', 'off');
    handleInput.setAttribute('autocapitalize', 'none');
    handleInput.setAttribute('spellcheck', 'false');
    handleInput.value = '';
    handleInput.addEventListener('input', () => { newDmDraft = handleInput.value; });
    const startDmBtn = doc.createElement('button');
    startDmBtn.type = 'submit';
    startDmBtn.className = 'edit-btn edit-save-btn';
    startDmBtn.textContent = 'Message';

    newDmForm.addEventListener('submit', async (e) => {
      e.preventDefault();
      const rawInput = handleInput.value.trim();
      const raw = isMatrixHandleOrRoom(rawInput) ? rawInput : rawInput.replace(/^@/, '');
      if (!raw) {
        onOpenCompose?.({ visibility: 'direct' });
        return;
      }
      startDmBtn.disabled = true;
      try {
        await startDirectConversation(raw);
      } catch (err) {
        showAlert('Direct Message Failed', describeFetchError(err, 'Unable to start conversation.'));
      } finally {
        startDmBtn.disabled = false;
      }
    });
    newDmForm.append(handleInput, startDmBtn);
    attachSearchSuggestions(handleInput, {
      anchorEl: newDmForm,
      debounceMs: 220,
      minChars: 2,
      maxItems: 6,
      getLocalSuggestions: (rawQ) => {
        const q = String(rawQ || '').trim().replace(/^[@#]/, '').toLowerCase();
        if (!q) return [];
        const matches = [];
        const seen = new Set();
        for (const c of [...fediConvos, ...bskyConvos, ...matrixConvos, ...matrixDiscoverableChannels]) {
          if (c?.network === 'matrix' && c.isSpace) continue;
          const rawAcct = String(c?.peerAcct || c?.peerHandle || c?.handle || c?.acct || '');
          const acct = c?.network === 'matrix' ? rawAcct : rawAcct.replace(/^@/, '');
          const name = String(c?.peerName || c?.displayName || '');
          if (!acct) continue;
          if (acct.toLowerCase().includes(q) || name.toLowerCase().includes(q)) {
            const key = acct.toLowerCase();
            if (seen.has(key)) continue;
            seen.add(key);
            const sublabel = acct.startsWith('@') || acct.startsWith('#') || acct.startsWith('!') ? acct : `@${acct}`;
            matches.push({
              kind: 'account',
              icon: c?.network === 'matrix' && c.isRoom ? 'hashtag' : 'account',
              network: c?.network,
              label: name || sublabel,
              sublabel,
              value: acct,
            });
          }
          if (matches.length >= 6) break;
        }
        for (const u of matrixPeerUsers) {
          if (matches.length >= 6) break;
          if (!u?.userId) continue;
          const key = u.userId.toLowerCase();
          if (seen.has(key)) continue;
          if (key.includes(q) || String(u.displayName || '').toLowerCase().includes(q)) {
            seen.add(key);
            matches.push({
              kind: 'account',
              icon: 'account',
              network: 'matrix',
              label: u.displayName || u.userId,
              sublabel: u.userId,
              value: u.userId,
            });
          }
        }
        return matches;
      },
      mergeSuggestions: (local, remote) => {
        const all = [...local, ...remote];
        const rank = (i) => (i.network !== 'matrix' ? 2 : (i.icon === 'hashtag' ? 0 : 1));
        return all.map((i, n) => [i, n]).sort((a, b) => rank(a[0]) - rank(b[0]) || a[1] - b[1]).map(([i]) => i);
      },
      fetchRemoteSuggestions: async (rawQ) => {
        const cleanQ = String(rawQ || '').trim().replace(/^[@#]/, '');
        if (!cleanQ) return [];
        const [fediAuth, bskyAuth, matrixAuth] = await Promise.all([
          getAuthenticatedAccount('fediverse').catch(() => null),
          getAuthenticatedAccount('bluesky').catch(() => null),
          getAuthenticatedAccount('matrix').catch(() => null),
        ]);
        const mxOpts = matrixAuth?.secrets?.accessToken
          ? {
              homeserverUrl: matrixAuth.meta?.instanceUrl || matrixAuth.meta?.serviceUrl,
              limit: 4,
              accessToken: matrixAuth.secrets.accessToken,
              refreshToken: matrixAuth.secrets.refreshToken,
              tokenEndpoint: matrixAuth.secrets.tokenEndpoint,
              clientId: matrixAuth.secrets.clientId,
              onSessionRefreshed: (tok) => updateAccountTokens(matrixAuth.meta.id, tok),
            }
          : null;
        const mxOwnUid = matrixAuth?.meta?.userId || matrixAuth?.meta?.acct || '';
        const [fediRes, bskyRes, mxUsers, mxRooms] = await Promise.all([
          fediAuth?.secrets?.accessToken
            ? searchFediverse({
                instanceUrl: fediAuth.meta?.instanceUrl,
                accessToken: fediAuth.secrets.accessToken,
                query: cleanQ,
                type: 'accounts',
                resolve: true,
                limit: 4,
              }).catch(() => ({ accounts: [] }))
            : Promise.resolve({ accounts: [] }),
          bskyAuth?.secrets?.accessJwt
            ? searchBskyActors({
                query: cleanQ,
                limit: 4,
                serviceUrl: bskyAuth.meta?.serviceUrl,
                accessJwt: bskyAuth.secrets.accessJwt,
                refreshJwt: bskyAuth.secrets.refreshJwt,
                onSessionRefreshed: (tok) => updateAccountTokens(bskyAuth.meta.id, tok),
              }).catch(() => ({ actors: [] }))
            : Promise.resolve({ actors: [] }),
          mxOpts
            ? searchMatrixUsers({
                ...mxOpts,
                query: cleanQ,
                ownUserId: mxOwnUid,
                fallbackRoomIds: matrixMemberRoomIds,
              }).catch((e) => { console.warn('[messages] Matrix user search failed', e); return []; })
            : Promise.resolve([]),
          mxOpts ? searchMatrixRooms({ ...mxOpts, query: cleanQ }).catch((e) => { console.warn('[messages] Matrix room search failed', e); return []; }) : Promise.resolve([]),
        ]);
        const bskyActors = bskyRes?.actors || [];
        const items = [];
        for (const a of fediRes?.accounts || []) {
          if (!a?.acct) continue;
          items.push({
            kind: 'account',
            icon: 'account',
            label: a.displayName || a.username || a.acct,
            sublabel: `@${a.acct}`,
            value: a.acct,
          });
        }
        for (const b of bskyActors) {
          const h = b?.handle || '';
          if (!h) continue;
          items.push({
            kind: 'account',
            icon: 'account',
            label: b.displayName || h,
            sublabel: `@${h}`,
            value: h,
          });
        }
        for (const m of Array.isArray(mxUsers) ? mxUsers : []) {
          if (!m?.userId) continue;
          items.push({
            kind: 'account',
            icon: 'account',
            network: 'matrix',
            label: m.displayName || m.userId,
            sublabel: m.userId,
            value: m.userId,
          });
        }
        for (const r of mxRooms) {
          items.push({
            kind: 'account',
            icon: 'hashtag',
            network: 'matrix',
            label: r.name,
            sublabel: `${r.target} · ${r.members} members`,
            value: r.target,
          });
        }
        return items;
      },
      onSelect: async (item) => {
        handleInput.value = '';
        newDmDraft = '';
        startDmBtn.disabled = true;
        try {
          await startDirectConversation(item.value);
        } catch (err) {
          showAlert('Direct Message Failed', describeFetchError(err, 'Unable to start conversation.'));
        } finally {
          startDmBtn.disabled = false;
        }
      },
    });
    }
    const placeholderParts = ['@user@instance'];
    if (authState.isBlueskyConnected) placeholderParts.push('handle.bsky.social');
    if (authState.isMatrixConnected) placeholderParts.push('@user:server', '#channel:server');
    newDmForm.querySelector('input').placeholder = `${authState.isMatrixConnected ? 'Find people or channels: ' : ''}${placeholderParts.join(', ')}`;
    wrap.appendChild(newDmForm);

    const focusRenameEl = appendAllProgramSessionsSection(wrap);
    if (getProgramsDirectory().length > 0) {
      const dmHeader = doc.createElement('div');
      dmHeader.className = 'messages-section-header';
      const dmLabel = doc.createElement('span');
      dmLabel.className = 'messages-section-label';
      dmLabel.textContent = 'Direct Messages';
      dmHeader.appendChild(dmLabel);
      wrap.appendChild(dmHeader);
    }

    const rowsHost = doc.createElement('div');
    rowsHost.className = 'messages-rows-list';
    const channelsHost = doc.createElement('div');
    channelsHost.className = 'messages-rows-list';
    const humanPool = [...fediConvos, ...bskyConvos, ...matrixConvos];
    const isChannel = (c) => c.network === 'matrix' && c.isRoom;
    const dmCount = humanPool.filter((c) => !isChannel(c)).length;

    for (const convo of humanPool) {
      const convoKey = getDirectConvoKey(convo);
      const isSelected = Boolean(selectedDirectKey && convoKey === selectedDirectKey);
      const isUnread = Boolean(convo.unread || (convo.unreadCount && convo.unreadCount > 0));
      const rowBtn = doc.createElement('button');
      rowBtn.type = 'button';
      rowBtn.className = `convo-row convo-row--human${isSelected ? ' is-selected' : ''}${isUnread ? ' is-unread' : ''}`;

      const avatarWrap = doc.createElement('div');
      avatarWrap.className = 'convo-avatar-wrap';
      const img = doc.createElement('img');
      img.className = 'convo-avatar';
      img.alt = convo.displayName;
      bindAvatarImage(img, convo.avatar || '', { mxAuth: convo.network === 'matrix' ? matrixAuthOpts : null });
      avatarWrap.appendChild(img);
      if (isUnread) {
        const badge = doc.createElement('span');
        badge.className = 'convo-badge';
        badge.setAttribute('aria-label', 'Unread');
        avatarWrap.appendChild(badge);
      }

      const bodyCol = doc.createElement('div');
      bodyCol.className = 'convo-body';

      const topLine = doc.createElement('div');
      topLine.className = 'convo-top-line';
      const nameEl = doc.createElement('strong');
      nameEl.textContent = convo.displayName;
      topLine.appendChild(nameEl);
      if (convo.handle) {
        const handleEl = doc.createElement('span');
        handleEl.className = 'post-author-handle';
        const rawRowHandle = String(convo.handle).trim();
        handleEl.textContent = rawRowHandle.startsWith('#') || rawRowHandle.startsWith('!')
          ? rawRowHandle
          : `@${rawRowHandle.replace(/^@/, '')}`;
        topLine.appendChild(handleEl);
      }

      const sub = doc.createElement('p');
      sub.className = 'convo-snippet';
      sub.textContent = convo.status === 'request'
        ? `Request · ${convo.snippet || 'New message request'}`
        : (convo.snippet || 'Direct conversation');

      bodyCol.append(topLine, sub);
      rowBtn.append(avatarWrap, bodyCol);
      rowBtn.addEventListener('click', () => {
        activateDirectConversation(convo);
      });
      (isChannel(convo) ? channelsHost : rowsHost).appendChild(rowBtn);
    }

    if (matrixNeedsReconnect) {
      rowsHost.appendChild(
        createOfflineNotice({
          variant: 'offline',
          message: 'Matrix session expired — click Reconnect Matrix to sign in again.',
          actionLabel: 'Reconnect Matrix',
          onAction: () => onOpenAccounts?.(),
        })
      );
    } else if (matrixLoadError) {
      rowsHost.appendChild(
        createOfflineNotice({ variant: 'offline', message: `Matrix sync failed: ${matrixLoadError}` })
      );
    }

    if (dmCount === 0) {
      if (!hasConnectedDmAccount(authState)) {
        rowsHost.appendChild(
          createOfflineNotice({
            variant: 'info',
            message: 'Connect Mastodon, Bluesky, or Matrix under Profile → Accounts & Bridges.',
            actionLabel: 'Accounts',
            onAction: () => onOpenAccounts?.(),
          })
        );
      } else if (dmLoading) {
        rowsHost.appendChild(createLoadingState('Loading direct messages…', { doc, compact: true }));
      } else {
        const emptyDm = doc.createElement('p');
        emptyDm.className = 'empty-state';
        emptyDm.textContent = 'No direct messages yet.';
        rowsHost.appendChild(emptyDm);
      }
    }

    wrap.appendChild(rowsHost);
    if (humanPool.length > dmCount) {
      const chHeader = doc.createElement('div');
      chHeader.className = 'messages-section-header';
      const chLabel = doc.createElement('span');
      chLabel.className = 'messages-section-label';
      chLabel.textContent = 'Matrix Channels';
      chHeader.appendChild(chLabel);
      wrap.append(chHeader, channelsHost);
    }
    bodyHost.appendChild(wrap);

    if (focusRenameEl) {
      focusRenameEl.focus?.();
      focusRenameEl.select?.();
    }
  }

  function renderProgramsTab() {
    const conn = connectionStore.get();
    const programs = getProgramsDirectory();
    const isOnline = conn.mode === 'online';
    const currentId = activeProgId || conn.activeProgram || programs[0]?.id || 'sebile';

    const wrap = doc.createElement('div');
    wrap.className = 'messages-programs-pane';

    if (conn.mode === 'dormant' && programs.length === 0) {
      wrap.appendChild(
        createOfflineNotice({
          variant: 'info',
          message: 'Configure Sanctuary Node under Settings → Project.',
        })
      );
    } else if (conn.mode === 'offline') {
      wrap.appendChild(
        createOfflineNotice({
          variant: 'offline',
          message: 'Node offline — cached Programs remain readable.',
        })
      );
    }

    // Programs Section Header (Strictly Program Management)
    const progHeader = doc.createElement('div');
    progHeader.className = 'messages-section-header';

    const progLabel = doc.createElement('span');
    progLabel.className = 'messages-section-label';
    progLabel.textContent = 'Programs';

    const progHeaderActions = doc.createElement('div');
    progHeaderActions.className = 'messages-header-actions';

    if (selectedGroupIds.size >= 2) {
      const groupBtn = doc.createElement('button');
      groupBtn.type = 'button';
      groupBtn.className = 'messages-header-pill is-accent';
      groupBtn.textContent = `Group Chat (${selectedGroupIds.size})`;
      groupBtn.disabled = !isOnline;
      groupBtn.addEventListener('click', async () => {
        const picked = Array.from(selectedGroupIds);
        const hostId = picked.includes(currentId) ? currentId : picked[0];
        const guestIds = picked.filter((id) => id !== hostId);
        groupBtn.disabled = true;
        try {
          const res = await startGroupSession(hostId, guestIds);
          if (res?.session_id) {
            activeProgId = hostId;
            newChatProgId = hostId;
            activeSessId = res.session_id;
            activeTab = 'direct';
            onSwitchProgram?.(hostId, res.session_id);
            await loadAllProgramSessions();
            renderView();
          }
        } catch (err) {
          showAlert('Group Session Failed', err?.message || 'Unable to start group session.');
        } finally {
          groupBtn.disabled = false;
        }
      });
      progHeaderActions.appendChild(groupBtn);
    }

    const importBtn = doc.createElement('button');
    importBtn.type = 'button';
    importBtn.className = 'messages-header-pill';
    importBtn.dataset.action = 'import-program';
    importBtn.innerHTML = `${USER_PLUS_SVG}<span>New Program</span>`;
    importBtn.disabled = !isOnline;
    importBtn.addEventListener('click', () => {
      openImportProgramModal({
        onCreated: async (res) => {
          await checkSanctuaryHealth();
          if (res?.program_id) {
            activeProgId = res.program_id;
            newChatProgId = res.program_id;
            activeSessId = 'default';
            onSwitchProgram?.(res.program_id, 'default');
          }
          await refreshLists();
          void onProgramChanged?.();
        },
      });
    });
    progHeaderActions.appendChild(importBtn);
    progHeader.append(progLabel, progHeaderActions);
    wrap.appendChild(progHeader);

    const rosterHost = doc.createElement('div');
    rosterHost.className = 'messages-rows-list program-roster-list';

    for (const prog of programs) {
      const isSelected = prog.id === currentId;
      const card = doc.createElement('div');
      card.className = `convo-row convo-row--program${isSelected ? ' is-selected' : ''}`;

      const mainBtn = doc.createElement('button');
      mainBtn.type = 'button';
      mainBtn.className = 'classic-select-card-main convo-row-main';

      const avatarWrap = doc.createElement('div');
      avatarWrap.className = 'convo-avatar-wrap';
      const avatarImg = doc.createElement('img');
      avatarImg.className = 'convo-avatar';
      avatarImg.src = resolveProgramMeta(prog, conn).avatarUrl;
      avatarImg.alt = prog.name || prog.id;
      avatarWrap.appendChild(avatarImg);
      if (isSelected) {
        const dot = doc.createElement('span');
        dot.className = 'convo-active-dot';
        dot.setAttribute('aria-hidden', 'true');
        avatarWrap.appendChild(dot);
      }

      const textStack = doc.createElement('div');
      textStack.className = 'convo-body';
      const nameRow = doc.createElement('div');
      nameRow.className = 'convo-top-line';
      const strongName = doc.createElement('strong');
      strongName.className = 'convo-title';
      strongName.textContent = prog.name || prog.id;
      nameRow.appendChild(strongName);

      textStack.appendChild(nameRow);
      if (!isOnline) {
        const sub = doc.createElement('p');
        sub.className = 'convo-snippet';
        sub.textContent = 'Sanctuary Offline • Tap to view cached chat';
        textStack.appendChild(sub);
      } else if (prog.personality) {
        const sub = doc.createElement('p');
        sub.className = 'convo-snippet';
        sub.textContent = prog.personality;
        textStack.appendChild(sub);
      }
      mainBtn.append(avatarWrap, textStack);
      mainBtn.addEventListener('click', async () => {
        activeProgId = prog.id;
        newChatProgId = prog.id;
        activeSessId = 'default';
        renamingSessionKey = null;
        if (isOnline) {
          try {
            await selectProgram(prog.id);
            await checkSanctuaryHealth();
          } catch (err) {
            showAlert('Switch Failed', err?.message || 'Unable to select Program.');
            return;
          }
        }
        onSwitchProgram?.(prog.id, 'default');
        await loadSessionsForProgram(prog.id);
        renderView();
      });

      const actions = doc.createElement('div');
      actions.className = 'row-icon-actions';

      if (programs.length >= 2) {
        const groupCheck = doc.createElement('input');
        groupCheck.type = 'checkbox';
        groupCheck.className = 'program-group-check';
        groupCheck.checked = selectedGroupIds.has(prog.id);
        groupCheck.disabled = !isOnline;
        groupCheck.title = 'Include in Group Session';
        groupCheck.setAttribute('aria-label', `Include ${prog.name || prog.id} in group session`);
        groupCheck.addEventListener('click', (e) => e.stopPropagation());
        groupCheck.addEventListener('change', () => {
          if (groupCheck.checked) selectedGroupIds.add(prog.id);
          else selectedGroupIds.delete(prog.id);
          renderView();
        });
        actions.appendChild(groupCheck);
      }

      const paletteBtn = doc.createElement('button');
      paletteBtn.type = 'button';
      paletteBtn.className = 'row-icon-btn';
      paletteBtn.title = 'Accent Palette';
      paletteBtn.setAttribute('aria-label', `Palette for ${prog.name || prog.id}`);
      paletteBtn.disabled = !isOnline;
      paletteBtn.innerHTML = PALETTE_ICON_SVG;
      paletteBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        openPaletteModal({
          programId: prog.id,
          programName: prog.name || prog.id,
          activeUser,
          activeProgramId: currentId,
          onUpdated: () => {
            void onProgramChanged?.();
            void refreshLists();
          },
        });
      });

      const editBtn = doc.createElement('button');
      editBtn.type = 'button';
      editBtn.className = 'row-icon-btn';
      editBtn.title = 'Edit Program';
      editBtn.setAttribute('aria-label', `Edit ${prog.name || prog.id}`);
      editBtn.disabled = !isOnline;
      editBtn.innerHTML = EDIT_ICON_SVG;
      editBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        openProgramCardModal({
          programId: prog.id,
          activeUser,
          activeProgramId: currentId,
          onSaved: () => {
            void checkSanctuaryHealth();
            void onProgramChanged?.();
            void refreshLists();
          },
          onDeleted: async (deletedId) => {
            const targetId = deletedId || prog.id;
            selectedGroupIds.delete(targetId);
            sessionsByProgram.delete(targetId);
            const latestConn = connectionStore.get();
            const nextProgId = latestConn.activeProgram || latestConn.programs?.[0]?.id || '';
            if (activeProgId === targetId || currentId === targetId) {
              activeProgId = nextProgId;
              newChatProgId = nextProgId;
              activeSessId = 'default';
              onSwitchProgram?.(nextProgId, 'default');
            }
            await refreshLists();
            void onProgramChanged?.();
          },
        });
      });

      actions.append(editBtn, paletteBtn);
      card.append(mainBtn, actions);
      rosterHost.appendChild(card);
    }

    if (programs.length === 0) {
      const empty = doc.createElement('p');
      empty.className = 'empty-state';
      empty.textContent = 'No Programs available.';
      rosterHost.appendChild(empty);
    }

    wrap.appendChild(rosterHost);
    bodyHost.appendChild(wrap);
  }

  function renderView() {
    if (destroyed) return;
    directTabBtn.classList.toggle('active', activeTab === 'direct');
    directTabBtn.setAttribute('aria-pressed', activeTab === 'direct' ? 'true' : 'false');
    programsTabBtn.classList.toggle('active', activeTab === 'programs');
    programsTabBtn.setAttribute('aria-pressed', activeTab === 'programs' ? 'true' : 'false');

    const hadFocus = Boolean(newDmDraft) && doc.activeElement?.classList?.contains?.('onboarding-input')
      && bodyHost.contains(doc.activeElement);
    bodyHost.replaceChildren();
    if (activeTab === 'programs') {
      renderProgramsTab();
    } else {
      renderDirectTab();
      if (hadFocus) {
        const input = bodyHost.querySelector('.messages-new-dm-form input');
        input?.focus?.();
        input?.dispatchEvent(new doc.defaultView.Event('input'));
      }
    }
  }

  const connSig = (s) =>
    `${s.mode}:${s.activeProgram}:${(s.generatingSessions || []).join(',')}:${JSON.stringify(s.programs || [])}`;
  let prevProgSig = `${connectionStore.get().mode}:${(connectionStore.get().programs || []).map((p) => p.id).join(',')}`;
  let prevConnSig = connSig(connectionStore.get());
  const unsubConn = connectionStore.subscribe((connState) => {
    if (destroyed) return;
    const sig = `${connState.mode}:${(connState.programs || []).map((p) => p.id).join(',')}`;
    if (sig !== prevProgSig) {
      prevProgSig = sig;
      if (activeTab === 'direct') void loadAllProgramSessions();
    }
    // The 4s health poll rewrites lastCheckedAt every tick; only re-render on displayed changes.
    const nextConnSig = connSig(connState);
    if (nextConnSig === prevConnSig) return;
    prevConnSig = nextConnSig;
    renderView();
  });

  const buildAuthSig = (s) =>
    `${Boolean(s?.hydrated)}:${Boolean(s?.vaultLocked)}:${s?.activeFediverseId || ''}:${s?.activeBlueskyId || ''}:${s?.activeMatrixId || ''}:${(s?.accounts || []).map((a) => a.id).join(',')}`;
  let prevAuthSig = buildAuthSig(authStore.get());
  const unsubAuth = authStore.subscribe((authState) => {
    if (destroyed) return;
    const sig = buildAuthSig(authState);
    if (sig !== prevAuthSig) {
      prevAuthSig = sig;
      void refreshLists();
    } else {
      renderView();
    }
  });

  let prevSessSig = '';
  const unsubSession = sessionStore.subscribe((sessState) => {
    if (destroyed || activeTab !== 'direct' || activeDirectConvo || renamingSessionKey) return;
    let progChanged = false;
    if (sessState.activeProgramId && sessState.activeProgramId !== activeProgId) {
      activeProgId = sessState.activeProgramId;
      newChatProgId = sessState.activeProgramId;
      progChanged = true;
    }
    if (sessState.activeSessionId && sessState.activeSessionId !== activeSessId) {
      activeSessId = sessState.activeSessionId;
    }
    if (progChanged) {
      void loadSessionsForProgram(activeProgId);
    }
    const snippet = deriveLiveSnippetFromMessages(sessState.messages);
    const sig = `${activeProgId}:${activeSessId}:${sessState.messages?.length || 0}:${snippet}`;
    if (sig === prevSessSig) return;
    prevSessSig = sig;
    if (snippet && activeProgId) {
      const bucket = sessionsByProgram.get(activeProgId);
      if (Array.isArray(bucket) && bucket.length > 0) {
        const meta = resolveProgramMeta(
          getProgramsDirectory().find((p) => p.id === activeProgId) || activeProgId
        );
        sessionsByProgram.set(
          activeProgId,
          bucket.map((item) => {
            const norm = normalizeSessionItem(item, meta);
            return norm.id === activeSessId
              ? { ...norm, snippet, message_count: sessState.messages?.length || norm.message_count }
              : norm;
          })
        );
      }
    }
    renderView();
  });

  if (activeTab === 'direct' && connectionStore.get().programs?.length > 0) {
    void loadAllProgramSessions();
  }
  void refreshLists();
  const dmPollTimer = setInterval(() => {
    if (!destroyed) void pollDirectMessages();
  }, 60_000);
  dmPollTimer?.unref?.();
  const onVisibilityDmCheck = () => {
    if (doc.visibilityState === 'visible' && !destroyed) {
      void pollDirectMessages();
    }
  };
  doc.addEventListener?.('visibilitychange', onVisibilityDmCheck);
  renderView();
  if (initialDirectRecipient) {
    void startDirectConversation(initialDirectRecipient).catch((err) => {
      showAlert('Direct Message Failed', describeFetchError(err, 'Unable to open direct conversation.'));
    });
  }

  return {
    setTab(tabName) {
      activeTab = tabName === 'programs' ? 'programs' : 'direct';
      destroyInlineDm();
      activeDirectConvo = null;
      renamingSessionKey = null;
      if (activeTab === 'direct') void loadAllProgramSessions();
      renderView();
    },
    setSelectedDirectConvo(convoOrNull) {
      selectedDirectKey = getDirectConvoKey(convoOrNull);
      if (!destroyed && activeTab === 'direct' && !renamingSessionKey) {
        renderView();
      }
    },
    openDirectRecipient(target) {
      return startDirectConversation(target).catch((err) => {
        showAlert('Direct Message Failed', describeFetchError(err, 'Unable to open direct conversation.'));
      });
    },
    pollNow() {
      return pollDirectMessages();
    },
    destroy() {
      destroyed = true;
      clearInterval(dmPollTimer);
      doc.removeEventListener?.('visibilitychange', onVisibilityDmCheck);
      destroyInlineDm();
      unsubConn();
      unsubAuth();
      unsubSession();
    },
  };
}
