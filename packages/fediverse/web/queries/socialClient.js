import { MastodonAdapter } from '#fediverse/adapters/mastodon/index.js';
import { normalizeInstanceUrl } from '#shell/constants/endpoints.js';
import {
  buildSynthesizedReplyContext,
  canonicalizeActorHandle,
  deduplicateUnifiedItems,
  isUnifiedItemModerated,
  plainTextToHtml,
  toUnifiedItem,
} from '#fediverse/core/schema/unifiedItem.js';
import {
  hydrateMetricsLedger,
  recordItemMetrics,
} from '#fediverse/state/metricsLedger.js';
import { fetchWrapper } from '#shell/queries/fetch/fetchWrapper.js';
import { extractFirstHttpsUrl, fetchLinkPreview } from '#shell/queries/linkPreview.js';
import {
  addAccountsToList,
  blockAccount,
  cleanMastodonMediaUrl,
  createFilterRule,
  createUserList,
  decodeHtmlEntities,
  deleteFilterRule,
  deleteUserList,
  followAccount,
  getAccountFollowers,
  getAccountFollowing,
  getAccountProfile,
  getAccountStatuses,
  getBlocks,
  getFilters,
  getFollowRequests,
  getListAccounts,
  getMutes,
  getRelationships,
  getStatus,
  getStatusContext,
  getTimeline,
  getUserLists,
  lookupAccountByAcct,
  muteAccount,
  removeAccountsFromList,
  removeFollower,
  respondFollowRequest,
  sanitizeFediverseHtmlToString,
  searchFediverse,
  translateMastodonStatus,
  updateCredentials,
} from '#fediverse/queries/fediverse.js';
import { authStore, getAuthenticatedAccount, upsertSocialAccount } from '#fediverse/state/authStore.js';
import {
  feedStore,
  hydrateCachedModeration,
  mutatePostAcrossStreams,
  persistCachedFilters,
  purgeModeratedAuthorAffinity,
  recordViewerInteraction,
  setFilterRules,
  setModeratedActors,
} from '#fediverse/state/feedStore.js';
import { connectionStore } from '#shell/state/connectionStore.js';
import {
  deleteSanctuaryLinkedPost,
  fetchSanctuaryKeywordFilters,
  fetchSanctuaryLinkedPosts,
  requestSocialBridge,
  saveSanctuaryKeywordFilters,
  saveSanctuaryLinkedPost,
  syncMastodonUserProfileToSanctuary,
} from '#fediverse/queries/socialVault.js';
import {
  deleteLocalFilterRule,
  deleteLocalLinkedChildren as deleteLocalLinkedChildrenOnDevice,
  deleteLocalLinkedPost as deleteLocalLinkedPostOnDevice,
  deleteLocalRetry,
  findLocalLinkedPost,
  findLocalLinkedPostGroup,
  getLocalModeratedAccounts,
  kvGet,
  kvSet,
  listLocalFilterRules,
  listLocalLinkedPosts,
  listLocalRetries,
  removeLocalModeratedAccount,
  saveLocalFilterRule,
  saveLocalLinkedPost as saveLocalLinkedPostOnDevice,
  saveLocalModeratedAccounts,
} from '#shell/storage/nativeStore.js';

const IS_NODE_RUNTIME = typeof globalThis.process?.versions?.node === 'string';
const LINKED_POST_DELETIONS_KEY = 'social_linked_post_deletions_v1';
const LINKED_POST_FIELDS = [
  'mastodonStatusId',
  'mastodonInstance',
  'parentCanonicalId',
  'formId',
  'mediaHash',
  'chatThreadId',
];

