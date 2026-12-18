import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

import { installMockDom } from '#mocks/mockDom.js';
import { detectPostLanguageInfo } from '#fediverse/core/postLanguage.js';
import {
  applyKeywordFilters,
  canonicalizeActorHandle,
  canonicalizeUrlForDedupe,
  deduplicateAppendItems,
  deduplicateUnifiedItems,
  resolveContextualStreamItems,
  toUnifiedItem,
} from '#fediverse/core/schema/unifiedItem.js';
import {
  addKeywordFilter,
  clearTranslationCacheForTests,
  deleteUnified,
  editUnified,
  enrichUnifiedItemsMetrics,
  fetchAuthorWithRelationship,
  fetchFollowConnections,
  fetchModerationAccounts,
  fetchOwnStatuses,
  fetchPostThread,
  fetchUnifiedNotifications,
  hideReplyUnified,
  likeUnified,
  normalizeAccountRecord,
  pinUnified,
  publishUnified,
  removeFollowerAccount,
  removeModeratedAccount,
  replyUnified,
  repostUnified,
  resetModerationCacheForTests,
  runBridgeRetry,
  searchAccountsAndPosts,
  toggleBlockAuthor,
  translateUnifiedPost,
} from '#fediverse/queries/socialClient.js';
import { cleanMastodonMediaUrl, getLemmyLocalPosts, normalizeMastodonStatus, renderProfileLinksAndFields } from '#fediverse/queries/fediverse.js';
import { createAppShell } from '#shell/app/_layout.js';
import { mountActivityScreen } from '#fediverse/app/activity.js';
import { mountComposeModal, publishOrganicPost } from '#fediverse/app/composeModal.js';
import { mountFeedScreen } from '#fediverse/app/feed.js';
import { renderPostThreadView } from '#fediverse/app/postThread.js';
import { mountProfileScreen, openEditMastodonProfileModal, openEditPostDialog } from '#fediverse/app/profile.js';
import { composeStore, prefillFromUserBubble, resetCompose } from '#fediverse/state/composeStore.js';
import { mountSearchScreen } from '#fediverse/app/search.js';
import { openAuthorSheetModal } from '#fediverse/components/AuthorSheetModal.js';
import { createPostCard, getPostActionCapabilities, resolvePostBadgeProtocols, syncPostCardReactions } from '#fediverse/components/PostCard.js';
import { openFeedTuningModal } from '#fediverse/components/FeedTuningModal.js';
import { openFollowGraphModal } from '#fediverse/components/FollowGraphModal.js';
import { openSettingsModal } from '#shell/components/SettingsModal.js';
import { openUserModal } from '#shell/components/UserModal.js';
import { createLoadingState, updateLoadingStateLabel } from '#shell/components/ui/index.js';
import {
  DEFAULT_FEED_TUNING,
  extractLearnedTasteTopics,
  getCanonicalBoosterKey,
  isDefaultFeedTuning,
  normalizeFeedTuning,
  rankFeedItems,
  scoreConversationVelocity,
  scorePersonalTasteLexical,
  spreadConsecutiveAuthors,
} from '#fediverse/core/feedRanker.js';
import {
  DEFAULT_SANCTUARY_CHANNELS,
  DEFAULT_SANCTUARY_INSTANCES,
  clearHarvesterCacheForTests,
  conceptToHashtag,
  fetchDiscoveryInstanceTimeline,
  harvestSanctuaryFeed,
} from '#fediverse/queries/feedHarvester.js';
import { clearLinkPreviewCacheForTests, extractFirstHttpsUrl, parseVideoEmbedInfo } from '#shell/queries/linkPreview.js';
import {
  activityStore,
  groupActivityNotifications,
  refreshActivityNotifications,
  resetActivityStoreForTests,
} from '#fediverse/state/activityStore.js';
import { authStore, getAuthenticatedAccount, resetAuthStoreForTests, upsertSocialAccount } from '#fediverse/state/authStore.js';
import { connectionStore, resetConnectionStoreForTests } from '#sanctuary/state/connection.js';
import {
  appendStreamItems,
  buildFollowingStyleAnchors,
  clearLearnedTasteMemory,
  feedStore,
  hydrateCachedModeration,
  hydrateFeedTuning,
  persistStreamCache,
  reconcileEnrichedStreamItems,
  recordAuthorInteraction,
  recordBehavioralSignal,
  resetFeedStoreForTests,
  setFilterRules,
  setStreamItems,
  setTasteScores,
  updateFeedTuning,
} from '#fediverse/state/feedStore.js';
import {
  enqueueLocalRetry,
  resetMemoryStorageForTests,
  findLocalLinkedPostGroup,
  saveLocalLinkedPost,
  saveLocalModeratedAccounts,
} from '#shell/storage/nativeStore.js';

test('UnifiedItem normalizes protocols, deduplicates mirrors, and applies keyword filters', () => {
  assert.equal(canonicalizeActorHandle('@Alice@Mastodon.Social', 'mastodon'), 'mastodon:alice@mastodon.social');

  const ts = '2026-11-18T12:00:00.000Z';
  const mastoA = toUnifiedItem({
    network: 'fediverse',
    id: 'm1',
    instanceUrl: 'https://mastodon.social',
    url: 'https://mastodon.social/@alice/m1',
    uri: 'https://mastodon.social/users/alice/statuses/m1',
    contentHtml: '<p>Crossposted note from bridge</p>',
    text: 'Crossposted note from bridge',
    createdAt: ts,
    author: { id: '99', acct: 'alice@mastodon.social', displayName: 'Alice' },
  });
  const mastoB = toUnifiedItem({
    network: 'fediverse',
    id: 'm1_dup',
    instanceUrl: 'https://hachyderm.io',
    url: 'https://mastodon.social/@alice/m1',
    uri: 'https://mastodon.social/users/alice/statuses/m1',
    contentHtml: '<p>Crossposted note from bridge</p>',
    text: 'Crossposted note from bridge',
    createdAt: ts,
    author: { id: '99', acct: 'alice@mastodon.social', displayName: 'Alice' },
    metrics: { replies: 1, reposts: 2, likes: 3 },
  });

  const deduped = deduplicateUnifiedItems([mastoA, mastoB]);
  assert.equal(deduped.length, 1);
  assert.equal(deduped[0].protocol, 'mastodon');

  const filtered = applyKeywordFilters(
    [
      toUnifiedItem({ network: 'fediverse', id: 'p1', text: 'Spoiler movie ending', createdAt: ts, author: { acct: 'a' } }),
      toUnifiedItem({ network: 'fediverse', id: 'p2', text: 'Muted crypto spam link', createdAt: ts, author: { acct: 'b' } }),
      toUnifiedItem({ network: 'fediverse', id: 'p3', text: 'Morning coffee', createdAt: ts, author: { acct: 'c' } }),
    ],
    [
      { id: 'f1', title: 'Movie Spoilers', phrase: 'spoiler', filter_action: 'warn' },
      { id: 'f2', title: 'Crypto Spam', phrase: 'crypto', filter_action: 'hide' },
    ]
  );
  assert.equal(filtered.length, 2);
  assert.equal(filtered[0]._meta.mastodon.spoilerText, 'Movie Spoilers');
  assert.equal(filtered[1].content_text, 'Morning coffee');
});

test('publishUnified publishes to Mastodon, saves linkedIds, deletes, replies, edits, pins, and fetches notifications', async () => {
  const calls = [];
  const prevFetch = globalThis.fetch;
  let mastoCounter = 100;

  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    const method = (init.method || 'GET').toUpperCase();
    calls.push({ url: u, method, body: init.body });

    if (u.endsWith('/api/v1/statuses') && method === 'POST') {
      mastoCounter += 1;
      const id = String(mastoCounter);
      return new Response(
        JSON.stringify({
          id,
          uri: `https://mastodon.social/users/alice/statuses/${id}`,
          url: `https://mastodon.social/@alice/${id}`,
          content: `<p>${JSON.parse(init.body).status}</p>`,
          created_at: new Date().toISOString(),
          account: { id: 'u1', username: 'alice', acct: 'alice@mastodon.social', display_name: 'Alice' },
          media_attachments: [],
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }

    if (u.includes('/api/v1/statuses/') && method === 'DELETE') {
      return new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } });
    }

    if (u.includes('/api/v1/statuses/') && method === 'PUT') {
      const id = u.split('/').pop();
      return new Response(
        JSON.stringify({
          id,
          content: `<p>${JSON.parse(init.body).status}</p>`,
          created_at: new Date().toISOString(),
          account: { id: 'u1', username: 'alice', acct: 'alice@mastodon.social' },
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }

    if (u.includes('/pin')) {
      return new Response(
        JSON.stringify({ id: '102', pinned: true, content: '<p>Pinned</p>', account: { id: 'u1', acct: 'alice@mastodon.social' } }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }

    if (u.includes('/api/v1/notifications')) {
      return new Response(
        JSON.stringify([
          {
            id: 'mn1',
            type: 'mention',
            created_at: '2026-11-18T11:00:00.000Z',
            account: { id: 'u2', acct: 'alice@hachyderm.io', display_name: 'Alice Hachy' },
            status: { id: 's2', content: '<p>Hello federated world</p>', created_at: '2026-11-18T11:00:00.000Z', account: { id: 'u2', acct: 'alice@hachyderm.io' } },
          },
        ]),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }

    return new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } });
  };

  try {
    resetMemoryStorageForTests();
    resetAuthStoreForTests();

    await upsertSocialAccount(
      { id: 'fediverse:alice@mastodon.social', platform: 'fediverse', instanceUrl: 'https://mastodon.social', handle: 'alice', acct: 'alice@mastodon.social', userId: 'u1' },
      { accessToken: 'm_tok' }
    );

    // 1. Publish long post to Mastodon and save linkedIds
    const longDraft = `${'mastodon '.repeat(42)}ending`;
    const pubRes = await publishUnified({ text: longDraft });
    assert.equal(pubRes.items.length, 1);
    assert.ok(pubRes.linkedIds.mastodonStatusId);

    // 2. Delete hits Mastodon
    calls.length = 0;
    const delRes = await deleteUnified(pubRes.items[0]);
    assert.equal(delRes.deleted, true);
    assert.ok(calls.some((c) => c.method === 'DELETE' && c.url.includes('/api/v1/statuses/')));

    // 3. Publish another post, reply, edit & pin on Mastodon
    const pub2 = await publishUnified({ text: 'Resilient publish test' });
    assert.equal(pub2.items.length, 1);

    calls.length = 0;
    const mastoReply = await replyUnified({
      targetItem: pub2.items[0],
      text: 'Reply on Mastodon',
    });
    assert.equal(mastoReply.protocol, 'mastodon');
    assert.ok(calls.some((c) => c.url.endsWith('/api/v1/statuses') && c.method === 'POST'));

    const edited = await editUnified(pub2.items[0].id, 'Edited post');
    assert.equal(edited.content_text, 'Edited post');
    const pinned = await pinUnified(pub2.items[0], false);
    assert.equal(pinned._meta.mastodon.pinned, true);

    // 4. Unified notifications load Mastodon items
    calls.length = 0;
    const notifs = await fetchUnifiedNotifications();
    assert.equal(notifs.items.length, 1);
    assert.equal(notifs.items[0].content_text, 'Hello federated world');
  } finally {
    globalThis.fetch = prevFetch;
  }
});

test('Profile screen edits credentials and SettingsModal Moderation manages keyword filters', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  const requests = [];

  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    const method = (init.method || 'GET').toUpperCase();
    requests.push({ url: u, method, body: init.body });

    if (u.includes('/api/v1/accounts/verify_credentials')) {
      return new Response(
        JSON.stringify({
          id: 'u1',
          username: 'alice',
          acct: 'alice@mastodon.social',
          display_name: 'Alice',
          note: '<p>Don&#39;t you ever give up.</p>',
          url: 'https://mastodon.social/@alice',
          avatar: 'https://mastodon.social/a.png',
          header: 'https://mastodon.social/h.png',
          fields: [{ name: 'Institute coop', value: 'https://institute.coop/', verified_at: '2026-11-18T00:00:00Z' }],
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }

    if (u.includes('/api/v1/accounts/update_credentials') && method === 'PATCH') {
      return new Response(
        JSON.stringify({
          id: 'u1',
          username: 'alice',
          acct: 'alice@mastodon.social',
          display_name: 'Alice Updated',
          note: '<p>Updated bio</p>',
          url: 'https://mastodon.social/@alice',
          avatar: 'https://mastodon.social/a.png',
          header: 'https://mastodon.social/h.png',
          bot: true,
          indexable: false,
          hide_collections: true,
          source: {
            privacy: 'unlisted',
            sensitive: true,
            language: 'fr',
            attribution_domains: ['institute.coop'],
          },
          fields: [{ name: 'Site', value: 'https://example.org', verified_at: '2026-11-18T00:00:00Z' }],
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }

    if (u.includes('/api/v1/accounts/u1/statuses')) {
      return new Response(
        JSON.stringify([
          {
            id: 'p_own_1',
            content: '<p>My Mastodon Post</p>',
            created_at: '2026-11-18T10:00:00.000Z',
            account: { id: 'u1', username: 'alice', acct: 'alice@mastodon.social', display_name: 'Alice Updated' },
          },
        ]),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }

    if (u.includes('/api/v1/mutes')) {
      return new Response(
        JSON.stringify([{ id: 'm1', username: 'noisy', acct: 'noisy@mastodon.social', display_name: 'Noisy Masto' }]),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }

    if (u.includes('/api/v1/blocks')) {
      return new Response(
        JSON.stringify([{ id: 'b1', username: 'blocked', acct: 'blocked@mastodon.social', display_name: 'Blocked Masto' }]),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }

    if (u.includes('/api/v1/accounts/b1/unblock') && method === 'POST') {
      return new Response(JSON.stringify({ id: 'b1', blocking: false }), { status: 200, headers: { 'content-type': 'application/json' } });
    }

    if (u.includes('/api/v2/filters/') && method === 'DELETE') {
      return new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } });
    }

    if (u.includes('/api/v2/filters') && method === 'POST') {
      return new Response(
        JSON.stringify({ id: 'flt_9', title: 'spoiler', context: ['home', 'public'], filter_action: 'hide', keywords: [{ keyword: 'spoiler' }] }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }

    if (u.includes('/api/v2/filters')) {
      return new Response(
        JSON.stringify([
          { id: 'flt_1', title: 'noise', filter_action: 'hide', keywords: [{ keyword: 'noise' }] },
          { id: 'flt_2', title: 'politics', filter_action: 'warn', keywords: [{ keyword: 'politics' }] },
        ]),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }

    return new Response('[]', { status: 200, headers: { 'content-type': 'application/json' } });
  };

  try {
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    await upsertSocialAccount(
      {
        id: 'fediverse:alice@mastodon.social',
        platform: 'fediverse',
        instanceUrl: 'https://mastodon.social',
        handle: 'alice',
        acct: 'alice@mastodon.social',
        displayName: 'Alice',
        userId: 'u1',
      },
      { accessToken: 'tok_u1' }
    );

    const doc = dom.document;
    const host = doc.createElement('div');
    doc.body.appendChild(host);
    const profCtrl = mountProfileScreen(host, {});
    await new Promise((r) => setTimeout(r, 30));

    assert.ok(host.textContent.includes('Alice'));
    assert.ok(host.textContent.includes("Don't you ever give up."));
    assert.equal(host.textContent.includes('&#39;'), false);
    const fieldLink = host.querySelector('.profile-links-row .profile-link-chip');
    assert.ok(fieldLink);
    assert.equal(fieldLink.getAttribute('href'), 'https://institute.coop/');
    assert.equal(fieldLink.getAttribute('target'), '_blank');
    assert.equal(fieldLink.getAttribute('rel'), 'noopener noreferrer');
    assert.ok(host.querySelector('.profile-verified-check'));
    assert.ok(host.textContent.includes('My Mastodon Post'));

    const editModal = openEditMastodonProfileModal({ accountMeta: authStore.get().accounts[0] });
    const editTabs = Array.from(editModal.dialog.querySelectorAll('[data-profile-edit-tab]')).map((b) => b.textContent);
    assert.deepEqual(editTabs, ['Profile & Media', 'Privacy & Posting']);
    assert.ok(editModal.dialog.querySelector('.profile-edit-banner-wrap'));
    assert.ok(editModal.dialog.querySelector('.profile-edit-avatar-preview'));

    const nameIn = editModal.dialog.querySelector('#edit-masto-display-name');
    nameIn.value = 'Alice Updated';
    const attrIn = editModal.dialog.querySelector('#edit-masto-attribution-domains');
    attrIn.value = 'institute.coop';
    const langSel = editModal.dialog.querySelector('#edit-masto-language');
    langSel.value = 'fr';
    const botChk = editModal.dialog.querySelector('#edit-masto-bot');
    botChk.checked = true;
    const hideCollChk = editModal.dialog.querySelector('#edit-masto-hide-collections');
    hideCollChk.checked = true;
    const sensChk = editModal.dialog.querySelector('#edit-masto-sensitive');
    sensChk.checked = true;

    editModal.dialog.querySelector('form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    await new Promise((r) => setTimeout(r, 30));

    const patchReq = requests.find((r) => r.method === 'PATCH' && r.url.includes('/api/v1/accounts/update_credentials'));
    assert.ok(patchReq);
    assert.equal(patchReq.body.get('bot'), 'true');
    assert.equal(patchReq.body.get('hide_collections'), 'true');
    assert.equal(patchReq.body.get('source[sensitive]'), 'true');
    assert.equal(patchReq.body.get('source[language]'), 'fr');
    assert.equal(patchReq.body.get('attribution_domains[]'), 'institute.coop');
    assert.equal(authStore.get().accounts[0].displayName, 'Alice Updated');
    assert.equal(authStore.get().accounts[0].bot, true);
    assert.equal(authStore.get().accounts[0].hideCollections, true);

    const settingsModal = openSettingsModal({ initialTab: 'accounts' });
    await new Promise((r) => setTimeout(r, 40));

    assert.ok(settingsModal.dialog.querySelector('.settings-accounts-host'));
    assert.ok(settingsModal.dialog.querySelector('[data-protocol="fediverse"]'));
    assert.ok(settingsModal.dialog.querySelector('[data-protocol="matrix"]'));
    assert.ok(settingsModal.dialog.textContent.includes('Boundaries'));

    const filterChips = settingsModal.dialog.querySelectorAll('.moderation-filter-chip');
    assert.equal(filterChips.length, 2);
    assert.equal(settingsModal.dialog.querySelector('.moderation-filter-chips .list-entry-row'), null);
    assert.equal(filterChips[0].querySelector('.moderation-filter-chip-label')?.textContent, 'noise');
    assert.equal(filterChips[0].querySelector('.moderation-filter-chip-mode'), null);
    assert.equal(filterChips[1].querySelector('.moderation-filter-chip-mode')?.textContent, 'warn');

    const modRows = settingsModal.dialog.querySelectorAll('.moderation-account-row');
    assert.equal(modRows.length, 2);
    assert.equal(modRows[0].querySelector('.post-protocol-badge'), null);
    assert.equal(modRows[1].querySelector('.post-protocol-badge'), null);
    assert.ok(settingsModal.dialog.textContent.includes('Muted Accounts (1)'));
    assert.ok(settingsModal.dialog.textContent.includes('Blocked Accounts (1)'));
    assert.ok(settingsModal.dialog.textContent.includes('Noisy Masto'));
    assert.ok(settingsModal.dialog.textContent.includes('Blocked Masto'));

    const unblockBtn = Array.from(modRows[1].querySelectorAll('button')).find((b) => b.textContent === 'Unblock');
    assert.ok(unblockBtn);
    unblockBtn.click();
    await new Promise((r) => setTimeout(r, 30));
    const unblockReq = requests.find((r) => r.method === 'POST' && r.url.includes('/api/v1/accounts/b1/unblock'));
    assert.ok(unblockReq);

    const phraseIn = settingsModal.dialog.querySelector('#moderation-filter-phrase');
    assert.ok(phraseIn);
    phraseIn.value = 'spoiler';
    phraseIn.parentNode.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    await new Promise((r) => setTimeout(r, 30));
    assert.ok(requests.some((r) => r.method === 'POST' && r.url.includes('/api/v2/filters')));

    settingsModal.dialog.querySelector('.moderation-filter-chip-remove').click();
    await new Promise((r) => setTimeout(r, 30));
    assert.ok(requests.some((r) => r.method === 'DELETE' && r.url.includes('/api/v2/filters/flt_1')));

    settingsModal.close();
    profCtrl.destroy();
  } finally {
    globalThis.fetch = prevFetch;
    dom.restore();
  }
});

test('AuthorSheetModal renders Mastodon profile, graph actions, and Recent Posts, and Search uses <progress> spinner', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  const requests = [];

  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    const method = (init.method || 'GET').toUpperCase();
    requests.push({ url: u, method, body: init.body });

    if (u.includes('/api/v1/accounts/lookup')) {
      return new Response(
        JSON.stringify({
          id: 'acct_mikey',
          username: 'mrmikeymonster',
          acct: 'mrmikeymonster@mastodon.social',
          display_name: 'michael monster',
          avatar: 'https://mastodon.social/a.png',
          header: 'https://mastodon.social/b.png',
          note: '<p>Creator of indie things</p>',
          followers_count: 412,
          following_count: 88,
          statuses_count: 19,
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }

    if (u.includes('/api/v1/accounts/acct_mikey/statuses')) {
      return new Response(
        JSON.stringify([
          {
            id: 'mikey_p1',
            content: '<p>Latest Mastodon post from Mike</p>',
            created_at: '2026-11-18T11:00:00.000Z',
            account: { id: 'acct_mikey', username: 'mrmikeymonster', acct: 'mrmikeymonster@mastodon.social', display_name: 'michael monster' },
            replies_count: 1,
            reblogs_count: 2,
            favourites_count: 5,
          },
        ]),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }

    if (u.includes('/api/v1/accounts/acct_mikey/follow') && method === 'POST') {
      return new Response(JSON.stringify({ id: 'acct_mikey', following: true, requested: false }), { status: 200, headers: { 'content-type': 'application/json' } });
    }
    if (u.includes('/api/v1/accounts/acct_mikey/mute') && method === 'POST') {
      return new Response(JSON.stringify({ id: 'acct_mikey', muting: true }), { status: 200, headers: { 'content-type': 'application/json' } });
    }
    if (u.includes('/api/v1/accounts/acct_mikey/block') && method === 'POST') {
      return new Response(JSON.stringify({ id: 'acct_mikey', blocking: true }), { status: 200, headers: { 'content-type': 'application/json' } });
    }

    if (u.includes('/api/v1/accounts/acct_mikey')) {
      return new Response(
        JSON.stringify({
          id: 'acct_mikey',
          username: 'mrmikeymonster',
          acct: 'mrmikeymonster@mastodon.social',
          display_name: 'michael monster',
          avatar: 'https://mastodon.social/a.png',
          header: 'https://mastodon.social/b.png',
          note: '<p>Creator of indie things</p>',
          followers_count: 412,
          following_count: 88,
          statuses_count: 19,
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }

    if (u.includes('/api/v1/accounts/relationships')) {
      return new Response(JSON.stringify([{ id: 'acct_mikey', following: false, muting: false, blocking: false }]), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }

    if (u.includes('/api/v2/search')) {
      await new Promise((r) => setTimeout(r, 25));
      return new Response(
        JSON.stringify({
          accounts: [
            {
              id: 'acct_mikey',
              username: 'mrmikeymonster',
              acct: 'mrmikeymonster@mastodon.social',
              display_name: 'michael monster',
              avatar: 'https://mastodon.social/a.png',
            },
          ],
          statuses: [],
          hashtags: [],
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }

    return new Response(JSON.stringify({ accounts: [], statuses: [], hashtags: [] }), {
      status: 200,
      headers: { 'content-type': 'application/json' },
    });
  };

  try {
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    await upsertSocialAccount(
      {
        id: 'fediverse:self@mastodon.social',
        platform: 'fediverse',
        instanceUrl: 'https://mastodon.social',
        handle: 'self',
        acct: 'self@mastodon.social',
        displayName: 'Self',
        userId: 'u_self',
      },
      { accessToken: 'tok_self' }
    );

    const sheet = openAuthorSheetModal({
      author: {
        id: 'acct_mikey',
        name: 'michael monster',
        handle: 'mrmikeymonster@mastodon.social',
        protocol: 'mastodon',
      },
      instanceUrl: 'https://mastodon.social',
    });
    await new Promise((r) => setTimeout(r, 40));

    assert.ok(sheet.dialog.querySelector('.profile-hero-card'));
    assert.ok(sheet.dialog.querySelector('.author-recent-section'));
    assert.equal(sheet.dialog.querySelector('.profile-display-name').textContent, 'michael monster');
    assert.equal(sheet.dialog.querySelector('.profile-hero-names .post-author-handle').textContent, '@mrmikeymonster@mastodon.social');
    const statsRow = sheet.dialog.querySelector('.profile-stats-row');
    assert.ok(statsRow.textContent.includes('19 Posts'));
    assert.ok(statsRow.textContent.includes('88 Following'));
    assert.ok(statsRow.textContent.includes('412 Followers'));
    assert.equal(statsRow.querySelectorAll('.profile-stat-btn').length, 2);
    assert.ok(sheet.dialog.textContent.includes('Creator of indie things'));
    assert.ok(sheet.dialog.textContent.includes('Latest Mastodon post from Mike'));

    const actionButtons = Array.from(sheet.dialog.querySelectorAll('.author-sheet-actions button'));
    assert.deepEqual(actionButtons.map((b) => b.textContent), ['Follow', 'Message', 'Mute', 'Block']);

    actionButtons[0].dispatchEvent(new Event('click', { bubbles: true }));
    await new Promise((r) => setTimeout(r, 25));
    assert.equal(sheet.dialog.querySelectorAll('.author-sheet-actions button')[0].textContent, 'Following');

    sheet.dialog.querySelectorAll('.author-sheet-actions button')[2].dispatchEvent(new Event('click', { bubbles: true }));
    await new Promise((r) => setTimeout(r, 25));
    assert.equal(sheet.dialog.querySelectorAll('.author-sheet-actions button')[2].textContent, 'Unmute');
    assert.ok(sheet.dialog.textContent.includes('Muted'));

    sheet.dialog.querySelectorAll('.author-sheet-actions button')[3].dispatchEvent(new Event('click', { bubbles: true }));
    await new Promise((r) => setTimeout(r, 25));
    assert.equal(sheet.dialog.querySelectorAll('.author-sheet-actions button')[3].textContent, 'Unblock');
    assert.ok(sheet.dialog.textContent.includes('Blocked'));
    sheet.close();

    const doc = dom.document;
    const searchHost = doc.createElement('div');
    doc.body.appendChild(searchHost);
    let pickedAuthor = null;
    const searchCtrl = mountSearchScreen(searchHost, {
      onSelectAuthor: (a) => {
        pickedAuthor = a;
      },
    });
    const searchIn = searchHost.querySelector('#global-search-input');
    searchIn.value = 'mikey';
    searchHost.querySelector('.search-bar-form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));

    const spinner = searchHost.querySelector('.loading-state-card progress.loading-spinner');
    assert.ok(spinner);
    assert.equal(spinner.getAttribute('value'), null);

    await new Promise((r) => setTimeout(r, 45));
    const acctBtn = searchHost.querySelector('.search-account-meta-btn');
    assert.ok(acctBtn);
    acctBtn.dispatchEvent(new Event('click', { bubbles: true }));
    assert.equal(pickedAuthor?.protocol, 'mastodon');
    assert.equal(pickedAuthor?.id, 'acct_mikey');
    searchCtrl.destroy();
  } finally {
    globalThis.fetch = prevFetch;
    dom.restore();
  }
});

test('normalizeAccountRecord harmonizes snake_case backend accounts and Search renders truncated Mastodon rows', async () => {
  const emptyNameAcc = normalizeAccountRecord({
    id: '88',
    username: 'koalicja_las_jest_nasz',
    acct: 'koalicja_las_jest_nasz@mastodon.com.pl',
    display_name: '',
    avatar_url: 'https://mastodon.com.pl/av.png',
    followers_count: 14,
  });
  assert.equal(emptyNameAcc.displayName, 'koalicja_las_jest_nasz');
  assert.equal(emptyNameAcc.avatar, 'https://mastodon.com.pl/av.png');
  assert.equal(emptyNameAcc.followersCount, 14);

  const entityAcc = normalizeAccountRecord({
    id: '89',
    username: 'tylersaunders',
    acct: 'tylersaunders@fosstodon.org',
    display_name: 'Tyler &#39;Dev&#39; Saunders',
    avatar_url: 'https://fosstodon.org/t.png',
  });
  assert.equal(entityAcc.displayName, "Tyler 'Dev' Saunders");
  assert.equal(entityAcc.avatar, 'https://fosstodon.org/t.png');

  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u.includes('/api/v2/search')) {
      return new Response(
        JSON.stringify({
          accounts: [
            {
              id: '88',
              username: 'koalicja_las_jest_nasz',
              acct: 'koalicja_las_jest_nasz@mastodon.com.pl',
              display_name: '',
              avatar: 'https://mastodon.com.pl/av.png',
            },
          ],
          statuses: [],
          hashtags: [],
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (u.includes('/api/v1/accounts/relationships')) {
      return new Response(JSON.stringify([{ id: '88', following: false }]), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    return new Response(JSON.stringify({ actors: [], posts: [] }), {
      status: 200,
      headers: { 'content-type': 'application/json' },
    });
  };

  try {
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    await upsertSocialAccount(
      {
        id: 'fediverse:alice@mastodon.social',
        platform: 'fediverse',
        instanceUrl: 'https://mastodon.social',
        handle: 'alice',
        acct: 'alice@mastodon.social',
        displayName: 'Alice',
        userId: 'u1',
      },
      { accessToken: 'tok_u1' }
    );

    const doc = dom.document;
    const host = doc.createElement('div');
    doc.body.appendChild(host);
    const searchCtrl = mountSearchScreen(host, {});
    const searchIn = host.querySelector('#global-search-input');
    searchIn.value = 'koalicja';
    host.querySelector('.search-bar-form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));

    await new Promise((r) => setTimeout(r, 35));
    const nameEl = host.querySelector('.search-account-name');
    const avatarEl = host.querySelector('.search-account-row .post-avatar');
    const followBtn = host.querySelector('.search-account-follow-btn');
    assert.ok(nameEl);
    assert.equal(nameEl.textContent, 'koalicja_las_jest_nasz');
    assert.equal(avatarEl.getAttribute('src'), 'https://mastodon.com.pl/av.png');
    assert.ok(followBtn);
    assert.equal(followBtn.textContent, 'Follow');
    searchCtrl.destroy();
  } finally {
    globalThis.fetch = prevFetch;
    dom.restore();
  }
});

test('2-tab Profile Editor updates Mastodon profile, renders compact link chips, and opens interactive Following/Followers manager', async () => {
  assert.equal(cleanMastodonMediaUrl('https://mastodon.social/avatars/original/missing.png'), '');
  assert.equal(cleanMastodonMediaUrl('https://mastodon.social/media/avatar.png'), 'https://mastodon.social/media/avatar.png');

  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  let updateCredsCalled = false;
  let removedFollowerId = '';
  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    if (u.includes('/api/v1/accounts/update_credentials')) {
      updateCredsCalled = true;
      return new Response(
        JSON.stringify({
          id: 'u1',
          username: 'davy',
          acct: 'davy',
          display_name: 'Davy Updated',
          note: '<p>Building open bridges</p>',
          avatar: 'https://mastodon.social/avatars/original/missing.png',
          header: 'https://mastodon.social/headers/original/missing.png',
          fields: [
            { name: 'Institute coop', value: '<a href="https://institute.coop/">institute.coop</a>', verified_at: '2026-11-19T00:00:00Z' },
          ],
          followers_count: 12,
          following_count: 4,
          statuses_count: 3,
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (u.includes('/api/v1/accounts/u1/following')) {
      return new Response(
        JSON.stringify([{ id: 'p1', username: 'peer', acct: 'peer@mastodon.social', display_name: 'Peer Dev' }]),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (u.includes('/api/v1/accounts/u1/followers')) {
      return new Response(
        JSON.stringify([{ id: 'f1', username: 'fan', acct: 'fan@mastodon.social', display_name: 'Fan User' }]),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (u.includes('/api/v1/accounts/relationships')) {
      return new Response(JSON.stringify([{ id: 'p1', following: true, followed_by: true }, { id: 'f1', following: false }]), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    if (u.includes('/api/v1/follow_requests')) {
      return new Response(JSON.stringify([]), { status: 200, headers: { 'content-type': 'application/json' } });
    }
    if (u.includes('/api/v1/accounts/f1/remove_from_followers')) {
      removedFollowerId = 'f1';
      return new Response(JSON.stringify({ id: 'f1', followed_by: false }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    return new Response(JSON.stringify([]), { status: 200, headers: { 'content-type': 'application/json' } });
  };

  try {
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    const doc = dom.document;

    // 1. Compact link chip renderer hides raw https:// URL behind label while keeping href and checkmark
    const chipsHost = doc.createElement('div');
    renderProfileLinksAndFields(chipsHost, [
      { name: 'Institute coop', value: 'https://institute.coop/', verified_at: '2026-11-19T00:00:00Z' },
      { name: 'Pronouns', value: 'they/them' },
    ]);
    const chipAnchor = chipsHost.querySelector('.profile-link-chip');
    assert.ok(chipAnchor);
    assert.equal(chipAnchor.getAttribute('href'), 'https://institute.coop/');
    assert.equal(chipAnchor.querySelector('.profile-link-chip-label').textContent, 'Institute coop');
    assert.ok(chipAnchor.querySelector('.profile-verified-check'));
    assert.equal(chipAnchor.textContent.includes('https://'), false);
    assert.ok(chipsHost.querySelector('.profile-meta-chip'));

    // 2. Connect Mastodon, then submit 2-tab Profile Studio modal
    const mastoMeta = await upsertSocialAccount(
      {
        id: 'fediverse:davy@mastodon.social',
        platform: 'fediverse',
        instanceUrl: 'https://mastodon.social',
        handle: 'davy',
        acct: 'davy@mastodon.social',
        displayName: 'Davy',
        fields: [{ name: 'Institute coop', value: 'https://institute.coop/' }],
        followersCount: 12,
        followingCount: 4,
        statusesCount: 3,
        userId: 'u1',
      },
      { accessToken: 'tok_u1' }
    );

    const editModal = openEditMastodonProfileModal({ accountMeta: mastoMeta });
    const tabs = [...editModal.dialog.querySelectorAll('[data-profile-edit-tab]')];
    assert.equal(tabs.length, 2);
    assert.ok(editModal.dialog.querySelector('details.profile-advanced-disclosure'));

    editModal.dialog.querySelector('#edit-masto-display-name').value = 'Davy Updated';
    editModal.dialog.querySelector('#edit-masto-note').value = 'Building open bridges';
    editModal.dialog.querySelector('.profile-edit-form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    await new Promise((r) => setTimeout(r, 40));

    assert.equal(updateCredsCalled, true);
    assert.equal(authStore.get().accounts[0].displayName, 'Davy Updated');

    // 3. Interactive Following/Followers modal & remove follower
    const graphModal = openFollowGraphModal({
      accountId: 'u1',
      acct: 'davy@mastodon.social',
      displayName: 'Davy',
      instanceUrl: 'https://mastodon.social',
      protocol: 'mastodon',
      initialTab: 'following',
      isOwnProfile: true,
    });
    await new Promise((r) => setTimeout(r, 40));
    assert.equal(graphModal.dialog.querySelectorAll('.follow-graph-net-btn').length, 0);
    assert.ok(graphModal.dialog.querySelector('.modal-tab-btn[aria-selected="true"]'));
    assert.equal(graphModal.dialog.querySelector('.search-account-name').textContent, 'Peer Dev');
    assert.ok(graphModal.dialog.querySelector('.follow-mutual-pill'));

    const followerPage = await fetchFollowConnections('u1', { kind: 'followers', instanceUrl: 'https://mastodon.social' });
    assert.equal(followerPage.accounts[0].acct, 'fan@mastodon.social');
    await removeFollowerAccount('f1');
    assert.equal(removedFollowerId, 'f1');
    graphModal.close();
  } finally {
    globalThis.fetch = prevFetch;
    dom.restore();
  }
});

test('Centralized Connections modal lists Mastodon following/followers and Own Profile shows counts', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  const prevLoc = globalThis.location;
  globalThis.location = { origin: 'http://127.0.0.1:5000', protocol: 'http:', hostname: '127.0.0.1', port: '5000' };

  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u.includes('/api/v1/accounts/verify_credentials')) {
      return new Response(
        JSON.stringify({
          id: 'u_masto',
          username: 'davy',
          acct: 'davy',
          display_name: 'Davy Rhodes',
          followers_count: 2,
          following_count: 3,
          statuses_count: 5,
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (u.includes('/api/v1/accounts/u_masto/statuses')) {
      return new Response(JSON.stringify([]), { status: 200, headers: { 'content-type': 'application/json' } });
    }
    if (u.includes('/api/v1/accounts/u_masto/following')) {
      return new Response(
        JSON.stringify([
          { id: 'm1', acct: 'peer@mastodon.social', username: 'peer', display_name: 'Mastodon Peer', avatar: '' },
          { id: 'm2', acct: 'cam@hachyderm.io', username: 'cam', display_name: 'Cam Hachy', avatar: '' },
        ]),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (u.includes('/api/v1/accounts/u_masto/followers')) {
      return new Response(
        JSON.stringify([
          { id: 'm_fan', acct: 'fan@mastodon.social', username: 'fan', display_name: 'Masto Fan', avatar: '' },
        ]),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (u.includes('/api/v1/accounts/relationships')) {
      return new Response(
        JSON.stringify([
          { id: 'm1', following: true, followed_by: false },
          { id: 'm2', following: true, followed_by: false },
          { id: 'm_fan', following: false, followed_by: true },
        ]),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (u.includes('/api/v1/follow_requests')) {
      return new Response(JSON.stringify([]), { status: 200, headers: { 'content-type': 'application/json' } });
    }
    return new Response(JSON.stringify({}), { status: 404 });
  };

  let profileCtrl = null;
  let graphModal = null;
  try {
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    await upsertSocialAccount(
      {
        id: 'fediverse:davy@mastodon.social',
        platform: 'fediverse',
        instanceUrl: 'https://mastodon.social',
        handle: 'davy',
        acct: 'davy@mastodon.social',
        displayName: 'Davy Rhodes',
        userId: 'u_masto',
        followersCount: 1,
        followingCount: 1,
        statusesCount: 5,
      },
      { accessToken: 'm_tok' }
    );

    const host = dom.document.createElement('div');
    dom.document.body.appendChild(host);
    profileCtrl = mountProfileScreen(host, {});
    await new Promise((r) => setTimeout(r, 60));

    const statBtns = Array.from(host.querySelectorAll('.profile-stat-btn'));
    const statTexts = statBtns.map((b) => b.textContent);
    assert.deepEqual(statTexts, ['3 Following', '2 Followers']);
    assert.equal(host.textContent.includes('Bridge Active'), false);

    // Clicking Following stat button opens FollowGraphModal in the document
    statBtns[0].click();
    await new Promise((r) => setTimeout(r, 40));
    const openedFromProfile = dom.document.getElementById('follow-graph-dialog');
    assert.ok(openedFromProfile && openedFromProfile.open === true);
    openedFromProfile.querySelector('.close-modal-btn').click();
    assert.equal(dom.document.getElementById('follow-graph-dialog'), null);

    const userModal = openUserModal();
    await new Promise((r) => setTimeout(r, 20));
    assert.equal(userModal.dialog.textContent.includes('Auto-Active'), false);
    assert.equal(userModal.dialog.textContent.includes('Auto-Bridge'), false);
    assert.equal(userModal.dialog.querySelectorAll('.status-badge.status-online').length, 1);
    userModal.close();

    graphModal = openFollowGraphModal({
      accountId: 'u_masto',
      acct: 'davy@mastodon.social',
      displayName: 'Davy Rhodes',
      instanceUrl: 'https://mastodon.social',
      protocol: 'mastodon',
      initialTab: 'followers',
      isOwnProfile: true,
    });
    await new Promise((r) => setTimeout(r, 60));

    assert.equal(graphModal.dialog.open, true);
    assert.equal(dom.document.getElementById('follow-graph-dialog'), graphModal.dialog);
    assert.equal(graphModal.dialog.querySelector('#follow-graph-title').textContent, 'Connections');
    assert.equal(graphModal.dialog.querySelectorAll('.follow-graph-net-btn').length, 0);
    const tabList = graphModal.dialog.querySelector('[role="tablist"]');
    assert.equal(tabList.getAttribute('focusgroup'), 'tablist nomemory');
    assert.equal(graphModal.dialog.querySelector('#follow-graph-tab-followers').getAttribute('aria-selected'), 'true');
    assert.equal(graphModal.dialog.querySelector('#follow-graph-tab-following').getAttribute('aria-selected'), 'false');

    const followerNames = Array.from(graphModal.dialog.querySelectorAll('.search-account-name')).map((el) => el.textContent);
    assert.deepEqual(followerNames, ['Masto Fan']);
    const followerBadges = Array.from(graphModal.dialog.querySelectorAll('.follow-graph-proto-pill')).map((el) => el.textContent);
    assert.deepEqual(followerBadges, ['Fediverse']);

    graphModal.dialog.querySelector('#follow-graph-tab-following').click();
    await new Promise((r) => setTimeout(r, 60));

    const followingNames = Array.from(graphModal.dialog.querySelectorAll('.search-account-name')).map((el) => el.textContent);
    assert.deepEqual(followingNames, ['Mastodon Peer', 'Cam Hachy']);
    const followingBtns = Array.from(graphModal.dialog.querySelectorAll('.search-account-follow-btn')).map((el) => el.textContent);
    assert.deepEqual(followingBtns, ['Following', 'Following']);
  } finally {
    graphModal?.close();
    profileCtrl?.destroy();
    globalThis.location = prevLoc;
    globalThis.fetch = prevFetch;
    dom.restore();
  }
});

test('renderPostThreadView loads Mastodon ancestors/descendants, nests replies, and supports inline replies', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  const prevLoc = globalThis.location;
  globalThis.location = { origin: 'http://127.0.0.1:5000', protocol: 'http:', hostname: '127.0.0.1', port: '5000' };

  const createdStatuses = [];
  let inlineReplied = false;

  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    const method = (init.method || 'GET').toUpperCase();
    if (u.includes('/api/v1/statuses/focal1/context')) {
      const descendants = [
        {
          id: 'r1',
          in_reply_to_id: 'focal1',
          created_at: '2026-11-19T01:10:00Z',
          content: '<p>First reply to Yaroslava</p>',
          account: { id: 'u_alice', username: 'alice', acct: 'alice@mastodon.social', display_name: 'Alice' },
          replies_count: 1,
          favourites_count: 3,
          reblogs_count: 0,
        },
        {
          id: 'r2',
          in_reply_to_id: 'r1',
          created_at: '2026-11-19T01:12:00Z',
          content: '<p>Nested reply to Alice</p>',
          account: { id: 'u_bob', username: 'bob', acct: 'bob@mastodon.social', display_name: 'Bob' },
          replies_count: 0,
          favourites_count: 1,
          reblogs_count: 0,
        },
      ];
      if (inlineReplied) {
        descendants.push({
          id: 'r_inline',
          in_reply_to_id: 'focal1',
          created_at: '2026-11-19T01:20:00Z',
          content: '<p>Inline reply from thread view</p>',
          account: { id: 'u_me', username: 'me', acct: 'me@mastodon.social', display_name: 'Me' },
          replies_count: 0,
          favourites_count: 0,
          reblogs_count: 0,
        });
      }
      return new Response(
        JSON.stringify({
          ancestors: [
            {
              id: 'root1',
              created_at: '2026-11-19T01:00:00Z',
              content: '<p>Original thread starter</p>',
              account: { id: 'u_root', username: 'root', acct: 'root@mastodon.social', display_name: 'Root Author' },
            },
          ],
          descendants,
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (u.includes('/api/v1/statuses/focal1') && method === 'GET') {
      return new Response(
        JSON.stringify({
          id: 'focal1',
          in_reply_to_id: 'root1',
          created_at: '2026-11-19T01:05:00Z',
          content: '<p>Morning in Kyiv.</p>',
          account: { id: 'u_yaro', username: 'strategywoman', acct: 'strategywoman@mastodon.social', display_name: 'Yaroslava' },
          replies_count: 2,
          favourites_count: 152,
          reblogs_count: 0,
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (u.endsWith('/api/v1/statuses') && method === 'POST') {
      const parsed = JSON.parse(init.body || '{}');
      createdStatuses.push(parsed);
      return new Response(
        JSON.stringify({
          id: `new_${createdStatuses.length}`,
          in_reply_to_id: parsed.in_reply_to_id,
          created_at: '2026-11-19T01:20:00Z',
          content: `<p>${parsed.status}</p>`,
          account: { id: 'u_me', username: 'me', acct: 'me@mastodon.social', display_name: 'Me' },
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    return new Response(JSON.stringify({}), { status: 404 });
  };

  let threadCtrl = null;
  try {
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    resetCompose();
    await upsertSocialAccount(
      {
        id: 'fediverse:me@mastodon.social',
        platform: 'fediverse',
        instanceUrl: 'https://mastodon.social',
        handle: 'me',
        acct: 'me@mastodon.social',
        displayName: 'Me',
        userId: 'u_me',
      },
      { accessToken: 'm_tok' }
    );

    const host = dom.document.createElement('div');
    dom.document.body.appendChild(host);
    threadCtrl = renderPostThreadView(host, {
      post: {
        id: 'mastodon:focal1',
        protocol: 'mastodon',
        content_text: 'Morning in Kyiv.',
        author: { id: 'u_yaro', name: 'Yaroslava', handle: 'strategywoman@mastodon.social' },
        _meta: { mastodon: { statusId: 'focal1', instanceUrl: 'https://mastodon.social' } },
      },
    });

    await new Promise((r) => setTimeout(r, 60));

    assert.ok(host.querySelector('.thread-ancestors .post-card'));
    assert.ok(host.textContent.includes('Original thread starter'));
    assert.equal(host.querySelector('.thread-replies-heading').textContent, 'Replies (2)');

    const nestedCard = host.querySelector('.thread-reply-item[data-depth="1"] .post-card');
    assert.ok(nestedCard);
    assert.ok(nestedCard.textContent.includes('Nested reply to Alice'));

    // Clicking Reply on a nested reply prefills composeStore and targets r2
    const nestedReplyBtn = nestedCard.querySelector('button[title="Reply"]');
    assert.ok(nestedReplyBtn);
    nestedReplyBtn.click();
    const cs = composeStore.get();
    assert.equal(cs.isOpen, true);
    assert.equal(cs.text, '@bob@mastodon.social ');
    assert.equal(cs.replyTo.id, 'mastodon:r2');

    await publishOrganicPost({ text: 'Replying to Bob inside thread', replyTo: cs.replyTo });
    assert.equal(createdStatuses.length, 1);
    assert.equal(createdStatuses[0].in_reply_to_id, 'r2');

    // Submitting inline reply form sends reply to focal post and renders immediately
    resetCompose();
    const inlineIn = host.querySelector('.thread-inline-reply-form .inline-compose-input');
    inlineIn.value = 'Inline reply from thread view';
    inlineReplied = true;
    host.querySelector('.thread-inline-reply-form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    await new Promise((r) => setTimeout(r, 60));

    assert.equal(createdStatuses.length, 2);
    assert.equal(createdStatuses[1].in_reply_to_id, 'focal1');
    assert.ok(host.querySelector('.thread-descendants').textContent.includes('Inline reply from thread view'));
  } finally {
    threadCtrl?.destroy();
    resetCompose();
    globalThis.location = prevLoc;
    globalThis.fetch = prevFetch;
    dom.restore();
  }
});

test('applyKeywordFilters enforces word boundaries & link cards, and Feed tab loads + reacts live to Moderation filter edits', async () => {
  const ts = '2026-11-19T05:00:00.000Z';
  const rules = [
    { id: 'f_trump', phrase: 'trump', filter_action: 'hide' },
    { id: 'f_dem', phrase: 'democrats', filter_action: 'hide' },
    { id: 'f_ai', phrase: 'AI', filter_action: 'hide' },
    { id: 'f_art', phrase: 'art', filter_action: 'hide' },
    { id: 'f_men', phrase: 'men', filter_action: 'hide' },
    { id: 'f_sub', phrase: 'substack', filter_action: 'hide' },
  ];

  const keptAndHidden = applyKeywordFilters(
    [
      toUnifiedItem({
        network: 'fediverse',
        id: 'm_trump',
        text: 'Democrats must grow a spine & begin serious investigations into whatever is going on with Trump & Co.',
        linkCard: { url: 'https://www.rawstory.com/a', title: 'Sinister plot sees Trump using outage havoc' },
        createdAt: ts,
        author: { id: 'u1', handle: 'mary@mastodon.social' },
      }),
      toUnifiedItem({
        network: 'fediverse',
        id: 'm_singular_dem',
        text: 'Local Democrat candidate announced a transit plan.',
        createdAt: ts,
        author: { id: 'u2', handle: 'civic@mastodon.social' },
      }),
      toUnifiedItem({
        network: 'fediverse',
        id: 'm_substack_url',
        text: 'Read my essay today.',
        linkCard: { url: 'https://writer.substack.com/p/essay', title: 'Weekly Notes' },
        createdAt: ts,
        author: { id: 'u3', handle: 'writer@mastodon.social' },
      }),
      toUnifiedItem({
        network: 'fediverse',
        id: 'm_short_match',
        text: 'New #AI digital art created by men.',
        createdAt: ts,
        author: { id: 'u4', handle: 'gen@mastodon.social' },
      }),
      toUnifiedItem({
        network: 'fediverse',
        id: 'm_safe',
        text: 'She said wait at the department for the government comment on the part she wrote.',
        createdAt: ts,
        author: { id: 'u5', handle: 'safe@mastodon.social' },
      }),
    ],
    rules
  );
  assert.equal(keptAndHidden.length, 1);
  assert.equal(keptAndHidden[0].id, 'mastodon:m_safe');

  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    const method = (init.method || 'GET').toUpperCase();
    if (u.includes('/api/v2/filters') && method === 'GET') {
      return new Response(
        JSON.stringify([
          { id: 'mf_trump', title: 'Politics', context: ['home', 'public'], filter_action: 'hide', keywords: [{ keyword: 'trump' }] },
        ]),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (u.includes('/api/v2/filters') && method === 'POST') {
      const body = JSON.parse(init.body || '{}');
      return new Response(
        JSON.stringify({
          id: 'mf_guitar',
          title: body.title,
          context: body.context,
          filter_action: body.filter_action,
          keywords: [{ keyword: body.keywords_attributes?.[0]?.keyword || 'guitar' }],
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (u.includes('/api/v1/trends/statuses')) {
      return new Response(
        JSON.stringify([
          {
            id: 'ft_1',
            created_at: '2026-11-19T05:00:00Z',
            content: '<p>Breaking Trump headline today.</p>',
            account: { id: 'u_t', username: 'news', acct: 'news@mastodon.social', display_name: 'News' },
          },
          {
            id: 'ft_2',
            created_at: '2026-11-19T04:59:00Z',
            content: '<p>Guitar of the Day: 1962 Jazzmaster.</p>',
            account: { id: 'u_g', username: 'luthier', acct: 'luthier@mastodon.social', display_name: 'Luthier' },
          },
          {
            id: 'ft_3',
            created_at: '2026-11-19T04:58:00Z',
            content: '<p>Morning coffee &amp; shader debugging.</p>',
            account: { id: 'u_s', username: 'shaderdev', acct: 'shaderdev@mastodon.social', display_name: 'ShaderDev' },
          },
        ]),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (u.includes('/api/v1/timelines/public') || u.includes('/api/v1/timelines/tag/') || u.includes('/api/v1/timelines/home')) {
      return new Response('[]', { status: 200, headers: { 'content-type': 'application/json' } });
    }
    return new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } });
  };

  let feedCtrl = null;
  try {
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    resetFeedStoreForTests();
    clearHarvesterCacheForTests();
    await upsertSocialAccount(
      {
        id: 'fediverse:alice@mastodon.social',
        platform: 'fediverse',
        instanceUrl: 'https://mastodon.social',
        handle: 'alice',
        acct: 'alice@mastodon.social',
        userId: 'u1',
      },
      { accessToken: 'm_tok' }
    );

    const host = dom.document.createElement('div');
    dom.document.body.appendChild(host);
    feedCtrl = mountFeedScreen(host);
    await new Promise((r) => setTimeout(r, 60));

    // "trump" must be hidden automatically on the default Feed tab
    assert.doesNotMatch(host.textContent, /Breaking Trump headline/);
    assert.match(host.textContent, /Guitar of the Day/);
    assert.match(host.textContent, /Morning coffee/);

    // Adding a new filter via SettingsModal / addKeywordFilter updates the live Feed immediately
    await addKeywordFilter({ title: 'guitar', phrase: 'guitar', filterAction: 'hide' });
    await new Promise((r) => setTimeout(r, 20));
    assert.doesNotMatch(host.textContent, /Guitar of the Day/);
    assert.match(host.textContent, /Morning coffee/);
  } finally {
    feedCtrl?.destroy();
    clearHarvesterCacheForTests();
    resetFeedStoreForTests();
    globalThis.fetch = prevFetch;
    dom.restore();
  }
});

test('rankFeedItems preserves chronological parity when default and enforces all 10 feed balances', () => {
  const baseMs = Date.parse('2026-11-19T12:00:00.000Z');
  const isoAgo = (mins) => new Date(baseMs - mins * 60_000).toISOString();

  const items = [
    toUnifiedItem({
      id: 'mastodon:ad_post',
      protocol: 'mastodon',
      content_text: 'FLASH SALE! Limited drop merch — use promo code SAVE20 at checkout!',
      date_published: isoAgo(2),
      author: { id: 'a1', name: 'ShopBrand', handle: 'shop@mastodon.social' },
      metrics: { likes: 5, replies: 0, reposts: 1 },
      _meta: { linkCard: { url: 'https://gumroad.com/l/item', title: 'Buy Now $49' }, mastodon: { statusId: 'ad_post' } },
    }),
    toUnifiedItem({
      id: 'mastodon:pundit_1',
      protocol: 'mastodon',
      content_text: 'Democrats and Republicans battle over Senate polling numbers ahead of midterms!',
      date_published: isoAgo(5),
      author: { id: 'a2', name: 'PunditWatch', handle: 'pundit@mastodon.social' },
      metrics: { likes: 4500, replies: 6000, reposts: 800 },
      _meta: { linkCard: { url: 'https://www.politico.com/story', title: 'White House race' }, mastodon: { statusId: 'pundit_1' } },
    }),
    toUnifiedItem({
      id: 'mastodon:nsfw_masto',
      protocol: 'mastodon',
      content_text: 'Late night figure study 18+ NSFW',
      date_published: isoAgo(6),
      author: { id: 'a3', name: 'Studio', handle: 'studio@mastodon.social' },
      metrics: { likes: 40, replies: 2, reposts: 3 },
      attachments: [{ url: 'https://img.example/1.jpg', mime_type: 'image/jpeg', alt_text: 'Charcoal sketch' }],
      _meta: { mastodon: { statusId: 'nsfw_masto', sensitive: true, spoilerText: 'NSFW / 18+' } },
    }),
    toUnifiedItem({
      id: 'mastodon:art_2',
      protocol: 'mastodon',
      labels: ['nudity'],
      content_text: 'Adult illustration upload',
      date_published: isoAgo(7),
      author: { id: 'a4', name: 'ArtistB', handle: 'artistb@mastodon.social' },
      metrics: { likes: 22, replies: 1, reposts: 2 },
      attachments: [{ url: 'https://img.example/2.jpg', mime_type: 'image/jpeg', alt_text: 'Painting' }],
      _meta: { mastodon: { statusId: 'art_2' } },
    }),
    toUnifiedItem({
      id: 'mastodon:repost_item',
      protocol: 'mastodon',
      content_text: 'Boosted note from yesterday',
      date_published: isoAgo(10),
      author: { id: 'a5', name: 'Booster', handle: 'boost@mastodon.social' },
      metrics: { likes: 15, replies: 1, reposts: 9 },
      _meta: { mastodon: { statusId: 'repost_item', rebloggedBy: { id: 'r1', acct: 'friend@mastodon.social' } } },
    }),
    toUnifiedItem({
      id: 'mastodon:deep_coop',
      protocol: 'mastodon',
      content_text: 'Notes from our neighborhood worker cooperative bakery after six months of open-book accounting and shared scheduling.\nEveryone rotates oven shifts while funding mutual aid loaves for seniors.',
      date_published: isoAgo(90),
      author: { id: 'a6', name: 'CoopBaker', handle: 'coop@mastodon.social' },
      metrics: { likes: 18, replies: 4, reposts: 3 },
      _meta: {
        mastodon: { statusId: 'deep_coop' },
      },
    }),
    toUnifiedItem({
      id: 'mastodon:plain_link',
      protocol: 'mastodon',
      content_text: 'Longer commentary introducing an external essay on municipal transit governance, regional rail scheduling, and public budgeting across small towns.',
      date_published: isoAgo(15),
      author: { id: 'a8', name: 'LinkPoster', handle: 'links@mastodon.social' },
      metrics: { likes: 4, replies: 1, reposts: 0 },
      _meta: {
        linkCard: { url: 'https://example.org/essay', title: 'Transit Essay' },
        mastodon: { statusId: 'plain_link' },
      },
    }),
    toUnifiedItem({
      id: 'mastodon:quote_with_img',
      protocol: 'mastodon',
      content_text: 'Look at this meme reply',
      date_published: isoAgo(4),
      author: { id: 'a9', name: 'QuoteImg', handle: 'qimg@mastodon.social' },
      metrics: { likes: 12, replies: 1, reposts: 0 },
      _meta: {
        quotePost: { id: 'mastodon:q_img', text: 'Meme', thumbUrl: 'https://cdn.example/meme.jpg' },
        mastodon: { statusId: 'quote_with_img' },
      },
    }),
    toUnifiedItem({
      id: 'mastodon:quote_text_only',
      protocol: 'mastodon',
      content_text: 'Replying to a text-only post with extra context',
      date_published: isoAgo(8),
      author: { id: 'a10', name: 'QuoteTxt', handle: 'qtxt@mastodon.social' },
      metrics: { likes: 3, replies: 0, reposts: 0 },
      _meta: {
        quotePost: { id: 'mastodon:q_txt', text: 'Original text' },
        mastodon: { statusId: 'quote_text_only' },
      },
    }),
    toUnifiedItem({
      id: 'mastodon:quiet_friend',
      protocol: 'mastodon',
      content_text: 'Short hello',
      date_published: isoAgo(30),
      author: { id: 'a7', name: 'Friend', handle: 'pal@mastodon.social' },
      metrics: { likes: 3, replies: 1, reposts: 0 },
      _meta: { mastodon: { statusId: 'quiet_friend' } },
    }),
  ];

  // Default untuned preserves original input array order untouched
  assert.equal(isDefaultFeedTuning(null), true);
  const followingOut = rankFeedItems(items, null, { nowMs: baseMs, streamMode: 'following' });
  assert.deepEqual(followingOut.map((p) => p.id), items.map((p) => p.id));

  // Baseline guardrails in Feed mode demote commercial ads & punditry, keep mature art (blurred at UI), and reward affinity
  const rankedFeed = rankFeedItems(
    items,
    null,
    {
      nowMs: baseMs,
      streamMode: 'feed',
      interactedAuthors: { 'mastodon:pal@mastodon.social': 5 },
      tasteMemory: {
        positive: [{ id: 't_coop', text: 'co-op foundry machine shop cooperative', weight: 3.5 }],
        negative: [],
      },
    }
  );

  const keptIds = rankedFeed.map((p) => p.id);
  assert.equal(keptIds[0], 'mastodon:deep_coop');
  assert.ok(keptIds.includes('mastodon:quiet_friend'));
  assert.equal(keptIds.includes('mastodon:nsfw_masto'), false, 'Feed excludes image posts');
  assert.equal(keptIds.includes('mastodon:art_2'), false, 'Feed excludes image posts');
  assert.equal(keptIds.includes('mastodon:quote_with_img'), false, 'Feed excludes replies/quotes to posts with images');
  assert.ok(keptIds.indexOf('mastodon:quiet_friend') < keptIds.indexOf('mastodon:quote_text_only'), 'Text-only quote-posts/replies are demoted behind standalone posts');
  assert.ok(keptIds.indexOf('mastodon:deep_coop') < keptIds.indexOf('mastodon:ad_post'));
  assert.ok(keptIds.indexOf('mastodon:quiet_friend') < keptIds.indexOf('mastodon:plain_link'), 'Links are heavily demoted behind link-free text posts');

  const rankedPhotos = rankFeedItems(items, null, { nowMs: baseMs, streamMode: 'feed', discoveryMode: 'photos' });
  const photoIds = rankedPhotos.map((p) => p.id);
  assert.ok(photoIds.includes('mastodon:nsfw_masto'), 'Photos tab retains media');
  assert.ok(photoIds.includes('mastodon:art_2'), 'Photos tab retains media');

  // Automatic author & booster diversity spreads prolific consecutive posts from the same author or booster
  const flooding = [1, 2, 3].map((n) =>
    toUnifiedItem({
      id: `flood_${n}`,
      protocol: 'mastodon',
      content_text: `Flood post ${n}`,
      date_published: isoAgo(n),
      author: { id: 'flooder', name: 'Flooder', handle: 'flood@mastodon.social' },
      metrics: { likes: 50, replies: 0, reposts: 0 },
      _meta: { mastodon: { statusId: `flood_${n}` } },
    })
  );
  flooding.push(
    toUnifiedItem({
      id: 'other_author',
      protocol: 'mastodon',
      content_text: 'Distinct author post',
      date_published: isoAgo(8),
      author: { id: 'other', name: 'Other', handle: 'other@mastodon.social' },
      metrics: { likes: 10, replies: 0, reposts: 0 },
      _meta: { mastodon: { statusId: 'other_author' } },
    })
  );
  const diverse = rankFeedItems(flooding, null, { nowMs: baseMs, streamMode: 'feed' });
  assert.notEqual(diverse[1].author.handle, 'flood@mastodon.social');

  const sameBooster = [
    toUnifiedItem({
      id: 'b_1',
      protocol: 'mastodon',
      content_text: 'Boosted one',
      date_published: isoAgo(1),
      author: { id: 'u1', handle: 'u1@m.social' },
      _meta: { mastodon: { statusId: 'b_1', rebloggedBy: { id: 'rb', handle: 'prolific@m.social' } } },
    }),
    toUnifiedItem({
      id: 'b_2',
      protocol: 'mastodon',
      content_text: 'Boosted two',
      date_published: isoAgo(2),
      author: { id: 'u2', handle: 'u2@m.social' },
      _meta: { mastodon: { statusId: 'b_2', rebloggedBy: { id: 'rb', handle: 'prolific@m.social' } } },
    }),
    toUnifiedItem({
      id: 'b_3',
      protocol: 'mastodon',
      content_text: 'Unrelated post',
      date_published: isoAgo(3),
      author: { id: 'u3', handle: 'u3@m.social' },
      _meta: { mastodon: { statusId: 'b_3' } },
    }),
  ];
  const spreadBoosts = spreadConsecutiveAuthors(sameBooster);
  assert.equal(getCanonicalBoosterKey(spreadBoosts[0]), 'mastodon:prolific@m.social');
  assert.notEqual(getCanonicalBoosterKey(spreadBoosts[1]), 'mastodon:prolific@m.social');

  // External link posts are interleaved after leading text posts rather than lumped consecutively at the tail
  const mixedBatch = [
    ...Array.from({ length: 24 }, (_, idx) =>
      toUnifiedItem({
        id: `text_post_${idx}`,
        protocol: 'mastodon',
        content_text: `Standalone community note ${idx} about local repair cafes and shared workshops.`,
        date_published: isoAgo(10 + idx),
        author: { id: `ta_${idx}`, handle: `ta_${idx}@m.social` },
        metrics: { likes: 4, replies: 1, reposts: 0 },
        _meta: { mastodon: { statusId: `text_post_${idx}` } },
      })
    ),
    ...Array.from({ length: 6 }, (_, idx) =>
      toUnifiedItem({
        id: `link_post_${idx}`,
        protocol: 'mastodon',
        content_text: `Longer commentary introducing an external essay ${idx} on municipal transit governance and public budgeting.`,
        date_published: isoAgo(1 + idx),
        author: { id: `la_${idx}`, handle: `la_${idx}@m.social` },
        metrics: { likes: 8, replies: 1, reposts: 1 },
        _meta: {
          linkCard: { url: `https://example.org/essay-${idx}`, title: `Essay ${idx}` },
          mastodon: { statusId: `link_post_${idx}` },
        },
      })
    ),
  ];
  const spacedFeed = rankFeedItems(mixedBatch, null, { nowMs: baseMs, streamMode: 'feed' });
  assert.equal(spacedFeed.length, 30);
  for (let i = 0; i < 3; i += 1) {
    assert.equal(spacedFeed[i].id.startsWith('text_post_'), true, 'Leading Feed posts remain pure text');
  }
  for (let i = 1; i < spacedFeed.length; i += 1) {
    const prevIsLink = spacedFeed[i - 1].id.startsWith('link_post_');
    const curIsLink = spacedFeed[i].id.startsWith('link_post_');
    assert.equal(prevIsLink && curIsLink, false, 'Deweighted link posts must never clump back-to-back');
  }
});

test('openFeedTuningModal renders Communities & Feeds browser, searches Mastodon hashtags, edits sources, and syncs to /api/feed_profile', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  const savedBodies = [];

  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    if (u.includes('/api/feed_profile') && init.method === 'PUT') {
      const body = JSON.parse(init.body || '{}');
      savedBodies.push(body);
      return new Response(JSON.stringify({ ...body, updatedAt: Date.now() }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    if (u.includes('/api/v2/search') && u.includes('type=hashtags')) {
      return new Response(
        JSON.stringify({ hashtags: [{ name: 'woodworking', url: 'https://mastodon.world/tags/woodworking' }] }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    return new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } });
  };

  try {
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    resetConnectionStoreForTests();
    resetFeedStoreForTests();
    connectionStore.set({ mode: 'online', nodeUrl: 'http://127.0.0.1:5000' });

    const doc = dom.document;
    const modal = openFeedTuningModal();
    const dlg = doc.getElementById('feed-tuning-dialog');
    assert.ok(dlg && dlg.open);

    // Zero range sliders or legacy presets
    assert.equal(dlg.querySelectorAll('input[type="range"]').length, 0);
    assert.equal(dlg.querySelector('.feed-preset-btn'), null);

    // Search Communities & Feeds as-you-type dropdown for "woodworking"
    const searchInput = dlg.querySelector('#feed-community-search-input');
    assert.equal(searchInput.getAttribute('autocomplete'), 'off');
    assert.equal(dlg.querySelector('.feed-community-result-row'), null);
    searchInput.value = 'woodworking';
    searchInput.dispatchEvent(new Event('input', { bubbles: true }));
    await new Promise((r) => setTimeout(r, 270));

    const dropdown = dlg.querySelector('#feed-community-search-form .search-suggest-dropdown');
    assert.ok(dropdown && !dropdown.hidden);
    const suggestItems = [...dropdown.querySelectorAll('.search-suggest-item')];
    assert.ok(suggestItems.length >= 1);
    const woodOption = suggestItems.find((el) => el.textContent.includes('woodworking'));
    assert.ok(woodOption);
    woodOption.dispatchEvent(new Event('mousedown', { bubbles: true, cancelable: true }));
    await new Promise((r) => setTimeout(r, 30));

    assert.ok(feedStore.get().tuning.discoveryChannels.includes('#woodworking'));
    assert.equal(savedBodies.at(-1).sliders, undefined);
    assert.ok(savedBodies.at(-1).discoveryChannels.includes('#woodworking'));

    // Consolidated search/add bar (no separate duplicate #feed-channel-input)
    assert.equal(dlg.querySelector('#feed-channel-input'), null);
    searchInput.value = 'cooperatives';
    dlg.querySelector('#feed-community-search-form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    await new Promise((r) => setTimeout(r, 30));

    const instInput = dlg.querySelector('#feed-instance-input');
    assert.equal(instInput.getAttribute('autocomplete'), 'off');
    instInput.value = 'https://kolektiva.social/';
    instInput.closest('form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    await new Promise((r) => setTimeout(r, 25));

    assert.deepEqual(feedStore.get().tuning.discoveryChannels, ['#woodworking', 'cooperatives']);
    assert.deepEqual(feedStore.get().tuning.discoveryInstances, ['kolektiva.social']);
    assert.deepEqual(savedBodies.at(-1).discoveryChannels, ['#woodworking', 'cooperatives']);
    assert.deepEqual(savedBodies.at(-1).discoveryInstances, ['kolektiva.social']);

    // Non-clobbering check when remote /api/feed_profile omits discoveryChannels/discoveryInstances
    globalThis.fetch = async (url, init = {}) => {
      const u = String(url);
      if (u.includes('/api/feed_profile') && init.method === 'PUT') {
        return new Response(
          JSON.stringify({
            version: 2,
            updatedAt: Date.now(),
            updatedBy: 'user',
          }),
          { status: 200, headers: { 'content-type': 'application/json' } }
        );
      }
      return new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } });
    };
    await updateFeedTuning({ updatedBy: 'user' });
    assert.deepEqual(feedStore.get().tuning.discoveryChannels, ['#woodworking', 'cooperatives']);
    assert.deepEqual(feedStore.get().tuning.discoveryInstances, ['kolektiva.social']);

    // Remove channel chip cleanly
    dlg.querySelector('button[aria-label="Remove channel cooperatives"]').click();
    await new Promise((r) => setTimeout(r, 25));
    assert.deepEqual(feedStore.get().tuning.discoveryChannels, ['#woodworking']);

    // Local reciprocity recording
    await recordAuthorInteraction({ protocol: 'mastodon', author: { handle: 'ally@mastodon.social' } }, 'mastodon', 2);
    assert.equal(feedStore.get().interactedAuthors['mastodon:ally@mastodon.social'], 2);

    // Removed superfluous Snapshot Source Mix, Snapshot Language, and New Snapshot button
    assert.equal(dlg.querySelector('#feed-source-mix-select'), null);
    assert.equal(dlg.querySelector('#feed-language-filter-select'), null);
    assert.equal(dlg.querySelector('.feed-refresh-snapshot-btn'), null);

    // Explicit tasteScores rank human posts above outrage posts without sliders
    const nowSem = Date.UTC(2026, 10, 22, 12, 0, 0);
    const carpentryPost = toUnifiedItem({
      id: 'mastodon:carpentry_1',
      protocol: 'mastodon',
      content_text: 'Planing cedar boards in the shed while listening to rain on the tin roof.',
      date_published: new Date(nowSem - 5 * 60_000).toISOString(),
      author: { id: 'a1', handle: 'wood@mastodon.social' },
      metrics: { likes: 0, replies: 0, reposts: 0 },
      _meta: { feedSource: 'discovery', mastodon: { statusId: 'carpentry_1' } },
    });
    const outragePost = toUnifiedItem({
      id: 'mastodon:outrage_1',
      protocol: 'mastodon',
      content_text: 'Every single person defending this nonsense is utterly delusional.',
      date_published: new Date(nowSem - 2 * 60_000).toISOString(),
      author: { id: 'a2', handle: 'rage@mastodon.social' },
      metrics: { likes: 0, replies: 0, reposts: 0 },
      _meta: { feedSource: 'discovery', mastodon: { statusId: 'outrage_1' } },
    });
    const semanticRanked = rankFeedItems(
      [outragePost, carpentryPost],
      null,
      {
        nowMs: nowSem,
        streamMode: 'feed',
        tasteScores: {
          'mastodon:carpentry_1': 0.78,
          'mastodon:outrage_1': -0.2,
        },
      }
    );
    assert.equal(semanticRanked[0].id, 'mastodon:carpentry_1', 'tasteScores must rank non-cliché human posts above outrage posts');

    // Verify SettingsModal removes deprecated co-op placeholder and hardcoded GreenPT / Worker-Coop labels
    const settingsSrc = fs.readFileSync(path.join(process.cwd(), 'packages/shell/web/components/SettingsModal.js'), 'utf8');
    assert.equal(settingsSrc.includes('Patio.'), false);
    assert.equal(settingsSrc.includes('GreenPT / Worker-Coop'), false);

    modal.close();
  } finally {
    resetFeedStoreForTests();
    resetConnectionStoreForTests();
    globalThis.fetch = prevFetch;
    dom.restore();
  }
});

test('enrichUnifiedItemsMetrics preserves Mastodon counts without double-counting and PostCard renders metrics', async () => {
  const dom = installMockDom();
  try {
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    await saveLocalLinkedPost({
      canonicalId: 'mastodon:m_agg_1',
      mastodonStatusId: 'm_agg_1',
    });

    const mastoItem = toUnifiedItem({
      id: 'mastodon:m_agg_1',
      protocol: 'mastodon',
      content_text: 'Federated work',
      author: { id: 'u1', name: 'Alice', handle: 'alice@mastodon.social' },
      metrics: { likes: 3, replies: 1, reposts: 2 },
      _meta: { mastodon: { statusId: 'm_agg_1' } },
    });

    const enrichedOnce = await enrichUnifiedItemsMetrics([mastoItem]);
    assert.equal(enrichedOnce[0].metrics.likes, 3);
    assert.equal(enrichedOnce[0].metrics.replies, 1);
    assert.equal(enrichedOnce[0].metrics.reposts, 2);

    const enrichedTwice = await enrichUnifiedItemsMetrics(enrichedOnce);
    assert.equal(enrichedTwice[0].metrics.likes, 3);
    assert.equal(enrichedTwice[0].metrics.replies, 1);
    assert.equal(enrichedTwice[0].metrics.reposts, 2);

    const card = createPostCard(enrichedOnce[0]);
    const likeBtn = [...card.querySelectorAll('button.post-action-btn')].find((b) => b.getAttribute('aria-label')?.startsWith('Favourite'));
    assert.ok(likeBtn);
    assert.ok(likeBtn.textContent.includes('3'));
  } finally {
    resetAuthStoreForTests();
    dom.restore();
  }
});

test('openEditPostDialog edits Mastodon posts cleanly in-place', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  const calls = [];

  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    const method = (init.method || 'GET').toUpperCase();
    calls.push({ url: u, method });

    if (u.includes('/api/v1/statuses/') && method === 'PUT') {
      const body = JSON.parse(init.body || '{}');
      const sid = u.split('/api/v1/statuses/')[1]?.split('?')[0] || 'm_ed_1';
      return new Response(
        JSON.stringify({
          id: sid,
          content: `<p>${body.status}</p>`,
          created_at: '2026-11-19T12:00:00.000Z',
          account: { id: 'u1', username: 'alice', acct: 'alice@mastodon.social' },
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    return new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } });
  };

  try {
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    await upsertSocialAccount(
      { id: 'fediverse:alice@mastodon.social', platform: 'fediverse', instanceUrl: 'https://mastodon.social', handle: 'alice', acct: 'alice@mastodon.social', userId: 'u1' },
      { accessToken: 'm_tok' }
    );
    await saveLocalLinkedPost({
      canonicalId: 'mastodon:m_ed_1',
      mastodonStatusId: 'm_ed_1',
      mastodonInstance: 'https://mastodon.social',
    });

    const post = toUnifiedItem({
      id: 'mastodon:m_ed_1',
      protocol: 'mastodon',
      content_text: 'Original draft',
      _meta: {
        mastodon: { statusId: 'm_ed_1' },
        linkedIds: { mastodonStatusId: 'm_ed_1' },
      },
    });

    // Simplified Edit Post modal: Cancel + Update only, matching Fediverse handle, disabled until changed
    const saved1 = await new Promise((resolve) => {
      openEditPostDialog(post, { onSaved: resolve });
      const dlg = dom.document.getElementById('edit-post-dialog');
      assert.ok(dlg.querySelector('.compose-sheet-card'));
      assert.ok(dlg.querySelector('.compose-sheet-header'));
      assert.ok(dlg.querySelector('.compose-seamless-textarea'));
      assert.equal(dlg.querySelector('.compose-bridge-toggle-pill'), null);
      assert.equal(dlg.querySelector('#edit-post-replace-bridges'), null);
      assert.equal(dlg.querySelector('.compose-author-handle')?.textContent, '@alice');
      assert.equal(dlg.querySelector('.compose-author-dest')?.textContent, 'Fediverse');

      const updateBtn = dlg.querySelector('button[type="submit"]');
      assert.equal(updateBtn?.textContent, 'Update');
      assert.equal(updateBtn?.disabled, true);

      const ta = dlg.querySelector('textarea');
      ta.value = 'Edited on Fediverse';
      ta.dispatchEvent(new Event('input', { bubbles: true }));
      assert.equal(updateBtn?.disabled, false);

      dlg.querySelector('form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    assert.equal(saved1.content_text, 'Edited on Fediverse');
    assert.ok(calls.some((c) => c.method === 'PUT' && c.url.includes('/api/v1/statuses/m_ed_1')));
  } finally {
    resetAuthStoreForTests();
    globalThis.fetch = prevFetch;
    dom.restore();
  }
});

test('ComposeModal detects embedded YouTube URLs and PostCard loads iframe only on click', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  const calls = [];
  let publishedMastoCard = null;

  assert.equal(
    extractFirstHttpsUrl('Check https://youtu.be/j_wrosWPRTc?is=38GtLIIGCGc06tEB!'),
    'https://youtu.be/j_wrosWPRTc?is=38GtLIIGCGc06tEB'
  );
  const vInfo = parseVideoEmbedInfo('https://youtu.be/j_wrosWPRTc?is=38GtLIIGCGc06tEB');
  assert.equal(vInfo?.provider, 'youtube');
  assert.equal(vInfo?.embedUrl, 'https://www.youtube-nocookie.com/embed/j_wrosWPRTc?autoplay=1&rel=0');

  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    const method = (init.method || 'GET').toUpperCase();
    calls.push({ url: u, method, body: init.body });

    if (u.includes('youtube.com/oembed')) {
      return new Response(
        JSON.stringify({
          title: 'Workers Solidarity Session',
          author_name: 'Studio Collective',
          provider_name: 'YouTube',
          thumbnail_url: 'https://i.ytimg.com/vi/j_wrosWPRTc/hqdefault.jpg',
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (u.includes('i.ytimg.com')) {
      return new Response(new Uint8Array([1, 2, 3, 4]), { status: 200, headers: { 'content-type': 'image/jpeg' } });
    }
    if (u.includes('/api/v1/statuses') && method === 'POST') {
      const parsed = JSON.parse(init.body || '{}');
      return new Response(
        JSON.stringify({
          id: 'm_emb_1',
          content: `<p>${parsed.status}</p>`,
          created_at: '2026-11-19T12:00:00.000Z',
          account: { id: 'u1', username: 'alice', acct: 'alice@mastodon.social' },
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    return new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } });
  };

  let composeCtrl = null;
  try {
    clearLinkPreviewCacheForTests();
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    resetCompose();
    await upsertSocialAccount(
      { id: 'fediverse:alice@mastodon.social', platform: 'fediverse', instanceUrl: 'https://mastodon.social', handle: 'alice', acct: 'alice@mastodon.social', userId: 'u1' },
      { accessToken: 'm_tok' }
    );

    const doc = dom.document;
    const host = doc.createElement('div');
    doc.body.appendChild(host);
    composeCtrl = mountComposeModal(host, {
      onPublished: (results) => {
        publishedMastoCard = results?.[0] || null;
      },
    });

    composeStore.set({
      isOpen: true,
      text: 'https://youtu.be/j_wrosWPRTc?is=38GtLIIGCGc06tEB',
    });
    await new Promise((r) => setTimeout(r, 260));

    const previewHost = host.querySelector('.compose-link-preview-host');
    assert.ok(Boolean(previewHost?.querySelector('.post-embed-card')));
    assert.ok(previewHost.textContent.includes('Workers Solidarity Session'));
    assert.equal(Boolean(previewHost.querySelector('iframe')), false);

    // Dismissing preview hides it; re-enabling via another video URL shows new embed and publishes it
    previewHost.querySelector('.compose-embed-dismiss-btn')?.click();
    await new Promise((r) => setTimeout(r, 30));
    assert.equal(Boolean(previewHost.querySelector('.post-embed-card')), false);

    composeStore.set({ text: 'https://youtu.be/dQw4w9WgXcQ' });
    await new Promise((r) => setTimeout(r, 260));
    assert.ok(Boolean(previewHost.querySelector('.post-embed-card')));

    host.querySelector('.compose-publish-btn')?.click();
    await new Promise((r) => setTimeout(r, 90));

    assert.ok(publishedMastoCard);
    const cardEl = createPostCard(publishedMastoCard);
    assert.equal(Boolean(cardEl.querySelector('iframe')), false);
    const playBtn = cardEl.querySelector('.post-embed-play-btn');
    assert.ok(Boolean(playBtn));
    playBtn.click();
    const iframe = cardEl.querySelector('iframe.post-embed-iframe');
    assert.ok(Boolean(iframe));
    assert.equal(iframe.getAttribute('src'), 'https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ?autoplay=1&rel=0');
    assert.ok(iframe.getAttribute('sandbox').includes('allow-popups-to-escape-sandbox'));

    const origLoc = globalThis.location;
    globalThis.location = { hostname: '127.0.0.1', protocol: 'http:', port: '5000' };
    try {
      const loopbackCardEl = createPostCard(publishedMastoCard);
      loopbackCardEl.querySelector('.post-embed-play-btn').click();
      const loopbackIframe = loopbackCardEl.querySelector('iframe.post-embed-iframe');
      assert.equal(
        loopbackIframe.getAttribute('src'),
        'http://localhost:5000/api/social/video-embed?src=https%3A%2F%2Fwww.youtube-nocookie.com%2Fembed%2FdQw4w9WgXcQ%3Fautoplay%3D1%26rel%3D0'
      );
    } finally {
      globalThis.location = origLoc;
    }
  } finally {
    composeCtrl?.destroy?.();
    clearLinkPreviewCacheForTests();
    resetCompose();
    resetAuthStoreForTests();
    globalThis.fetch = prevFetch;
    dom.restore();
  }
});

test('feed removes top tune button (stays in Settings), updates likes in place without moving posts, and appends infinite scroll at tail', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  let feedCtrl = null;
  let favCalls = 0;

  const baseMs = Date.now();
  const isoMinsAgo = (m) => new Date(baseMs - m * 60_000).toISOString();

  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    const method = (init.method || 'GET').toUpperCase();
    if (u.includes('/api/v1/filters') || u.includes('/api/v1/mutes') || u.includes('/api/v1/blocks')) {
      return new Response('[]', { status: 200, headers: { 'content-type': 'application/json' } });
    }
    if (u.includes('/api/v1/statuses/s_boost/favourite') && method === 'POST') {
      favCalls += 1;
      // Mastodon returns unwrapped original status (without `reblog` wrapper) and per-instance favourites_count=3
      return new Response(
        JSON.stringify({
          id: 's_boost',
          uri: 'https://mastodon.social/users/quiet/statuses/s_boost',
          url: 'https://mastodon.social/users/quiet/statuses/s_boost',
          created_at: isoMinsAgo(40),
          content: '<p>Boosted note kept in place</p>',
          favourited: true,
          favourites_count: 3,
          reblogs_count: 1,
          replies_count: 1,
          reblogged: false,
          account: { id: 'q1', username: 'quiet', acct: 'quiet@mastodon.social', display_name: 'Quiet Author' },
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (u.includes('/api/v1/timelines/public')) {
      return new Response('[]', { status: 200, headers: { 'content-type': 'application/json' } });
    }
    return new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } });
  };

  try {
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    resetFeedStoreForTests();
    resetConnectionStoreForTests();

    await upsertSocialAccount(
      {
        id: 'fediverse:alice@mastodon.social',
        platform: 'fediverse',
        instanceUrl: 'https://mastodon.social',
        handle: 'alice',
        acct: 'alice@mastodon.social',
        userId: 'u1',
      },
      { accessToken: 'm_tok' }
    );

    await updateFeedTuning(
      {
        sliders: {
          recencyHalfLifeHours: 8,
          everydayChatter: 75,
          scienceTheory: 25,
          newsPolitics: -50,
          commercial: -70,
        },
      },
      { syncRemote: false }
    );

    const pTop = toUnifiedItem({
      id: 'mastodon:s_top',
      protocol: 'mastodon',
      content_html: '<p>Top small web post</p>',
      content_text: 'Top small web post',
      date_published: isoMinsAgo(1),
      author: { id: 'a_top', name: 'TopAuthor', handle: 'topauthor@mastodon.social' },
      metrics: { likes: 4, replies: 1, reposts: 0 },
      _meta: { mastodon: { statusId: 's_top', instanceUrl: 'https://mastodon.social' } },
    });
    const pBoost = toUnifiedItem({
      id: 'mastodon:s_boost',
      protocol: 'mastodon',
      url: 'https://mastodon.social/users/quiet/statuses/s_boost',
      content_html: '<p>Boosted note kept in place</p>',
      content_text: 'Boosted note kept in place',
      date_published: isoMinsAgo(40),
      author: { id: 'q1', name: 'Quiet Author', handle: 'quiet@mastodon.social' },
      metrics: { likes: 2, replies: 1, reposts: 1 },
      _meta: {
        mastodon: {
          statusId: 's_boost',
          instanceUrl: 'https://mastodon.social',
          favourited: false,
          rebloggedBy: { id: 'b1', name: 'Booster', handle: 'booster@mastodon.social' },
        },
        metricsBreakdown: {
          mastodon: { likes: 2, replies: 1, reposts: 1 },
        },
      },
    });
    const pMid = toUnifiedItem({
      id: 'mastodon:s_mid',
      protocol: 'mastodon',
      content_html: '<p>Mid chronological note</p>',
      content_text: 'Mid chronological note',
      date_published: isoMinsAgo(15),
      author: { id: 'a_mid', name: 'MidAuthor', handle: 'mid@mastodon.social' },
      metrics: { likes: 2, replies: 0, reposts: 0 },
      _meta: { mastodon: { statusId: 's_mid', instanceUrl: 'https://mastodon.social' } },
    });

    setStreamItems('feed', [pTop, pMid, pBoost], { fedi: 'cursor_p2' });

    const host = dom.document.createElement('div');
    dom.document.body.appendChild(host);
    feedCtrl = mountFeedScreen(host);
    await new Promise((r) => setTimeout(r, 20));

    // Top bar keeps Refresh and omits top Tune button; Settings -> Moderation still opens Tune Feed modal
    assert.ok(host.querySelector('.feed-stream-tabs .feed-refresh-btn'));
    assert.equal(host.querySelector('.feed-tune-btn'), null);

    const settingsModal = openSettingsModal({ initialTab: 'moderation' });
    await new Promise((r) => setTimeout(r, 30));
    const settingsDlg = dom.document.getElementById('connection-settings-dialog');
    const tuneInSettingsBtn = Array.from(settingsDlg.querySelectorAll('button')).find((b) =>
      b.textContent.includes('Tune Feed')
    );
    assert.ok(tuneInSettingsBtn, 'Settings -> Moderation must retain Tune Feed button');
    tuneInSettingsBtn.click();
    const tuningDlg = dom.document.getElementById('feed-tuning-dialog');
    assert.ok(tuningDlg && tuningDlg.open);
    tuningDlg.close();
    settingsModal.close();

    const initialOrder = Array.from(host.querySelectorAll('article.post-card')).map((el) => el.dataset.postId);
    assert.equal(initialOrder.length, 3);

    const boostArticle = host.querySelector('article.post-card[data-post-id="mastodon:s_boost"]');
    const likeBtn = boostArticle.querySelector('.post-action-like');
    assert.ok(boostArticle.querySelector('.post-reblog-banner'));
    assert.equal(likeBtn.getAttribute('aria-pressed'), 'false');

    likeBtn.click();
    // Immediate optimistic update without losing node identity or order
    assert.equal(likeBtn.getAttribute('aria-pressed'), 'true');
    assert.equal(likeBtn.querySelector('.post-action-count').textContent, '3');

    await new Promise((r) => setTimeout(r, 35));
    assert.equal(favCalls, 1);
    assert.ok(
      host.querySelector('article.post-card[data-post-id="mastodon:s_boost"]') === boostArticle,
      'Card DOM node must stay in place'
    );
    assert.ok(
      boostArticle.querySelector('.post-action-like') === likeBtn,
      'Like button DOM node must stay in place'
    );
    assert.equal(likeBtn.getAttribute('aria-pressed'), 'true');
    assert.equal(likeBtn.querySelector('.post-action-count').textContent, '3');
    assert.ok(boostArticle.querySelector('.post-reblog-banner'), 'Boost banner must survive Like update');
    assert.deepEqual(
      Array.from(host.querySelectorAll('article.post-card')).map((el) => el.dataset.postId),
      initialOrder,
      'Liking a post must never shuffle feed order'
    );

    // Infinite scroll append places new page strictly after initial rendered items even if newly appended post scores higher
    const pOlderHighScore = toUnifiedItem({
      id: 'mastodon:s_older_page2',
      protocol: 'mastodon',
      content_html: '<p>Older post from Quiet Author with high reciprocity + smallWeb score</p>',
      content_text: 'Older post from Quiet Author with high reciprocity + smallWeb score',
      date_published: isoMinsAgo(3),
      author: { id: 'q1', name: 'Quiet Author', handle: 'quiet@mastodon.social' },
      metrics: { likes: 1, replies: 0, reposts: 0 },
      _meta: { mastodon: { statusId: 's_older_page2', instanceUrl: 'https://mastodon.social' } },
    });
    appendStreamItems('feed', [pOlderHighScore], null);
    await new Promise((r) => setTimeout(r, 20));

    assert.deepEqual(
      Array.from(host.querySelectorAll('article.post-card')).map((el) => el.dataset.postId),
      [...initialOrder, 'mastodon:s_older_page2'],
      'Appended page items must render strictly after already-visible items'
    );
  } finally {
    feedCtrl?.destroy();
    resetFeedStoreForTests();
    resetAuthStoreForTests();
    resetConnectionStoreForTests();
    globalThis.fetch = prevFetch;
    dom.restore();
  }
});

test('Activity unread nav badge, grouped Mastodon notifications with totals, and persistent notification deletion', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  const dismissCalls = [];
  let clearCalls = 0;

  const isoAgo = (mins) => new Date(Date.now() - mins * 60_000).toISOString();

  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    const method = String(init?.method || 'GET').toUpperCase();

    if (u.includes('/api/v1/timelines/home') || u.includes('/api/v1/trends/statuses')) {
      return new Response('[]', { status: 200, headers: { 'content-type': 'application/json' } });
    }
    if (u.includes('/api/v1/notifications/clear') && method === 'POST') {
      clearCalls += 1;
      return new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } });
    }
    if (/\/api\/v1\/notifications\/[^/]+\/dismiss/.test(u) && method === 'POST') {
      dismissCalls.push(u);
      return new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } });
    }
    if (u.includes('/api/v1/notifications')) {
      return new Response(
        JSON.stringify([
          {
            id: 'mn_like_1',
            type: 'favourite',
            created_at: isoAgo(1),
            account: { id: 'u_m1', username: 'hammer_of_the_proles', acct: 'hammer_of_the_proles@mastodon.social', display_name: 'hammer_of_the_proles', avatar: '' },
            status: {
              id: 'm_act_1',
              created_at: isoAgo(30),
              content: '<p>Capitalism will kill you act accordingly</p>',
              favourites_count: 2,
              reblogs_count: 1,
              replies_count: 1,
              account: { id: 'u_me', username: 'davyrhodes_', acct: 'davyrhodes_@mastodon.social', display_name: 'Davy' },
              media_attachments: [
                { id: 'att1', type: 'image', preview_url: 'https://cdn.example.test/thumb_act.jpg', url: 'https://cdn.example.test/full_act.jpg' },
              ],
            },
          },
          {
            id: 'mn_like_2',
            type: 'favourite',
            created_at: isoAgo(2),
            account: { id: 'u_m2', username: 'semiamniotic', acct: 'semiamniotic@mastodon.social', display_name: 'semiamniotic', avatar: '' },
            status: {
              id: 'm_act_1',
              created_at: isoAgo(30),
              content: '<p>Capitalism will kill you act accordingly</p>',
              favourites_count: 2,
              reblogs_count: 1,
              replies_count: 1,
              account: { id: 'u_me', username: 'davyrhodes_', acct: 'davyrhodes_@mastodon.social', display_name: 'Davy' },
              media_attachments: [
                { id: 'att1', type: 'image', preview_url: 'https://cdn.example.test/thumb_act.jpg', url: 'https://cdn.example.test/full_act.jpg' },
              ],
            },
          },
          {
            id: 'mn_reblog_1',
            type: 'reblog',
            created_at: isoAgo(5),
            account: { id: 'u_m3', username: 'guymontout', acct: 'guymontout@mastodon.social', display_name: 'guymontout', avatar: '' },
            status: {
              id: 'm_act_1',
              created_at: isoAgo(30),
              content: '<p>Capitalism will kill you act accordingly</p>',
              favourites_count: 2,
              reblogs_count: 1,
              replies_count: 1,
              account: { id: 'u_me', username: 'davyrhodes_', acct: 'davyrhodes_@mastodon.social', display_name: 'Davy' },
              media_attachments: [],
            },
          },
        ]),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    return new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } });
  };

  let shell = null;
  try {
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    resetConnectionStoreForTests();
    resetFeedStoreForTests();
    resetActivityStoreForTests();

    await upsertSocialAccount(
      { id: 'fediverse:davyrhodes_@mastodon.social', platform: 'fediverse', instanceUrl: 'https://mastodon.social', handle: 'davyrhodes_', acct: 'davyrhodes_@mastodon.social', userId: 'u_me' },
      { accessToken: 'm_tok' }
    );

    const host = dom.document.createElement('div');
    dom.document.body.appendChild(host);
    shell = createAppShell(host, { initialTab: 'home', skipBackgroundInit: true });

    // Unread red dot illuminates on Heart icon in nav while on Home
    await refreshActivityNotifications({ limit: 40, background: true });
    const actBtn = host.querySelector('.primary-tab-btn[data-tab="activity"]');
    const dotEl = actBtn?.querySelector('.nav-unread-dot');
    assert.ok(actBtn && dotEl);
    assert.equal(dotEl.hidden, false);
    assert.equal(actBtn.classList.contains('has-unread-activity'), true);
    assert.equal(actBtn.getAttribute('aria-label'), 'Activity (unread notifications)');
    assert.equal(actBtn.textContent.trim(), '');

    // Opening Activity clears the unread red dot
    shell.navigateToTab('activity');
    await new Promise((r) => setTimeout(r, 60));
    assert.equal(dotEl.hidden, true);
    assert.equal(actBtn.classList.contains('has-unread-activity'), false);

    // Likes collapse into one grouped row ("hammer_of_the_proles and 1 other")
    const likeRows = host.querySelectorAll('.activity-row--like');
    assert.equal(likeRows.length, 1);
    const likeRow = likeRows[0];
    assert.ok(likeRow.querySelector('.activity-kind-badge--like'));
    assert.equal(likeRow.querySelector('.activity-actor-btn')?.textContent, 'hammer_of_the_proles');
    assert.equal(likeRow.querySelector('.activity-others-label')?.textContent, 'and 1 other');
    assert.equal(likeRow.querySelector('.activity-media-thumb')?.getAttribute('src'), 'https://cdn.example.test/thumb_act.jpg');
    assert.ok(likeRow.querySelector('.activity-post-metrics')?.textContent.includes('♥ 2'));
    assert.ok(likeRow.querySelector('.activity-post-metrics')?.textContent.includes('↻ 1'));

    // Totals summary bar shows aggregated likes, reposts, comments
    const totalsText = host.querySelector('.activity-totals-bar')?.textContent || '';
    assert.ok(totalsText.includes('♥ 2'));
    assert.ok(totalsText.includes('↻ 1'));
    const commentTotalPill = host.querySelector('.activity-totals-bar .activity-filter-pill[data-filter="comment"]');
    assert.ok(commentTotalPill?.querySelector('.activity-pill-icon'));
    assert.equal(commentTotalPill?.textContent.trim(), '1');

    // Deleting the grouped Like row dismisses Mastodon notifications
    const moreBtn = likeRow.querySelector('.activity-more-btn');
    const delBtn = likeRow.querySelector('.activity-action-item.is-danger');
    assert.ok(moreBtn && delBtn);
    moreBtn.click();
    delBtn.click();
    await new Promise((r) => setTimeout(r, 50));

    assert.equal(host.querySelectorAll('.activity-row--like').length, 0);
    assert.equal(dismissCalls.length, 2);

    // Re-fetching does not resurrect any dismissed notification
    await refreshActivityNotifications({ limit: 40, markSeen: true });
    await new Promise((r) => setTimeout(r, 30));
    assert.equal(host.querySelectorAll('.activity-row--like').length, 0);

    // Clear all removes remaining rows and calls Mastodon clear
    const clearBtn = host.querySelector('.activity-clear-all-btn');
    assert.ok(clearBtn && !clearBtn.hidden);
    clearBtn.click();
    await new Promise((r) => setTimeout(r, 40));
    assert.equal(host.querySelectorAll('.activity-row').length, 0);
    assert.ok(clearCalls >= 1);
    assert.ok(host.textContent.includes('No notifications.'));
  } finally {
    shell?.destroy();
    resetActivityStoreForTests();
    resetFeedStoreForTests();
    resetAuthStoreForTests();
    resetConnectionStoreForTests();
    globalThis.fetch = prevFetch;
    dom.restore();
  }
});

test('fetchPostThread resolves Mastodon thread replies cleanly', async () => {
  const prevFetch = globalThis.fetch;

  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u.includes('/api/v1/statuses/m_uni_1/context')) {
      return new Response(
        JSON.stringify({
          ancestors: [],
          descendants: [
            {
              id: 'm_rep_1',
              in_reply_to_id: 'm_uni_1',
              created_at: '2026-11-19T14:01:00.000Z',
              content: '<p>Mastodon reply</p>',
              account: { id: 'f1', username: 'fedi_pal', acct: 'fedi_pal@fosstodon.org', display_name: 'Fedi Pal' },
              media_attachments: [],
            },
          ],
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (u.includes('/api/v1/statuses/m_uni_1')) {
      return new Response(
        JSON.stringify({
          id: 'm_uni_1',
          created_at: '2026-11-19T14:00:00.000Z',
          content: '<p>Root post</p>',
          account: { id: 'u_me', username: 'davy', acct: 'davy@mastodon.social', display_name: 'Davy' },
          media_attachments: [],
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    return new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } });
  };

  try {
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    await upsertSocialAccount(
      { id: 'fediverse:alice@mastodon.social', platform: 'fediverse', instanceUrl: 'https://mastodon.social', handle: 'alice', acct: 'alice@mastodon.social', userId: 'u1' },
      { accessToken: 'm_tok' }
    );

    const ctx = await fetchPostThread({
      id: 'mastodon:m_uni_1',
      protocol: 'mastodon',
      content_text: 'Root post',
      _meta: {
        mastodon: { statusId: 'm_uni_1', instanceUrl: 'https://mastodon.social' },
        linkedIds: { mastodonStatusId: 'm_uni_1' },
      },
    });
    const descIds = ctx.descendants.map((d) => d.item.id);
    assert.ok(descIds.includes('mastodon:m_rep_1'));
  } finally {
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    globalThis.fetch = prevFetch;
  }
});

test('Sovereign Sanctuary Feed harvester replaces whats-hot with topic/instance discovery and enforces dialectical anti-hegemonic sieve', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  clearHarvesterCacheForTests();
  const fetchedUrls = [];
  const nowIso = new Date().toISOString();

  globalThis.fetch = async (url) => {
    const u = String(url);
    fetchedUrls.push(u);

    if (u.includes('example-coop.social/api/v1/timelines/tag/cooperatives')) {
      return new Response(
        JSON.stringify([
          {
            id: 'm_marx_1',
            content: '<p>Democrats, Republicans, and neoliberal capitalism cannot reform away wage-slavery while private owners control the means of production. Build worker cooperatives and class struggle.</p>',
            created_at: nowIso,
            account: { id: 'u_coop', username: 'bakery', acct: 'bakery@example-coop.social', display_name: 'Bakery Collective' },
            favourites_count: 14,
            reblogs_count: 3,
            replies_count: 2,
          },
          {
            id: 'm_nyt_1',
            content: '<p>Must-read column on bipartisan Senate strategy https://www.nytimes.com/story</p>',
            created_at: nowIso,
            account: { id: 'u_nyt', username: 'beltway', acct: 'beltway@example-coop.social', display_name: 'Beltway' },
            card: { url: 'https://www.nytimes.com/2026/11/story.html', title: 'Senate moderates negotiate' },
            favourites_count: 5,
            reblogs_count: 1,
            replies_count: 0,
          },
        ]),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (u.includes('kolektiva.social/api/v1/trends/statuses')) {
      return new Response(
        JSON.stringify([
          {
            id: 'm_kol_1',
            content: '<p>Mutual aid tool library opened three blocks from the union hall.</p>',
            created_at: nowIso,
            account: { id: 'u_k1', username: 'solidarity', acct: 'solidarity@kolektiva.social', display_name: 'Solidarity' },
            favourites_count: 9,
            reblogs_count: 2,
            replies_count: 1,
          },
          {
            id: 'm_psyop_1',
            content: '<p>Anyone criticizing NATO rules-based international order is just tankies defending authoritarian regimes.</p>',
            created_at: nowIso,
            account: { id: 'u_p1', username: 'nafo_guy', acct: 'nafo@kolektiva.social', display_name: 'NAFO' },
            favourites_count: 40,
            reblogs_count: 5,
            replies_count: 0,
          },
        ]),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (u.includes('/api/fediverse/commons')) {
      return new Response(
        JSON.stringify({
          items: [
            {
              id: 'mastodon:comm_1',
              protocol: 'mastodon',
              content_text: 'Rank-and-file shop stewards ratified a democratic strike fund.',
              date_published: nowIso,
              author: { id: 'u_union', handle: 'union@kolektiva.social', name: 'Shop Steward', discoverable: true, indexable: true },
              metrics: { likes: 18, reposts: 4, replies: 2 },
              _meta: { mastodon: { statusId: 'comm_1', instanceUrl: 'https://kolektiva.social' } },
            },
            {
              id: 'mastodon:comm_2',
              protocol: 'mastodon',
              content_text: 'Open-source lathe controller firmware released for community maker spaces.',
              date_published: nowIso,
              author: { id: 'u_craft', handle: 'craft@fosstodon.org', name: 'Coop Foundry', discoverable: true, indexable: true },
              metrics: { likes: 11, reposts: 2, replies: 1 },
              _meta: { mastodon: { statusId: 'comm_2', instanceUrl: 'https://fosstodon.org' } },
            },
          ],
          hosts: ['kolektiva.social', 'fosstodon.org'],
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    return new Response('[]', { status: 200, headers: { 'content-type': 'application/json' } });
  };

  let feedCtrl = null;
  try {
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    resetConnectionStoreForTests();
    resetFeedStoreForTests();
    connectionStore.set({ mode: 'online', nodeUrl: 'http://127.0.0.1:5000' });

    await upsertSocialAccount(
      { id: 'fediverse:me@example-coop.social', platform: 'fediverse', instanceUrl: 'https://example-coop.social', handle: 'me', acct: 'me@example-coop.social', userId: 'u_me' },
      { accessToken: 'm_tok' }
    );
    await updateFeedTuning({
      discoveryChannels: ['cooperatives'],
      discoveryInstances: ['kolektiva.social'],
    }, { syncRemote: false });

    // Direct harvester verification
    const harvested = await harvestSanctuaryFeed({
      fediAuth: await getAuthenticatedAccount('fediverse'),
      tuning: feedStore.get().tuning,
    });
    const harvestedTexts = harvested.items.map((p) => p.content_text);
    assert.ok(harvestedTexts.some((t) => t.includes('means of production')));
    assert.ok(harvestedTexts.some((t) => t.includes('Mutual aid tool library')));
    assert.ok(harvestedTexts.some((t) => t.includes('democratic strike fund')));
    assert.ok(harvestedTexts.some((t) => t.includes('Open-source lathe controller')));

    assert.ok(fetchedUrls.some((u) => u.includes('/api/v1/timelines/tag/cooperatives')));
    assert.ok(fetchedUrls.some((u) => u.includes('kolektiva.social/api/v1/trends/statuses')));
    assert.ok(fetchedUrls.some((u) => u.includes('/api/fediverse/commons')));

    // Full Feed screen preserves the cooperative & craft posts
    const host = dom.document.createElement('div');
    dom.document.body.appendChild(host);
    feedCtrl = mountFeedScreen(host);
    await new Promise((r) => setTimeout(r, 60));

    assert.ok(host.textContent.includes('means of production'));
    assert.ok(host.textContent.includes('Mutual aid tool library'));
  } finally {
    feedCtrl?.destroy();
    clearHarvesterCacheForTests();
    resetMemoryStorageForTests();
    resetFeedStoreForTests();
    resetAuthStoreForTests();
    resetConnectionStoreForTests();
    globalThis.fetch = prevFetch;
    dom.restore();
  }
});

test('UserModal formats OAuth JSON retry errors cleanly and shell.css enforces modal text containment', async () => {
  const dom = installMockDom();
  let modal = null;
  try {
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    await enqueueLocalRetry({
      id: 'retry_fedi_1',
      protocol: 'fediverse',
      operation: 'publish',
      lastError:
        'Fediverse publish failed (400): {"error":{"message":"Rate limit exceeded.","code":200,"type":"OAuthException","fbtrace_id":"A_V9nKjl9qQa06wFPx_F164"}}',
    });

    modal = openUserModal();
    await new Promise((r) => setTimeout(r, 20));

    const retrySub = modal.dialog.querySelector('.retry-error-subtext');
    assert.ok(retrySub);
    assert.equal(retrySub.textContent, 'Fediverse publish failed (400): Rate limit exceeded.');
    assert.equal(retrySub.textContent.includes('fbtrace_id'), false);

    const css = fs.readFileSync(path.resolve(process.cwd(), 'packages/shell/web/assets/css/shell.css'), 'utf8');
    const modalStatusBlock = css.slice(css.indexOf('.classic-modal-status {'), css.indexOf('.classic-section-label'));
    assert.ok(modalStatusBlock.includes('overflow-wrap: anywhere;'));
    const feedbackBlock = css.slice(css.indexOf('.user-modal-feedback {'), css.indexOf('.account-connected-row'));
    assert.ok(feedbackBlock.includes('overflow-wrap: anywhere;'));
    assert.ok(feedbackBlock.includes('min-inline-size: 0;'));
    assert.ok(feedbackBlock.includes('max-inline-size: 100%;'));
    const retryBannerBlock = css.slice(css.indexOf('.bridge-retry-msg {'), css.indexOf('.search-landmark'));
    assert.ok(retryBannerBlock.includes('overflow-wrap: break-word;'));
    assert.ok(retryBannerBlock.includes('min-inline-size: 0;'));
    const composeStatusBlock = css.slice(css.indexOf('.modal-card.compose-sheet-card p.compose-status-msg {'), css.indexOf('.compose-footer-left'));
    assert.ok(composeStatusBlock.includes('overflow-wrap: break-word;'));
  } finally {
    modal?.close();
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    dom.restore();
  }
});

test('Profile screen replaces Pinned tab with Boosts and pins posts to top of Posts', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  const calls = [];
  let p2Pinned = false;
  let mastoUnboosted = false;

  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    const method = (init.method || 'GET').toUpperCase();
    calls.push({ url: u, method, body: init.body });

    if (u.includes('/api/v1/accounts/verify_credentials')) {
      return new Response(
        JSON.stringify({
          id: 'u1',
          username: 'alice',
          acct: 'alice',
          display_name: 'Alice',
          note: '<p>Worker coop builder</p>',
          followers_count: 10,
          following_count: 5,
          statuses_count: 12,
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }

    if (u.includes('/api/v1/statuses/p_own_2/pin')) {
      p2Pinned = true;
      return new Response(
        JSON.stringify({
          id: 'p_own_2',
          pinned: true,
          content: '<p>Latest thought</p>',
          created_at: '2026-11-20T10:00:00.000Z',
          account: { id: 'u1', username: 'alice', acct: 'alice@mastodon.social', display_name: 'Alice' },
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }

    if (u.includes('/api/v1/statuses/rb_target_1/unreblog')) {
      mastoUnboosted = true;
      return new Response(
        JSON.stringify({
          id: 'rb_target_1',
          reblogged: false,
          reblogs_count: 4,
          content: '<p>Mastodon Boosted Post</p>',
          created_at: '2026-11-18T08:00:00.000Z',
          account: { id: 'other_m1', username: 'comrade', acct: 'comrade@mas.to', display_name: 'Comrade' },
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }

    if (u.includes('/api/v1/accounts/u1/statuses')) {
      const parsed = new URL(u);
      if (parsed.searchParams.get('pinned') === 'true') {
        const pinnedRows = [
          {
            id: 'p_pin_1',
            pinned: true,
            content: '<p>Pinned manifesto</p>',
            created_at: '2026-11-10T10:00:00.000Z',
            account: { id: 'u1', username: 'alice', acct: 'alice@mastodon.social', display_name: 'Alice' },
          },
        ];
        if (p2Pinned) {
          pinnedRows.push({
            id: 'p_own_2',
            pinned: true,
            content: '<p>Latest thought</p>',
            created_at: '2026-11-20T10:00:00.000Z',
            account: { id: 'u1', username: 'alice', acct: 'alice@mastodon.social', display_name: 'Alice' },
          });
        }
        return new Response(JSON.stringify(pinnedRows), { status: 200, headers: { 'content-type': 'application/json' } });
      }
      if (parsed.searchParams.get('only_media') === 'true') {
        return new Response(
          JSON.stringify([
            {
              id: 'p_media_1',
              content: '<p>Authored photo</p>',
              created_at: '2026-11-19T12:00:00.000Z',
              account: { id: 'u1', username: 'alice', acct: 'alice@mastodon.social', display_name: 'Alice' },
              media_attachments: [{ id: 'm1', type: 'image', url: 'https://cdn.example/own.jpg', preview_url: 'https://cdn.example/own.jpg' }],
            },
          ]),
          { status: 200, headers: { 'content-type': 'application/json' } }
        );
      }
      if (parsed.searchParams.get('exclude_replies') === 'true') {
        return new Response(
          JSON.stringify([
            {
              id: 'p_own_2',
              pinned: p2Pinned,
              content: '<p>Latest thought</p>',
              created_at: '2026-11-20T10:00:00.000Z',
              account: { id: 'u1', username: 'alice', acct: 'alice@mastodon.social', display_name: 'Alice' },
            },
            {
              id: 'p_pin_1',
              pinned: true,
              content: '<p>Pinned manifesto</p>',
              created_at: '2026-11-10T10:00:00.000Z',
              account: { id: 'u1', username: 'alice', acct: 'alice@mastodon.social', display_name: 'Alice' },
            },
          ]),
          { status: 200, headers: { 'content-type': 'application/json' } }
        );
      }
      if (parsed.searchParams.get('exclude_reblogs') === 'true') {
        return new Response(
          JSON.stringify([
            {
              id: 'p_rep_1',
              in_reply_to_id: 'other_post_9',
              content: '<p>Mastodon reply note</p>',
              created_at: '2026-11-20T08:30:00.000Z',
              account: { id: 'u1', username: 'alice', acct: 'alice@mastodon.social', display_name: 'Alice' },
            },
            {
              id: 'p_own_2',
              content: '<p>Latest thought</p>',
              created_at: '2026-11-20T10:00:00.000Z',
              account: { id: 'u1', username: 'alice', acct: 'alice@mastodon.social', display_name: 'Alice' },
            },
          ]),
          { status: 200, headers: { 'content-type': 'application/json' } }
        );
      }
      return new Response(
        JSON.stringify([
          {
            id: 'p_own_2',
            content: '<p>Latest thought</p>',
            created_at: '2026-11-20T10:00:00.000Z',
            account: { id: 'u1', username: 'alice', acct: 'alice@mastodon.social', display_name: 'Alice' },
          },
          {
            id: 'wrap_m2',
            created_at: '2026-11-20T12:00:00.000Z',
            account: { id: 'u1', username: 'alice', acct: 'alice@mastodon.social', display_name: 'Alice' },
            reblog: {
              id: 'rb_target_2',
              content: '<p>Newer Federated Boost</p>',
              created_at: '2026-11-19T05:00:00.000Z',
              reblogged: true,
              reblogs_count: 3,
              account: { id: 'other_m2', username: 'friend', acct: 'friend@hachyderm.io', display_name: 'Friend' },
            },
          },
          ...(mastoUnboosted
            ? []
            : [
                {
                  id: 'wrap_m1',
                  created_at: '2026-11-20T11:30:00.000Z',
                  account: { id: 'u1', username: 'alice', acct: 'alice@mastodon.social', display_name: 'Alice' },
                  reblog: {
                    id: 'rb_target_1',
                    content: '<p>Mastodon Boosted Post</p>',
                    created_at: '2026-11-18T08:00:00.000Z',
                    reblogged: true,
                    reblogs_count: 5,
                    account: { id: 'other_m1', username: 'comrade', acct: 'comrade@mas.to', display_name: 'Comrade' },
                  },
                },
              ]),
        ]),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }

    return new Response(JSON.stringify({}), { status: 200, headers: { 'content-type': 'application/json' } });
  };

  let profCtrl = null;
  try {
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    await upsertSocialAccount(
      {
        id: 'fediverse:alice@mastodon.social',
        platform: 'fediverse',
        instanceUrl: 'https://mastodon.social',
        handle: 'alice',
        acct: 'alice@mastodon.social',
        displayName: 'Alice',
        userId: 'u1',
      },
      { accessToken: 'tok_u1' }
    );

    const doc = dom.document;
    const host = doc.createElement('div');
    doc.body.appendChild(host);
    profCtrl = mountProfileScreen(host, {});
    await new Promise((r) => setTimeout(r, 80));

    // Accessible tablist/tab/tabpanel semantics with Boosts instead of Pinned
    const tablist = host.querySelector('.profile-sub-tabs');
    assert.equal(tablist.getAttribute('role'), 'tablist');
    assert.equal(tablist.getAttribute('focusgroup'), 'tablist nomemory');
    const tabs = Array.from(tablist.querySelectorAll('[role="tab"]'));
    assert.deepEqual(tabs.map((t) => t.textContent), ['Posts', 'Replies', 'Media', 'Boosts']);
    assert.equal(tabs[0].getAttribute('aria-selected'), 'true');
    assert.equal(tabs[3].getAttribute('aria-selected'), 'false');

    const panel = host.querySelector('.profile-posts-list');
    assert.equal(panel.getAttribute('role'), 'tabpanel');
    assert.equal(panel.getAttribute('aria-labelledby'), 'profile-tab-posts');

    // Keyboard arrow navigation moves focus across tabs without auto-fetching
    tabs[0].focus();
    tabs[0].dispatchEvent(Object.assign(new Event('keydown', { bubbles: true }), { key: 'ArrowRight' }));
    assert.equal(doc.activeElement, tabs[1]);
    tabs[1].dispatchEvent(Object.assign(new Event('keydown', { bubbles: true }), { key: 'End' }));
    assert.equal(doc.activeElement, tabs[3]);

    // Posts tab places Pinned manifesto first even though Latest thought is newer
    let cards = Array.from(panel.querySelectorAll('article.post-card'));
    assert.equal(cards.length, 2);
    assert.ok(cards[0].textContent.includes('Pinned post'));
    assert.ok(cards[0].textContent.includes('Pinned manifesto'));
    assert.ok(cards[1].textContent.includes('Latest thought'));

    // Pinning Latest thought updates card banner live on Posts
    const pinItemBtn = Array.from(cards[1].querySelectorAll('.post-context-menuitem')).find((b) =>
      b.textContent.includes('Pin to Profile')
    );
    assert.ok(pinItemBtn);
    pinItemBtn.click();
    await new Promise((r) => setTimeout(r, 25));
    cards = Array.from(panel.querySelectorAll('article.post-card'));
    assert.ok(cards.every((c) => c.textContent.includes('Pinned post')));

    // Replies tab shows Mastodon replies and excludes non-reply posts
    tabs[1].click();
    await new Promise((r) => setTimeout(r, 40));
    assert.equal(tabs[1].getAttribute('aria-selected'), 'true');
    assert.equal(panel.getAttribute('aria-labelledby'), 'profile-tab-replies');
    assert.ok(panel.textContent.includes('Mastodon reply note'));
    assert.equal(panel.textContent.includes('Latest thought'), false);

    // Media tab shows authored media only
    tabs[2].click();
    await new Promise((r) => setTimeout(r, 40));
    assert.ok(panel.textContent.includes('Authored photo'));

    // Boosts tab shows Mastodon boosts ordered newest-boosted first
    tabs[3].click();
    await new Promise((r) => setTimeout(r, 40));
    assert.equal(panel.getAttribute('aria-labelledby'), 'profile-tab-boosts');
    const boostCards = Array.from(panel.querySelectorAll('article.post-card'));
    assert.equal(boostCards.length, 2);
    assert.ok(boostCards[0].textContent.includes('Newer Federated Boost'));
    assert.ok(boostCards[1].textContent.includes('Mastodon Boosted Post'));
    assert.equal(panel.textContent.includes('Latest thought'), false);

    // Unboosting Mastodon boost removes it immediately from the Boosts tab
    boostCards[1].querySelector('.post-action-repost').click();
    await new Promise((r) => setTimeout(r, 25));
    assert.ok(calls.some((c) => c.url.includes('/api/v1/statuses/rb_target_1/unreblog')));
    assert.equal(panel.querySelectorAll('article.post-card').length, 1);
    assert.equal(panel.textContent.includes('Mastodon Boosted Post'), false);
    assert.ok(panel.textContent.includes('Newer Federated Boost'));
  } finally {
    profCtrl?.destroy();
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    globalThis.fetch = prevFetch;
    dom.restore();
  }
});

test('Unsupported post actions are disabled across Mastodon visibility & disconnected states (PostCard, Feed, and Activity)', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response('[]', { status: 200, headers: { 'content-type': 'application/json' } });

  let feedCtrl = null;
  let actCtrl = null;

  try {
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    resetFeedStoreForTests();
    resetActivityStoreForTests();
    resetConnectionStoreForTests();

    await upsertSocialAccount(
      { id: 'fediverse:alice@mastodon.social', platform: 'fediverse', instanceUrl: 'https://mastodon.social', userId: 'm_me', acct: 'alice@mastodon.social', handle: 'alice' },
      { accessToken: 'm_tok' }
    );

    const mastoDirectPost = toUnifiedItem({
      id: 'mastodon:m_dm_1',
      protocol: 'mastodon',
      content_text: 'Private mention',
      date_published: '2026-11-20T09:20:00.000Z',
      author: { id: 'm_other', name: 'Peer', handle: 'peer@mastodon.social' },
      _meta: { mastodon: { statusId: 'm_dm_1', visibility: 'direct' } },
    });
    const mastoForeignPriv = toUnifiedItem({
      id: 'mastodon:m_priv_foreign',
      protocol: 'mastodon',
      content_text: 'Followers only peer',
      date_published: '2026-11-20T09:21:00.000Z',
      author: { id: 'm_other', name: 'Peer', handle: 'peer@mastodon.social' },
      _meta: { mastodon: { statusId: 'm_priv_foreign', visibility: 'private' } },
    });
    const mastoOwnPriv = toUnifiedItem({
      id: 'mastodon:m_priv_own',
      protocol: 'mastodon',
      content_text: 'Own followers only',
      date_published: '2026-11-20T09:22:00.000Z',
      author: { id: 'm_me', name: 'Alice', handle: 'alice@mastodon.social' },
      _meta: { mastodon: { statusId: 'm_priv_own', visibility: 'private' } },
    });

    setStreamItems('feed', [mastoDirectPost, mastoForeignPriv]);
    setStreamItems('following', [mastoOwnPriv]);
    const feedHost = dom.document.createElement('div');
    dom.document.body.appendChild(feedHost);
    feedCtrl = mountFeedScreen(feedHost);

    const dmCard = feedHost.querySelector('article.post-card[data-post-id="mastodon:m_dm_1"]');
    assert.equal(dmCard.querySelector('.post-action-like').disabled, false);
    assert.equal(dmCard.querySelector('.post-action-reply').disabled, false);
    assert.equal(dmCard.querySelector('.post-action-repost').disabled, true);

    const foreignPrivCard = feedHost.querySelector('article.post-card[data-post-id="mastodon:m_priv_foreign"]');
    assert.equal(foreignPrivCard.querySelector('.post-action-repost').disabled, true);

    feedHost.querySelector('.stage-tab-btn[data-stream="following"]').click();
    const ownPrivCard = feedHost.querySelector('article.post-card[data-post-id="mastodon:m_priv_own"]');
    assert.equal(ownPrivCard.querySelector('.post-action-repost').disabled, false);

    // Disconnecting all accounts disables disconnected protocol controls across capabilities
    resetAuthStoreForTests();
    const mastoPubPost = toUnifiedItem({
      id: 'mastodon:m_pub_1',
      protocol: 'mastodon',
      content_text: 'Public Mastodon post',
      author: { id: 'm_pub', handle: 'pub@mastodon.social' },
      _meta: { mastodon: { statusId: 'm_pub_1', instanceUrl: 'https://mastodon.social' } },
    });
    const disconnCard = createPostCard(mastoPubPost, { onToggleLike: () => {}, onReply: () => {}, onToggleRepost: () => {} });
    assert.equal(disconnCard.querySelector('.post-action-like').disabled, true);
    assert.equal(disconnCard.querySelector('.post-action-reply').disabled, true);
    assert.equal(disconnCard.querySelector('.post-action-repost').disabled, true);
    assert.equal(getPostActionCapabilities(mastoPubPost).reply.enabled, false);

    // Connecting Mastodon enables capabilities live
    await upsertSocialAccount(
      { id: 'fediverse:alice@mastodon.social', platform: 'fediverse', instanceUrl: 'https://mastodon.social', userId: 'm_me', acct: 'alice@mastodon.social' },
      { accessToken: 'm_tok' }
    );
    assert.equal(getPostActionCapabilities(mastoPubPost).reply.enabled, true);
  } finally {
    feedCtrl?.destroy();
    actCtrl?.destroy();
    resetActivityStoreForTests();
    resetFeedStoreForTests();
    resetConnectionStoreForTests();
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    globalThis.fetch = prevFetch;
    dom.restore();
  }
});

test('PostCard context menu shows Interested, Not Interested, Mute Account, and Block Account (omitting View Profile & Follow/Unfollow) with slight algorithm nudges & keyboard nav', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response('[]', { status: 200, headers: { 'content-type': 'application/json' } });

  let feedCtrl = null;
  let clickedAuthor = null;

  try {
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    resetFeedStoreForTests();
    resetConnectionStoreForTests();

    await upsertSocialAccount(
      { id: 'fediverse:alice@mastodon.social', platform: 'fediverse', instanceUrl: 'https://mastodon.social', userId: 'm_me', acct: 'alice@mastodon.social', handle: 'alice' },
      { accessToken: 'm_tok' }
    );

    const post1 = toUnifiedItem({
      id: 'mastodon:m_ctx_1',
      protocol: 'mastodon',
      content_text: 'Long-form notes on decentralized open infrastructure and worker cooperatives across regions.',
      date_published: '2026-11-20T09:00:00.000Z',
      author: { id: 'm_p1', name: 'Comrade P1', handle: 'p1@mastodon.social' },
      metrics: { likes: 5, replies: 1, reposts: 0 },
      _meta: { mastodon: { statusId: 'm_ctx_1' } },
    });
    const post2 = toUnifiedItem({
      id: 'mastodon:m_ctx_2',
      protocol: 'mastodon',
      content_text: 'Short reactionary outrage rant on cable pundits',
      date_published: '2026-11-20T09:05:00.000Z',
      author: { id: 'm_mundowav', name: 'mundowav', handle: 'mundowav@mastodon.social' },
      metrics: { likes: 300, replies: 10, reposts: 50 },
      _meta: { mastodon: { statusId: 'm_ctx_2' } },
    });
    const post3 = toUnifiedItem({
      id: 'mastodon:m_peer_3',
      protocol: 'mastodon',
      content_text: 'Third post for order stability check',
      date_published: '2026-11-20T08:50:00.000Z',
      author: { id: 'm_3', name: 'Peer 3', handle: 'peer3@mastodon.social' },
      _meta: { mastodon: { statusId: 'm_peer_3' } },
    });

    setStreamItems('feed', [post2, post1, post3]);
    const feedHost = dom.document.createElement('div');
    dom.document.body.appendChild(feedHost);
    feedCtrl = mountFeedScreen(feedHost, {
      onSelectAuthor: (author) => {
        clickedAuthor = author;
      },
    });

    const p1Card = feedHost.querySelector('article.post-card[data-post-id="mastodon:m_ctx_1"]');
    assert.ok(p1Card);
    const menuPanel = p1Card.querySelector('.post-context-menu');
    assert.equal(menuPanel.getAttribute('focusgroup'), 'menu nomemory');
    assert.ok(menuPanel.querySelector('hr.post-context-sep'));
    const labels = [...p1Card.querySelectorAll('.post-context-menuitem')].map((b) => b.textContent);
    assert.deepEqual(labels, ['Interested', 'Not Interested', 'Mute Account', 'Block Account']);
    assert.equal(labels.includes('View Profile'), false);
    assert.equal(labels.includes('Follow / Unfollow'), false);
    assert.equal(labels.includes('Add / Remove from Lists'), false);

    // Author name click still invokes onSelectAuthor
    p1Card.querySelector('.post-author-meta').click();
    assert.equal(clickedAuthor?.handle, 'p1@mastodon.social');

    // Keyboard ArrowDown opens menu and focuses first item; Escape closes & restores focus to trigger
    const moreBtn = p1Card.querySelector('.post-more-btn');
    const menuPopover = p1Card.querySelector('.post-menu-popover');
    assert.ok(menuPopover && menuPanel.parentElement === menuPopover && moreBtn.parentElement === menuPopover.parentElement);
    p1Card.classList.add('is-below-fold');
    moreBtn.focus();
    moreBtn.dispatchEvent(Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'ArrowDown' }));
    assert.equal(menuPanel.hidden, false);
    assert.equal(moreBtn.getAttribute('aria-expanded'), 'true');
    assert.equal(p1Card.classList.contains('has-open-menu'), true);
    assert.equal(dom.document.activeElement.textContent, 'Interested');
    menuPanel.dispatchEvent(Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Escape' }));
    assert.equal(menuPanel.hidden, true);
    assert.equal(p1Card.classList.contains('has-open-menu'), false);
    p1Card.classList.remove('is-below-fold');
    assert.equal(dom.document.activeElement, moreBtn);

    const initialIds = [...feedHost.querySelectorAll('article.post-card')].map((el) => el.dataset.postId);

    // Click Interested on post1 -> boosts affinity (+3.5) & tasteMemory (3.5), updates label to 'Interested ✓', keeps card order
    const intBtn = [...p1Card.querySelectorAll('.post-context-menuitem')].find((b) => b.textContent === 'Interested');
    intBtn.click();
    await new Promise((r) => setTimeout(r, 25));

    assert.equal(feedStore.get().interactedAuthors['mastodon:p1@mastodon.social'], 3.5);
    assert.equal(feedStore.get().tasteMemory.positive[0]?.weight, 3.5);
    assert.deepEqual(
      [...feedHost.querySelectorAll('article.post-card')].map((el) => el.dataset.postId),
      initialIds,
      'Interested feedback must not shuffle currently rendered feed cards'
    );
    const updatedP1Card = feedHost.querySelector('article.post-card[data-post-id="mastodon:m_ctx_1"]');
    assert.ok([...updatedP1Card.querySelectorAll('.post-context-menuitem')].some((b) => b.textContent === 'Interested ✓'));

    // Click Not Interested on post2 -> negative affinity (-4.5), dismisses post2 immediately without shuffling post1/post3
    const p2Card = feedHost.querySelector('article.post-card[data-post-id="mastodon:m_ctx_2"]');
    const notIntBtn = [...p2Card.querySelectorAll('.post-context-menuitem')].find((b) => b.textContent === 'Not Interested');
    notIntBtn.click();
    await new Promise((r) => setTimeout(r, 25));

    assert.equal(feedStore.get().interactedAuthors['mastodon:mundowav@mastodon.social'], -4.5);
    assert.equal(feedStore.get().tasteMemory.negative[0]?.weight, 4);
    assert.ok((feedStore.get().dismissedPostIds || []).includes('mastodon:m_ctx_2'));
    assert.equal(
      feedHost.querySelector('article.post-card[data-post-id="mastodon:m_ctx_2"]'),
      null
    );
    assert.deepEqual(
      [...feedHost.querySelectorAll('article.post-card')].map((el) => el.dataset.postId),
      ['mastodon:m_ctx_1', 'mastodon:m_peer_3']
    );

    // Hydrate tuning/dismissed state across reload and confirm dismissed post stays hidden & downvoted author ranks lower
    const futureMundowav = toUnifiedItem({
      id: 'mastodon:m_ctx_3',
      protocol: 'mastodon',
      content_text: 'New post from mundowav',
      date_published: '2026-11-20T09:10:00.000Z',
      author: { id: 'm_mundowav', name: 'mundowav', handle: 'mundowav@mastodon.social' },
      _meta: { mastodon: { statusId: 'm_ctx_3' } },
    });
    const futureP1 = toUnifiedItem({
      id: 'mastodon:m_ctx_4',
      protocol: 'mastodon',
      content_text: 'Follow-up post from Comrade P1',
      date_published: '2026-11-20T09:09:00.000Z',
      author: { id: 'm_p1', name: 'Comrade P1', handle: 'p1@mastodon.social' },
      _meta: { mastodon: { statusId: 'm_ctx_4' } },
    });
    const rankedFuture = rankFeedItems([futureMundowav, futureP1], feedStore.get().tuning, {
      nowMs: Date.parse('2026-11-20T09:11:00.000Z'),
      interactedAuthors: feedStore.get().interactedAuthors,
    });
    assert.equal(rankedFuture[0].id, futureP1.id);

    // Simulated reload keeps dismissedPostIds & hides post2 even if returned again by stream
    feedCtrl.destroy();
    feedCtrl = null;
    resetFeedStoreForTests();
    await hydrateFeedTuning();
    assert.ok((feedStore.get().dismissedPostIds || []).includes('mastodon:m_ctx_2'));
    setStreamItems('feed', [post2, futureP1]);
    const feedHost2 = dom.document.createElement('div');
    dom.document.body.appendChild(feedHost2);
    feedCtrl = mountFeedScreen(feedHost2);
    assert.equal(
      feedHost2.querySelector('article.post-card[data-post-id="mastodon:m_ctx_2"]'),
      null
    );
    assert.ok(feedHost2.querySelector('article.post-card[data-post-id="mastodon:m_ctx_4"]'));
  } finally {
    feedCtrl?.destroy();
    resetFeedStoreForTests();
    resetConnectionStoreForTests();
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    globalThis.fetch = prevFetch;
    dom.restore();
  }
});

test('Unified loading states, instant Settings Moderation rendering + scoped mutations, and deduplicated search', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  let settingsModal = null;
  let searchCtrl = null;

  try {
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    resetFeedStoreForTests();
    resetConnectionStoreForTests();
    resetModerationCacheForTests();

    const doc = dom.document;
    // 1. createLoadingState size/inline variants + updateLoadingStateLabel
    const compactLoader = createLoadingState('Loading replies…', { doc, size: 'compact' });
    assert.equal(compactLoader.classList.contains('is-compact'), true);
    assert.equal(compactLoader.classList.contains('is-inline'), false);
    const compactSpinner = compactLoader.querySelector('progress.loading-spinner');
    assert.ok(compactSpinner);
    assert.equal(compactSpinner.getAttribute('value'), null);

    const inlineLoader = createLoadingState('Indexing…', { doc, inline: true });
    assert.equal(inlineLoader.classList.contains('is-inline'), true);
    updateLoadingStateLabel(inlineLoader, 'Scraping URL…');
    assert.equal(inlineLoader.querySelector('.loading-state-label')?.textContent, 'Scraping URL…');
    assert.equal(inlineLoader.querySelector('progress.loading-spinner')?.getAttribute('aria-label'), 'Scraping URL…');

    // 2. SettingsModal -> Moderation renders cached Keyword Filters & Feed Algorithm synchronously (0ms)
    // and keeps Muted/Blocked sections on unified <progress> spinners without blocking or re-fetching on filter edits
    await upsertSocialAccount(
      {
        id: 'fediverse:davy@mastodon.social',
        platform: 'fediverse',
        instanceUrl: 'https://mastodon.social',
        handle: 'davy',
        acct: 'davy@mastodon.social',
        displayName: 'Davy',
        userId: 'u_davy',
      },
      { accessToken: 'tok_davy' }
    );
    setFilterRules([{ id: 'flt_pre', phrase: 'crypto', title: 'crypto', filter_action: 'hide' }]);

    let mutesCalls = 0;
    let blocksCalls = 0;
    let releaseModerationNetwork = null;
    const modNetworkGate = new Promise((resolve) => {
      releaseModerationNetwork = resolve;
    });

    globalThis.fetch = async (url, init = {}) => {
      const u = String(url);
      const method = String(init?.method || 'GET').toUpperCase();
      if (u.includes('/api/v1/mutes')) {
        mutesCalls += 1;
        await modNetworkGate;
        return new Response(JSON.stringify([]), { status: 200, headers: { 'content-type': 'application/json' } });
      }
      if (u.includes('/api/v1/blocks')) {
        blocksCalls += 1;
        await modNetworkGate;
        return new Response(JSON.stringify([]), { status: 200, headers: { 'content-type': 'application/json' } });
      }
      if (u.includes('/api/v2/filters') && method === 'GET') {
        await modNetworkGate;
        return new Response(
          JSON.stringify([{ id: 'flt_pre', title: 'crypto', filter_action: 'hide', keywords: [{ keyword: 'crypto' }] }]),
          { status: 200, headers: { 'content-type': 'application/json' } }
        );
      }
      if (u.includes('/api/v2/filters') && method === 'POST') {
        return new Response(
          JSON.stringify({ id: 'flt_new', title: 'ads', filter_action: 'hide', keywords: [{ keyword: 'ads' }] }),
          { status: 200, headers: { 'content-type': 'application/json' } }
        );
      }
      if (u.includes('/api/v2/filters/') && method === 'DELETE') {
        return new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } });
      }
      return new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } });
    };

    settingsModal = openSettingsModal({ initialTab: 'moderation' });

    // Synchronous check BEFORE network promises resolve:
    assert.equal(settingsModal.dialog.textContent.includes('Loading Moderation Rules'), false);
    assert.ok(settingsModal.dialog.textContent.includes('Tune Feed...'));
    const syncChips = settingsModal.dialog.querySelectorAll('.moderation-filter-chip');
    assert.equal(syncChips.length, 1);
    assert.equal(syncChips[0].querySelector('.moderation-filter-chip-label')?.textContent, 'crypto');
    assert.equal(settingsModal.dialog.querySelectorAll('.loading-state-card progress.loading-spinner').length, 2);

    releaseModerationNetwork();
    await new Promise((r) => setTimeout(r, 35));
    assert.equal(mutesCalls, 1);
    assert.equal(blocksCalls, 1);
    assert.equal(settingsModal.dialog.querySelectorAll('.loading-state-card progress.loading-spinner').length, 0);
    assert.ok(settingsModal.dialog.textContent.includes('No muted accounts.'));
    assert.ok(settingsModal.dialog.textContent.includes('No blocked accounts.'));

    // Adding & deleting a keyword filter mutates chips in-place without re-fetching mutes/blocks
    const phraseIn = settingsModal.dialog.querySelector('#moderation-filter-phrase');
    phraseIn.value = 'ads';
    phraseIn.parentNode.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    await new Promise((r) => setTimeout(r, 25));
    assert.equal(settingsModal.dialog.querySelectorAll('.moderation-filter-chip').length, 2);
    assert.equal(mutesCalls, 1);
    assert.equal(blocksCalls, 1);

    settingsModal.dialog.querySelector('.moderation-filter-chip-remove').click();
    await new Promise((r) => setTimeout(r, 25));
    assert.equal(settingsModal.dialog.querySelectorAll('.moderation-filter-chip').length, 1);
    assert.equal(mutesCalls, 1);
    assert.equal(blocksCalls, 1);
    settingsModal.close();
    settingsModal = null;

    // 3. mountSearchScreen deduplicates Mastodon account results cleanly
    resetModerationCacheForTests();
    let searchCalls = 0;
    globalThis.fetch = async (url) => {
      const u = String(url);
      if (u.includes('/api/v2/search')) {
        searchCalls += 1;
        return new Response(
          JSON.stringify({
            accounts: [
              { id: 'acc_coop', username: 'coop', acct: 'coop@mastodon.social', display_name: 'Coop Guild', avatar: '' },
            ],
            statuses: [],
            hashtags: [],
          }),
          { status: 200, headers: { 'content-type': 'application/json' } }
        );
      }
      if (u.includes('/api/v1/accounts/relationships')) {
        return new Response(JSON.stringify([{ id: 'acc_coop', following: false }]), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        });
      }
      return new Response(JSON.stringify({ accounts: [], statuses: [], hashtags: [] }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    };

    const searchHost = doc.createElement('div');
    doc.body.appendChild(searchHost);
    searchCtrl = mountSearchScreen(searchHost, {});
    const searchIn = searchHost.querySelector('#global-search-input');
    searchIn.value = 'coop';
    searchHost.querySelector('.search-bar-form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    await new Promise((r) => setTimeout(r, 35));
    assert.equal(searchCalls, 1);
    assert.equal(searchHost.querySelectorAll('.search-account-row').length, 1);
    assert.ok(searchHost.textContent.includes('Coop Guild'));
  } finally {
    settingsModal?.close();
    searchCtrl?.destroy();
    resetModerationCacheForTests();
    resetFeedStoreForTests();
    resetConnectionStoreForTests();
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    globalThis.fetch = prevFetch;
    dom.restore();
  }
});

test('Sovereign Feed v3 blends Following + 2nd-degree graph + learned taste, ranks multi-signal out of the box, tracks dwell/skip signals without DOM shuffle, and resets learned taste', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  const prevIO = globalThis.IntersectionObserver;
  const nowMs = Date.now();
  const isoMinsAgo = (m) => new Date(nowMs - m * 60_000).toISOString();
  const fetchedUrls = [];
  const ioInstances = [];

  class MockIntersectionObserver {
    constructor(callback, options = {}) {
      this.callback = callback;
      this.options = options;
      this.observed = new Set();
      ioInstances.push(this);
    }
    observe(target) {
      this.observed.add(target);
    }
    unobserve(target) {
      this.observed.delete(target);
    }
    disconnect() {
      this.observed.clear();
    }
    trigger(entries) {
      this.callback(entries, this);
    }
  }
  globalThis.IntersectionObserver = MockIntersectionObserver;

  globalThis.fetch = async (url) => {
    const u = String(url);
    fetchedUrls.push(u);

    if (u.includes('/api/v1/timelines/home')) {
      return new Response(
        JSON.stringify([
          {
            id: 'fedi_follow_1',
            uri: 'tag:example-coop.social:fedi_follow_1',
            url: 'https://example-coop.social/users/ally/statuses/fedi_follow_1',
            created_at: isoMinsAgo(6),
            content: '<p>Cooperative foundry machining notes from our followed guild workshop.</p>',
            favourites_count: 3,
            reblogs_count: 1,
            replies_count: 2,
            account: { id: 'acc_ally', username: 'ally', acct: 'ally@example-coop.social', display_name: 'Ally' },
          },
          {
            id: 'fedi_boost_wrap_1',
            created_at: isoMinsAgo(5),
            account: { id: 'acc_ally', username: 'ally', acct: 'ally@example-coop.social', display_name: 'Ally' },
            reblog: {
              id: 'second_deg_boost_1',
              uri: 'tag:fosstodon.org:second_deg_boost_1',
              url: 'https://fosstodon.org/@friend2/1',
              created_at: isoMinsAgo(5),
              content: '<p>Community repair cafe schematic repository and parts catalog released.</p>',
              favourites_count: 9,
              reblogs_count: 3,
              replies_count: 4,
              account: { id: 'acc_friend2', username: 'friend2', acct: 'friend2@fosstodon.org', display_name: 'Friend Two' },
            },
          },
        ]),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (u.includes('/api/v1/timelines/tag/agroecology')) {
      return new Response(
        JSON.stringify([
          {
            id: 'taste_disco_1',
            uri: 'tag:example-coop.social:taste_disco_1',
            url: 'https://example-coop.social/@disco1/1',
            created_at: isoMinsAgo(4),
            content: '<p>Practical agroecology soil sensor calibration field logs from cooperative plots.</p>',
            favourites_count: 8,
            reblogs_count: 1,
            replies_count: 2,
            account: { id: 'acc_disco1', username: 'disco1', acct: 'disco1@example-coop.social', display_name: 'Agro Guild' },
          },
        ]),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (u.includes('/api/v1/accounts/lookup')) {
      return new Response(
        JSON.stringify({ id: 'acc_ally', acct: 'ally@example-coop.social', username: 'ally', display_name: 'Ally' }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (u.includes('/api/v1/accounts/acc_ally/statuses')) {
      return new Response('[]', { status: 200, headers: { 'content-type': 'application/json' } });
    }
    if (u.includes('/api/v1/timelines/public')) {
      return new Response(
        JSON.stringify([
          {
            id: 'fedi_follow_1',
            uri: 'tag:example-coop.social:fedi_follow_1',
            url: 'https://example-coop.social/users/ally/statuses/fedi_follow_1',
            created_at: isoMinsAgo(6),
            content: '<p>Cooperative foundry machining notes from our followed guild workshop.</p>',
            favourites_count: 3,
            reblogs_count: 1,
            replies_count: 2,
            account: { id: 'acc_ally', username: 'ally', acct: 'ally@example-coop.social', display_name: 'Ally' },
          },
        ]),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    return new Response('[]', { status: 200, headers: { 'content-type': 'application/json' } });
  };

  let feedCtrl = null;
  let tuningHandle = null;
  try {
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    resetConnectionStoreForTests();
    resetFeedStoreForTests();
    clearHarvesterCacheForTests();

    // 1. Unauthenticated harvest never touches Following endpoints
    const unauthHarvest = await harvestSanctuaryFeed({
      fediAuth: null,
      tuning: DEFAULT_FEED_TUNING,
    });
    assert.ok(Array.isArray(unauthHarvest.items));
    assert.equal(fetchedUrls.some((u) => u.includes('/api/v1/timelines/home')), false);

    // 2. Authenticated harvest separates Following from Feed and harvests 2-hop Home boosts + learned taste tags
    fetchedUrls.length = 0;
    clearHarvesterCacheForTests();
    await upsertSocialAccount(
      { id: 'fediverse:me@example-coop.social', platform: 'fediverse', instanceUrl: 'https://example-coop.social', handle: 'me', acct: 'me@example-coop.social', userId: 'u_me' },
      { accessToken: 'm_tok' }
    );

    const tasteTopics = extractLearnedTasteTopics({
      positive: [
        { text: 'Agroecology soil sensor field calibration notes', weight: 1.0 },
        { text: 'Watershed agroecology cooperative bylaws', weight: 0.9 },
      ],
      negative: [{ text: 'Sponsored celebrity gossip thread', weight: 1.0 }],
    });
    assert.ok(tasteTopics.includes('agroecology'));

    const authHarvest = await harvestSanctuaryFeed({
      fediAuth: await getAuthenticatedAccount('fediverse'),
      tuning: DEFAULT_FEED_TUNING,
      interactedAuthors: { 'mastodon:ally@example-coop.social': 3.5 },
      tasteMemory: {
        positive: [
          { text: 'Agroecology soil sensor field calibration notes', weight: 1.0 },
          { text: 'Watershed agroecology cooperative bylaws', weight: 0.9 },
        ],
        negative: [],
      },
    });
    const byId = new Map(authHarvest.items.map((it) => [it.id, it]));
    assert.equal(byId.has('mastodon:fedi_follow_1'), false, 'Followed author direct post must stay in Following, not Feed');
    const secondDeg = byId.get('mastodon:second_deg_boost_1');
    const tasteDisco = byId.get('mastodon:taste_disco_1');

    assert.ok(secondDeg && secondDeg._meta?.feedSource === 'second_degree');
    assert.ok(tasteDisco, 'Learned taste topic query must yield discovery post');
    assert.ok(fetchedUrls.some((u) => u.includes('/api/v1/timelines/home')));
    assert.ok(fetchedUrls.some((u) => u.includes('/api/v1/timelines/tag/agroecology')));

    // Boost-burst merging & thread-root collapsing
    const boostA = toUnifiedItem({
      id: 'mastodon:shared_1',
      protocol: 'mastodon',
      content_text: 'Open hardware CNC router build logs.',
      date_published: isoMinsAgo(10),
      author: { id: 'maker', handle: 'maker@fosstodon.org', name: 'Maker' },
      _meta: {
        feedSource: 'second_degree',
        mastodon: { statusId: 'shared_1', rebloggedBy: { id: 'b1', handle: 'alice@coop.social', name: 'Alice' } },
      },
    });
    const boostB = toUnifiedItem({
      id: 'mastodon:shared_1_dup',
      protocol: 'mastodon',
      content_text: 'Open hardware CNC router build logs.',
      date_published: isoMinsAgo(10),
      author: { id: 'maker', handle: 'maker@fosstodon.org', name: 'Maker' },
      _meta: {
        feedSource: 'second_degree',
        mastodon: { statusId: 'shared_1_dup', rebloggedBy: { id: 'b2', handle: 'bob@coop.social', name: 'Bob' } },
      },
    });
    const mergedBoosts = deduplicateUnifiedItems([boostA, boostB]);
    assert.equal(mergedBoosts.length, 1);
    assert.equal(mergedBoosts[0]._meta.boosters.length, 2);
    assert.equal(mergedBoosts[0]._meta.peerVouches, 2);
    const mergedCard = createPostCard(mergedBoosts[0], {});
    assert.ok(mergedCard.querySelector('.post-reblog-banner')?.textContent.includes('+ 1 other boosted'));

    const threadRoot = toUnifiedItem({
      id: 'mastodon:th_root',
      protocol: 'mastodon',
      content_text: 'Thread root post',
      date_published: isoMinsAgo(10),
      author: { id: 'u_th', handle: 'th@mastodon.social' },
      _meta: { mastodon: { statusId: 'th_root' } },
    });
    const threadReply = toUnifiedItem({
      id: 'mastodon:th_r1',
      protocol: 'mastodon',
      content_text: 'Reply inside thread',
      date_published: isoMinsAgo(9),
      author: { id: 'u_th', handle: 'th@mastodon.social' },
      _meta: { mastodon: { statusId: 'th_r1', inReplyToId: 'th_root' } },
    });
    const collapsedFeed = resolveContextualStreamItems([threadRoot, threadReply], { streamMode: 'feed' });
    assert.deepEqual(collapsedFeed.map((p) => p.id), ['mastodon:th_root']);

    // 3. Multi-signal ranker vs strict chronological Following
    const activeThreadPost = toUnifiedItem({
      id: 'mastodon:vel_high',
      protocol: 'mastodon',
      content_text: 'Open-source lathe controller firmware benchmark results and cooperative workshop schematics.',
      date_published: isoMinsAgo(10),
      author: { id: 'a_vel', name: 'Lathe Guild', handle: 'lathe@coop.social' },
      metrics: { likes: 45, replies: 14, reposts: 6 },
    });
    const passivePost = toUnifiedItem({
      id: 'mastodon:vel_low',
      protocol: 'mastodon',
      content_text: 'Quick morning coffee photo on the train.',
      date_published: isoMinsAgo(10),
      author: { id: 'a_pas', name: 'Train Cam', handle: 'train@masto.social' },
      metrics: { likes: 45, replies: 0, reposts: 0 },
    });
    const ratioedPost = toUnifiedItem({
      id: 'mastodon:vel_ratio',
      protocol: 'mastodon',
      content_text: 'Hot take bait designed purely to farm angry replies.',
      date_published: isoMinsAgo(10),
      author: { id: 'a_rat', name: 'Ratio Bait', handle: 'bait@masto.social' },
      metrics: { likes: 3, replies: 24, reposts: 1 },
    });
    assert.ok(scoreConversationVelocity(activeThreadPost, nowMs) > scoreConversationVelocity(passivePost, nowMs));
    assert.ok(scoreConversationVelocity(ratioedPost, nowMs) < 0, 'Ratioed outrage replies must receive negative velocity');

    const tasteMem = {
      positive: [{ text: 'lathe controller firmware cooperative workshop', weight: 1.0 }],
      negative: [{ text: 'sponsored morning commute promo', weight: 1.0 }],
    };
    assert.ok(scorePersonalTasteLexical(activeThreadPost, tasteMem) > scorePersonalTasteLexical(passivePost, tasteMem));

    const coldNewer = toUnifiedItem({
      id: 'mastodon:cold_newer',
      protocol: 'mastodon',
      content_text: 'Newest random status update with zero graph or taste match.',
      date_published: isoMinsAgo(2),
      author: { id: 'u_cold', handle: 'cold@mastodon.social', displayName: 'Cold Account' },
      metrics: { likes: 0, replies: 0, reposts: 0 },
      _meta: { mastodon: { statusId: 'cold_newer' } },
    });
    const tasteMatchOlder = toUnifiedItem({
      id: 'mastodon:taste_match',
      protocol: 'mastodon',
      content_text: 'Open-source lathe controller firmware notes with followed workshop details.',
      date_published: isoMinsAgo(12),
      author: { id: 'u_ally', handle: 'ally@mastodon.social', displayName: 'Ally Workshop' },
      metrics: { likes: 6, replies: 5, reposts: 2 },
      _meta: { feedSource: 'second_degree', mastodon: { statusId: 'taste_match' } },
    });

    const tasteOffsetOrder = rankFeedItems(
      [coldNewer, tasteMatchOlder],
      DEFAULT_FEED_TUNING,
      {
        nowMs,
        streamMode: 'feed',
        interactedAuthors: { 'mastodon:ally@mastodon.social': 3.5 },
        tasteScores: { 'mastodon:taste_match': 0.85, 'mastodon:cold_newer': -0.1 },
        tasteMemory: tasteMem,
      }
    );
    assert.equal(tasteOffsetOrder[0].id, 'mastodon:taste_match', 'Explicit taste + 2nd-degree provenance rank matching post first');

    const followingOrder = rankFeedItems(
      [coldNewer, tasteMatchOlder],
      DEFAULT_FEED_TUNING,
      {
        nowMs,
        streamMode: 'following',
        interactedAuthors: { 'mastodon:ally@mastodon.social': 3.5 },
        tasteScores: { 'mastodon:taste_match': 0.85, 'mastodon:cold_newer': -0.1 },
        tasteMemory: tasteMem,
      }
    );
    assert.equal(followingOrder[0].id, 'mastodon:cold_newer', 'Following stream must stay strictly chronological');

    // 4. Explicit-only taste tracking: passive dwell/scroll_past/open_thread/profile_click are ignored
    await recordBehavioralSignal(tasteMatchOlder, 'profile_click');
    await recordBehavioralSignal(tasteMatchOlder, 'dwell');
    await recordBehavioralSignal(tasteMatchOlder, 'scroll_past');
    await recordBehavioralSignal(tasteMatchOlder, 'open_thread');
    assert.deepEqual(feedStore.get().tasteMemory, { positive: [], negative: [] });
    assert.equal(feedStore.get().implicitAuthors, undefined);

    setStreamItems('feed', [tasteMatchOlder, coldNewer], null);
    const host = dom.document.createElement('div');
    dom.document.body.appendChild(host);
    feedCtrl = mountFeedScreen(host);
    await new Promise((r) => setTimeout(r, 30));

    const cards = Array.from(host.querySelectorAll('article.post-card'));
    assert.equal(cards.length, 2);
    const dwellIo = ioInstances.find((inst) => inst.observed.has(cards[0]));
    assert.equal(dwellIo, undefined, 'mountFeedScreen must NOT attach any dwell IntersectionObserver to Feed cards');

    await recordBehavioralSignal(tasteMatchOlder, 'like');
    const savedTaste = {
      positive: [...(feedStore.get().tasteMemory?.positive || [])],
      negative: [...(feedStore.get().tasteMemory?.negative || [])],
    };
    assert.equal(savedTaste.positive.length, 1);
    await new Promise((r) => setTimeout(r, 60));
    resetFeedStoreForTests();
    await hydrateFeedTuning();
    assert.equal(feedStore.get().tasteMemory?.positive?.length, savedTaste.positive.length);

    // 5. FeedTuningModal Explicit Taste section & Reset Learned Taste button
    setTasteScores({ 'mastodon:taste_match': 0.85 });
    tuningHandle = openFeedTuningModal();
    await new Promise((r) => setTimeout(r, 20));
    const tuningDlg = dom.document.getElementById('feed-tuning-dialog');
    assert.ok(tuningDlg && tuningDlg.open);
    assert.ok(tuningDlg.textContent.includes('Explicit Taste'));
    const resetTasteBtn = Array.from(tuningDlg.querySelectorAll('button')).find((b) =>
      b.textContent.includes('Reset Learned Taste')
    );
    assert.ok(resetTasteBtn, 'Reset Learned Taste button must be present in FeedTuningModal');
    resetTasteBtn.click();
    assert.deepEqual(feedStore.get().tasteMemory, { positive: [], negative: [] });
    assert.deepEqual(feedStore.get().tasteScores, {});
  } finally {
    tuningHandle?.close();
    feedCtrl?.destroy();
    clearHarvesterCacheForTests();
    resetMemoryStorageForTests();
    resetFeedStoreForTests();
    resetAuthStoreForTests();
    resetConnectionStoreForTests();
    globalThis.IntersectionObserver = prevIO;
    globalThis.fetch = prevFetch;
    dom.restore();
  }
});

test('Canonical deduplication collapses syndicated dlvr.it URL duplicates, federated ActivityPub URIs, append pages, and post-enrichment updates', async () => {
  const prevFetch = globalThis.fetch;
  const nowMs = Date.now();
  const isoMinsAgo = (m) => new Date(nowMs - m * 60_000).toISOString();

  try {
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    resetConnectionStoreForTests();
    resetFeedStoreForTests();
    clearHarvesterCacheForTests();

    assert.equal(
      canonicalizeUrlForDedupe('https://www.Jacobin.com/2026/11/ottoman-history/?utm_source=dlvr.it&utm_medium=mastodon#top'),
      'https://jacobin.com/2026/11/ottoman-history'
    );
    assert.equal(
      canonicalizeUrlForDedupe('nimueblue-share.nimueblue.workers.dev/r/rb-123/?ref=home'),
      'https://nimueblue-share.nimueblue.workers.dev/r/rb-123'
    );

    await upsertSocialAccount(
      {
        id: 'fediverse:davyrhodes_@mastodon.social',
        platform: 'fediverse',
        instanceUrl: 'https://mastodon.social',
        handle: 'davyrhodes_',
        acct: 'davyrhodes_@mastodon.social',
        userId: 'u_davy',
      },
      { accessToken: 'm_tok' }
    );

    const shareUrl = 'https://nimueblue-share.nimueblue.workers.dev/r/rb-5ce4d41f5afb46048402d10e4ce47721';
    const davyMasto = toUnifiedItem({
      id: 'mastodon:m_space1',
      protocol: 'mastodon',
      content_text: shareUrl,
      content_html: `<p><a href="${shareUrl}">${shareUrl}</a></p>`,
      date_published: isoMinsAgo(59),
      author: { id: 'u_davy', name: 'Davy Rhodes', handle: 'davyrhodes_@mastodon.social' },
      metrics: { likes: 1, replies: 0, reposts: 0 },
      _meta: {
        mastodon: { statusId: 'm_space1', instanceUrl: 'https://mastodon.social', uri: 'https://mastodon.social/users/davyrhodes_/statuses/m_space1' },
        linkCard: { url: shareUrl, title: 'KMGP-LP "Space 101.1" Seattle, Washington | NIMUEBLUE' },
      },
    });
    const davyMastoRemote = toUnifiedItem({
      id: 'mastodon:m_space1_remote',
      protocol: 'mastodon',
      content_text: shareUrl,
      content_html: `<p><a href="${shareUrl}">${shareUrl}</a></p>`,
      date_published: isoMinsAgo(59),
      author: { id: 'u_davy_r', name: 'Davy Rhodes', handle: 'davyrhodes_@mastodon.social' },
      metrics: { likes: 2, replies: 0, reposts: 1 },
      _meta: {
        mastodon: { statusId: 'm_space1_remote', instanceUrl: 'https://hachyderm.io', uri: 'https://mastodon.social/users/davyrhodes_/statuses/m_space1' },
        linkCard: { url: shareUrl, title: 'KMGP-LP "Space 101.1" Seattle, Washington | NIMUEBLUE' },
      },
    });

    // Syndicated dlvr.it article clones vs distinct human commentary
    const jacobinTracked = 'https://jacobin.com/2026/11/ottoman-history-capitalism-colonialism-origins?utm_source=dlvr.it&utm_medium=mastodon';
    const verdantDiscovery = toUnifiedItem({
      id: 'mastodon:m_verdant',
      protocol: 'mastodon',
      content_text: `What the Ottomans Tell Us About Plunder and Capitalism\n${jacobinTracked} #socialism`,
      date_published: isoMinsAgo(39),
      author: { id: 'a_verdant', name: 'Verdant Square Network', handle: 'verdantsquare@mastodon.world' },
      metrics: { likes: 0, replies: 0, reposts: 0 },
      _meta: {
        feedSource: 'discovery',
        mastodon: { statusId: 'm_verdant', instanceUrl: 'https://mastodon.social', uri: 'https://mastodon.world/users/verdantsquare/statuses/1' },
        linkCard: { url: jacobinTracked, title: 'What the Ottomans Tell Us About Plunder and Capitalism' },
      },
    });
    const natalieFollowing = toUnifiedItem({
      id: 'mastodon:m_natalie',
      protocol: 'mastodon',
      content_text: `What the Ottomans Tell Us About Plunder and Capitalism\n${jacobinTracked} #socialism`,
      date_published: isoMinsAgo(38),
      author: { id: 'a_natalie', name: 'Natalie Davis', handle: 'NatalieDavis@journa.host' },
      metrics: { likes: 4, replies: 1, reposts: 2 },
      _meta: {
        feedSource: 'following',
        mastodon: { statusId: 'm_natalie', instanceUrl: 'https://mastodon.social', uri: 'https://journa.host/users/NatalieDavis/statuses/2' },
        linkCard: { url: jacobinTracked, title: 'What the Ottomans Tell Us About Plunder and Capitalism' },
      },
    });
    const scholarCommentary = toUnifiedItem({
      id: 'mastodon:m_scholar',
      protocol: 'mastodon',
      content_text: `Important Ottoman agrarian historiography piece, compare with Brenner:\n${jacobinTracked}`,
      date_published: isoMinsAgo(35),
      author: { id: 'a_scholar', name: 'History Desk', handle: 'scholar@historians.social' },
      _meta: {
        feedSource: 'following',
        mastodon: { statusId: 'm_scholar', instanceUrl: 'https://mastodon.social', uri: 'https://historians.social/users/scholar/statuses/3' },
        linkCard: { url: jacobinTracked, title: 'What the Ottomans Tell Us About Plunder and Capitalism' },
      },
    });

    // Federated copies with different local IDs sharing ActivityPub URI (even 5 hours apart)
    const fedOrig = toUnifiedItem({
      id: 'mastodon:101',
      protocol: 'mastodon',
      content_text: 'Original federated dispatch about cooperative energy microgrids.',
      date_published: isoMinsAgo(300),
      author: { id: 'a_fed', name: 'Grid Lab', handle: 'grid@journa.host' },
      _meta: {
        feedSource: 'following',
        mastodon: { statusId: '101', instanceUrl: 'https://mastodon.social', uri: 'https://journa.host/users/grid/statuses/555' },
      },
    });
    const fedRemoteBoost = toUnifiedItem({
      id: 'mastodon:909',
      protocol: 'mastodon',
      content_text: 'Original federated dispatch about cooperative energy microgrids.',
      date_published: isoMinsAgo(10),
      author: { id: 'a_fed_local', name: 'Grid Lab', handle: 'grid@journa.host' },
      _meta: {
        feedSource: 'discovery',
        mastodon: {
          statusId: '909',
          instanceUrl: 'https://kolektiva.social',
          uri: 'https://journa.host/users/grid/statuses/555',
          rebloggedBy: { id: 'b1', handle: 'pal@kolektiva.social', name: 'Pal' },
        },
      },
    });

    // 1. setStreamItems('following', ...) deduplicates ActivityPub URI mirror, dlvr.it twin, and federated URI clone
    setStreamItems('following', [davyMastoRemote, davyMasto, verdantDiscovery, natalieFollowing, scholarCommentary, fedOrig, fedRemoteBoost]);
    const followingItems = feedStore.get().streams.following.items;
    const followingIds = followingItems.map((it) => it.id);
    assert.equal(followingItems.filter((it) => it.content_text.includes('rb-5ce4d41f')).length, 1);

    const jacobinMatches = followingItems.filter((it) => (it._meta?.linkCard?.url || '').includes('ottoman-history'));
    assert.equal(jacobinMatches.length, 2, 'Syndicated dlvr.it duplicates must collapse to 1 while preserving scholar commentary');
    const syndicatedWinner = jacobinMatches.find((it) => !it.content_text.includes('historiography'));
    assert.equal(syndicatedWinner.id, 'mastodon:m_natalie', 'following must beat discovery on syndicated duplicate');
    assert.equal(syndicatedWinner._meta.mastodon.statusId, 'm_natalie');
    assert.ok(followingIds.includes('mastodon:101') && !followingIds.includes('mastodon:909'));

    // 2. harvestSanctuaryFeed filters own posts & self-boosts and collapses syndicated twins
    globalThis.fetch = async (url) => {
      const u = String(url);
      if (u.includes('/api/v1/timelines/home')) {
        return new Response(
          JSON.stringify([
            {
              id: 'm_space1',
              uri: 'https://mastodon.social/users/davyrhodes_/statuses/m_space1',
              created_at: isoMinsAgo(59),
              content: `<p><a href="${shareUrl}">${shareUrl}</a></p>`,
              card: { url: shareUrl, title: 'KMGP-LP "Space 101.1" Seattle, Washington | NIMUEBLUE' },
              account: { id: 'u_davy', username: 'davyrhodes_', acct: 'davyrhodes_@mastodon.social', display_name: 'Davy Rhodes' },
            },
            {
              id: 'm_self_boost_wrap',
              created_at: isoMinsAgo(55),
              account: { id: 'u_davy', username: 'davyrhodes_', acct: 'davyrhodes_@mastodon.social', display_name: 'Davy Rhodes' },
              reblog: {
                id: 'm_self_boost_1',
                created_at: isoMinsAgo(56),
                content: '<p>Self boosted post should not appear in Feed</p>',
                account: { id: 'u_tiny', username: 'tiny', acct: 'tiny@mastodon.world', display_name: 'tinybaby' },
              },
            },
          ]),
          { status: 200, headers: { 'content-type': 'application/json' } }
        );
      }
      if (u.includes('/api/v1/timelines/tag/')) {
        return new Response(
          JSON.stringify([
            {
              id: 'm_verdant',
              uri: 'https://mastodon.world/users/verdantsquare/statuses/1',
              created_at: isoMinsAgo(39),
              content: `<p>What the Ottomans Tell Us About Plunder and Capitalism <a href="${jacobinTracked}">${jacobinTracked}</a> <a class="mention hashtag" href="https://mastodon.world/tags/socialism">#socialism</a></p>`,
              card: { url: jacobinTracked, title: 'What the Ottomans Tell Us About Plunder and Capitalism' },
              account: { id: 'a_verdant', username: 'verdantsquare', acct: 'verdantsquare@mastodon.world', display_name: 'Verdant Square Network' },
            },
          ]),
          { status: 200, headers: { 'content-type': 'application/json' } }
        );
      }
      if (u.includes('/api/v1/trends/statuses')) {
        return new Response(
          JSON.stringify([
            {
              id: 'm_natalie',
              uri: 'https://journa.host/users/NatalieDavis/statuses/2',
              created_at: isoMinsAgo(38),
              content: `<p>What the Ottomans Tell Us About Plunder and Capitalism <a href="${jacobinTracked}">${jacobinTracked}</a> <a class="mention hashtag" href="https://journa.host/tags/socialism">#socialism</a></p>`,
              card: { url: jacobinTracked, title: 'What the Ottomans Tell Us About Plunder and Capitalism' },
              account: { id: 'a_natalie', username: 'NatalieDavis', acct: 'NatalieDavis@journa.host', display_name: 'Natalie Davis' },
            },
          ]),
          { status: 200, headers: { 'content-type': 'application/json' } }
        );
      }
      return new Response('[]', { status: 200, headers: { 'content-type': 'application/json' } });
    };

    const harvested = await harvestSanctuaryFeed({
      fediAuth: await getAuthenticatedAccount('fediverse'),
      tuning: DEFAULT_FEED_TUNING,
    });
    assert.equal(harvested.items.filter((it) => it.content_text.includes('rb-5ce4d41f')).length, 0);
    assert.equal(harvested.items.filter((it) => it.content_text.includes('Self boosted post')).length, 0);
    assert.equal(harvested.items.filter((it) => (it._meta?.linkCard?.url || '').includes('ottoman-history')).length, 1);

    // 3. appendStreamItems drops syndicated/URI duplicates of Page 1 without reordering Page 1
    setStreamItems('feed', [davyMasto, natalieFollowing]);
    appendStreamItems('feed', [davyMastoRemote, verdantDiscovery, scholarCommentary]);
    const appendedIds = feedStore.get().streams.feed.items.map((it) => it.id);
    assert.deepEqual(appendedIds, ['mastodon:m_natalie', 'mastodon:m_space1', 'mastodon:m_scholar']);

    // 4. reconcileEnrichedStreamItems updates metrics in place cleanly
    const unlinkedMasto = toUnifiedItem({
      id: 'mastodon:link_m1',
      protocol: 'mastodon',
      content_text: 'Full Mastodon essay body version.',
      date_published: isoMinsAgo(5),
      author: { id: 'u_davy', name: 'Davy Rhodes', handle: 'davyrhodes_@mastodon.social' },
      metrics: { likes: 3, replies: 0, reposts: 0 },
      _meta: { mastodon: { statusId: 'link_m1', instanceUrl: 'https://mastodon.social' } },
    });
    setStreamItems('feed', [unlinkedMasto]);
    reconcileEnrichedStreamItems([
      {
        ...unlinkedMasto,
        metrics: { likes: 8, replies: 1, reposts: 2 },
        _meta: {
          ...unlinkedMasto._meta,
          linkedIds: { mastodonStatusId: 'link_m1' },
          metricsBreakdown: { mastodon: { likes: 8, replies: 1, reposts: 2 } },
        },
      },
    ]);
    const reconciled = feedStore.get().streams.feed.items;
    assert.equal(reconciled.length, 1);
    assert.equal(reconciled[0].id, 'mastodon:link_m1');
    assert.equal(reconciled[0].metrics.likes, 8);

    // Explicit direct unit check of deduplicateAppendItems preserving target slot order
    const directAppend = deduplicateAppendItems([unlinkedMasto], [scholarCommentary]);
    assert.equal(directAppend.nextExisting[0].id, 'mastodon:link_m1');
    assert.equal(directAppend.appended.length, 1);
  } finally {
    clearHarvesterCacheForTests();
    resetMemoryStorageForTests();
    resetFeedStoreForTests();
    resetAuthStoreForTests();
    resetConnectionStoreForTests();
    globalThis.fetch = prevFetch;
  }
});

test('Feed hides cached own posts and self-boosts (kept in Following), sinks already-liked items, and skips own affinity', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  let feedCtrl = null;
  const isoMinsAgo = (mins) => new Date(Date.now() - mins * 60_000).toISOString();
  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u.includes('/api/v1/timelines/home')) {
      return new Response('[]', { status: 200, headers: { 'content-type': 'application/json' } });
    }
    return new Response('[]', { status: 200, headers: { 'content-type': 'application/json' } });
  };

  try {
    resetMemoryStorageForTests();
    resetFeedStoreForTests();
    resetAuthStoreForTests();
    resetConnectionStoreForTests();

    await upsertSocialAccount(
      {
        id: 'fediverse:davyrhodes_@mastodon.social',
        platform: 'fediverse',
        instanceUrl: 'https://mastodon.social',
        handle: 'davyrhodes_',
        acct: 'davyrhodes_@mastodon.social',
        userId: 'u_davy',
      },
      { accessToken: 'm_tok' }
    );

    const ownPost = toUnifiedItem({
      id: 'mastodon:own_1',
      protocol: 'mastodon',
      content_text: 'My own post should stay out of Feed',
      date_published: isoMinsAgo(2),
      author: { id: 'u_davy', name: 'Davy Rhodes', handle: 'davyrhodes_@mastodon.social' },
      _meta: { mastodon: { statusId: 'own_1', instanceUrl: 'https://mastodon.social' } },
    });
    const selfBoost = toUnifiedItem({
      id: 'mastodon:self_boost_1',
      protocol: 'mastodon',
      content_text: 'Hoodie no shirt post',
      date_published: isoMinsAgo(3),
      author: { id: 'u_other1', name: 'tinybaby', handle: 'tiny@mastodon.world' },
      _meta: {
        mastodon: {
          statusId: 'self_boost_1',
          instanceUrl: 'https://mastodon.social',
          rebloggedBy: { id: 'u_davy', handle: 'davyrhodes_@mastodon.social', name: 'Davy Rhodes' },
        },
      },
    });
    const likedOther = toUnifiedItem({
      id: 'mastodon:liked_1',
      protocol: 'mastodon',
      content_text: 'Already liked peer post',
      date_published: isoMinsAgo(1),
      author: { id: 'a_peer', name: 'Peer', handle: 'peer@mastodon.social' },
      _meta: { mastodon: { statusId: 'liked_1', instanceUrl: 'https://mastodon.social', favourited: true } },
    });
    const unseenOther = toUnifiedItem({
      id: 'mastodon:unseen_1',
      protocol: 'mastodon',
      content_text: 'Fresh unseen peer post about local community',
      date_published: isoMinsAgo(10),
      author: { id: 'a_other', name: 'Other', handle: 'other@mastodon.social' },
      _meta: { mastodon: { statusId: 'unseen_1', instanceUrl: 'https://mastodon.social' } },
    });

    // 1. rankFeedItems sinks already-liked items behind unseen items in Feed
    const ranked = rankFeedItems([likedOther, unseenOther], DEFAULT_FEED_TUNING, { streamMode: 'feed' });
    assert.deepEqual(ranked.map((it) => it.id), ['mastodon:unseen_1', 'mastodon:liked_1']);

    // 2. recordAuthorInteraction, recordBehavioralSignal, and buildFollowingStyleAnchors ignore ownAccounts
    await recordAuthorInteraction(ownPost, 'mastodon', 3);
    await recordBehavioralSignal(ownPost, 'like');
    assert.equal(Object.keys(feedStore.get().interactedAuthors || {}).length, 0);
    assert.equal((feedStore.get().tasteMemory?.positive || []).length, 0);
    const anchors = buildFollowingStyleAnchors([ownPost, selfBoost, unseenOther]);
    assert.deepEqual(anchors.map((a) => a.id), ['mastodon:unseen_1']);

    // 3. mountFeedScreen hides cached own posts & self-boosts in Feed, while keeping them in Following
    setStreamItems('feed', [ownPost, selfBoost, unseenOther]);
    setStreamItems('following', [ownPost, selfBoost, unseenOther]);

    const host = dom.document.createElement('div');
    dom.document.body.appendChild(host);
    feedCtrl = mountFeedScreen(host);
    await new Promise((r) => setTimeout(r, 20));

    assert.equal(host.textContent.includes('My own post should stay out of Feed'), false);
    assert.equal(host.textContent.includes('Hoodie no shirt post'), false);
    assert.equal(host.textContent.includes('Fresh unseen peer post'), true);

    host.querySelector('.stage-tab-btn[data-stream="following"]').click();
    await new Promise((r) => setTimeout(r, 20));
    assert.equal(host.textContent.includes('My own post should stay out of Feed'), true);
    assert.equal(host.textContent.includes('Hoodie no shirt post'), true);
  } finally {
    feedCtrl?.destroy();
    clearHarvesterCacheForTests();
    resetMemoryStorageForTests();
    resetFeedStoreForTests();
    resetAuthStoreForTests();
    resetConnectionStoreForTests();
    globalThis.fetch = prevFetch;
    dom.restore();
  }
});

test('PostCard renders Mastodon logo instead of protocol text with accessible labels', () => {
  const dom = installMockDom();
  try {
    resetAuthStoreForTests();
    const singleMasto = toUnifiedItem({
      id: 'mastodon:single_m',
      protocol: 'mastodon',
      content_text: 'Mastodon post.',
      date_published: '2026-11-20T10:00:00Z',
      author: { id: 'u2', name: 'M', handle: 'm@mastodon.social' },
      _meta: { mastodon: { statusId: 'single_m', instanceUrl: 'https://mastodon.social' } },
    });

    assert.deepEqual(resolvePostBadgeProtocols(singleMasto), ['mastodon']);

    const card = createPostCard(singleMasto, {});
    assert.equal(card.querySelector('.post-protocol-badge--icons'), null, 'Top-right protocol badge should be removed in favor of bottom-right tracker');
    const tracker = card.querySelector('.post-network-resonance');
    assert.ok(tracker, 'PostCard must render bottom-right network tracker');
    assert.equal(tracker.getAttribute('role'), 'group');
    assert.equal(tracker.dataset.protocols, 'mastodon');

    const chip = tracker.querySelector('.post-resonance-chip--mastodon');
    assert.ok(chip, 'Missing mastodon resonance chip');
    const iconEl = chip.querySelector('.post-resonance-icon');
    assert.ok(iconEl);
    assert.equal(iconEl.getAttribute('aria-hidden'), 'true');
    assert.ok(
      iconEl.innerHTML.includes('<svg') &&
      iconEl.innerHTML.includes('aria-hidden="true"') &&
      iconEl.innerHTML.includes('</svg>'),
      'Missing inline SVG markup for mastodon'
    );
  } finally {
    resetAuthStoreForTests();
    dom.restore();
  }
});

test('PostCard shows accessible inline translate button only on non-English posts and toggles cached translations cleanly', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  try {
    resetAuthStoreForTests();
    resetConnectionStoreForTests();
    clearTranslationCacheForTests();

    const mastoNormFr = toUnifiedItem(
      normalizeMastodonStatus(
        {
          id: 'm_fr_9',
          content: '<p>Bonjour les camarades de la coopérative.</p>',
          language: 'fr',
          created_at: '2026-11-20T10:00:00Z',
          account: { id: 'u_fr', acct: 'claire@mastodon.social', display_name: 'Claire' },
        },
        'https://mastodon.social'
      )
    );
    assert.equal(mastoNormFr.language, 'fr');

    const mastoNormEs = toUnifiedItem(
      normalizeMastodonStatus(
        {
          id: 'm_es_1',
          content: '<p>La asamblea de trabajadores comienza hoy por la tarde.</p>',
          language: 'es',
          created_at: '2026-11-20T10:00:00Z',
          account: { id: 'u_es', acct: 'diego@mastodon.social', display_name: 'Diego' },
        },
        'https://mastodon.social'
      )
    );
    assert.equal(mastoNormEs.language, 'es');

    // Language detection cases
    assert.equal(
      detectPostLanguageInfo({ content_text: 'Open-source tooling release notes for Linux.', language: 'en' }).shouldOfferTranslate,
      false
    );
    assert.equal(
      detectPostLanguageInfo({ content_text: 'https://example.org @alice #release 🎉', language: 'fr' }).shouldOfferTranslate,
      false,
      'Non-linguistic URL/mention/emoji posts must not offer translation'
    );
    assert.equal(
      detectPostLanguageInfo({
        content_text: 'The workshop guild decided that this maintenance policy will improve reliability.',
        language: 'fr',
      }).shouldOfferTranslate,
      false,
      'Mis-tagged pure-English prose must not trigger false translate prompts'
    );

    const frInfo = detectPostLanguageInfo(mastoNormFr);
    assert.equal(frInfo.shouldOfferTranslate, true);
    assert.equal(frInfo.langTag, 'fr');
    assert.equal(frInfo.languageName, 'French');

    const esInfo = detectPostLanguageInfo(mastoNormEs);
    assert.equal(esInfo.shouldOfferTranslate, true);
    assert.equal(esInfo.langTag, 'es');
    assert.equal(esInfo.languageName, 'Spanish');

    const misTaggedJa = detectPostLanguageInfo({
      protocol: 'mastodon',
      content_text: '新しい協力工場の案内を公開しました。',
      language: 'en',
    });
    assert.equal(misTaggedJa.shouldOfferTranslate, true);
    assert.equal(misTaggedJa.langTag, 'ja');
    assert.equal(misTaggedJa.languageName, 'Japanese');

    const untaggedKo = detectPostLanguageInfo({
      protocol: 'mastodon',
      content_text: '협동조합 회의가 오늘 오후에 열립니다.',
    });
    assert.equal(untaggedKo.shouldOfferTranslate, true);
    assert.equal(untaggedKo.langTag, 'ko');
    assert.equal(untaggedKo.languageName, 'Korean');

    const untaggedUk = detectPostLanguageInfo({
      protocol: 'mastodon',
      content_text: 'Сьогодні відкривається нова громадська майстерня.',
    });
    assert.equal(untaggedUk.shouldOfferTranslate, true);
    assert.equal(untaggedUk.langTag, 'uk');
    assert.equal(untaggedUk.languageName, 'Ukrainian');

    const untaggedDe = detectPostLanguageInfo({
      protocol: 'mastodon',
      content_text: 'Unsere Genossenschaft arbeitet heute an der neuen Werkstatt.',
    });
    assert.equal(untaggedDe.shouldOfferTranslate, true);
    assert.equal(untaggedDe.langTag, 'de');
    assert.equal(untaggedDe.languageName, 'German');

    const untaggedEs = detectPostLanguageInfo({
      protocol: 'mastodon',
      content_text: 'Trabajadores de la cooperativa organizan una reunión mañana.',
    });
    assert.equal(untaggedEs.shouldOfferTranslate, true);
    assert.equal(untaggedEs.langTag, 'es');

    // English PostCard omits translate UI completely
    const englishCard = createPostCard(
      toUnifiedItem({
        id: 'mastodon:m_en_1',
        protocol: 'mastodon',
        language: 'en',
        content_text: 'Just another quiet morning debugging CSS layout rules.',
        date_published: '2026-11-20T10:00:00Z',
        author: { id: 'u_en', name: 'Sam', handle: 'sam@mastodon.social' },
      }),
      {}
    );
    assert.equal(englishCard.querySelector('.post-translate-btn'), null);
    assert.equal(englishCard.querySelector('.post-translate-bar'), null);

    // Non-English PostCard renders accessible inline translate toggle and uses cache on toggle
    let translateRequests = 0;
    let openedThreadCount = 0;
    globalThis.fetch = async (url) => {
      const u = String(url);
      if (u.includes('/api/v1/statuses/') && u.includes('/translate')) {
        return new Response(JSON.stringify({ error: 'Not supported' }), { status: 404 });
      }
      if (u.includes('translate.googleapis.com/translate_a/single')) {
        translateRequests += 1;
        return new Response(
          JSON.stringify([
            [['Published the new cooperative workshop guide.', '新しい協力工場の案内を公開しました。', null, null]],
            null,
            'ja',
          ]),
          { status: 200, headers: { 'content-type': 'application/json' } }
        );
      }
      return new Response('{}', { status: 404 });
    };

    const jaPost = toUnifiedItem({
      id: 'mastodon:m_ja_9',
      protocol: 'mastodon',
      language: 'ja',
      content_text: '新しい協力工場の案内を公開しました。',
      date_published: '2026-11-20T10:05:00Z',
      author: { id: 'u_ja9', name: 'Ken', handle: 'ken@mastodon.social' },
      _meta: { mastodon: { statusId: 'm_ja_9', instanceUrl: 'https://mastodon.social' } },
    });

    const jaCard = createPostCard(jaPost, {
      onOpenThread: () => { openedThreadCount += 1; },
    });
    const origBody = jaCard.querySelector('.post-body-html');
    const trBody = jaCard.querySelector('.post-translated-body');
    const trBtn = jaCard.querySelector('.post-translate-btn');
    const trMeta = jaCard.querySelector('.post-translate-meta');

    assert.equal(origBody.getAttribute('lang'), 'ja');
    assert.ok(trBody && trBody.hidden === true);
    assert.equal(trBody.getAttribute('lang'), 'en');
    assert.ok(trBtn && trBtn.type === 'button');
    assert.ok(trBtn.textContent.includes('Translate from Japanese'));

    trBtn.click();
    await new Promise((r) => setTimeout(r, 30));

    assert.equal(openedThreadCount, 0, 'Clicking translate button must not open thread');
    assert.equal(translateRequests, 1);
    assert.equal(origBody.hidden, true);
    assert.equal(trBody.hidden, false);
    assert.ok(trBody.innerHTML.includes('Published the new cooperative workshop guide.'));
    assert.equal(trMeta.hidden, false);
    assert.ok(trMeta.textContent.includes('Translated from Japanese'));
    assert.ok(trBtn.textContent.includes('Show original'));

    // Toggling back and forth reuses cached result with zero additional fetch calls
    trBtn.click();
    assert.equal(origBody.hidden, false);
    assert.equal(trBody.hidden, true);
    assert.equal(trMeta.hidden, true);
    assert.ok(trBtn.textContent.includes('Translate from Japanese'));

    trBtn.click();
    assert.equal(origBody.hidden, true);
    assert.equal(trBody.hidden, false);
    assert.equal(translateRequests, 1);

    // Direct translateUnifiedPost call with error recovery path
    clearTranslationCacheForTests();
    let failOnce = true;
    const errCard = createPostCard(mastoNormFr, {
      onTranslatePost: async () => {
        if (failOnce) {
          failOnce = false;
          throw new Error('Network unreachable');
        }
        return translateUnifiedPost({
          id: 'mastodon:mock_err_ok',
          protocol: 'mastodon',
          language: 'fr',
          content_text: 'Bonjour.',
        }).catch(() => ({ text: 'Hello.', html: '<p>Hello.</p>', detectedSourceLanguage: 'fr' }));
      },
    });
    const errBtn = errCard.querySelector('.post-translate-btn');
    const errStatus = errCard.querySelector('.post-translate-error');
    assert.equal(errStatus.getAttribute('role'), 'status');
    errBtn.click();
    await new Promise((r) => setTimeout(r, 20));
    assert.ok(errBtn.textContent.includes('Retry translation'));
    assert.ok(errStatus.textContent.includes('Translation unavailable'));
  } finally {
    clearTranslationCacheForTests();
    resetAuthStoreForTests();
    resetConnectionStoreForTests();
    globalThis.fetch = prevFetch;
    dom.restore();
  }
});

test('Visual URL truncation preserves full textContent, stripHtmlToText, and skips human labels or pre-truncated ellipsis', async () => {
  const dom = installMockDom();
  try {
    resetAuthStoreForTests();
    resetConnectionStoreForTests();
    const {
      MAX_VISIBLE_URL_CHARS,
      renderSanitizedHtml,
    } = await import('#fediverse/queries/fediverse.js');
    const { plainTextToHtml, stripHtmlToText } = await import('#fediverse/core/schema/unifiedItem.js');
    const { createPostCard } = await import('#fediverse/components/PostCard.js');

    assert.equal(MAX_VISIBLE_URL_CHARS, 26);
    const longUrl = 'https://docs.google.com/document/d/e/2PACX-1vSM3FIWv7JoAiUECvR9DiukYFePGcUEJILQLyjvokmO2xGBwHCAsMGTpFk8nxVO2bMunZSFpsdcgIVL/pub';

    // 1. plainTextToHtml emits .invisible and .ellipsis while preserving stripHtmlToText
    const plainHtml = plainTextToHtml(`Check out ${longUrl} today`);
    assert.ok(plainHtml.includes('class="invisible"'), 'plainTextToHtml must hide scheme via .invisible');
    assert.ok(plainHtml.includes('class="ellipsis"'), 'plainTextToHtml must cap visible portion via .ellipsis');
    assert.equal(stripHtmlToText(plainHtml), `Check out ${longUrl} today`);

    // 2. Already-truncated anchor label ending in ... and multi-word human anchor labels are NOT double-truncated
    const preTruncBox = dom.document.createElement('div');
    renderSanitizedHtml(preTruncBox, `<p><a href="${longUrl}">youtu.be/JLjyYDakdXo?...</a></p>`);
    assert.equal(preTruncBox.querySelectorAll('.ellipsis').length, 0);
    assert.equal(preTruncBox.querySelector('a').textContent, 'youtu.be/JLjyYDakdXo?...');

    const humanLabelBox = dom.document.createElement('div');
    renderSanitizedHtml(humanLabelBox, `<p><a href="${longUrl}">Read the full document here</a></p>`);
    assert.equal(humanLabelBox.querySelectorAll('.ellipsis').length, 0);
    assert.equal(humanLabelBox.querySelector('a').textContent, 'Read the full document here');

    // 3. Bare raw URL <a> inside sanitized HTML + Mastodon server spans survive renderSanitizedHtml
    const bareBox = dom.document.createElement('div');
    renderSanitizedHtml(bareBox, `<p><a href="${longUrl}">${longUrl}</a></p>`);
    assert.ok(bareBox.querySelector('a .invisible'));
    assert.ok(bareBox.querySelector('a .ellipsis'));
    assert.equal(bareBox.querySelector('a').textContent, longUrl);

    const mastoSpanBox = dom.document.createElement('div');
    renderSanitizedHtml(
      mastoSpanBox,
      `<p><a href="${longUrl}"><span class="invisible">https://</span><span class="ellipsis">docs.google.com/docum</span><span class="invisible">ent/d/rest</span></a></p>`
    );
    assert.equal(mastoSpanBox.querySelectorAll('a .invisible').length, 2);
    assert.equal(mastoSpanBox.querySelectorAll('a .ellipsis').length, 1);
    assert.equal(mastoSpanBox.querySelector('a').textContent, 'https://docs.google.com/document/d/rest');

    // 4. PostCard body and QuotePostCard render truncated URLs without nesting <a> inside <button>
    const itemWithQuote = toUnifiedItem({
      id: 'mastodon:u_url_1',
      protocol: 'mastodon',
      content_text: `Moon Heart notes: ${longUrl}`,
      date_published: '2026-11-20T12:00:00Z',
      author: { id: 'u_url', name: 'Davy', handle: 'davy@mastodon.social' },
      _meta: {
        mastodon: { statusId: 'u_url_1', instanceUrl: 'https://mastodon.social' },
        quotePost: {
          id: 'mastodon:q1_2',
          protocol: 'mastodon',
          url: 'https://mastodon.social/@q1/2',
          author: { name: 'Quoted', handle: 'q1@mastodon.social' },
          text: `Quoted doc: ${longUrl}`,
        },
      },
    });
    const card = createPostCard(itemWithQuote);
    const bodyEl = card.querySelector('.post-body-html');
    assert.ok(bodyEl.querySelector('a .ellipsis'), 'PostCard body must visually truncate raw HTTP URL');
    assert.ok(bodyEl.querySelector('a .invisible'));
    assert.ok(bodyEl.textContent.includes(longUrl), 'DOM textContent must preserve complete URL');

    const quoteEl = card.querySelector('.post-quote-card');
    assert.ok(quoteEl);
    assert.equal(quoteEl.querySelectorAll('a').length, 0, 'Quote card button must not contain nested <a>');
    const quoteUrlSpan = quoteEl.querySelector('.post-quote-url');
    assert.ok(quoteUrlSpan, 'Quote card must wrap raw HTTP URL in .post-quote-url');
    assert.ok(quoteUrlSpan.querySelector('.ellipsis'));
    assert.ok(quoteUrlSpan.querySelector('.invisible'));
    assert.ok(quoteUrlSpan.textContent.includes(longUrl));
  } finally {
    resetAuthStoreForTests();
    resetConnectionStoreForTests();
    dom.restore();
  }
});

test('Account mute and block persist across Feed harvests, AuthorSheet, SettingsModal, and isolate Mastodon instances', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  let settingsHandle = null;
  let authorSheetHandle = null;

  try {
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    resetConnectionStoreForTests();
    resetFeedStoreForTests();
    resetModerationCacheForTests();
    clearHarvesterCacheForTests();

    const { openAuthorSheetModal } = await import('#fediverse/components/AuthorSheetModal.js');
    const { openSettingsModal } = await import('#shell/components/SettingsModal.js');
    const { activityStore, removeActivityByActor, resetActivityStoreForTests } = await import('#fediverse/state/activityStore.js');
    const {
      DEFAULT_FEED_TUNING,
      hydrateCachedModeration,
      purgeModeratedAuthorAffinity,
      removePostAcrossStreams,
    } = await import('#fediverse/state/feedStore.js');
    const { harvestSanctuaryFeed } = await import('#fediverse/queries/feedHarvester.js');
    const { toggleMuteAuthor } = await import('#fediverse/queries/socialClient.js');
    const { isUnifiedItemModerated } = await import('#fediverse/core/schema/unifiedItem.js');
    const { getLocalModeratedAccounts } = await import('#shell/storage/nativeStore.js');

    resetActivityStoreForTests();

    await upsertSocialAccount(
      {
        id: 'fediverse:davy@mastodon.social',
        platform: 'fediverse',
        instanceUrl: 'https://mastodon.social',
        handle: 'davy',
        acct: 'davy@mastodon.social',
        userId: 'u_davy',
      },
      { accessToken: 'tok_davy' }
    );

    const millStatus = {
      id: 'm_mill_1',
      created_at: new Date(Date.now() - 120_000).toISOString(),
      content: '<p>Billionaires Always Want to Maintain Control #socialism</p>',
      url: 'https://mastodon.world/@millmessenger/1',
      account: {
        id: 'm_u_mill',
        username: 'millmessenger',
        acct: 'millmessenger@mastodon.world',
        display_name: 'MILL MESSENGER',
      },
    };
    const keepStatus = {
      id: 'm_keep_1',
      created_at: new Date(Date.now() - 60_000).toISOString(),
      content: '<p>Worker cooperative annual report published today.</p>',
      url: 'https://fosstodon.org/@coopnews/1',
      account: {
        id: 'm_u_keep',
        username: 'coopnews',
        acct: 'coopnews@fosstodon.org',
        display_name: 'Co-op News',
      },
    };
    const fosstodonAlice = {
      id: 'm_foss_alice',
      created_at: new Date(Date.now() - 90_000).toISOString(),
      content: '<p>Alice on Fosstodon</p>',
      url: 'https://fosstodon.org/@alice/1',
      account: { id: '9901', username: 'alice', acct: 'alice@fosstodon.org', display_name: 'Alice Foss' },
    };
    const kolektivaAlice = {
      id: 'm_kol_alice',
      created_at: new Date(Date.now() - 80_000).toISOString(),
      content: '<p>Alice on Kolektiva</p>',
      url: 'https://kolektiva.social/@alice/1',
      account: { id: '7701', username: 'alice', acct: 'alice@kolektiva.social', display_name: 'Alice Kol' },
    };

    const mastoLookupCalls = [];
    const mastoMuteCalls = [];
    globalThis.fetch = async (url, init = {}) => {
      const u = String(url);
      const method = String(init?.method || 'GET').toUpperCase();
      if (u.includes('/api/v1/trends/statuses') || u.includes('/api/v1/timelines/tag/') || u.includes('/api/v1/timelines/public')) {
        return new Response(
          JSON.stringify([millStatus, keepStatus, fosstodonAlice, kolektivaAlice]),
          { status: 200, headers: { 'content-type': 'application/json' } }
        );
      }
      if (u.includes('/api/v1/accounts/lookup')) {
        mastoLookupCalls.push(u);
        if (u.includes('millmessenger')) {
          return new Response(
            JSON.stringify({ id: 'remote_mill', acct: 'millmessenger@mastodon.world' }),
            { status: 200, headers: { 'content-type': 'application/json' } }
          );
        }
        return new Response(
          JSON.stringify({ id: 'remote_9901', acct: 'alice@fosstodon.org' }),
          { status: 200, headers: { 'content-type': 'application/json' } }
        );
      }
      if (u.includes('/api/v1/accounts/') && u.includes('/mute')) {
        mastoMuteCalls.push({ url: u, method });
        return new Response(JSON.stringify({ id: 'remote_9901', muting: true }), { status: 200, headers: { 'content-type': 'application/json' } });
      }
      if (u.includes('/api/v1/accounts/') && u.includes('/unmute')) {
        return new Response(JSON.stringify({ id: 'remote_mill', muting: false }), { status: 200, headers: { 'content-type': 'application/json' } });
      }
      if (u.includes('/api/v1/mutes') || u.includes('/api/v1/blocks') || u.includes('/api/v2/filters')) {
        return new Response(JSON.stringify([]), { status: 200, headers: { 'content-type': 'application/json' } });
      }
      return new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } });
    };

    // 1. Initial harvest includes @millmessenger@mastodon.world when unmuted
    const initialHarvest = await harvestSanctuaryFeed({
      fediAuth: await getAuthenticatedAccount('fediverse'),
      tuning: DEFAULT_FEED_TUNING,
      moderatedActors: feedStore.get().moderatedActors,
      forceRefresh: true,
    });
    assert.ok(initialHarvest.items.some((p) => p.author?.handle === 'millmessenger@mastodon.world'));

    const millUnified = toUnifiedItem({
      id: 'mastodon:m_mill_1',
      protocol: 'mastodon',
      content_text: 'Billionaires Always Want to Maintain Control',
      date_published: '2026-11-20T12:00:00Z',
      author: { id: 'm_u_mill', name: 'MILL MESSENGER', handle: 'millmessenger@mastodon.world' },
      _meta: { mastodon: { statusId: 'm_mill_1', instanceUrl: 'https://mastodon.world' } },
    });
    setStreamItems('feed', initialHarvest.items);
    activityStore.set({
      ...activityStore.get(),
      items: [
        {
          id: 'act_mill_1',
          protocol: 'mastodon',
          _meta: { notification: { actor: { id: 'm_u_mill', handle: 'millmessenger@mastodon.world' } } },
          author: { id: 'm_u_mill', handle: 'millmessenger@mastodon.world' },
        },
      ],
    });
    recordBehavioralSignal(millUnified, 'open_thread');

    // 2. Mute @millmessenger@mastodon.world and purge streams/activity/affinity
    await toggleMuteAuthor(millUnified.author.id, false, {
      protocol: 'mastodon',
      acct: 'millmessenger@mastodon.world',
      displayName: 'MILL MESSENGER',
      instanceUrl: 'https://mastodon.world',
    });
    removePostAcrossStreams((it) => isUnifiedItemModerated(it, feedStore.get().moderatedActors));
    removeActivityByActor(millUnified.author, 'mastodon');
    purgeModeratedAuthorAffinity([
      canonicalizeActorHandle('millmessenger@mastodon.world', 'mastodon'),
      'm_u_mill',
    ]);

    assert.ok(feedStore.get().moderatedActors.includes('mastodon:millmessenger@mastodon.world'));
    assert.equal(
      feedStore.get().streams.feed.items.some((p) => (p.author?.handle || '').includes('millmessenger')),
      false,
      'Muted account posts must be removed from Feed immediately'
    );
    assert.equal(activityStore.get().items.length, 0);
    assert.equal(feedStore.get().interactedAuthors['mastodon:millmessenger@mastodon.world'], undefined);

    // 3. Simulated app reload: re-hydrate moderation from nativeStore and re-harvest upstream Feed
    clearHarvesterCacheForTests();
    resetFeedStoreForTests();
    await hydrateCachedModeration();
    const afterReloadHarvest = await harvestSanctuaryFeed({
      fediAuth: await getAuthenticatedAccount('fediverse'),
      tuning: DEFAULT_FEED_TUNING,
      moderatedActors: feedStore.get().moderatedActors,
      forceRefresh: true,
    });
    assert.equal(
      afterReloadHarvest.items.some((p) => (p.author?.handle || '').includes('millmessenger')),
      false,
      'Muted account must remain filtered after reload and fresh Feed harvest'
    );

    // 4. AuthorSheetModal reflects Muted badge + Unmute button
    authorSheetHandle = openAuthorSheetModal({
      author: { id: 'm_u_mill', name: 'MILL MESSENGER', handle: 'millmessenger@mastodon.world', protocol: 'mastodon' },
      instanceUrl: 'https://mastodon.world',
      item: millUnified,
    });
    await new Promise((r) => setTimeout(r, 20));
    const sheetDlg = dom.document.getElementById('author-sheet-dialog');
    assert.ok(sheetDlg);
    assert.ok(sheetDlg.textContent.includes('Muted'));
    assert.ok(sheetDlg.textContent.includes('Unmute'));
    authorSheetHandle?.close?.();
    authorSheetHandle = null;

    // 5. SettingsModal -> Moderation lists locally persisted @millmessenger@mastodon.world and Unmute clears it
    settingsHandle = openSettingsModal({ initialTab: 'moderation' });
    await new Promise((r) => setTimeout(r, 30));
    const settingsDlg = dom.document.getElementById('connection-settings-dialog');
    assert.ok(settingsDlg && settingsDlg.textContent.includes('millmessenger@mastodon.world'));
    const unmuteBtn = Array.from(settingsDlg.querySelectorAll('button')).find(
      (b) => b.textContent.trim() === 'Unmute'
    );
    assert.ok(unmuteBtn, 'SettingsModal must show Unmute button for locally muted account');
    unmuteBtn.click();
    await new Promise((r) => setTimeout(r, 40));
    assert.equal(feedStore.get().moderatedActors.includes('mastodon:millmessenger@mastodon.world'), false);
    const localAfterUnmute = await getLocalModeratedAccounts();
    assert.equal(
      localAfterUnmute.mutes.some((m) => String(m.acct || m.username || '').includes('millmessenger')),
      false
    );
    settingsHandle?.close?.();
    settingsHandle = null;

    // 6. Mastodon remote instance mute resolves lookup_account and isolates same username across instances
    const fossUnified = toUnifiedItem({
      network: 'fediverse',
      id: 'm_foss_alice',
      instanceUrl: 'https://fosstodon.org',
      content_text: 'Alice on Fosstodon',
      date_published: '2026-11-20T12:00:00Z',
      author: { id: '9901', name: 'Alice Foss', handle: 'alice@fosstodon.org' },
      _meta: { mastodon: { statusId: 'm_foss_alice', instanceUrl: 'https://fosstodon.org' } },
    });
    const kolUnified = toUnifiedItem({
      network: 'fediverse',
      id: 'm_kol_alice',
      instanceUrl: 'https://kolektiva.social',
      content_text: 'Alice on Kolektiva',
      date_published: '2026-11-20T12:00:00Z',
      author: { id: '7701', name: 'Alice Kol', handle: 'alice@kolektiva.social' },
      _meta: { mastodon: { statusId: 'm_kol_alice', instanceUrl: 'https://kolektiva.social' } },
    });
    await toggleMuteAuthor(fossUnified.author.id, false, {
      protocol: 'mastodon',
      acct: 'alice@fosstodon.org',
      displayName: 'Alice Foss',
      instanceUrl: 'https://fosstodon.org',
    });
    assert.ok(mastoLookupCalls.some((u) => u.includes('alice%40fosstodon.org') || u.includes('alice@fosstodon.org')));
    assert.ok(mastoMuteCalls.some((c) => c.url.includes('/api/v1/accounts/remote_9901/mute')));
    assert.equal(isUnifiedItemModerated(fossUnified, feedStore.get().moderatedActors), true);
    assert.equal(isUnifiedItemModerated(kolUnified, feedStore.get().moderatedActors), false);
  } finally {
    authorSheetHandle?.close?.();
    settingsHandle?.close?.();
    clearHarvesterCacheForTests();
    resetMemoryStorageForTests();
    resetFeedStoreForTests();
    resetAuthStoreForTests();
    resetConnectionStoreForTests();
    globalThis.fetch = prevFetch;
    dom.restore();
  }
});

test('Default Sanctuary discovery sources, Lemmy v3 post harvesting, and auth-gated Mastodon trends fallback work cleanly', async () => {
  assert.deepEqual([...DEFAULT_SANCTUARY_CHANNELS], []);
  assert.deepEqual([...DEFAULT_SANCTUARY_INSTANCES], []);
  assert.equal(conceptToHashtag('workers councils'), 'workerscouncils');
  assert.equal(conceptToHashtag('worker councils'), 'workerscouncils');
  assert.deepEqual(normalizeFeedTuning({ discoveryInstances: ['://lemmy.dbzer0.com'] }).discoveryInstances, ['lemmy.dbzer0.com']);

  const seenUrls = [];
  const mockFetch = async (url) => {
    const u = String(url);
    seenUrls.push(u);
    if (u.startsWith('https://hexbear.net/api/v3/post/list')) {
      return new Response(
        JSON.stringify({
          next_page: 'P99ec80',
          posts: [
            {
              post: {
                id: 10089572,
                name: 'Council communism discussion thread',
                body: 'Notes on workers councils.\n\nSecond paragraph.',
                url: 'https://example.org/essay',
                ap_id: 'https://hexbear.net/post/10089572',
                published: '2026-11-20T19:59:17Z',
                nsfw: false,
              },
              creator: {
                id: 220,
                name: 'wombat',
                display_name: 'wombat',
                actor_id: 'https://hexbear.net/u/wombat',
              },
              community: {
                id: 342883,
                name: 'theory',
                nsfw: false,
              },
              counts: {
                comments: 4,
                upvotes: 19,
                score: 19,
              },
            },
          ],
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (u.startsWith('https://lemmy.dbzer0.com/api/v3/post/list')) {
      return new Response(
        JSON.stringify({
          next_page: 'P4b142c4',
          posts: [
            {
              post: {
                id: 78726672,
                name: 'Mutual aid infographic',
                url: 'https://lemmy.dbzer0.com/pictrs/image/sample.webp',
                thumbnail_url: 'https://lemmy.dbzer0.com/pictrs/image/thumb.webp',
                ap_id: 'https://lemmy.dbzer0.com/post/78726672',
                published: '2026-11-20T21:18:11Z',
              },
              creator: {
                id: 15,
                name: 'archivist',
                actor_id: 'https://lemmy.dbzer0.com/u/archivist',
              },
              community: { name: 'anarchism', nsfw: false },
              counts: { comments: 1, upvotes: 7 },
            },
          ],
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (u.startsWith('https://todon.eu/api/v1/timelines/public')) {
      return new Response(JSON.stringify({ error: 'This method requires an authenticated user' }), {
        status: 422,
        headers: { 'content-type': 'application/json' },
      });
    }
    if (u.startsWith('https://todon.eu/api/v1/trends/statuses')) {
      return new Response(
        JSON.stringify([
          {
            id: 't_trend_1',
            created_at: '2026-11-20T20:39:43.000Z',
            content: '<p>Trending status on todon.eu</p>',
            url: 'https://todon.eu/@member/1',
            uri: 'https://todon.eu/users/member/statuses/1',
            account: { id: 'm1', username: 'member', acct: 'member', display_name: 'Member' },
            media_attachments: [],
            emojis: [],
          },
        ]),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    return new Response('[]', { status: 200, headers: { 'content-type': 'application/json' } });
  };

  const hexbearPage = await getLemmyLocalPosts({ instanceUrl: 'https://hexbear.net', limit: 12, fetchImpl: mockFetch });
  assert.equal(hexbearPage.items.length, 1);
  assert.equal(hexbearPage.nextCursor, 'P99ec80');
  assert.equal(hexbearPage.items[0].linkCard.url, 'https://example.org/essay');
  assert.equal(hexbearPage.items[0].author.acct, 'wombat@hexbear.net');

  const dbzPage = await fetchDiscoveryInstanceTimeline({ host: 'lemmy.dbzer0.com', maxId: 'P100', fetchImpl: mockFetch });
  assert.equal(dbzPage.items.length, 1);
  assert.equal(dbzPage.items[0].media[0].url, 'https://lemmy.dbzer0.com/pictrs/image/sample.webp');
  assert.ok(seenUrls.some((u) => u.includes('lemmy.dbzer0.com/api/v3/post/list') && u.includes('page_cursor=P100')));

  const todonPage = await fetchDiscoveryInstanceTimeline({ host: 'todon.eu', fetchImpl: mockFetch });
  assert.equal(todonPage.items.length, 1);
  assert.equal(todonPage.items[0].id, 't_trend_1');
  assert.ok(seenUrls.some((u) => u.includes('todon.eu/api/v1/trends/statuses')));

  const harvested = await harvestSanctuaryFeed({
    tuning: {
      sliders: { recencyHalfLifeHours: 8 },
      discoveryChannels: ['council communism'],
      discoveryInstances: ['hexbear.net', 'todon.eu'],
    },
    fetchImpl: mockFetch,
    forceRefresh: true,
  });
  assert.ok(harvested.items.some((it) => it.content_text.includes('Council communism discussion thread')));
  assert.ok(harvested.items.some((it) => it.content_text.includes('Trending status on todon.eu')));
});

test('Feed preserves and hydrates viewer activity across deduplication, authenticated trending, and stream reloads', async () => {
  const { getTrendingStatuses } = await import('#fediverse/queries/fediverse.js');
  const { deduplicateUnifiedItems } = await import('#fediverse/core/schema/unifiedItem.js');
  const {
    feedStore,
    mutatePostAcrossStreams,
    resetFeedStoreForTests,
    setStreamItems,
  } = await import('#fediverse/state/feedStore.js');

  resetFeedStoreForTests();

  const authRequests = [];
  const mockFetch = async (url, init = {}) => {
    const u = String(url);
    const hdrs = new Headers(init.headers || {});
    authRequests.push({ url: u, auth: hdrs.get('authorization') || '' });
    if (u.includes('/api/v1/trends/statuses')) {
      return new Response(
        JSON.stringify([
          {
            id: 'trend-1',
            uri: 'https://mastodon.social/users/alice/statuses/trend-1',
            url: 'https://mastodon.social/@alice/trend-1',
            created_at: '2026-04-01T10:00:00.000Z',
            content: '<p>Trending post</p>',
            account: { id: 'a1', username: 'alice', acct: 'alice', display_name: 'Alice', url: 'https://mastodon.social/@alice' },
            favourited: true,
            reblogged: false,
            bookmarked: true,
            favourites_count: 5,
            reblogs_count: 1,
            replies_count: 0,
          },
        ]),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    return new Response('{}', { status: 404 });
  };

  const trendRes = await getTrendingStatuses({
    instanceUrl: 'https://mastodon.social',
    accessToken: 'masto_tok_123',
    fetchImpl: mockFetch,
  });
  assert.equal(authRequests[0].auth, 'Bearer masto_tok_123');
  assert.equal(trendRes.items[0].viewerState.favourited, true);
  assert.equal(trendRes.items[0].viewerState.bookmarked, true);

  // Deduplicating an interacted copy with an unauthenticated copy preserves viewer activity
  const deduped = deduplicateUnifiedItems([
    {
      id: 'mastodon:remote-99',
      protocol: 'mastodon',
      url: 'https://mastodon.social/@alice/trend-1',
      content_text: 'Trending post',
      date_published: '2026-04-01T10:00:00.000Z',
      author: { id: 'a1', handle: 'alice@mastodon.social', name: 'Alice' },
      _meta: {
        feedSource: 'following',
        mastodon: { statusId: 'remote-99', uri: 'https://mastodon.social/users/alice/statuses/trend-1', favourited: false, reblogged: false, bookmarked: false },
      },
    },
    {
      id: 'mastodon:home-99',
      protocol: 'mastodon',
      url: 'https://mastodon.social/@alice/trend-1',
      content_text: 'Trending post',
      date_published: '2026-04-01T10:00:00.000Z',
      author: { id: 'a1', handle: 'alice@mastodon.social', name: 'Alice' },
      _meta: {
        feedSource: 'discovery',
        feedFeedback: 'interested',
        mastodon: { statusId: 'home-99', uri: 'https://mastodon.social/users/alice/statuses/trend-1', favourited: true, reblogged: true, bookmarked: true },
      },
    },
  ]);
  assert.equal(deduped.length, 1);
  assert.equal(deduped[0]._meta.mastodon.favourited, true);
  assert.equal(deduped[0]._meta.mastodon.reblogged, true);
  assert.equal(deduped[0]._meta.mastodon.bookmarked, true);
  assert.equal(deduped[0]._meta.feedFeedback, 'interested');

  // Persisted viewerInteractions re-applies likes/boosts/bookmarks when a fresh feed reload arrives
  setStreamItems('feed', [
    {
      id: 'mastodon:disc-1',
      protocol: 'mastodon',
      url: 'https://fosstodon.org/@carol/55',
      content_text: 'Hello fediverse',
      date_published: '2026-04-01T11:00:00.000Z',
      author: { id: 'c1', handle: 'carol@fosstodon.org', name: 'Carol' },
      _meta: {
        mastodon: { statusId: 'disc-1', instanceUrl: 'https://mastodon.world', uri: 'https://fosstodon.org/users/carol/statuses/55', favourited: false, reblogged: false, bookmarked: false },
      },
    },
  ]);
  mutatePostAcrossStreams('mastodon:disc-1', (cur) => ({
    ...cur,
    _meta: {
      ...cur._meta,
      mastodon: { ...cur._meta.mastodon, favourited: true, bookmarked: true },
    },
  }));
  // Simulate fresh feed load from another unauthenticated instance with the same ActivityPub URI
  setStreamItems('feed', [
    {
      id: 'mastodon:other-inst-999',
      protocol: 'mastodon',
      url: 'https://fosstodon.org/@carol/55',
      content_text: 'Hello fediverse',
      date_published: '2026-04-01T11:00:00.000Z',
      author: { id: 'c1', handle: 'carol@fosstodon.org', name: 'Carol' },
      _meta: {
        mastodon: { statusId: 'other-inst-999', instanceUrl: 'https://mstdn.social', uri: 'https://fosstodon.org/users/carol/statuses/55', favourited: false, reblogged: false, bookmarked: false },
      },
    },
  ]);
  const reloaded = feedStore.get().streams.feed.items[0];
  assert.equal(reloaded._meta.mastodon.favourited, true);
  assert.equal(reloaded._meta.mastodon.bookmarked, true);

  resetFeedStoreForTests();
});

test('Replies tab hydrates Mastodon parent statuses cleanly', async () => {
  const { fetchOwnStatuses } = await import('#fediverse/queries/socialClient.js');
  const { createPostCard } = await import('#fediverse/components/PostCard.js');

  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u.includes('/api/v1/accounts/u1/statuses')) {
      return new Response(
        JSON.stringify([
          {
            id: 'reply_masto_1',
            uri: 'https://mastodon.social/users/alice/statuses/reply_masto_1',
            url: 'https://mastodon.social/@alice/reply_masto_1',
            created_at: '2026-11-23T07:00:00.000Z',
            content: '<p>@mike We need centralized commons</p>',
            in_reply_to_id: 'parent_masto_99',
            account: { id: 'u1', username: 'alice', acct: 'alice@mastodon.social', display_name: 'Alice' },
          },
        ]),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (u.includes('/api/v1/statuses/parent_masto_99')) {
      return new Response(
        JSON.stringify({
          id: 'parent_masto_99',
          uri: 'https://social.thegreens.uk/users/mike/statuses/parent_masto_99',
          url: 'https://social.thegreens.uk/@mike/parent_masto_99',
          created_at: '2026-11-23T06:30:00.000Z',
          content: '<p>Original message from Rev Mike about self-hosting</p>',
          account: { id: 'm1', username: 'mike', acct: 'mike@social.thegreens.uk', display_name: 'Rev Mike' },
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    return new Response(JSON.stringify({}), { status: 200, headers: { 'content-type': 'application/json' } });
  };

  try {
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    await upsertSocialAccount(
      {
        id: 'fediverse:alice@mastodon.social',
        platform: 'fediverse',
        instanceUrl: 'https://mastodon.social',
        handle: 'alice',
        acct: 'alice@mastodon.social',
        displayName: 'Alice',
        userId: 'u1',
      },
      { accessToken: 'tok_u1' }
    );

    const replies = await fetchOwnStatuses('u1', {
      tab: 'replies',
      protocol: 'mastodon',
      instanceUrl: 'https://mastodon.social',
      includeBridges: false,
      skipMetricsEnrichment: true,
    });
    assert.equal(replies.length, 1);
    assert.equal(replies[0]._meta?.replyContext?.text, 'Original message from Rev Mike about self-hosting');
    const card = createPostCard(replies[0], {});
    const ctxText = card.querySelector('.post-reply-context-text')?.textContent || '';
    assert.equal(ctxText.includes('Original message from Rev Mike'), true);
  } finally {
    resetAuthStoreForTests();
    globalThis.fetch = prevFetch;
    dom.restore();
  }
});

test('PostCard and Feed show active reply indicator for commented Mastodon posts and after publishing a reply', async () => {
  const { syncOwnViewerActivity } = await import('#fediverse/queries/feedHarvester.js');
  const { createPostCard } = await import('#fediverse/components/PostCard.js');
  const {
    feedStore,
    mergeDiscoveredViewerInteractions,
    resetFeedStoreForTests,
    setStreamItems,
  } = await import('#fediverse/state/feedStore.js');

  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u.includes('mastodon.social/api/v1/accounts/u_me/statuses')) {
      return new Response(
        JSON.stringify([
          {
            id: 'my_reply_1',
            created_at: '2026-11-23T07:50:00.000Z',
            content: '<p>@davidho Except the world is not a dead turkey.</p>',
            in_reply_to_id: 'home_copy_of_davidho',
            account: { id: 'u_me', username: 'davy', acct: 'davy@mastodon.social' },
          },
        ]),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (u.includes('mastodon.social/api/v1/statuses/home_copy_of_davidho')) {
      return new Response(
        JSON.stringify({
          id: 'home_copy_of_davidho',
          uri: 'https://mastodon.world/users/davidho/statuses/999',
          url: 'https://mastodon.world/@davidho/999',
          created_at: '2026-11-23T06:00:00.000Z',
          content: '<p>The whole idea of overshoot is crazy.</p>',
          account: { id: 'dh1', username: 'davidho', acct: 'davidho@mastodon.world' },
          favourited: false,
          reblogged: false,
          bookmarked: false,
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (u.includes('mastodon.social/api/v1/favourites')) {
      return new Response('[]', { status: 200, headers: { 'content-type': 'application/json' } });
    }
    return new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } });
  };

  try {
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    resetFeedStoreForTests();

    await upsertSocialAccount(
      {
        id: 'fediverse:davy@mastodon.social',
        platform: 'fediverse',
        instanceUrl: 'https://mastodon.social',
        handle: 'davy',
        acct: 'davy@mastodon.social',
        userId: 'u_me',
      },
      { accessToken: 'tok_me' }
    );

    setStreamItems('feed', [
      {
        id: 'mastodon:world_999',
        protocol: 'mastodon',
        url: 'https://mastodon.world/@davidho/999',
        content_text: 'The whole idea of overshoot is crazy.',
        date_published: '2026-11-23T06:00:00.000Z',
        author: { id: 'dh1', handle: 'davidho@mastodon.world', name: 'David Ho' },
        metrics: { replies: 4, reposts: 86, likes: 70 },
        _meta: {
          mastodon: {
            statusId: 'world_999',
            instanceUrl: 'https://mastodon.world',
            uri: 'https://mastodon.world/users/davidho/statuses/999',
          },
        },
      },
    ]);

    const entries = await syncOwnViewerActivity({
      fediAuth: await getAuthenticatedAccount('fediverse'),
    });
    mergeDiscoveredViewerInteractions(entries);

    const feedItems = feedStore.get().streams.feed.items;
    const mastoPost = feedItems.find((it) => it.id === 'mastodon:world_999');
    assert.equal(mastoPost._meta.viewerReplied, true);

    const mastoCard = createPostCard(mastoPost, {});
    const mastoReplyBtn = mastoCard.querySelector('.post-action-reply');
    assert.equal(mastoReplyBtn.classList.contains('is-active'), true);
    assert.equal(mastoReplyBtn.getAttribute('aria-pressed'), 'true');
    assert.equal(mastoReplyBtn.getAttribute('aria-label')?.startsWith('Replied'), true);
  } finally {
    resetFeedStoreForTests();
    resetAuthStoreForTests();
    globalThis.fetch = prevFetch;
    dom.restore();
  }
});

test('Video posting attaches video to Mastodon cleanly', async () => {
  const prevFetch = globalThis.fetch;
  const calls = [];

  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    const method = (init.method || 'GET').toUpperCase();
    calls.push({ url: u, method, body: init.body });

    if (u.endsWith('/images/generated/clip.mp4')) {
      return new Response(new Blob(['fake-mp4-bytes'], { type: 'video/mp4' }), {
        status: 200,
        headers: { 'content-type': 'video/mp4' },
      });
    }
    if (u.includes('/api/v2/media') && method === 'POST') {
      return new Response(
        JSON.stringify({
          id: 'm_vid_1',
          type: 'video',
          url: 'https://cdn.mastodon.social/media/clip.mp4',
          preview_url: 'https://cdn.mastodon.social/media/clip.png',
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (u.endsWith('/api/v1/statuses') && method === 'POST') {
      return new Response(
        JSON.stringify({
          id: 'm_stat_vid_1',
          uri: 'https://mastodon.social/users/alice/statuses/m_stat_vid_1',
          url: 'https://mastodon.social/@alice/m_stat_vid_1',
          content: '<p>Video post</p>',
          created_at: new Date().toISOString(),
          account: { id: 'u1', username: 'alice', acct: 'alice@mastodon.social' },
          media_attachments: [
            {
              id: 'm_vid_1',
              type: 'video',
              url: 'https://cdn.mastodon.social/media/clip.mp4',
              preview_url: 'https://cdn.mastodon.social/media/clip.png',
            },
          ],
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    return new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } });
  };

  try {
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    resetCompose();
    connectionStore.set({ mode: 'offline', nodeUrl: '' });

    await upsertSocialAccount(
      { id: 'fediverse:alice@mastodon.social', platform: 'fediverse', instanceUrl: 'https://mastodon.social', handle: 'alice', acct: 'alice@mastodon.social', userId: 'u1' },
      { accessToken: 'm_tok' }
    );

    // Post video from Sanctuary without explicit mimeType (URL-only .mp4)
    prefillFromUserBubble({
      text: 'Video post',
      media: [{ url: 'https://sanctuary.local/images/generated/clip.mp4', source: 'web' }],
    });
    const composedMedia = composeStore.get().mediaAttachments;
    assert.equal(composedMedia[0].type, 'video');
    assert.equal(composedMedia[0].mimeType, 'video/mp4');

    const pubOut = await publishOrganicPost({
      text: 'Video post',
      mediaAttachments: composedMedia,
    });
    assert.equal(pubOut.errors.length, 0);

    const mediaUpload = calls.find((c) => c.url.includes('/api/v2/media') && c.method === 'POST');
    assert.ok(mediaUpload);
    const statusCreate = calls.find((c) => c.url.endsWith('/api/v1/statuses') && c.method === 'POST');
    assert.ok(statusCreate);
    assert.deepEqual(JSON.parse(String(statusCreate.body)).media_ids, ['m_vid_1']);
  } finally {
    resetCompose();
    resetMemoryStorageForTests();
    resetAuthStoreForTests();
    globalThis.fetch = prevFetch;
  }
});