export function mintCanonicalPostId() {
  const rand = globalThis.crypto?.randomUUID?.();
  if (rand) return `sanc_${rand}`;
  return `sanc_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
}
const CROSSPOST_MATCH_WINDOW_MS = 10 * 60 * 1000;
let linkedPostSyncPromise = null;

function mergeLinkedPostRecords(local = {}, remote = {}) {
  const localIsNewer = Number(local.updatedAt || 0) >= Number(remote.updatedAt || 0);
  const preferred = localIsNewer ? local : remote;
  const secondary = localIsNewer ? remote : local;
  const merged = { ...secondary, ...preferred };
  for (const field of LINKED_POST_FIELDS) {
    merged[field] = String(preferred[field] || secondary[field] || '');
    if (!merged[field]) delete merged[field];
  }
  merged.canonicalId = String(local.canonicalId || remote.canonicalId || '');
  return merged;
}

function sameLinkedPostFields(a = {}, b = {}) {
  return LINKED_POST_FIELDS.every((field) => String(a[field] || '') === String(b[field] || ''));
}

async function queueLinkedPostDeletions(canonicalIds) {
  const pending = await kvGet(LINKED_POST_DELETIONS_KEY, []);
  const next = new Set(Array.isArray(pending) ? pending.map(String) : []);
  for (const canonicalId of canonicalIds) {
    if (canonicalId) next.add(String(canonicalId));
  }
  await kvSet(LINKED_POST_DELETIONS_KEY, [...next]);
}

export async function saveLocalLinkedPost(record) {
  if (!record?.canonicalId) return;
  const saved = {
    ...record,
    updatedAt: Math.max(Date.now(), Number(record.updatedAt || 0)),
  };
  await saveLocalLinkedPostOnDevice(saved);
  const nodeUrl = connectionStore.get().nodeUrl;
  if (nodeUrl) {
    void saveSanctuaryLinkedPost(saved.canonicalId, saved, { nodeUrl }).catch((err) => {
      console.error('[social links] Could not sync a cross-post mapping:', err);
    });
  }
}

export async function deleteLocalLinkedPost(anyId) {
  const group = await findLocalLinkedPostGroup(anyId);
  const record = group[0] || await findLocalLinkedPost(anyId);
  const canonicalIds = [...new Set(
    [...group, ...(record ? [record] : [])]
      .map((item) => String(item?.canonicalId || item?.canonical_id || ''))
      .filter(Boolean)
  )];
  await deleteLocalLinkedPostOnDevice(anyId);
  if (canonicalIds.length > 0) {
    await queueLinkedPostDeletions(canonicalIds);
    void syncLinkedPostsWithSanctuary().catch((err) => {
      console.error('[social links] Could not sync cross-post deletion:', err);
    });
  }
}

export async function deleteLocalLinkedChildren(parentCanonicalId) {
  const group = await findLocalLinkedPostGroup(parentCanonicalId);
  const childIds = group
    .filter((record) => String(record.parentCanonicalId || '') === String(parentCanonicalId))
    .map((record) => String(record.canonicalId || record.canonical_id || ''))
    .filter(Boolean);
  await deleteLocalLinkedChildrenOnDevice(parentCanonicalId);
  if (childIds.length > 0) {
    await queueLinkedPostDeletions(childIds);
    void syncLinkedPostsWithSanctuary().catch((err) => {
      console.error('[social links] Could not sync cross-post deletion:', err);
    });
  }
}

export async function syncLinkedPostsWithSanctuary() {
  if (linkedPostSyncPromise) return linkedPostSyncPromise;
  const nodeUrl = connectionStore.get().nodeUrl;
  if (!nodeUrl) return false;

  linkedPostSyncPromise = (async () => {
    const pending = await kvGet(LINKED_POST_DELETIONS_KEY, []);
    for (const canonicalId of Array.isArray(pending) ? pending : []) {
      await deleteSanctuaryLinkedPost(String(canonicalId), { nodeUrl });
    }
    await kvSet(LINKED_POST_DELETIONS_KEY, []);

    const response = await fetchSanctuaryLinkedPosts({ nodeUrl });
    if (Array.isArray(response?.fields)) {
      for (const field of response.fields) {
        const clean = String(field || '').trim();
        if (clean && !LINKED_POST_FIELDS.includes(clean)) {
          LINKED_POST_FIELDS.push(clean);
        }
      }
    }
    const remoteRecords = Array.isArray(response?.records) ? response.records : [];
    const deletedIds = new Set(
      Array.isArray(response?.deletedIds) ? response.deletedIds.map(String) : []
    );
    for (const canonicalId of deletedIds) {
      await deleteLocalLinkedPostOnDevice(canonicalId);
    }

    const localRecords = await listLocalLinkedPosts(100000);
    const remoteById = new Map(
      remoteRecords
        .filter((record) => record?.canonicalId)
        .map((record) => [String(record.canonicalId), record])
    );
    const localById = new Map(
      localRecords
        .filter((record) => record?.canonicalId || record?.canonical_id)
        .map((record) => [String(record.canonicalId || record.canonical_id), record])
    );

    for (const [canonicalId, local] of localById) {
      if (deletedIds.has(canonicalId)) continue;
      const remote = remoteById.get(canonicalId);
      if (!remote) {
        await saveSanctuaryLinkedPost(canonicalId, local, { nodeUrl });
        continue;
      }
      const merged = mergeLinkedPostRecords(local, remote);
      if (!sameLinkedPostFields(merged, local)) {
        await saveLocalLinkedPostOnDevice(merged);
      }
      if (!sameLinkedPostFields(merged, remote)) {
        await saveSanctuaryLinkedPost(canonicalId, merged, { nodeUrl });
      }
    }

    for (const [canonicalId, remote] of remoteById) {
      if (!deletedIds.has(canonicalId) && !localById.has(canonicalId)) {
        await saveLocalLinkedPostOnDevice(remote);
      }
    }
    return true;
  })().finally(() => {
    linkedPostSyncPromise = null;
  });
  return linkedPostSyncPromise;
}

function crossPostText(item) {
  return String(item?.content_text || item?.text || '')
    .normalize('NFKC')
    .replace(/\s+/g, ' ')
    .trim();
}

function crossPostTimestamp(item) {
  return Date.parse(item?.date_published || item?.createdAt || '');
}

export function findUniqueCrossPostMatches(primaryItems, secondaryItems) {
  const secondariesByText = new Map();
  for (const item of secondaryItems || []) {
    const text = crossPostText(item);
    const timestamp = crossPostTimestamp(item);
    if (text.length < 3 || !Number.isFinite(timestamp) || !item?.id) continue;
    const bucket = secondariesByText.get(text) || [];
    bucket.push({ item, timestamp });
    secondariesByText.set(text, bucket);
  }

  const primariesByText = new Map();
  const primaryRows = [];
  for (const item of primaryItems || []) {
    const text = crossPostText(item);
    const timestamp = crossPostTimestamp(item);
    if (text.length < 3 || !Number.isFinite(timestamp) || !item?.id) continue;
    const row = { item, text, timestamp };
    primaryRows.push(row);
    const bucket = primariesByText.get(text) || [];
    bucket.push(row);
    primariesByText.set(text, bucket);
  }

  const matches = new Map();
  for (const primary of primaryRows) {
    const candidates = (secondariesByText.get(primary.text) || [])
      .filter((secondary) => Math.abs(secondary.timestamp - primary.timestamp) <= CROSSPOST_MATCH_WINDOW_MS);
    if (candidates.length !== 1) continue;
    const candidate = candidates[0];
    const competingPrimaries = (primariesByText.get(primary.text) || [])
      .filter((other) => Math.abs(other.timestamp - candidate.timestamp) <= CROSSPOST_MATCH_WINDOW_MS);
    if (competingPrimaries.length === 1) {
      matches.set(String(primary.item.id), candidate.item);
    }
  }
  return matches;
}

export async function recoverUniqueCrossPostLinks() {
  return { recovered: 0, skipped: true };
}

function getItemLinkKey(item) {
  return String(
    item?.id ||
      (item?._meta?.mastodon?.statusId ? `mastodon:${item._meta.mastodon.statusId}` : '')
  );
}

function resolveLinkedRecordFromItem(item, stored) {
  const existing = item?._meta?.linkedIds || {};
  const mastoId = String(
    stored?.mastodonStatusId ||
      existing.mastodonStatusId ||
      item?._meta?.mastodon?.statusId ||
      (item?.protocol === 'mastodon' ? String(item?.id || '').replace(/^mastodon:/, '') : '')
  );
  return {
    ...(mastoId ? { mastodonStatusId: mastoId } : {}),
  };
}

/**
 * Resolve linked post records and record Mastodon metrics into the local ledger.
 */
export async function enrichUnifiedItemsMetrics(items = []) {
  if (!Array.isArray(items) || items.length === 0) return Array.isArray(items) ? items : [];
  await hydrateMetricsLedger();

  const allStored = await listLocalLinkedPosts(1000).catch((err) => {
    console.warn('[socialClient] listLocalLinkedPosts failed:', err);
    return [];
  });
  const storedIndex = new Map();
  for (const rec of Array.isArray(allStored) ? allStored : []) {
    if (!rec || typeof rec !== 'object') continue;
    const cid = String(rec.canonicalId || rec.canonical_id || '').trim();
    if (cid) storedIndex.set(cid, rec);
    if (rec.mastodonStatusId) storedIndex.set(`mastodon:${String(rec.mastodonStatusId)}`, rec);
  }

  const storedByKey = new Map();
  for (const item of items) {
    const key = getItemLinkKey(item);
    if (!key) continue;
    const stored = storedIndex.get(key)
      || (item?._meta?.mastodon?.statusId ? storedIndex.get(`mastodon:${item._meta.mastodon.statusId}`) : null)
      || null;
    if (stored) storedByKey.set(key, stored);
  }

  if (storedByKey.size === 0) {
    return items;
  }

  return items.map((item) => {
    const stored = storedByKey.get(getItemLinkKey(item)) || null;
    if (!stored) return item;
    const link = resolveLinkedRecordFromItem(item, stored);
    const enrichedItem = {
      ...item,
      _meta: {
        ...(item?._meta || {}),
        ...(Object.keys(link).length > 0 ? { linkedIds: { ...(item?._meta?.linkedIds || {}), ...link } } : {}),
      },
    };
    recordItemMetrics(enrichedItem);
    return enrichedItem;
  });
}

async function getClientAdapters() {
  const mastoAuth = await getAuthenticatedAccount('fediverse');
  const masto = mastoAuth
    ? new MastodonAdapter({
        instanceUrl: mastoAuth.meta.instanceUrl,
        accessToken: mastoAuth.secrets.accessToken,
      })
    : null;
  return { mastoAuth, masto };
}

function cleanLinkedIdsSummary(row) {
  if (!row || typeof row !== 'object') return {};
  return {
    ...(row.mastodonStatusId ? { mastodonStatusId: row.mastodonStatusId } : {}),
  };
}

function isVideoAttachment(att) {
  const t = String(att?.type || '').toLowerCase();
  const m = String(att?.mimeType || att?.mime_type || att?.file?.type || att?.blob?.type || '').toLowerCase();
  const u = String(att?.url || att?.file?.name || '').split(/[?#]/)[0].toLowerCase();
  return t === 'video' || t === 'gifv' || m.startsWith('video/') || /\.(?:mp4|webm|mov|m4v)$/.test(u);
}

function normalizeOutboundAttachment(att) {
  const rawMime = String(att?.mimeType || att?.mime_type || att?.file?.type || att?.blob?.type || '').trim();
  const isVid = isVideoAttachment(att);
  const inferredMime = rawMime && rawMime !== 'application/octet-stream'
    ? rawMime
    : (isVid ? 'video/mp4' : 'image/jpeg');
  const type = String(att?.type || (isVid ? 'video' : inferredMime.startsWith('audio/') ? 'audio' : 'image')).toLowerCase();
  return {
    blob: att.blob || att.file || null,
    url: att.url || '',
    mimeType: inferredMime,
    type,
    altText: att.altText || att.alt_text || '',
    ...(Number.isFinite(Number(att.width)) && Number(att.width) > 0 ? { width: Number(att.width) } : {}),
    ...(Number.isFinite(Number(att.height)) && Number(att.height) > 0 ? { height: Number(att.height) } : {}),
  };
}

/**
 * Publish a post or thread to the connected Mastodon/Fediverse account with local linked-post tracking.
 */
export async function publishUnified({
  text = '',
  mediaAttachments = [],
  threadItems = [],
  visibility = 'public',
  spoilerText = '',
  sensitive = false,
  language = 'en',
  linkCard = null,
  dismissLinkCard = false,
} = {}) {
  const cleanText = String(text || '').trim();
  const extraParts = Array.isArray(threadItems)
    ? threadItems.map((it) => String(it?.text ?? it ?? '').trim()).filter(Boolean)
    : [];
  const rawParts = [cleanText, ...extraParts].filter((p, idx) => idx === 0 || Boolean(p));

  const { masto } = await getClientAdapters();
  if (!masto) {
    throw new Error('Connect Mastodon under Settings → Accounts.');
  }

  const normalizedMedia = (mediaAttachments || []).map(normalizeOutboundAttachment);

  let resolvedCard = null;
  if (normalizedMedia.length === 0 && !dismissLinkCard) {
    if (linkCard?.url && String(linkCard.url).startsWith('https://')) {
      resolvedCard = { ...linkCard };
    } else {
      const firstUrl = extractFirstHttpsUrl(rawParts[0] || '');
      if (firstUrl) {
        resolvedCard = await fetchLinkPreview(firstUrl).catch(() => null);
      }
    }
  }

  const mastoResults = [];
  let parentMastoId = null;

  for (let i = 0; i < rawParts.length; i += 1) {
    const published = await masto.publish(rawParts[i], i === 0 ? normalizedMedia : [], {
      visibility,
      spoilerText: i === 0 ? spoilerText : '',
      sensitive: i === 0 ? Boolean(sensitive) : false,
      inReplyToId: parentMastoId,
      language,
    });
    delete published._uploadedMediaUrls;
    if (i === 0 && resolvedCard && !published._meta?.linkCard) {
      published._meta = { ...(published._meta || {}), linkCard: resolvedCard };
    }
    mastoResults.push(published);
    parentMastoId = published._meta.mastodon.statusId;
  }

  const rootCanonical = mastoResults[0].id;
  for (let i = 0; i < mastoResults.length; i += 1) {
    const m = mastoResults[i];
    const linkedIds = {
      mastodonStatusId: m._meta.mastodon.statusId,
    };
    m._meta.linkedIds = linkedIds;
    await saveLocalLinkedPost({
      canonicalId: m.id,
      mastodonStatusId: linkedIds.mastodonStatusId,
      mastodonInstance: masto.instanceUrl,
      parentCanonicalId: i === 0 ? '' : rootCanonical,
    });
  }

  const retries = await listLocalRetries();
  authStore.set({ retryQueue: retries });
  return {
    canonicalId: rootCanonical,
    items: mastoResults,
    results: mastoResults,
    linkedIds: mastoResults[0]._meta.linkedIds,
    warnings: [],
    retryQueue: retries,
  };
}

/**
 * Route a reply through the connected Mastodon/Fediverse adapter.
 */
export async function replyUnified({ targetItem, text, mediaAttachments = [], visibility = 'public', sensitive = false }) {
  const item = toUnifiedItem(targetItem);
  const { masto } = await getClientAdapters();
  if (!masto) throw new Error('Connect Mastodon to reply.');
  return masto.reply(item, text, mediaAttachments, { visibility, sensitive: Boolean(sensitive) });
}

/**
 * Delete a post and any linked thread parts on Mastodon and clean up local link records.
 */
export async function deleteUnified(itemOrId) {
  const item = typeof itemOrId === 'string' ? { id: itemOrId, protocol: 'mastodon', _meta: {} } : toUnifiedItem(itemOrId);

  const group = await findLocalLinkedPostGroup(item.id);
  const linked = item._meta?.linkedIds || {};

  const mastoTargets = [];
  if (group.length > 0) {
    for (const rec of group) {
      if (rec.mastodonStatusId) mastoTargets.push(rec.mastodonStatusId);
    }
  } else {
    const mId = linked.mastodonStatusId || item._meta?.mastodon?.statusId || (item.protocol === 'mastodon' ? item.id.replace(/^mastodon:/, '') : '');
    if (mId) mastoTargets.push(mId);
  }

  const uniqueMasto = [...new Set(mastoTargets.filter(Boolean))];
  const { masto } = await getClientAdapters();
  const tasks = [];
  for (const sid of uniqueMasto) {
    if (masto) {
      tasks.push(masto.delete({ statusId: sid }));
    }
  }

  const settled = await Promise.allSettled(tasks);
  for (const res of settled) {
    if (res.status === 'rejected') {
      throw res.reason instanceof Error ? res.reason : new Error(res.reason?.message || 'Delete failed');
    }
  }

  await deleteLocalLinkedPost(item.id);

  const retries = await listLocalRetries();
  authStore.set({ retryQueue: retries });
  return { deleted: true, warnings: [], retryQueue: retries };
}

export async function editUnified(
  itemOrId,
  draft,
  spoilerText = '',
  _opts = {}
) {
  const item = typeof itemOrId === 'object' && itemOrId !== null ? toUnifiedItem(itemOrId) : null;
  const rawId = typeof itemOrId === 'string' ? itemOrId : (item?.id || '');
  const { masto } = await getClientAdapters();
  const cleanId = String(item?._meta?.mastodon?.statusId || rawId || '').replace(/^mastodon:/, '');

  if (!masto) throw new Error('Connect Mastodon to edit posts.');
  const updated = await masto.edit(cleanId, draft, spoilerText);

  const nextLinkedIds = cleanLinkedIdsSummary({ mastodonStatusId: cleanId });
  updated._meta = {
    ...(updated._meta || {}),
    linkedIds: nextLinkedIds,
  };
  return updated;
}

export async function pinUnified(itemOrId, unpin = false) {
  const item = typeof itemOrId === 'string' ? { id: itemOrId, _meta: { mastodon: { statusId: itemOrId } } } : toUnifiedItem(itemOrId);
  const sid = item._meta?.mastodon?.statusId || item.id.replace(/^mastodon:/, '');

  const { masto } = await getClientAdapters();
  if (!masto) throw new Error('Connect Mastodon to pin posts.');
  return masto.pin(sid, unpin);
}

export async function likeUnified(targetItem, unlike = undefined) {
  const item = toUnifiedItem(targetItem);
  const currentlyLiked = Boolean(item._meta?.mastodon?.favourited);
  const undo = unlike !== undefined ? Boolean(unlike) : currentlyLiked;

  const { masto } = await getClientAdapters();
  if (!masto) throw new Error('Connect Mastodon to favourite posts.');
  const updated = await masto.like(item, undo);
  if (updated) {
    mutatePostAcrossStreams(updated.id || item.id, () => updated);
    recordViewerInteraction(updated);
  }
  return updated;
}

export async function repostUnified(targetItem, unrepost = undefined) {
  const item = toUnifiedItem(targetItem);
  const currentlyReposted = Boolean(item._meta?.mastodon?.reblogged);
  const undo = unrepost !== undefined ? Boolean(unrepost) : currentlyReposted;

  const { masto } = await getClientAdapters();
  if (!masto) throw new Error('Connect Mastodon to boost posts.');
  const updated = await masto.repost(item, undo);
  if (updated) {
    mutatePostAcrossStreams(updated.id || item.id, () => updated);
    recordViewerInteraction(updated);
  }
  return updated;
}

const ACTIVITY_DISMISSED_KV_KEY = 'activity_dismissed_v1';
const HIDDEN_REPLIES_KV_KEY = 'hidden_replies_v1';

async function getHiddenReplyIds() {
  const raw = await kvGet(HIDDEN_REPLIES_KV_KEY, []).catch(() => []);
  return new Set((Array.isArray(raw) ? raw : []).map((x) => String(x || '').trim()).filter(Boolean));
}

async function addHiddenReplyIds(ids = []) {
  const cur = await getHiddenReplyIds();
  const next = [...new Set([...cur, ...(Array.isArray(ids) ? ids : []).map((x) => String(x || '').trim()).filter(Boolean)])].slice(-1000);
  await kvSet(HIDDEN_REPLIES_KV_KEY, next).catch(() => {});
  return new Set(next);
}

async function getClientModeratedActorSet() {
  const keys = new Set((feedStore.get()?.moderatedActors || []).map((x) => String(x || '').toLowerCase()).filter(Boolean));
  const localMod = await getLocalModeratedAccounts().catch(() => ({ blocks: [], mutes: [] }));
  for (const bucket of [localMod.blocks || [], localMod.mutes || []]) {
    for (const row of bucket) {
      const proto = row?.protocol === 'fediverse' ? 'mastodon' : String(row?.protocol || 'mastodon').toLowerCase();
      for (const raw of [row?.canonicalActor, row?.acct, row?.username]) {
        const val = String(raw || '').trim().replace(/^@/, '').toLowerCase();
        if (!val) continue;
        keys.add(val);
        const canon = canonicalizeActorHandle(val, proto);
        if (canon && canon !== `${proto}:`) keys.add(canon);
      }
      const rid = String(row?.id || '').trim().toLowerCase();
      if (rid) {
        keys.add(rid);
        keys.add(rid.includes(':') ? rid : `${proto}:${rid}`);
      }
    }
  }
  return keys;
}

function isItemHiddenOrModeratedClient(item, hiddenSet, modSet) {
  if (!item || typeof item !== 'object') return false;
  const meta = item._meta || {};
  const nm = meta.notification || {};
  if (hiddenSet?.size > 0) {
    const mSid = String(meta.mastodon?.statusId || '');
    const candidates = [
      String(item.id || ''),
      String(nm.notifId || ''),
      mSid ? `mastodon:${mSid}` : '',
    ];
    if (candidates.some((c) => c && hiddenSet.has(c))) return true;
  }
  return isUnifiedItemModerated(item, modSet);
}

export async function hideReplyUnified(replyItem, _opts = {}) {
  const item = typeof replyItem === 'string'
    ? { id: replyItem, protocol: 'mastodon', _meta: {} }
    : toUnifiedItem(replyItem);
  const meta = item._meta || {};
  const mSid = String(meta.mastodon?.statusId || (item.protocol === 'mastodon' ? String(item.id || '').replace(/^mastodon:/, '') : '')).trim();

  const aliases = [...new Set([
    String(item.id || '').trim(),
    mSid ? `mastodon:${mSid}` : '',
  ].filter(Boolean))];

  await addHiddenReplyIds(aliases);
  const dismissIds = [...aliases];
  if (meta.notification?.notifId) dismissIds.push(String(meta.notification.notifId));
  await dismissUnifiedNotifications({ ids: [...new Set(dismissIds)] }).catch(() => {});

  return { hidden: true, ids: aliases, warnings: [] };
}

async function getActivityDismissedState() {
  const raw = await kvGet(ACTIVITY_DISMISSED_KV_KEY, null).catch(() => null);
  const data = raw && typeof raw === 'object' ? raw : {};
  return {
    ids: Array.isArray(data.ids) ? data.ids.map((x) => String(x || '')).filter(Boolean).slice(-600) : [],
    clearedBeforeMs: Number(data.clearedBeforeMs || 0) || 0,
  };
}

function isNotificationLocallyDismissed(item, dismissedIdSet, clearedBeforeMs) {
  const id = String(item?.id || '');
  const notifId = String(item?._meta?.notification?.notifId || '');
  if ((id && dismissedIdSet.has(id)) || (notifId && dismissedIdSet.has(notifId))) return true;
  if (clearedBeforeMs > 0) {
    const ts = Date.parse(item?.date_published || '');
    if (Number.isFinite(ts) && ts > 0 && ts <= clearedBeforeMs) return true;
  }
  return false;
}

function findCachedFeedItemForLink(linkedRow) {
  const streams = feedStore.get()?.streams || {};
  const targetCanon = String(linkedRow?.canonicalId || '');
  const targetMasto = String(linkedRow?.mastodonStatusId || '');
  for (const bucket of Object.values(streams)) {
    for (const post of bucket?.items || []) {
      const mId = String(post?._meta?.mastodon?.statusId || '');
      if (
        (targetCanon && post?.id === targetCanon)
        || (targetMasto && mId === targetMasto)
      ) {
        return post;
      }
    }
  }
  return null;
}

function cleanLinkedIdsObject(row) {
  if (!row || typeof row !== 'object') return {};
  return {
    ...(row.mastodonStatusId ? { mastodonStatusId: String(row.mastodonStatusId) } : {}),
  };
}

export async function fetchUnifiedNotifications({ limit = 60, forceRefresh = false } = {}) {
  const { masto } = await getClientAdapters();
  const linkedRows = await listLocalLinkedPosts(80).catch(() => []);
  const byCanonical = new Map();
  const byMasto = new Map();
  for (const row of linkedRows) {
    if (row?.canonicalId) byCanonical.set(String(row.canonicalId), row);
    if (row?.mastodonStatusId) byMasto.set(String(row.mastodonStatusId), row);
  }

  const notifFetchOpts = forceRefresh ? { cache: 'no-store' } : {};
  const tasks = [];
  if (masto) tasks.push(masto.fetchNotifications('', Math.min(limit, 80), notifFetchOpts));

  const settled = await Promise.allSettled(tasks);
  const collected = [];
  const warnings = [];
  for (const res of settled) {
    if (res.status === 'fulfilled' && Array.isArray(res.value)) {
      collected.push(...res.value);
    } else if (res.status === 'rejected') {
      warnings.push(res.reason?.message || 'Notification fetch failed');
    }
  }

  const dismissedState = await getActivityDismissedState();
  const dismissedSet = new Set(dismissedState.ids);

  for (const it of collected) {
    if (!it || typeof it !== 'object') continue;
    const meta = (it._meta = it._meta || {});
    const nm = (meta.notification = meta.notification || {});
    const kind = String(nm.type || 'mention');
    const mId = String(meta.mastodon?.statusId || '');
    const mReplyId = String(meta.mastodon?.inReplyToId || '');
    const matched = byMasto.get(mId) || byMasto.get(mReplyId) || null;
    if (!matched) continue;
    const cleanLinked = cleanLinkedIdsObject(matched);
    nm.canonicalPostKey = matched.canonicalId;
    if (Object.keys(cleanLinked).length > 0) nm.linkedIds = cleanLinked;
    const isDirect =
      kind === 'like'
      || kind === 'repost'
      || (mId && mId === String(matched.mastodonStatusId || ''));
    if (isDirect && Object.keys(cleanLinked).length > 0) {
      meta.linkedIds = cleanLinked;
    }
  }

  const [hiddenSet, modSet] = await Promise.all([
    getHiddenReplyIds(),
    getClientModeratedActorSet(),
  ]);
  const filtered = collected.filter(
    (it) =>
      !isNotificationLocallyDismissed(it, dismissedSet, dismissedState.clearedBeforeMs)
      && !isItemHiddenOrModeratedClient(it, hiddenSet, modSet)
  );
  const deduped = deduplicateUnifiedItems(filtered);

  // Enrich direct like/repost notifications via batch metrics helper
  const directTargets = [];
  const directIdxs = [];
  deduped.forEach((it, idx) => {
    const kind = String(it?._meta?.notification?.type || '');
    if (it?._meta?.linkedIds && (kind === 'like' || kind === 'repost')) {
      directTargets.push(it);
      directIdxs.push(idx);
    }
  });
  if (directTargets.length > 0) {
    const enrichedDirect = await enrichUnifiedItemsMetrics(directTargets).catch(() => directTargets);
    directIdxs.forEach((origIdx, i) => {
      if (enrichedDirect[i]) deduped[origIdx] = enrichedDirect[i];
    });
  }

  const canonKeys = new Set(
    deduped.map((it) => it?._meta?.notification?.canonicalPostKey).filter(Boolean)
  );
  const linkedTotals = new Map();
  for (const cid of canonKeys) {
    const row = byCanonical.get(String(cid));
    if (!row) continue;
    const cached = findCachedFeedItemForLink(row);
    const breakdown = {};
    if (cached?._meta?.metricsBreakdown) {
      for (const [p, vals] of Object.entries(cached._meta.metricsBreakdown)) {
        if (vals && typeof vals === 'object') {
          breakdown[p] = {
            likes: Number(vals.likes || 0),
            replies: Number(vals.replies || 0),
            reposts: Number(vals.reposts || 0),
          };
        }
      }
    }
    for (const it of deduped) {
      if (it?._meta?.notification?.canonicalPostKey !== cid) continue;
      if (it?._meta?.metricsBreakdown) {
        for (const [p, vals] of Object.entries(it._meta.metricsBreakdown)) {
          if (vals && typeof vals === 'object') {
            breakdown[p] = {
              likes: Number(vals.likes || 0),
              replies: Number(vals.replies || 0),
              reposts: Number(vals.reposts || 0),
            };
          }
        }
      } else if (
        it?.protocol === 'mastodon'
        && ['like', 'repost'].includes(String(it?._meta?.notification?.type || ''))
      ) {
        breakdown.mastodon = breakdown.mastodon || {
          likes: Number(it.metrics?.likes || 0),
          replies: Number(it.metrics?.replies || 0),
          reposts: Number(it.metrics?.reposts || 0),
        };
      }
    }
    if (Object.keys(breakdown).length > 0) {
      const total = { likes: 0, replies: 0, reposts: 0 };
      for (const v of Object.values(breakdown)) {
        total.likes += Number(v.likes || 0);
        total.replies += Number(v.replies || 0);
        total.reposts += Number(v.reposts || 0);
      }
      linkedTotals.set(String(cid), { metrics: total, breakdown, cached });
    }
  }

  for (const it of deduped) {
    const cid = it?._meta?.notification?.canonicalPostKey;
    if (!cid || !linkedTotals.has(String(cid))) continue;
    const lt = linkedTotals.get(String(cid));
    it._meta.notification.postMetrics = { ...lt.metrics };
    it._meta.notification.postMetricsBreakdown = { ...lt.breakdown };
    const kind = String(it._meta.notification.type || '');
    if (kind === 'like' || kind === 'repost') {
      it.metrics = { ...lt.metrics };
      it._meta.metricsBreakdown = { ...lt.breakdown };
      if (!it.content_text && lt.cached?.content_text) {
        it.content_text = lt.cached.content_text;
        it.content_html = lt.cached.content_html || it.content_html || '';
      }
      if ((!it.attachments || it.attachments.length === 0) && Array.isArray(lt.cached?.attachments) && lt.cached.attachments.length > 0) {
        it.attachments = [...lt.cached.attachments];
      }
    }
  }

  return { items: deduped.slice(0, limit), warnings };
}

export async function dismissUnifiedNotifications({
  ids = [],
  mastodonNotifIds = [],
} = {}) {
  const cleanIds = (Array.isArray(ids) ? ids : []).map((x) => String(x || '').trim()).filter(Boolean);
  const prev = await getActivityDismissedState();
  await kvSet(ACTIVITY_DISMISSED_KV_KEY, {
    ...prev,
    ids: [...new Set([...prev.ids, ...cleanIds])].slice(-600),
  }).catch(() => {});

  const { masto } = await getClientAdapters();
  const cleanMasto = [...new Set((Array.isArray(mastodonNotifIds) ? mastodonNotifIds : []).map(String).filter(Boolean))];
  if (masto && cleanMasto.length > 0) {
    await Promise.allSettled(cleanMasto.map((mid) => masto.dismissNotification(mid)));
  }
  return { dismissed: cleanIds.length };
}

export async function clearUnifiedNotifications() {
  const now = Date.now();
  const prev = await getActivityDismissedState();
  await kvSet(ACTIVITY_DISMISSED_KV_KEY, {
    ...prev,
    clearedBeforeMs: Math.max(prev.clearedBeforeMs || 0, now),
  }).catch(() => {});

  const { masto } = await getClientAdapters();
  if (masto) await masto.clearNotifications().catch(() => {});
  return { cleared: true, clearedBeforeMs: now };
}

export async function markUnifiedNotificationsSeen() {
  return { seen: true };
}

export async function updateMastodonProfileCredentials(patch = {}) {
  const { mastoAuth } = await getClientAdapters();
  if (!mastoAuth) throw new Error('Connect Mastodon first.');
  return updateCredentials({
    instanceUrl: mastoAuth.meta.instanceUrl,
    accessToken: mastoAuth.secrets.accessToken,
    ...patch,
  });
}

export function isUnifiedPublicDiscoveryEnabled(accounts = []) {
  const list = Array.isArray(accounts) ? accounts : [];
  const fedi = list.filter((a) => a && (a.platform === 'fediverse' || a.platform === 'mastodon'));
  if (fedi.length === 0) return false;
  return fedi.every(
    (a) =>
      a.discoverable !== false
      && a.indexable !== false
      && !a.locked
      && String(a.defaultVisibility || 'public').toLowerCase() === 'public'
  );
}

export async function setUnifiedPublicDiscovery(enabled) {
  const makePublic = Boolean(enabled);
  const mastoAuth = await getAuthenticatedAccount('fediverse');
  if (!mastoAuth) {
    throw new Error('Connect Mastodon first.');
  }
  const updated = await updateCredentials({
    instanceUrl: mastoAuth.meta.instanceUrl,
    accessToken: mastoAuth.secrets.accessToken,
    discoverable: makePublic,
    indexable: makePublic,
    ...(makePublic ? { locked: false, defaultVisibility: 'public' } : {}),
  });
  await upsertSocialAccount({
    ...mastoAuth.meta,
    id: mastoAuth.meta.id,
    platform: 'fediverse',
    discoverable: updated.discoverable,
    indexable: updated.indexable,
    locked: updated.locked,
    defaultVisibility: updated.defaultVisibility,
  });
  return {
    enabled: makePublic,
    updatedMastodon: true,
  };
}

async function resolveMastoClientTarget(accountId, instanceUrl = 'https://mastodon.social', acct = '') {
  const { mastoAuth } = await getClientAdapters();
  const remoteOrigin = normalizeInstanceUrl(instanceUrl || 'https://mastodon.social');
  const homeOrigin = mastoAuth?.meta?.instanceUrl ? normalizeInstanceUrl(mastoAuth.meta.instanceUrl) : '';
  const useHome = Boolean(mastoAuth && (!homeOrigin || homeOrigin === remoteOrigin));
  let targetId = accountId;
  let targetOrigin = useHome ? homeOrigin : remoteOrigin;
  let token = useHome ? (mastoAuth?.secrets?.accessToken || '') : '';

  if (mastoAuth && homeOrigin && acct && (!accountId || homeOrigin !== remoteOrigin)) {
    try {
      const localProfile = await lookupAccountByAcct({
        instanceUrl: homeOrigin,
        accessToken: mastoAuth.secrets.accessToken,
        acct,
      });
      if (localProfile?.id) {
        targetId = localProfile.id;
        targetOrigin = homeOrigin;
        token = mastoAuth.secrets.accessToken;
      }
    } catch {
      // Keep remote public instance if home lookup fails
    }
  }
  return { targetId, targetOrigin, token };
}

function isBoostUnifiedItem(item) {
  return Boolean(item?._meta?.mastodon?.rebloggedBy);
}

function isReplyUnifiedItem(item) {
  return Boolean(item?._meta?.mastodon?.inReplyToId);
}

function getBoostSortMs(item) {
  const ts = item?._meta?.mastodon?.rebloggedAt || item?.date_published || '';
  return Date.parse(ts) || 0;
}

function mergePinnedAndPosts(pinnedItems = [], postItems = []) {
  const seen = new Set();
  const out = [];
  for (const it of [...pinnedItems, ...postItems]) {
    const id = String(it?.id || '');
    if (id && seen.has(id)) continue;
    if (id) seen.add(id);
    out.push(it);
  }
  return out;
}

const replyParentContextCache = new Map();

function hasPopulatedReplyContext(item) {
  const ctx = item?._meta?.replyContext;
  return Boolean(ctx && (ctx.text || ctx.authorHandle || ctx.authorName));
}

async function hydrateReplyContexts(
  items = [],
  { candidatePool = [], mastoOrigin = '', mastoToken = '' } = {}
) {
  const list = Array.isArray(items) ? items : [];
  if (list.length === 0) return list;

  const byKey = new Map();
  const indexItem = (raw) => {
    if (!raw || typeof raw !== 'object') return;
    const u = raw._meta ? raw : toUnifiedItem(raw);
    if (u.id) byKey.set(String(u.id), u);
    if (u._meta?.mastodon?.statusId) byKey.set(`mastodon:${String(u._meta.mastodon.statusId)}`, u);
  };
  for (const row of candidatePool) indexItem(row);
  for (const it of list) indexItem(it);

  const missingMastoIds = new Set();

  for (const it of list) {
    if (hasPopulatedReplyContext(it)) continue;
    if (it.protocol === 'mastodon') {
      const pid = String(it._meta?.mastodon?.inReplyToId || '').trim();
      if (pid) {
        const key = `mastodon:${pid}`;
        if (!byKey.has(key) && !replyParentContextCache.has(key)) {
          missingMastoIds.add(pid);
        }
      }
    }
  }

  const fetches = [];
  if (missingMastoIds.size > 0 && mastoOrigin) {
    for (const pid of [...missingMastoIds].slice(0, 20)) {
      fetches.push(
        getStatus({
          instanceUrl: mastoOrigin,
          accessToken: mastoToken,
          statusId: pid,
        })
          .then((status) => {
            if (!status?.id || !(status.contentHtml || status.sanitizedHtml || status.author?.username)) {
              return;
            }
            const ctx = buildSynthesizedReplyContext(toUnifiedItem(status));
            replyParentContextCache.set(`mastodon:${pid}`, ctx);
          })
          .catch(() => {})
      );
    }
  }

  if (fetches.length > 0) {
    await Promise.allSettled(fetches);
  }

  return list.map((it) => {
    if (hasPopulatedReplyContext(it)) return it;
    let ctx = null;
    if (it.protocol === 'mastodon') {
      const pid = String(it._meta?.mastodon?.inReplyToId || '').trim();
      if (pid) {
        const key = `mastodon:${pid}`;
        ctx = replyParentContextCache.get(key) || (byKey.has(key) ? buildSynthesizedReplyContext(byKey.get(key)) : null);
      }
    }
    if (!ctx) return it;
    return {
      ...it,
      _meta: {
        ...(it._meta || {}),
        replyContext: ctx,
      },
    };
  });
}

function sortTabStatuses(items = [], tab = 'posts') {
  if (tab === 'boosts') {
    return [...items].sort((a, b) => getBoostSortMs(b) - getBoostSortMs(a));
  }
  if (tab === 'replies' || tab === 'posts' || tab === 'media') {
    return [...items].sort((a, b) => (Date.parse(b?.date_published || '') || 0) - (Date.parse(a?.date_published || '') || 0));
  }
  return items;
}

export async function fetchOwnStatuses(
  accountId,
  {
    tab = 'posts',
    instanceUrl = 'https://mastodon.social',
    maxId = '',
    mastoDone = false,
    acct = '',
    skipMetricsEnrichment = false,
    returnPageMeta = false,
  } = {}
) {
  const wrapPageResult = (finalItems, nextCursor = null) => (
    returnPageMeta ? { items: finalItems, nextCursor: nextCursor || null } : finalItems
  );

  const { targetId, targetOrigin, token } = await resolveMastoClientTarget(accountId, instanceUrl, acct);
  const fetchMastoPage = async (cursorMaxId) => getAccountStatuses({
    instanceUrl: targetOrigin,
    accessToken: token,
    accountId: targetId,
    excludeReplies: tab === 'posts',
    excludeReblogs: tab === 'posts' || tab === 'replies' || tab === 'media',
    onlyMedia: tab === 'media',
    pinned: tab === 'pinned',
    limit: tab === 'boosts' || tab === 'replies' ? 40 : 20,
    maxId: cursorMaxId,
  });

  const [initialRows, pinnedRows] = await Promise.all([
    mastoDone ? Promise.resolve([]) : fetchMastoPage(maxId),
    tab === 'posts' && !maxId
      ? getAccountStatuses({
          instanceUrl: targetOrigin,
          accessToken: token,
          accountId: targetId,
          pinned: true,
          limit: 20,
        }).catch(() => [])
      : Promise.resolve([]),
  ]);

  let rows = Array.isArray(initialRows) ? initialRows : [];
  let activeMastoCursor = maxId;
  if (returnPageMeta && !mastoDone && (tab === 'replies' || tab === 'boosts')) {
    const hasMatch = (list) => list.some((r) => {
      const u = toUnifiedItem(r);
      return tab === 'boosts' ? isBoostUnifiedItem(u) : (!isBoostUnifiedItem(u) && isReplyUnifiedItem(u));
    });
    for (let extra = 0; extra < 2 && rows.length > 0 && !hasMatch(rows); extra += 1) {
      const candMax = String(rows[rows.length - 1]?.id || '');
      if (!candMax || candMax === activeMastoCursor) break;
      activeMastoCursor = candMax;
      const moreRows = await fetchMastoPage(activeMastoCursor).catch(() => []);
      if (!Array.isArray(moreRows) || moreRows.length === 0) {
        rows = [];
        break;
      }
      rows = moreRows;
    }
  }

  const rawNextMaxId = rows.length > 0 ? String(rows[rows.length - 1]?.id || '') : '';
  const nextMaxId = rawNextMaxId && rawNextMaxId !== activeMastoCursor ? rawNextMaxId : '';
  const nextMastoDone = Boolean(mastoDone || !nextMaxId);
  const nextCursor = !nextMastoDone
    ? { maxId: nextMaxId, mastoDone: nextMastoDone }
    : null;

  let items = rows.map((r) => toUnifiedItem(r));
  if (tab === 'posts') {
    const pinnedItems = pinnedRows
      .map((r) => toUnifiedItem(r))
      .filter((it) => Boolean(it?._meta?.mastodon?.pinned) && !isBoostUnifiedItem(it));
    const basePosts = items.filter((it) => !isBoostUnifiedItem(it) && !isReplyUnifiedItem(it));
    const nonPinnedCombined = sortTabStatuses(deduplicateUnifiedItems(basePosts), 'posts');
    items = mergePinnedAndPosts(pinnedItems, nonPinnedCombined);
  } else if (tab === 'media') {
    const mediaBase = items.filter((it) => !isBoostUnifiedItem(it));
    items = sortTabStatuses(deduplicateUnifiedItems(mediaBase), 'media');
  } else if (tab === 'replies') {
    items = await hydrateReplyContexts(
      items.filter((it) => !isBoostUnifiedItem(it) && isReplyUnifiedItem(it)),
      { candidatePool: rows, mastoOrigin: targetOrigin, mastoToken: token }
    );
  } else if (tab === 'boosts') {
    items = sortTabStatuses(items.filter(isBoostUnifiedItem), 'boosts');
  }

  const finalItems = skipMetricsEnrichment ? items : await enrichUnifiedItemsMetrics(items);
  return wrapPageResult(finalItems, nextCursor);
}

export async function fetchLists() {
  const { mastoAuth } = await getClientAdapters();
  if (!mastoAuth) return [];
  return getUserLists({ instanceUrl: mastoAuth.meta.instanceUrl, accessToken: mastoAuth.secrets.accessToken });
}

export async function createMastodonList(title, repliesPolicy = 'list') {
  const { mastoAuth } = await getClientAdapters();
  if (!mastoAuth) throw new Error('Connect Mastodon first.');
  return createUserList({ instanceUrl: mastoAuth.meta.instanceUrl, accessToken: mastoAuth.secrets.accessToken, title, repliesPolicy });
}

export async function deleteMastodonList(listId) {
  const { mastoAuth } = await getClientAdapters();
  if (!mastoAuth) throw new Error('Connect Mastodon first.');
  return deleteUserList({ instanceUrl: mastoAuth.meta.instanceUrl, accessToken: mastoAuth.secrets.accessToken, listId });
}

/**
 * Normalize snake_case or camelCase account metadata into one uniform shape.
 * @param {object} raw
 */
export function normalizeAccountRecord(raw) {
  const acct = String(raw?.acct || raw?.handle || raw?.username || '').trim().replace(/^@/, '');
  const username = String(raw?.username || acct.split('@')[0] || '').trim();
  const displayName = decodeHtmlEntities(String(raw?.displayName || raw?.display_name || '')).trim() || username || acct;
  const protocol = raw?.protocol || 'mastodon';
  return {
    id: String(raw?.id || ''),
    protocol,
    network: raw?.network || 'fediverse',
    username,
    acct,
    displayName,
    avatar: cleanMastodonMediaUrl(raw?.avatar || raw?.avatar_url),
    header: cleanMastodonMediaUrl(raw?.header || raw?.header_url),
    url: String(raw?.url || ''),
    note: String(raw?.note || raw?.note_html || ''),
    noteText: String(raw?.noteText || raw?.note_text || ''),
    fields: Array.isArray(raw?.fields) ? raw.fields : [],
    emojis: Array.isArray(raw?.emojis) ? raw.emojis : [],
    locked: Boolean(raw?.locked),
    bot: Boolean(raw?.bot),
    discoverable: raw?.discoverable !== false,
    indexable: raw?.indexable !== false,
    hideCollections: Boolean(raw?.hideCollections ?? raw?.hide_collections),
    defaultVisibility: raw?.defaultVisibility || raw?.default_visibility || 'public',
    defaultSensitive: Boolean(raw?.defaultSensitive ?? raw?.default_sensitive),
    defaultLanguage: raw?.defaultLanguage || raw?.default_language || 'en',
    attributionDomains: Array.isArray(raw?.attributionDomains)
      ? raw.attributionDomains
      : (Array.isArray(raw?.attribution_domains) ? raw.attribution_domains : []),
    followersCount: Number(raw?.followersCount ?? raw?.followers_count ?? 0),
    followingCount: Number(raw?.followingCount ?? raw?.following_count ?? 0),
    statusesCount: Number(raw?.statusesCount ?? raw?.statuses_count ?? 0),
    localModeration: Boolean(raw?.localModeration),
    viewer: raw?.viewer || null,
    relationship: raw?.relationship || null,
  };
}

export async function fetchListAccounts(listId) {
  const { mastoAuth } = await getClientAdapters();
  if (!mastoAuth) return [];
  return getListAccounts({ instanceUrl: mastoAuth.meta.instanceUrl, accessToken: mastoAuth.secrets.accessToken, listId });
}

export async function addAccountToMastodonList(listId, accountId) {
  const { mastoAuth } = await getClientAdapters();
  if (!mastoAuth) throw new Error('Connect Mastodon first.');
  return addAccountsToList({ instanceUrl: mastoAuth.meta.instanceUrl, accessToken: mastoAuth.secrets.accessToken, listId, accountIds: [accountId] });
}

export async function removeAccountFromMastodonList(listId, accountId) {
  const { mastoAuth } = await getClientAdapters();
  if (!mastoAuth) throw new Error('Connect Mastodon first.');
  return removeAccountsFromList({ instanceUrl: mastoAuth.meta.instanceUrl, accessToken: mastoAuth.secrets.accessToken, listId, accountIds: [accountId] });
}

function filterRuleDedupeKey(norm) {
  const kws = Array.isArray(norm?.keywords) ? norm.keywords : [];
  const termsKey = kws.length > 1
    ? kws.map((k) => String(k || '').trim().toLowerCase()).filter(Boolean).sort().join('|')
    : String(norm?.phrase || kws[0] || norm?.title || '').trim().toLowerCase();
  return `${termsKey}:${norm?.filter_action || 'hide'}`;
}

function normalizeFilterRuleRecord(rule) {
  if (!rule || typeof rule !== 'object') return null;
  const kws = Array.isArray(rule.keywords)
    ? rule.keywords.map((k) => String(typeof k === 'string' ? k : k?.keyword || '').trim()).filter(Boolean)
    : [];
  const phrase = String(rule.phrase || kws[0] || rule.title || '').trim();
  if (!phrase && kws.length === 0) return null;
  return {
    ...rule,
    id: String(rule.id || `local_${phrase}`),
    title: String(rule.title || phrase),
    phrase,
    ...(kws.length > 0 ? { keywords: kws } : {}),
    filter_action: String(rule.filter_action || 'hide').toLowerCase(),
  };
}

function syncStoreFilters(rules) {
  const normalized = (Array.isArray(rules) ? rules : []).map(normalizeFilterRuleRecord).filter(Boolean);
  setFilterRules(normalized);
  void persistCachedFilters(normalized).catch(() => {});
  return normalized;
}

export async function fetchKeywordFilters() {
  const conn = connectionStore.get();
  const nodeUrl = conn.mode === 'online' ? conn.nodeUrl : '';
  const [{ mastoAuth }, localRules, serverRules] = await Promise.all([
    getClientAdapters(),
    listLocalFilterRules().catch(() => []),
    nodeUrl ? fetchSanctuaryKeywordFilters({ nodeUrl }).catch(() => []) : Promise.resolve([]),
  ]);

  const remoteRules = mastoAuth?.secrets?.accessToken
    ? await getFilters({
        instanceUrl: mastoAuth.meta.instanceUrl,
        accessToken: mastoAuth.secrets.accessToken,
      }).catch(() => [])
    : [];

  const combined = [];
  const seen = new Set();
  for (const r of [...remoteRules, ...serverRules, ...localRules]) {
    const norm = normalizeFilterRuleRecord(r);
    if (!norm) continue;
    const key = filterRuleDedupeKey(norm);
    if (seen.has(key)) continue;
    seen.add(key);
    combined.push(norm);
  }

  // Do not overwrite hydrated KV filter rules with empty state before social auth finishes loading.
  const existingFilters = feedStore.get().filters || [];
  if (!mastoAuth && combined.length === 0 && existingFilters.length > 0) {
    return existingFilters;
  }

  const synced = syncStoreFilters(combined);
  if (nodeUrl && synced.length > serverRules.length) {
    void saveSanctuaryKeywordFilters(synced, { nodeUrl }).catch(() => {});
  }
  return synced;
}

export async function addKeywordFilter({ title, phrase, filterAction = 'hide' }) {
  let remoteCreated = null;
  const { mastoAuth } = await getClientAdapters();
  if (mastoAuth) {
    try {
      remoteCreated = await createFilterRule({
        instanceUrl: mastoAuth.meta.instanceUrl,
        accessToken: mastoAuth.secrets.accessToken,
        title: title || phrase,
        phrase,
        filterAction,
      });
    } catch {
      remoteCreated = null;
    }
  }
  const localRecord = {
    id: remoteCreated?.id ? String(remoteCreated.id) : `local_${Date.now()}`,
    ...(remoteCreated?.mastodon_filter_id ? { mastodon_filter_id: String(remoteCreated.mastodon_filter_id) } : {}),
    title: remoteCreated?.title || title || phrase,
    phrase: remoteCreated?.phrase || phrase,
    filter_action: remoteCreated?.filter_action || filterAction,
  };
  await saveLocalFilterRule(localRecord).catch(() => {});
  const norm = normalizeFilterRuleRecord(localRecord);
  if (norm) {
    const key = filterRuleDedupeKey(norm);
    const next = [
      ...(feedStore.get().filters || []).filter(
        (f) => String(f.id) !== String(norm.id) && filterRuleDedupeKey(f) !== key
      ),
      norm,
    ];
    const synced = syncStoreFilters(next);
    if (connectionStore.get().mode === 'online') {
      void saveSanctuaryKeywordFilters(synced, { nodeUrl: connectionStore.get().nodeUrl }).catch(() => {});
    }
  }
  return norm || localRecord;
}

export async function removeKeywordFilter(filterId) {
  const idStr = String(filterId || '');
  const existing = (feedStore.get().filters || []).find((f) => String(f.id) === idStr);
  const { mastoAuth } = await getClientAdapters();
  if (mastoAuth && !idStr.startsWith('local_')) {
    await deleteFilterRule({
      instanceUrl: mastoAuth.meta.instanceUrl,
      accessToken: mastoAuth.secrets.accessToken,
      filterId: existing?.mastodon_filter_id || idStr,
    }).catch(() => {});
  }
  await deleteLocalFilterRule(idStr).catch(() => {});
  if (existing?.mastodon_filter_id && String(existing.mastodon_filter_id) !== idStr) {
    await deleteLocalFilterRule(String(existing.mastodon_filter_id)).catch(() => {});
  }
  const localRows = await listLocalFilterRules().catch(() => []);
  const normPhrase = String(existing?.phrase || existing?.title || '').trim().toLowerCase();
  for (const row of localRows) {
    const rId = String(row?.id || '');
    const rMasto = String(row?.mastodon_filter_id || '');
    const rPhrase = String(row?.phrase || row?.title || '').trim().toLowerCase();
    if (rId === idStr || (rMasto && rMasto === idStr) || (normPhrase && rPhrase === normPhrase)) {
      await deleteLocalFilterRule(rId).catch(() => {});
    }
  }
  const next = (feedStore.get().filters || []).filter((f) => String(f.id) !== idStr);
  const synced = syncStoreFilters(next);
  if (connectionStore.get().mode === 'online') {
    void saveSanctuaryKeywordFilters(synced, { nodeUrl: connectionStore.get().nodeUrl }).catch(() => {});
  }
  return true;
}

const moderationAccountsCache = new Map();

function getModerationCacheKey(kind) {
  const accSig = (authStore.get().accounts || []).map((a) => a.id).filter(Boolean).sort().join('|');
  return `${accSig}:${kind}`;
}

export function peekCachedModerationAccounts(kind = 'mutes') {
  if (IS_NODE_RUNTIME || (kind !== 'mutes' && kind !== 'blocks')) return null;
  const cached = moderationAccountsCache.get(getModerationCacheKey(kind));
  return Array.isArray(cached) ? [...cached] : null;
}

export function resetModerationCacheForTests() {
  moderationAccountsCache.clear();
}

function updateModerationCacheEntry(kind, { removeId = '', removeCanon = '', invalidate = false } = {}) {
  if (kind !== 'mutes' && kind !== 'blocks') return;
  const key = getModerationCacheKey(kind);
  if (invalidate) {
    moderationAccountsCache.delete(key);
    return;
  }
  const existing = moderationAccountsCache.get(key);
  if (!Array.isArray(existing)) return;
  const filtered = existing.filter((acc) => {
    if (removeId && String(acc?.id || '') === String(removeId)) return false;
    if (removeCanon) {
      const c = canonicalizeActorHandle(acc?.acct || acc?.username || acc?.id, acc?.protocol || 'mastodon');
      if (c && c === removeCanon) return false;
    }
    return true;
  });
  moderationAccountsCache.set(key, filtered);
}

export async function fetchModerationAccounts(kind = 'mutes') {
  if (kind !== 'mutes' && kind !== 'blocks') return [];
  const [{ mastoAuth }, localMod] = await Promise.all([
    getClientAdapters(),
    getLocalModeratedAccounts().catch(() => ({ blocks: [], mutes: [] })),
  ]);

  const extra = mastoAuth?.secrets?.accessToken
    ? await (kind === 'blocks'
        ? getBlocks({ instanceUrl: mastoAuth.meta.instanceUrl, accessToken: mastoAuth.secrets.accessToken })
        : getMutes({ instanceUrl: mastoAuth.meta.instanceUrl, accessToken: mastoAuth.secrets.accessToken })
      )
        .then((list) => (list || []).map((a) => normalizeAccountRecord({ ...a, protocol: 'mastodon' })))
        .catch(() => [])
    : [];

  const localEntries = (localMod[kind] || []).map((row) => {
    const proto = row?.protocol === 'fediverse' ? 'mastodon' : String(row?.protocol || 'mastodon').toLowerCase();
    const fallbackAcct = row?.username || row?.id || '';
    const rowId = String(row?.id || row?.canonicalActor || `${proto}:${row?.username || ''}`);
    return {
      ...normalizeAccountRecord({
        id: rowId,
        protocol: proto,
        network: proto,
        username: row?.username || '',
        acct: row?.acct || fallbackAcct,
        displayName: row?.displayName || row?.acct || row?.username || rowId,
        localModeration: true,
      }),
      canonicalActor: row?.canonicalActor || '',
      localModeration: true,
    };
  });

  const seen = new Set();
  const out = [];
  for (const acc of [...extra, ...localEntries]) {
    if (!acc?.id) continue;
    const proto = acc.protocol || 'mastodon';
    const key = canonicalizeActorHandle(acc.acct || acc.username || acc.id, proto) || `${proto}:${acc.id}`;
    const idKey = acc.id ? `${proto}:${String(acc.id).toLowerCase()}` : '';
    if (seen.has(key) || (idKey && seen.has(idKey))) continue;
    seen.add(key);
    if (idKey) seen.add(idKey);
    out.push(acc);
  }
  if (out.length > 0) {
    const syncKeys = [];
    for (const acc of out) {
      const proto = acc.protocol || 'mastodon';
      const ck = canonicalizeActorHandle(acc.acct || acc.username, proto);
      if (ck && ck !== `${proto}:`) syncKeys.push(ck);
      const rid = String(acc.id || '').trim().toLowerCase();
      if (rid) {
        syncKeys.push(rid.includes(':') ? rid : `${proto}:${rid}`);
      }
    }
    if (syncKeys.length > 0) {
      setModeratedActors([...(feedStore.get().moderatedActors || []), ...syncKeys]);
    }
  }
  if (!IS_NODE_RUNTIME) {
    moderationAccountsCache.set(getModerationCacheKey(kind), [...out]);
  }
  return out;
}

export async function removeModeratedAccount(kind, account) {
  if (kind !== 'mutes' && kind !== 'blocks') return { ok: false };
  const targetId = String(account?.id || account?.canonicalActor || account?.username || account?.acct || '');
  await removeLocalModeratedAccount(kind, account || targetId).catch(() => {});
  const curActors = feedStore.get().moderatedActors || [];
  const proto = account?.protocol === 'fediverse' ? 'mastodon' : String(account?.protocol || 'mastodon').toLowerCase();
  const canon = canonicalizeActorHandle(account?.acct || account?.username || targetId, proto);
  const dropSet = new Set(
    [
      canon,
      String(account?.canonicalActor || '').toLowerCase(),
      targetId.toLowerCase(),
      targetId ? `${proto}:${targetId.toLowerCase()}` : '',
    ].filter(Boolean)
  );
  if (dropSet.size > 0) {
    setModeratedActors(curActors.filter((a) => !dropSet.has(String(a || '').toLowerCase())));
  }
  updateModerationCacheEntry(kind, { removeId: targetId, removeCanon: canon });
  await hydrateCachedModeration().catch(() => {});
  return { ok: true };
}

export async function fetchAuthorWithRelationship(
  accountId,
  instanceUrl = 'https://mastodon.social',
  { acct = '' } = {}
) {
  const { mastoAuth } = await getClientAdapters();
  const remoteOrigin = normalizeInstanceUrl(instanceUrl || 'https://mastodon.social');
  const homeOrigin = mastoAuth?.meta?.instanceUrl ? normalizeInstanceUrl(mastoAuth.meta.instanceUrl) : '';
  const token = mastoAuth?.secrets?.accessToken || '';

  if (mastoAuth && homeOrigin && homeOrigin === remoteOrigin) {
    const [profile, rels] = await Promise.all([
      getAccountProfile({ instanceUrl: homeOrigin, accessToken: token, accountId }),
      token ? getRelationships({ instanceUrl: homeOrigin, accessToken: token, accountIds: [accountId] }).catch(() => []) : [],
    ]);
    return { profile, relationship: rels[0] || null, resolvedInstanceUrl: homeOrigin };
  }

  if (mastoAuth && homeOrigin && acct) {
    let localProfile = null;
    try {
      localProfile = await lookupAccountByAcct({ instanceUrl: homeOrigin, accessToken: token, acct });
    } catch {
      const searched = await searchFediverse({
        instanceUrl: homeOrigin,
        accessToken: token,
        query: acct,
        type: 'accounts',
        resolve: true,
        limit: 1,
      }).catch(() => ({ accounts: [] }));
      localProfile = searched.accounts?.[0] || null;
    }
    if (localProfile?.id) {
      const rels = await getRelationships({
        instanceUrl: homeOrigin,
        accessToken: token,
        accountIds: [localProfile.id],
      }).catch(() => []);
      return { profile: localProfile, relationship: rels[0] || null, resolvedInstanceUrl: homeOrigin };
    }
  }

  const profile = await getAccountProfile({ instanceUrl: remoteOrigin, accessToken: '', accountId });
  return { profile, relationship: null, resolvedInstanceUrl: remoteOrigin };
}

export async function toggleFollowAuthor(accountId, unfollow = false, _opts = {}) {
  const { mastoAuth } = await getClientAdapters();
  if (!mastoAuth) throw new Error('Connect Mastodon first.');
  return followAccount({ instanceUrl: mastoAuth.meta.instanceUrl, accessToken: mastoAuth.secrets.accessToken, accountId, unfollow });
}

async function executeModerationToggle({ kind, accountId, undo = false, opts = {} }) {
  const isMute = kind === 'mutes';
  const actionName = isMute ? (undo ? 'unmute' : 'mute') : (undo ? 'unblock' : 'block');
  const cleanRawId = String(accountId || '').trim();
  const rawAcctInput = String(opts?.acct || '').trim().replace(/^@/, '');
  const proto = 'mastodon';

  const strippedAcct = rawAcctInput.replace(/^(?:mastodon|fediverse):/i, '').toLowerCase();
  const cleanId = cleanRawId.replace(/^(?:mastodon|fediverse):/i, '');
  const cleanTarget = cleanId || strippedAcct;
  if (!cleanTarget) throw new Error('Mastodon account identifier is required.');
  const acct = strippedAcct || cleanId;
  const username = acct ? acct.split('@')[0] : cleanId;
  const canon = strippedAcct ? canonicalizeActorHandle(strippedAcct, 'mastodon') : `mastodon:${cleanId.toLowerCase()}`;
  const targetKey = cleanTarget;

  const localMatchTarget = {
    id: cleanId || opts?.id || '',
    acct,
    username,
    protocol: proto,
    canonicalActor: canon,
  };

  if (undo) {
    await removeLocalModeratedAccount(kind, localMatchTarget).catch(() => {});
  } else {
    const curLocal = await getLocalModeratedAccounts().catch(() => ({ blocks: [], mutes: [] }));
    const existing = curLocal[kind] || [];
    const entry = {
      ...(localMatchTarget.id ? { id: localMatchTarget.id } : {}),
      username,
      displayName: opts?.displayName || acct || targetKey,
      acct,
      protocol: proto,
      canonicalActor: canon,
    };
    const nextList = [
      entry,
      ...existing.filter((r) => {
        const rc = String(r?.canonicalActor || '').toLowerCase();
        const ri = String(r?.id || '').toLowerCase();
        const ra = String(r?.acct || '').toLowerCase();
        if (canon && rc === canon) return false;
        if (localMatchTarget.id && ri && ri === localMatchTarget.id.toLowerCase()) return false;
        if (acct && ra && ra === acct.toLowerCase()) return false;
        return true;
      }),
    ];
    await saveLocalModeratedAccounts({ [kind]: nextList }).catch(() => {});
  }
  await hydrateCachedModeration().catch(() => {});
  if (!undo) {
    await purgeModeratedAuthorAffinity([
      canon,
      localMatchTarget.id ? `${proto}:${localMatchTarget.id.toLowerCase()}` : '',
    ]).catch(() => {});
  }

  const warnings = [];
  let remoteRes = null;

  const { mastoAuth } = await getClientAdapters();
  if (mastoAuth?.secrets?.accessToken) {
    try {
      const homeOrigin = normalizeInstanceUrl(mastoAuth.meta.instanceUrl);
      let resolvedTargetId = cleanId;
      const postInstance = opts?.instanceUrl ? normalizeInstanceUrl(opts.instanceUrl) : '';
      if (acct && acct.includes('@') && (!resolvedTargetId || (postInstance && postInstance !== homeOrigin))) {
        const lookedUp = await lookupAccountByAcct({
          instanceUrl: homeOrigin,
          accessToken: mastoAuth.secrets.accessToken,
          acct,
        }).catch(() => null);
        if (lookedUp?.id) resolvedTargetId = String(lookedUp.id);
      }
      if (resolvedTargetId) {
        const mFn = isMute ? muteAccount : blockAccount;
        remoteRes = await mFn({
          instanceUrl: homeOrigin,
          accessToken: mastoAuth.secrets.accessToken,
          accountId: resolvedTargetId,
          ...(isMute ? { unmute: undo } : { unblock: undo }),
        });
      }
    } catch (err) {
      warnings.push(err?.message || `Unable to sync ${actionName} on Mastodon`);
    }
  }

  updateModerationCacheEntry(
    kind,
    undo ? { removeId: localMatchTarget.id || targetKey, removeCanon: canon } : { invalidate: true }
  );
  return {
    ...(remoteRes && typeof remoteRes === 'object' ? remoteRes : {}),
    ...(isMute ? { muting: !undo } : { blocking: !undo }),
    localModeration: !undo && !remoteRes,
    acct,
    ...(warnings.length > 0 ? { warnings } : {}),
  };
}

export async function toggleMuteAuthor(accountId, unmute = false, opts = {}) {
  return executeModerationToggle({ kind: 'mutes', accountId, undo: unmute, opts });
}

export async function toggleBlockAuthor(accountId, unblock = false, opts = {}) {
  return executeModerationToggle({ kind: 'blocks', accountId, undo: unblock, opts });
}

export async function fetchFollowConnections(
  accountId,
  { kind = 'following', instanceUrl = 'https://mastodon.social', acct = '', cursor = '' } = {}
) {
  const { targetId, targetOrigin, token } = await resolveMastoClientTarget(accountId, instanceUrl, acct);
  return kind === 'followers'
    ? getAccountFollowers({ instanceUrl: targetOrigin, accessToken: token, accountId: targetId, maxId: cursor })
    : getAccountFollowing({ instanceUrl: targetOrigin, accessToken: token, accountId: targetId, maxId: cursor });
}

function connectionDedupeKey(account) {
  const proto = 'mastodon';
  const handle = account?.acct || account?.handle || account?.id || '';
  return canonicalizeActorHandle(handle, proto) || `${proto}:${account?.id || ''}`;
}

export function mergeCentralizedConnectionAccounts(existing = [], mastoAccounts = []) {
  const mastoList = Array.isArray(mastoAccounts) ? mastoAccounts : [];
  const incoming = mastoList
    .filter(Boolean)
    .map((acc) => ({ ...acc, protocol: acc.protocol || 'mastodon' }));

  const byKey = new Map();
  for (const rawItem of [...(Array.isArray(existing) ? existing : []), ...incoming]) {
    if (!rawItem) continue;
    const item = { ...rawItem, protocol: 'mastodon' };
    const key = connectionDedupeKey(item);
    if (!byKey.has(key)) {
      byKey.set(key, item);
    }
  }
  return Array.from(byKey.values());
}

export async function fetchCentralizedConnections({ kind = 'following', cursors = {} } = {}) {
  const mastoAuth = await getAuthenticatedAccount('fediverse');

  const hasCursorMap = Boolean(cursors && Object.hasOwn(cursors, 'mastodon'));
  const mastoTargetId = mastoAuth?.meta?.userId || mastoAuth?.meta?.accountId || '';
  const mastoAcct = mastoAuth?.meta?.acct || mastoAuth?.meta?.handle || '';
  const mastoInstance = mastoAuth?.meta?.instanceUrl || 'https://mastodon.social';

  const canFetchMasto = Boolean(mastoAuth?.meta && (mastoTargetId || mastoAcct));
  const wantMasto = canFetchMasto && (!hasCursorMap || Boolean(cursors.mastodon));

  let mastoAccounts = [];
  let mastoNext = null;
  const errors = [];

  if (wantMasto) {
    try {
      const page = await fetchFollowConnections(mastoTargetId || mastoAcct, {
        kind,
        instanceUrl: mastoInstance,
        acct: mastoAcct,
        cursor: cursors?.mastodon || '',
      });
      mastoAccounts = Array.isArray(page?.accounts) ? page.accounts : [];
      mastoNext = page?.nextCursor || null;
    } catch (err) {
      errors.push({ protocol: 'mastodon', message: err?.message || String(err || 'Failed') });
      throw err || new Error('Could not load connections.');
    }
  }

  const accounts = mergeCentralizedConnectionAccounts([], mastoAccounts);
  const nextCursors = { mastodon: mastoNext };
  const networks = canFetchMasto ? ['mastodon'] : [];

  return {
    accounts,
    mastoAccounts,
    cursors: nextCursors,
    hasMore: Boolean(mastoNext),
    networks,
    errors,
  };
}

export async function fetchPostThread(rawPost) {
  const focal = toUnifiedItem(rawPost);
  const proto = focal.protocol || 'mastodon';
  const [hiddenSet, modSet] = await Promise.all([
    getHiddenReplyIds(),
    getClientModeratedActorSet(),
  ]);

  if (proto !== 'mastodon') {
    return { focal, ancestors: [], descendants: [] };
  }

  let primaryTargetId = String(focal._meta?.mastodon?.statusId || String(focal.id || '').replace(/^mastodon:/, ''));
  if (!primaryTargetId) return { focal, ancestors: [], descendants: [] };

  const mastoAuth = await getAuthenticatedAccount('fediverse');
  const homeOrigin = mastoAuth?.meta?.instanceUrl ? normalizeInstanceUrl(mastoAuth.meta.instanceUrl) : '';
  const postOrigin = normalizeInstanceUrl(
    focal._meta?.mastodon?.instanceUrl || rawPost?.instanceUrl || homeOrigin || 'https://mastodon.social'
  );
  let targetOrigin = postOrigin;
  let token = '';
  if (homeOrigin && homeOrigin === postOrigin) {
    targetOrigin = homeOrigin;
    token = mastoAuth.secrets.accessToken || '';
  } else if (homeOrigin && focal.url) {
    const searchRes = await searchFediverse({
      instanceUrl: homeOrigin,
      accessToken: mastoAuth.secrets.accessToken,
      query: focal.url,
      type: 'statuses',
      resolve: true,
      limit: 1,
    }).catch(() => null);
    if (searchRes?.statuses?.[0]?.id) {
      primaryTargetId = searchRes.statuses[0].id;
      targetOrigin = homeOrigin;
      token = mastoAuth.secrets.accessToken || '';
    }
  }
  const ctx = await getStatusContext({ instanceUrl: targetOrigin, accessToken: token, statusId: primaryTargetId });
  const depthMap = new Map([[String(primaryTargetId), -1]]);
  const primaryDescendants = (Array.isArray(ctx?.descendants) ? ctx.descendants : []).map((d) => {
    const u = toUnifiedItem(d);
    const dSid = String(u._meta?.mastodon?.statusId || '');
    const parentSid = String(u._meta?.mastodon?.inReplyToId || '');
    const depth = depthMap.has(parentSid) ? Math.min(depthMap.get(parentSid) + 1, 3) : 0;
    if (dSid) depthMap.set(dSid, depth);
    return { item: u, depth };
  });
  const primaryFocal = ctx?.status ? toUnifiedItem(ctx.status) : focal;
  const primaryAncestors = Array.isArray(ctx?.ancestors) ? ctx.ancestors.map((a) => toUnifiedItem(a)) : [];

  const group = await findLocalLinkedPostGroup(primaryFocal.id || focal.id).catch(() => []);
  const linkedSummary = {
    ...cleanLinkedIdsSummary(group[0] || {}),
    ...(focal._meta?.linkedIds || {}),
    ...(primaryFocal._meta?.linkedIds || {}),
  };

  const [enrichedFocal] = await enrichUnifiedItemsMetrics([primaryFocal]);
  const finalFocal = enrichedFocal || primaryFocal;
  if (Object.keys(linkedSummary).length > 0) {
    finalFocal._meta = { ...(finalFocal._meta || {}), linkedIds: linkedSummary };
  }

  const ownAccounts = authStore.get().accounts || [];
  const fHandle = String(finalFocal.author?.handle || '').replace(/^@/, '').toLowerCase();
  const fId = String(finalFocal.author?.id || '');
  const isOwnThread = Boolean(group.length > 0 || ownAccounts.some((a) => {
    const ah = String(a.acct || a.handle || '').replace(/^@/, '').toLowerCase();
    return (ah && fHandle && ah === fHandle) || (a.userId && fId && String(a.userId) === fId);
  }));

  const visibleAncestors = primaryAncestors.filter((a) => !isItemHiddenOrModeratedClient(a, hiddenSet, modSet));
  const visibleDescendants = primaryDescendants
    .filter((e) => !isItemHiddenOrModeratedClient(e.item, hiddenSet, modSet))
    .map((e) => {
      if (isOwnThread) {
        e.item._meta = { ...(e.item._meta || {}), onOwnThread: true };
      }
      return e;
    });

  if (finalFocal.metrics) {
    finalFocal.metrics.replies = Math.max(Number(finalFocal.metrics.replies || 0), visibleDescendants.length);
  }
  recordItemMetrics(finalFocal);

  return {
    focal: finalFocal,
    ancestors: visibleAncestors,
    descendants: visibleDescendants,
  };
}

export async function removeFollowerAccount(accountId) {
  const { mastoAuth } = await getClientAdapters();
  if (!mastoAuth) throw new Error('Connect Mastodon first.');
  return removeFollower({
    instanceUrl: mastoAuth.meta.instanceUrl,
    accessToken: mastoAuth.secrets.accessToken,
    accountId,
  });
}

export async function fetchPendingFollowRequests() {
  const { mastoAuth } = await getClientAdapters();
  if (!mastoAuth) return [];
  return getFollowRequests({
    instanceUrl: mastoAuth.meta.instanceUrl,
    accessToken: mastoAuth.secrets.accessToken,
  });
}

export async function respondToFollowRequest(accountId, accept = true) {
  const { mastoAuth } = await getClientAdapters();
  if (!mastoAuth) throw new Error('Connect Mastodon first.');
  return respondFollowRequest({
    instanceUrl: mastoAuth.meta.instanceUrl,
    accessToken: mastoAuth.secrets.accessToken,
    accountId,
    accept: Boolean(accept),
  });
}

export async function searchAccountsAndPosts(query) {
  const { mastoAuth } = await getClientAdapters();
  const origin = mastoAuth?.meta?.instanceUrl || 'https://mastodon.social';
  const token = mastoAuth?.secrets?.accessToken || '';

  const res = await searchFediverse({ instanceUrl: origin, accessToken: token, query, resolve: Boolean(token) });
  let accounts = res.accounts || [];
  if (token && accounts.length) {
    const rels = await getRelationships({ instanceUrl: origin, accessToken: token, accountIds: accounts.map((a) => a.id) }).catch(() => []);
    const byId = new Map(rels.map((r) => [String(r.id), r]));
    accounts = accounts.map((a) => ({ ...a, relationship: byId.get(String(a.id)) || null }));
  }
  const statuses = (res.statuses || []).map((s) => toUnifiedItem(s));
  const hashtags = res.hashtags || [];

  return { accounts, statuses, hashtags };
}

export async function fetchHashtagPosts(rawTag, { limit = 30 } = {}) {
  const cleanTag = String(rawTag || '').replace(/^#/, '').trim();
  if (!cleanTag) return [];
  const { mastoAuth } = await getClientAdapters();
  const origin = mastoAuth?.meta?.instanceUrl || 'https://mastodon.social';
  const token = mastoAuth?.secrets?.accessToken || '';

  const res = await getTimeline({
    instanceUrl: origin,
    accessToken: token,
    stream: 'hashtag',
    hashtag: cleanTag,
    limit,
  }).catch(() => ({ items: [] }));
  const items = (res?.items || []).map((it) => toUnifiedItem(it));
  return deduplicateUnifiedItems(items).sort(
    (a, b) => (Date.parse(b?.date_published || '') || 0) - (Date.parse(a?.date_published || '') || 0)
  );
}

export async function fetchSocialBridgeStatus() {
  const retries = await listLocalRetries().catch(() => []);
  authStore.set({ retryQueue: retries });
  return { retryQueue: retries };
}

export async function runBridgeRetry(retryId) {
  const retries = await listLocalRetries();
  const entry = retries.find((r) => r.id === retryId);
  if (!entry) return { retryQueue: retries };
  await deleteLocalRetry(retryId);
  const next = await listLocalRetries();
  authStore.set({ retryQueue: next });
  return { retryQueue: next };
}

export async function dismissBridgeRetry(retryId) {
  await deleteLocalRetry(retryId);
  const next = await listLocalRetries();
  authStore.set({ retryQueue: next });
  return { retryQueue: next };
}

export const retrySocialBridgeItem = runBridgeRetry;
export const dismissSocialBridgeItem = dismissBridgeRetry;

/**
 * Push up to 3 most recent token-free own social posts to the Sanctuary node
 * so active AI Programs stay aware of what the user has been writing publicly.
 */
export async function syncRecentUserPostsToSanctuary({ preloadedItems = null, freshItems = null } = {}) {
  if (connectionStore.get().mode !== 'online') return { synced: false, count: 0 };
  const accounts = authStore.get().accounts || [];
  const mastoMeta = accounts.find((a) => a.platform === 'fediverse' || a.platform === 'mastodon');
  if (!mastoMeta) return { synced: false, count: 0 };

  let fetched = [];
  let fetchFailed = false;
  if (Array.isArray(preloadedItems)) {
    fetched = preloadedItems;
  } else {
    try {
      fetched = await fetchOwnStatuses(mastoMeta.userId || mastoMeta.acct || mastoMeta.handle, {
        tab: 'posts',
        instanceUrl: mastoMeta.instanceUrl || 'https://mastodon.social',
        acct: mastoMeta.acct || mastoMeta.handle || '',
      });
    } catch {
      fetchFailed = true;
      fetched = [];
    }
  }

  const combined = [...(Array.isArray(freshItems) ? freshItems : []), ...fetched];
  const collected = [];
  const seenTexts = new Set();
  for (const rawItem of combined) {
    if (!rawItem || typeof rawItem !== 'object') continue;
    const item = toUnifiedItem(rawItem);
    if (item._meta?.mastodon?.rebloggedBy || rawItem.reblog) continue;
    const text = String(item.content_text || item.text || '').trim();
    if (!text || seenTexts.has(text)) continue;
    seenTexts.add(text);
    const createdAt = String(item.date_published || item.createdAt || '').trim();
    const parsedTs = Date.parse(createdAt);
    collected.push({
      text,
      created_at: createdAt,
      _ts: Number.isFinite(parsedTs) ? parsedTs : 0,
    });
  }
  collected.sort((a, b) => b._ts - a._ts);
  const recentPosts = collected.slice(0, 3).map(({ text, created_at }) => ({ text, created_at }));

  if (fetchFailed && recentPosts.length === 0) {
    return { synced: false, count: 0 };
  }

  await syncMastodonUserProfileToSanctuary({
    username: mastoMeta.handle || '',
    acct: mastoMeta.acct || mastoMeta.handle || '',
    display_name: mastoMeta.displayName || mastoMeta.handle || '',
    note_text: mastoMeta.noteText || '',
    note: mastoMeta.note || '',
    fields: Array.isArray(mastoMeta.fields) ? mastoMeta.fields : [],
    recent_posts: recentPosts,
  });
  return { synced: true, count: recentPosts.length };
}

/**
 * Subscribe to real-time Mastodon /api/v1/streaming updates via direct Mastodon WebSocket.
 */
export function subscribeLiveSocialUpdates({ onUpdate, onDelete, onNotification: _onNotification } = {}) {
  let ws = null;
  let closed = false;
  void (async () => {
    const mastoAuth = await getAuthenticatedAccount('fediverse');
    if (closed || !mastoAuth || typeof globalThis.WebSocket !== 'function') return;
    try {
      const u = new URL(mastoAuth.meta.instanceUrl);
      const wsProto = u.protocol === 'https:' ? 'wss:' : 'ws:';
      const streamUrl = `${wsProto}//${u.host}/api/v1/streaming?stream=user&access_token=${encodeURIComponent(mastoAuth.secrets.accessToken)}`;
      ws = new globalThis.WebSocket(streamUrl);
      ws.onmessage = (ev) => {
        try {
          const msg = JSON.parse(ev.data || '{}');
          if ((msg.event === 'update' || msg.event === 'status.update') && msg.payload) {
            const payload = typeof msg.payload === 'string' ? JSON.parse(msg.payload) : msg.payload;
            // Lightweight raw normalization via dynamic import fallback
            if (payload?.id) onUpdate?.(toUnifiedItem({ network: 'fediverse', instanceUrl: mastoAuth.meta.instanceUrl, ...payload, id: String(payload.id), contentHtml: payload.content || '', createdAt: payload.created_at || '', author: payload.account || {} }));
          } else if (msg.event === 'delete' && msg.payload) {
            onDelete?.(`mastodon:${msg.payload}`);
          }
        } catch {
          // ignore parse errors
        }
      };
    } catch {
      // ignore offline WS failures
    }
  })();

  return () => {
    closed = true;
    ws?.close?.();
  };
}

/**
 * Score feed items semantically against concept anchors using the Sanctuary node CPU embedding bridge.
 * Returns {} immediately when the Sanctuary node is offline/dormant.
 */
export async function fetchSemanticFeedScores({
  items = [],
  boostConcepts = [],
  dampenConcepts = [],
  positiveExamples = [],
  negativeExamples = [],
  archivedTaste = null,
  evictedPositive = [],
  evictedNegative = [],
  includeAxes = false,
  timeoutMs = 4000,
} = {}) {
  const boost = Array.isArray(boostConcepts) ? boostConcepts : [];
  const dampen = Array.isArray(dampenConcepts) ? dampenConcepts : [];
  const posEx = Array.isArray(positiveExamples) ? positiveExamples.slice(0, 40) : [];
  const negEx = Array.isArray(negativeExamples) ? negativeExamples.slice(0, 25) : [];
  const evictPos = Array.isArray(evictedPositive) ? evictedPositive.slice(0, 40) : [];
  const evictNeg = Array.isArray(evictedNegative) ? evictedNegative.slice(0, 40) : [];
  const archPayload = archivedTaste && typeof archivedTaste === 'object'
    ? {
        modelId: String(archivedTaste.modelId || ''),
        posVector: Array.isArray(archivedTaste.posVector) ? archivedTaste.posVector : null,
        posWeightSum: Number(archivedTaste.posWeightSum || 0),
        negVector: Array.isArray(archivedTaste.negVector) ? archivedTaste.negVector : null,
        negWeightSum: Number(archivedTaste.negWeightSum || 0),
      }
    : null;
  const hasArchivedVecs = Boolean(archPayload && (archPayload.posVector?.length || archPayload.negVector?.length));
  if (
    (!includeAxes && boost.length === 0 && dampen.length === 0 && posEx.length === 0 && negEx.length === 0 && evictPos.length === 0 && evictNeg.length === 0 && !hasArchivedVecs) ||
    !Array.isArray(items) ||
    (items.length === 0 && evictPos.length === 0 && evictNeg.length === 0)
  ) {
    return { scores: {}, axisScores: {}, tasteScores: {}, archivedTaste: null, modelId: '' };
  }
  const payloadItems = items
    .filter((it) => it && it.id && (it.content_text || it.text || it._meta?.linkCard?.title || it._meta?.quotePost?.text))
    .slice(0, 120)
    .map((it) => ({
      id: String(it.id),
      text: [
        it.content_text || it.text || '',
        it._meta?.mastodon?.spoilerText || it.spoilerText || '',
        it._meta?.linkCard?.title || '',
        it._meta?.linkCard?.description || '',
        it._meta?.quotePost?.text || '',
        ...(Array.isArray(it.attachments) ? it.attachments.map((a) => a?.alt_text || '').filter(Boolean) : []),
      ]
        .filter(Boolean)
        .join(' ')
        .slice(0, 600),
    }));
  if (payloadItems.length === 0 && evictPos.length === 0 && evictNeg.length === 0) {
    return { scores: {}, axisScores: {}, tasteScores: {}, archivedTaste: null, modelId: '' };
  }
  const res = await requestSocialBridge(
    '/feed/semantic-score',
    {
      items: payloadItems,
      boostConcepts: boost,
      dampenConcepts: dampen,
      positiveExamples: posEx,
      negativeExamples: negEx,
      archivedTaste: archPayload,
      evictedPositive: evictPos,
      evictedNegative: evictNeg,
      includeAxes: Boolean(includeAxes),
    },
    { timeoutMs }
  );
  if (!res?.available) {
    return { scores: {}, axisScores: {}, tasteScores: {}, archivedTaste: null, modelId: '' };
  }
  return {
    scores: typeof res.scores === 'object' && res.scores ? res.scores : {},
    axisScores: typeof res.axisScores === 'object' && res.axisScores ? res.axisScores : {},
    tasteScores: typeof res.tasteScores === 'object' && res.tasteScores ? res.tasteScores : {},
    archivedTaste: res.archivedTaste && typeof res.archivedTaste === 'object' ? res.archivedTaste : null,
    modelId: String(res.modelId || ''),
  };
}

const postTranslationCache = new Map();

export function clearTranslationCacheForTests() {
  postTranslationCache.clear();
}

async function fetchDirectWebTranslation(text, sourceLang = 'auto', targetLang = 'en') {
  const cleanText = String(text || '').trim();
  if (!cleanText) return { text: '', detectedSourceLanguage: '' };
  const qs = new URLSearchParams({
    client: 'gtx',
    sl: sourceLang || 'auto',
    tl: targetLang || 'en',
    dt: 't',
    q: cleanText,
  });
  const data = await fetchWrapper(`https://translate.googleapis.com/translate_a/single?${qs.toString()}`, {
    timeoutMs: 7000,
  });
  if (!Array.isArray(data) || !Array.isArray(data[0])) {
    throw new Error('Translation response unavailable');
  }
  const translated = data[0].map((seg) => (Array.isArray(seg) ? String(seg[0] || '') : '')).join('').trim();
  if (!translated) {
    throw new Error('Empty translation returned');
  }
  const detected = String(typeof data[2] === 'string' ? data[2] : (sourceLang !== 'auto' ? sourceLang : '')).trim().toLowerCase();
  return { text: translated, detectedSourceLanguage: detected };
}

/**
 * Translate a non-English UnifiedItem via Mastodon native /translate, local Sanctuary LLM bridge, or HTTPS web translate.
 */
export async function translateUnifiedPost(rawPost, { targetLang = 'en', sourceLang = 'auto' } = {}) {
  const unified = toUnifiedItem(rawPost);
  const cleanTarget = String(targetLang || 'en').trim().toLowerCase() || 'en';
  const cleanSource = String(sourceLang || unified.language || 'auto').trim().toLowerCase() || 'auto';
  const text = String(unified.content_text || '').trim();
  const mMeta = unified._meta?.mastodon || {};
  const spoilerText = String(mMeta.spoilerText || '').trim();
  const statusId = String(mMeta.statusId || '').trim();
  const instanceUrl = String(mMeta.instanceUrl || 'https://mastodon.social').trim();
  const cacheKey = `${unified.id || text.slice(0, 120)}::${cleanTarget}`;

  if (postTranslationCache.has(cacheKey)) {
    return postTranslationCache.get(cacheKey);
  }
  if (!text && !spoilerText && !statusId) {
    throw new Error('No translatable text on post');
  }

  if (unified.protocol === 'mastodon' && statusId) {
    try {
      const fediAuth = await getAuthenticatedAccount('fediverse');
      const authOrigin = fediAuth?.meta?.instanceUrl ? normalizeInstanceUrl(fediAuth.meta.instanceUrl) : '';
      const targetOrigin = normalizeInstanceUrl(instanceUrl);
      const token = authOrigin && authOrigin === targetOrigin ? (fediAuth?.secrets?.accessToken || '') : '';
      const nativeRes = await translateMastodonStatus({
        instanceUrl: targetOrigin,
        accessToken: token,
        statusId,
        lang: cleanTarget,
      });
      if (nativeRes?.text || nativeRes?.html) {
        postTranslationCache.set(cacheKey, nativeRes);
        return nativeRes;
      }
    } catch {
      // Fall through to local LLM bridge or stateless web translate
    }
  }

  const bridgeRes = await requestSocialBridge('/translate', {
    text,
    spoilerText,
    sourceLang: cleanSource,
    targetLang: cleanTarget,
  });
  if (bridgeRes?.text) {
    const result = {
      ...bridgeRes,
      html: sanitizeFediverseHtmlToString(plainTextToHtml(bridgeRes.text), []),
    };
    postTranslationCache.set(cacheKey, result);
    return result;
  }

  const mainRes = text
    ? await fetchDirectWebTranslation(text, cleanSource, cleanTarget)
    : { text: '', detectedSourceLanguage: cleanSource !== 'auto' ? cleanSource : '' };
  let translatedSpoiler = '';
  let detectedLang = mainRes.detectedSourceLanguage;
  if (spoilerText) {
    const spRes = await fetchDirectWebTranslation(spoilerText, detectedLang || cleanSource, cleanTarget).catch(() => null);
    if (spRes?.text) {
      translatedSpoiler = spRes.text;
      if (!detectedLang && spRes.detectedSourceLanguage) {
        detectedLang = spRes.detectedSourceLanguage;
      }
    }
  }

  const result = {
    text: mainRes.text,
    html: sanitizeFediverseHtmlToString(plainTextToHtml(mainRes.text), []),
    spoilerText: translatedSpoiler,
    detectedSourceLanguage: detectedLang,
    provider: 'Web Translate',
  };
  postTranslationCache.set(cacheKey, result);
  return result;
}
