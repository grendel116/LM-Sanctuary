import test from 'node:test';
import assert from 'node:assert/strict';

import { installMockDom } from '#mocks/mockDom.js';
import { mountMessagesScreen, resolveDirectConversationTarget } from '#fediverse/app/messages.js';
import {
  completeMatrixOidcFlow,
  isMatrixHandleOrRoom,
  listMatrixConversations,
  resetMatrixSyncState,
  resolveMatrixHomeserver,
  searchMatrixUsers,
  startMatrixOidcLogin,
} from '#fediverse/queries/matrix.js';
import {
  authStore,
  getAuthenticatedAccount,
  resetAuthStoreForTests,
  setKeePassVaultMode,
  syncSocialAccountsWithServer,
  upsertSocialAccount,
} from '#fediverse/state/authStore.js';
import { connectionStore, resetConnectionStoreForTests } from '#sanctuary/state/connection.js';
import { resetMemoryStorageForTests } from '#shell/storage/kvStorage.js';

function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

test('Matrix protocol: .well-known discovery, MSC2965 OIDC PKCE flow, and MXID grammar', async () => {
  assert.equal(isMatrixHandleOrRoom('@grendel116:inference.coop'), true);
  assert.equal(isMatrixHandleOrRoom('#general:inference.coop'), true);
  assert.equal(isMatrixHandleOrRoom('!abc123:matrix.org'), true);
  assert.equal(isMatrixHandleOrRoom('@alice@mastodon.social'), false);
  assert.equal(isMatrixHandleOrRoom('alice.bsky.social'), false);
  assert.equal(isMatrixHandleOrRoom('https://matrix.inference.coop'), false);

  const prevFetch = globalThis.fetch;
  let registeredBody = null;
  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    if (u === 'https://inference.coop/.well-known/matrix/client') {
      return jsonResponse({ 'm.homeserver': { base_url: 'https://matrix.inference.coop:443' } });
    }
    if (u === 'https://matrix.inference.coop/_matrix/client/versions') {
      return jsonResponse({ versions: ['v1.11', 'v1.15'] });
    }
    if (u === 'https://matrix.inference.coop/_matrix/client/v1/auth_metadata') {
      return jsonResponse({
        issuer: 'https://account.inference.coop/',
        authorization_endpoint: 'https://account.inference.coop/authorize',
        token_endpoint: 'https://account.inference.coop/oauth2/token',
        registration_endpoint: 'https://account.inference.coop/oauth2/registration',
        'org.matrix.msc4198.login_hint_types_supported': ['mxid'],
      });
    }
    if (u === 'https://account.inference.coop/oauth2/registration') {
      registeredBody = JSON.parse(init.body);
      return jsonResponse({ client_id: 'sanctuary_dyn_client_1' });
    }
    if (u === 'https://account.inference.coop/oauth2/token') {
      return jsonResponse({ access_token: 'mdat_coop_tok', refresh_token: 'mref_coop_tok' });
    }
    if (u === 'https://matrix.inference.coop/_matrix/client/v3/account/whoami') {
      return jsonResponse({ user_id: '@grendel116:inference.coop', device_id: 'DEVCOOP1' });
    }
    if (u.startsWith('https://matrix.inference.coop/_matrix/client/v3/profile/')) {
      return jsonResponse({ displayname: 'Grendel' });
    }
    return jsonResponse({ error: `unexpected ${u}` }, 404);
  };

  try {
    const resolved = await resolveMatrixHomeserver('@grendel116:inference.coop');
    assert.equal(resolved.homeserverUrl, 'https://matrix.inference.coop');
    assert.equal(resolved.mxidHint, '@grendel116:inference.coop');

    const { authorizeUrl, pendingState } = await startMatrixOidcLogin({
      homeserverInput: '@grendel116:inference.coop',
      redirectUri: 'http://127.0.0.1:5000/',
    });
    assert.equal(registeredBody.application_type, 'native');
    const parsedAuth = new URL(authorizeUrl);
    assert.equal(parsedAuth.origin, 'https://account.inference.coop');
    assert.equal(parsedAuth.searchParams.get('client_id'), 'sanctuary_dyn_client_1');
    assert.equal(parsedAuth.searchParams.get('code_challenge_method'), 'S256');
    assert.equal(parsedAuth.searchParams.get('login_hint'), 'mxid:@grendel116:inference.coop');
    assert.match(parsedAuth.searchParams.get('scope') || '', /\burn:matrix:client:api:\*/);
    assert.match(parsedAuth.searchParams.get('scope') || '', /\burn:matrix:client:device:[A-Z0-9]{12}\b/);

    const completed = await completeMatrixOidcFlow({ pending: pendingState, code: 'auth_code_xyz' });
    assert.match(completed.meta.id, /^matrix:[0-9a-f]{20}$/);
    assert.ok(!completed.meta.id.includes('grendel116'));
    assert.equal(completed.meta.platform, 'matrix');
    assert.equal(completed.meta.displayName, 'Grendel');
    assert.equal(completed.secrets.accessToken, 'mdat_coop_tok');
    assert.equal(completed.secrets.refreshToken, 'mref_coop_tok');
  } finally {
    globalThis.fetch = prevFetch;
  }
});

test('Matrix Direct Messages: /sync room/DM/invite filtering, accept invite, and send message in Direct tab', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  resetAuthStoreForTests();

  await upsertSocialAccount(
    {
      id: 'matrix:@grendel116:inference.coop',
      platform: 'matrix',
      instanceUrl: 'https://matrix.inference.coop',
      serviceUrl: 'https://matrix.inference.coop',
      userId: '@grendel116:inference.coop',
      handle: '@grendel116:inference.coop',
      acct: '@grendel116:inference.coop',
      displayName: 'Grendel',
    },
    { accessToken: 'mdat_live', refreshToken: 'mref_live' }
  );

  let joinedRooms = [];
  let sentPayloads = [];
  let createdRoomPayloads = [];

  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    const method = (init.method || 'GET').toUpperCase();
    if (u.includes('/_matrix/client/v3/sync')) {
      return jsonResponse({
        next_batch: 's_batch_1',
        account_data: {
          events: [
            { type: 'm.direct', content: { '@steward:inference.coop': ['!dm1:inference.coop'] } },
          ],
        },
        rooms: {
          invite: {
            '!inv_space:inference.coop': {
              invite_state: {
                events: [
                  { type: 'm.room.create', content: { type: 'm.space' } },
                  { type: 'm.room.name', content: { name: 'Inference Cooperative' } },
                ],
              },
            },
          },
          join: {
            '!space_root:inference.coop': {
              state: { events: [{ type: 'm.room.create', content: { type: 'm.space' } }] },
              timeline: { events: [] },
            },
            '!dm1:inference.coop': {
              state: {
                events: [
                  { type: 'm.room.member', state_key: '@steward:inference.coop', content: { membership: 'join', displayname: 'Co-op Steward' } },
                ],
              },
              timeline: {
                events: [
                  {
                    event_id: '$ev1',
                    type: 'm.room.message',
                    sender: '@steward:inference.coop',
                    origin_server_ts: 1700000005000,
                    content: { msgtype: 'm.text', body: 'Welcome to the co-op!' },
                  },
                ],
              },
              unread_notifications: { notification_count: 1 },
            },
            '!general:inference.coop': {
              state: {
                events: [
                  { type: 'm.room.name', content: { name: 'General' } },
                  { type: 'm.room.canonical_alias', content: { alias: '#general:inference.coop' } },
                ],
              },
              timeline: {
                events: [
                  {
                    event_id: '$ev2',
                    type: 'm.room.message',
                    sender: '@alice:inference.coop',
                    origin_server_ts: 1700000009000,
                    content: { msgtype: 'm.text', body: 'Hello #general' },
                  },
                ],
              },
              unread_notifications: { notification_count: 0 },
            },
          },
        },
      });
    }
    if (u.includes('/_matrix/client/v3/rooms/') && u.includes('/messages')) {
      return jsonResponse({
        chunk: [
          {
            event_id: '$ev1',
            type: 'm.room.message',
            sender: '@steward:inference.coop',
            origin_server_ts: 1700000005000,
            content: { msgtype: 'm.text', body: 'Welcome to the co-op!' },
          },
        ],
      });
    }
    if (u.includes('/read_markers') && method === 'POST') {
      return jsonResponse({});
    }
    if (u.includes('/_matrix/client/v3/join/') && method === 'POST') {
      joinedRooms.push(decodeURIComponent(u.split('/join/')[1]));
      return jsonResponse({ room_id: '!inv_space:inference.coop' });
    }
    if (u.includes('/send/m.room.message/') && method === 'PUT') {
      sentPayloads.push(JSON.parse(init.body));
      return jsonResponse({ event_id: '$ev_sent_1' });
    }
    if (u.endsWith('/_matrix/client/v3/createRoom') && method === 'POST') {
      createdRoomPayloads.push(JSON.parse(init.body));
      return jsonResponse({ room_id: '!new_dm:inference.coop' });
    }
    if (u.includes('/account_data/m.direct')) {
      return jsonResponse({});
    }
    return jsonResponse({});
  };

  try {
    // 1. Verify /sync skips joined m.space container, includes Space invite, #general room, and 1:1 DM
    const synced = await listMatrixConversations({
      homeserverUrl: 'https://matrix.inference.coop',
      userId: '@grendel116:inference.coop',
      accessToken: 'mdat_live',
    });
    assert.equal(synced.conversations.length, 3);
    const ids = synced.conversations.map((c) => c.id);
    assert.ok(!ids.includes('!space_root:inference.coop'));
    assert.ok(ids.includes('!inv_space:inference.coop'));
    assert.ok(ids.includes('!general:inference.coop'));
    assert.ok(ids.includes('!dm1:inference.coop'));

    // 2. Verify MXID target resolution creates a 1:1 direct room
    const createdConvo = await resolveDirectConversationTarget('@bob:matrix.org', {
      matrixConvos: synced.conversations,
    });
    assert.equal(createdConvo.network, 'matrix');
    assert.equal(createdConvo.id, '!new_dm:inference.coop');
    assert.deepEqual(createdRoomPayloads[0].invite, ['@bob:matrix.org']);

    // 3. Mount Messages screen, open 1:1 Matrix DM, and send a message
    const host = dom.document.createElement('div');
    dom.document.body.appendChild(host);
    const screen = mountMessagesScreen(host, { initialTab: 'direct' });
    await new Promise((r) => setTimeout(r, 40));

    const rowButtons = [...host.querySelectorAll('.convo-row--human')];
    assert.equal(rowButtons.length, 2, 'Only active joined Matrix DMs and channels appear in inbox list');
    assert.ok(!rowButtons.some((btn) => btn.textContent.includes('Inference Cooperative (Space)')));
    assert.ok(rowButtons.some((btn) => btn.textContent.includes('General')));
    const dmRow = rowButtons.find((btn) => btn.textContent.includes('Co-op Steward'));
    assert.ok(dmRow, 'Expected Co-op Steward Matrix DM row');
    dmRow.click();
    await new Promise((r) => setTimeout(r, 30));

    assert.equal(host.querySelector('.dm-network-pill')?.textContent, 'Matrix');
    assert.match(host.textContent, /Welcome to the co-op!/);

    const input = host.querySelector('#human-dm-input');
    input.value = 'Glad to be here!';
    input.dispatchEvent(new Event('input', { bubbles: true }));
    host.querySelector('.human-dm-reply-form').dispatchEvent(
      new Event('submit', { bubbles: true, cancelable: true })
    );
    await new Promise((r) => setTimeout(r, 30));

    assert.equal(sentPayloads.length, 1);
    assert.deepEqual(sentPayloads[0], { msgtype: 'm.text', body: 'Glad to be here!' });

    screen.destroy?.();
  } finally {
    globalThis.fetch = prevFetch;
    dom.cleanup?.();
  }
});

test('Matrix Space hierarchy channels, room-member user fallback, and KeePassXC vault promotion preserve tokens and discover rooms/users', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  resetMemoryStorageForTests();
  resetAuthStoreForTests();
  resetConnectionStoreForTests();

  // Simulate OAuth callback saving locally before .kdbx vault mode activates
  await upsertSocialAccount(
    {
      id: 'matrix:coop1234567890abcdef',
      platform: 'matrix',
      instanceUrl: 'https://matrix.inference.coop',
      serviceUrl: 'https://matrix.inference.coop',
      userId: '@davy:inference.coop',
      handle: '@davy:inference.coop',
      acct: '@davy:inference.coop',
      displayName: 'Davy',
    },
    { accessToken: 'mdat_oidc_live', refreshToken: 'mref_oidc_live' }
  );

  await setKeePassVaultMode(true);
  const promoted = await getAuthenticatedAccount('matrix');
  assert.equal(promoted?.secrets?.accessToken, 'mdat_oidc_live');

  let serverPutPayload = null;
  let joinedTargets = [];
  connectionStore.set({ mode: 'online', nodeUrl: 'http://127.0.0.1:5000' });

  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    const method = (init.method || 'GET').toUpperCase();
    if (u === 'http://127.0.0.1:5000/api/social/accounts' && method === 'GET') {
      return jsonResponse({ accounts: [] });
    }
    if (u.startsWith('http://127.0.0.1:5000/api/social/accounts/') && method === 'PUT') {
      serverPutPayload = JSON.parse(init.body);
      return jsonResponse(serverPutPayload);
    }
    if (u.includes('/_matrix/client/v3/sync')) {
      return jsonResponse({
        next_batch: 's_space_1',
        rooms: {
          join: {
            '!coop_space:inference.coop': {
              state: {
                events: [
                  { type: 'm.room.create', content: { type: 'm.space' } },
                  { type: 'm.room.name', content: { name: 'Inference Co-op' } },
                  {
                    type: 'm.space.child',
                    state_key: '!models_room:inference.coop',
                    content: { via: ['inference.coop'] },
                  },
                ],
              },
              timeline: { events: [] },
            },
          },
        },
      });
    }
    if (u.includes('/_matrix/client/v1/rooms/') && u.includes('/hierarchy')) {
      return jsonResponse({
        rooms: [
          { room_id: '!coop_space:inference.coop', room_type: 'm.space', name: 'Inference Co-op' },
          {
            room_id: '!models_room:inference.coop',
            canonical_alias: '#models:inference.coop',
            name: 'Models & Inference',
            topic: 'Co-op GPU cluster coordination',
            num_joined_members: 18,
          },
        ],
      });
    }
    if (u.includes('/joined_members')) {
      return jsonResponse({
        joined: {
          '@davy:inference.coop': { display_name: 'Davy' },
          '@maya:inference.coop': { display_name: 'Maya Chen' },
        },
      });
    }
    if (u.includes('/_matrix/client/v3/user_directory/search')) {
      return jsonResponse({ results: [] });
    }
    if (u.includes('/_matrix/client/v3/join/') && method === 'POST') {
      joinedTargets.push(u);
      return jsonResponse({ room_id: '!models_room:inference.coop' });
    }
    if (u.includes('/_matrix/client/v3/rooms/') && u.includes('/messages')) {
      return jsonResponse({ chunk: [] });
    }
    return jsonResponse({});
  };

  try {
    assert.equal(await syncSocialAccountsWithServer(), true);
    assert.equal(serverPutPayload?.secrets?.accessToken, 'mdat_oidc_live');

    const users = await searchMatrixUsers({
      homeserverUrl: 'https://matrix.inference.coop',
      query: 'maya',
      ownUserId: '@davy:inference.coop',
      fallbackRoomIds: ['!coop_space:inference.coop'],
      accessToken: 'mdat_oidc_live',
    });
    assert.deepEqual(users, [{ userId: '@maya:inference.coop', displayName: 'Maya Chen' }]);

    const host = dom.document.createElement('div');
    dom.document.body.appendChild(host);
    const screen = mountMessagesScreen(host, { initialTab: 'direct' });
    await new Promise((r) => setTimeout(r, 50));

    // Unjoined Space channels stay out of MATRIX CHANNELS until engaged/joined via search
    assert.doesNotMatch(host.textContent, /Matrix Channels/);
    assert.doesNotMatch(host.textContent, /Models & Inference/);

    // Typing or submitting #models:inference.coop in the search bar discovers and joins the Space channel with viaServers
    const searchInp = host.querySelector('.messages-new-dm-form input');
    assert.ok(searchInp);
    searchInp.value = '#models:inference.coop';
    host.querySelector('.messages-new-dm-form').dispatchEvent(
      new Event('submit', { bubbles: true, cancelable: true })
    );
    await new Promise((r) => setTimeout(r, 40));

    assert.equal(joinedTargets.length, 1);
    assert.match(joinedTargets[0], /server_name=inference\.coop/);

    // Once joined, returning to the Direct list now renders the engaged channel under MATRIX CHANNELS
    host.querySelector('.dm-dock-back-btn')?.click();
    await new Promise((r) => setTimeout(r, 20));
    assert.match(host.textContent, /Matrix Channels/);
    assert.match(host.textContent, /Models & Inference/);
    screen.destroy?.();

    // Also verify missing vault token renders an actionable Reconnect Matrix notice instead of silent blank state
    resetAuthStoreForTests();
    authStore.set({
      accounts: [
        {
          id: 'matrix:missingtok1234567890',
          platform: 'matrix',
          instanceUrl: 'https://matrix.inference.coop',
          handle: '@davy:inference.coop',
          acct: '@davy:inference.coop',
        },
      ],
      activeMatrixId: 'matrix:missingtok1234567890',
      isMatrixConnected: true,
      hydrated: true,
    });
    const host2 = dom.document.createElement('div');
    dom.document.body.appendChild(host2);
    const screen2 = mountMessagesScreen(host2, { initialTab: 'direct' });
    await new Promise((r) => setTimeout(r, 40));
    assert.match(host2.textContent, /Matrix session expired/);
    screen2.destroy?.();
  } finally {
    globalThis.fetch = prevFetch;
    resetConnectionStoreForTests();
    resetAuthStoreForTests();
    resetMemoryStorageForTests();
    dom.cleanup?.();
  }
});

test('Matrix Messenger: resolves mxc:// avatars, displays member usernames, and sends/redacts m.reaction', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  resetMemoryStorageForTests();
  resetAuthStoreForTests();
  resetConnectionStoreForTests();

  const reactionPuts = [];
  const redactionPuts = [];
  const mediaDownloads = [];
  let timelineChunk = [
    {
      event_id: '$ev_msg_1',
      type: 'm.room.message',
      sender: '@alice:inference.coop',
      origin_server_ts: 1700000100000,
      content: { msgtype: 'm.text', body: 'Cluster status green!' },
    },
    {
      event_id: '$ev_react_me',
      type: 'm.reaction',
      sender: '@davy:inference.coop',
      origin_server_ts: 1700000101000,
      content: {
        'm.relates_to': { rel_type: 'm.annotation', event_id: '$ev_msg_1', key: '👍' },
      },
    },
    {
      event_id: '$ev_react_redacted',
      type: 'm.reaction',
      sender: '@alice:inference.coop',
      origin_server_ts: 1700000102000,
      content: {
        'm.relates_to': { rel_type: 'm.annotation', event_id: '$ev_msg_1', key: '😢' },
      },
    },
    {
      event_id: '$ev_redaction_1',
      type: 'm.room.redaction',
      sender: '@alice:inference.coop',
      redacts: '$ev_react_redacted',
      origin_server_ts: 1700000103000,
      content: {},
    },
  ];

  await upsertSocialAccount(
    {
      id: 'matrix:@davy:inference.coop',
      platform: 'matrix',
      instanceUrl: 'https://matrix.inference.coop',
      serviceUrl: 'https://matrix.inference.coop',
      userId: '@davy:inference.coop',
      handle: '@davy:inference.coop',
      acct: '@davy:inference.coop',
      displayName: 'Davy',
      avatar: 'mxc://inference.coop/davy_av',
    },
    { accessToken: 'mdat_live_react', refreshToken: 'mref_live_react' }
  );

  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    const method = (init.method || 'GET').toUpperCase();
    if (u.includes('/_matrix/client/v3/sync')) {
      return jsonResponse({
        next_batch: 's_react_1',
        rooms: {
          join: {
            '!general:inference.coop': {
              state: {
                events: [
                  { type: 'm.room.name', content: { name: 'General' } },
                  { type: 'm.room.canonical_alias', content: { alias: '#general:inference.coop' } },
                  { type: 'm.room.avatar', content: { url: 'mxc://inference.coop/room_av' } },
                ],
              },
              timeline: {
                events: [
                  {
                    event_id: '$ev_msg_1',
                    type: 'm.room.message',
                    sender: '@alice:inference.coop',
                    origin_server_ts: 1700000100000,
                    content: { msgtype: 'm.text', body: 'Cluster status green!' },
                  },
                ],
              },
              unread_notifications: { notification_count: 0 },
            },
          },
        },
      });
    }
    if (u.includes('/joined_members')) {
      return jsonResponse({
        joined: {
          '@davy:inference.coop': { display_name: 'Davy', avatar_url: 'mxc://inference.coop/davy_av' },
          '@alice:inference.coop': { display_name: 'Alice Coop', avatar_url: 'mxc://inference.coop/alice_av' },
        },
      });
    }
    if (u.includes('/_matrix/client/v3/rooms/') && u.includes('/messages')) {
      return jsonResponse({ chunk: [...timelineChunk].reverse() });
    }
    if (u.includes('/_matrix/client/v1/media/download/')) {
      mediaDownloads.push(u);
      return new Response(new Uint8Array([137, 80, 78, 71]), {
        status: 200,
        headers: { 'content-type': 'image/png' },
      });
    }
    if (u.includes('/send/m.reaction/') && method === 'PUT') {
      const payload = JSON.parse(init.body || '{}');
      reactionPuts.push(payload);
      timelineChunk.push({
        event_id: '$ev_react_fire',
        type: 'm.reaction',
        sender: '@davy:inference.coop',
        origin_server_ts: 1700000104000,
        content: payload,
      });
      return jsonResponse({ event_id: '$ev_react_fire' });
    }
    if (u.includes('/redact/') && method === 'PUT') {
      redactionPuts.push(u);
      timelineChunk = timelineChunk.filter((e) => e.event_id !== '$ev_react_me');
      return jsonResponse({ event_id: '$ev_redact_done' });
    }
    return jsonResponse({});
  };

  try {
    const host = dom.document.createElement('div');
    dom.document.body.appendChild(host);
    const screen = mountMessagesScreen(host, { initialTab: 'direct' });
    await new Promise((r) => setTimeout(r, 60));

    const roomRow = Array.from(host.querySelectorAll('.convo-row--human')).find((r) => r.textContent.includes('General'));
    assert.ok(roomRow);
    assert.match(roomRow.querySelector('.convo-avatar')?.src || '', /^blob:/);

    roomRow.click();
    await new Promise((r) => setTimeout(r, 60));

    const msgRow = host.querySelector('.message-row.program-row');
    assert.ok(msgRow);
    assert.equal(msgRow.querySelector('.dm-sender-label')?.textContent, 'Alice Coop');
    assert.equal(msgRow.querySelector('.dm-sender-handle')?.textContent, '@alice:inference.coop');
    assert.match(msgRow.querySelector('.avatar')?.src || '', /^blob:/);
    assert.ok(mediaDownloads.some((u) => u.includes('/alice_av')));
    assert.ok(mediaDownloads.some((u) => u.includes('/room_av')));

    // Redacted 😢 must not render; active 👍 must render
    const chips = Array.from(msgRow.querySelectorAll('.dm-reaction-chip'));
    assert.equal(chips.length, 1);
    assert.ok(chips[0].classList.contains('is-active'));
    assert.equal(chips[0].querySelector('.dm-reaction-emoji')?.textContent, '👍');

    // Add 🔥 reaction
    msgRow.querySelector('.dm-reaction-add-btn')?.click();
    const fireBtn = Array.from(msgRow.querySelectorAll('.dm-reaction-picker-btn')).find((b) => b.textContent === '🔥');
    assert.ok(fireBtn);
    fireBtn.click();
    await new Promise((r) => setTimeout(r, 50));

    assert.equal(reactionPuts.length, 1);
    assert.deepEqual(reactionPuts[0], {
      'm.relates_to': { rel_type: 'm.annotation', event_id: '$ev_msg_1', key: '🔥' },
    });

    // Click active 👍 chip to redact own reaction
    const activeThumb = host.querySelector('.message-row.program-row .dm-reaction-chip.is-active');
    assert.ok(activeThumb);
    activeThumb.click();
    await new Promise((r) => setTimeout(r, 50));

    assert.equal(redactionPuts.length, 1);
    assert.match(redactionPuts[0], /\/redact\/%24ev_react_me\//);

    screen.destroy?.();
  } finally {
    globalThis.fetch = prevFetch;
    resetConnectionStoreForTests();
    resetAuthStoreForTests();
    resetMemoryStorageForTests();
    dom.cleanup?.();
  }
});

test('Matrix Messenger: incremental /sync?since=, m.replace edits, redactions, replies, m.file, and scrollback pagination', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  resetAuthStoreForTests();
  resetMatrixSyncState();

  await upsertSocialAccount(
    {
      id: 'matrix:inc_test_1',
      platform: 'matrix',
      instanceUrl: 'https://matrix.inference.coop',
      serviceUrl: 'https://matrix.inference.coop',
      userId: '@grendel:inference.coop',
      handle: '@grendel:inference.coop',
      acct: '@grendel:inference.coop',
      displayName: 'Grendel',
    },
    { accessToken: 'mdat_inc', refreshToken: 'mref_inc', deviceId: 'DEVINC1' }
  );

  const syncUrls = [];
  const sentBodies = [];
  const messagesUrls = [];

  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    const method = (init.method || 'GET').toUpperCase();
    if (u.includes('/_matrix/client/v3/user/') && u.includes('/filter') && method === 'POST') {
      return jsonResponse({ filter_id: 'flt_inc_1' });
    }
    if (u.includes('/_matrix/client/v3/sync')) {
      syncUrls.push(u);
      if (u.includes('since=batch_1')) {
        return jsonResponse({
          next_batch: 'batch_2',
          rooms: {
            join: {
              '!room1:inference.coop': {
                ephemeral: {
                  events: [
                    { type: 'm.typing', content: { user_ids: ['@alice:inference.coop'] } },
                    {
                      type: 'm.receipt',
                      content: {
                        '$ev_orig': { 'm.read': { '@alice:inference.coop': { ts: 1700000010000 } } },
                      },
                    },
                  ],
                },
                timeline: { events: [] },
              },
            },
          },
        });
      }
      return jsonResponse({
        next_batch: 'batch_1',
        rooms: {
          join: {
            '!room1:inference.coop': {
              state: {
                events: [
                  { type: 'm.room.name', content: { name: 'Dev Room' } },
                  { type: 'm.room.member', state_key: '@alice:inference.coop', content: { membership: 'join', displayname: 'Alice' } },
                ],
              },
              timeline: {
                events: [
                  {
                    event_id: '$ev_orig',
                    type: 'm.room.message',
                    sender: '@alice:inference.coop',
                    origin_server_ts: 1700000001000,
                    content: { msgtype: 'm.text', body: 'Original draft' },
                  },
                ],
              },
              unread_notifications: { notification_count: 0 },
            },
          },
        },
      });
    }
    if (u.includes('/rooms/!room1%3Ainference.coop/messages')) {
      messagesUrls.push(u);
      if (u.includes('from=tok_older_1')) {
        return jsonResponse({
          start: 'tok_older_1',
          end: '',
          chunk: [
            {
              event_id: '$ev_ancient',
              type: 'm.room.message',
              sender: '@alice:inference.coop',
              origin_server_ts: 1700000000100,
              content: { msgtype: 'm.text', body: 'Older paginated message' },
            },
          ],
        });
      }
      return jsonResponse({
        start: 'tok_start_1',
        end: 'tok_older_1',
        chunk: [
          {
            event_id: '$ev_file',
            type: 'm.room.message',
            sender: '@alice:inference.coop',
            origin_server_ts: 1700000005000,
            content: {
              msgtype: 'm.file',
              body: 'spec.pdf',
              url: 'mxc://inference.coop/file_spec_1',
              info: { mimetype: 'application/pdf', size: 2048 },
            },
          },
          {
            event_id: '$ev_reply',
            type: 'm.room.message',
            sender: '@grendel:inference.coop',
            origin_server_ts: 1700000004000,
            content: {
              msgtype: 'm.text',
              body: '> <@alice:inference.coop> Edited text\n\nReplying to Alice!',
              'm.relates_to': { 'm.in_reply_to': { event_id: '$ev_orig' } },
            },
          },
          {
            event_id: '$ev_redact_ev',
            type: 'm.room.redaction',
            sender: '@alice:inference.coop',
            redacts: '$ev_deleted',
            origin_server_ts: 1700000003500,
            content: {},
          },
          {
            event_id: '$ev_deleted',
            type: 'm.room.message',
            sender: '@alice:inference.coop',
            origin_server_ts: 1700000003000,
            content: { msgtype: 'm.text', body: 'SHOULD_NOT_APPEAR_REDACTED' },
          },
          {
            event_id: '$ev_spoof_edit',
            type: 'm.room.message',
            sender: '@mallory:evil.org',
            origin_server_ts: 1700000002500,
            content: {
              msgtype: 'm.text',
              body: '* SPOOFED',
              'm.new_content': { msgtype: 'm.text', body: 'SPOOFED_BY_MALLORY' },
              'm.relates_to': { rel_type: 'm.replace', event_id: '$ev_orig' },
            },
          },
          {
            event_id: '$ev_valid_edit',
            type: 'm.room.message',
            sender: '@alice:inference.coop',
            origin_server_ts: 1700000002000,
            content: {
              msgtype: 'm.text',
              body: '* Edited text',
              'm.new_content': { msgtype: 'm.text', body: 'Edited text' },
              'm.relates_to': { rel_type: 'm.replace', event_id: '$ev_orig' },
            },
          },
          {
            event_id: '$ev_orig',
            type: 'm.room.message',
            sender: '@alice:inference.coop',
            origin_server_ts: 1700000001000,
            content: { msgtype: 'm.text', body: 'Original draft' },
          },
        ],
      });
    }
    if (u.includes('/joined_members')) {
      return jsonResponse({ joined: { '@alice:inference.coop': { display_name: 'Alice' } } });
    }
    if (u.includes('/send/m.room.message/') && method === 'PUT') {
      sentBodies.push(JSON.parse(init.body));
      return jsonResponse({ event_id: `$sent_${sentBodies.length}` });
    }
    if (u.includes('/read_markers') || u.includes('/typing/')) {
      return jsonResponse({});
    }
    return jsonResponse({});
  };

  try {
    const host = dom.document.createElement('div');
    dom.document.body.appendChild(host);
    const screen = mountMessagesScreen(host, { initialTab: 'direct' });
    await new Promise((r) => setTimeout(r, 60));

    // Subsequent poll uses incremental since=batch_1
    await screen.pollNow();
    assert.ok(syncUrls.some((u) => u.includes('since=batch_1')), 'expected incremental /sync?since=batch_1 on pollNow');

    const roomRow = Array.from(host.querySelectorAll('.convo-row--human')).find((r) => r.textContent.includes('Dev Room'));
    assert.ok(roomRow);
    roomRow.click();
    await new Promise((r) => setTimeout(r, 60));

    const allText = host.textContent || '';
    // Valid m.replace edit applied in-place; spoofed edit & redacted event absent
    assert.ok(allText.includes('Edited text'));
    assert.ok(!allText.includes('Original draft'));
    assert.ok(!allText.includes('SPOOFED_BY_MALLORY'));
    assert.ok(!allText.includes('SHOULD_NOT_APPEAR_REDACTED'));
    assert.ok(host.querySelector('.dm-edited-tag'));
    // Reply quote pill rendered with fallback stripped
    const quoteEl = host.querySelector('.dm-reply-quote');
    assert.ok(quoteEl);
    assert.ok(quoteEl.textContent.includes('Edited text'));
    assert.ok(allText.includes('Replying to Alice!'));
    // m.file download button rendered
    const dlBtn = host.querySelector('.dm-file-download-btn');
    assert.ok(dlBtn && dlBtn.textContent.includes('spec.pdf'));
    // Typing bar shows Alice from incremental sync
    const typingBar = host.querySelector('.dm-typing-bar');
    assert.ok(typingBar && !typingBar.hidden && typingBar.textContent.toLowerCase().includes('alice'));

    // Read receipt renders compact eye icon + "+ 1" with full display name on hover
    const receiptBadge = host.querySelector('.dm-read-receipt');
    assert.ok(receiptBadge, 'expected .dm-read-receipt badge');
    assert.equal(receiptBadge.querySelector('.dm-read-receipt-count')?.textContent, '+ 1');
    assert.match(receiptBadge.querySelector('.dm-read-receipt-icon')?.innerHTML || '', /<svg/i);
    assert.equal(receiptBadge.title, 'Seen by Alice');

    // Scrollback pagination loads older messages
    const olderBtn = host.querySelector('.dm-load-older-btn');
    assert.ok(olderBtn);
    olderBtn.click();
    await new Promise((r) => setTimeout(r, 60));
    assert.ok(messagesUrls.some((u) => u.includes('from=tok_older_1')));
    assert.ok((host.textContent || '').includes('Older paginated message'));

    // Hover action buttons match main program chat (.message-actions > .action-icon-btn)
    const replyBtn = host.querySelector('.message-row.program-row .message-actions .action-icon-btn[data-action="reply"]');
    assert.ok(replyBtn && /<svg/i.test(replyBtn.innerHTML || ''));
    replyBtn.click();
    const input = host.querySelector('#human-dm-input');
    input.value = 'Got your file!';
    host.querySelector('.human-dm-reply-form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    await new Promise((r) => setTimeout(r, 60));
    assert.ok(sentBodies.some((b) => b['m.relates_to']?.['m.in_reply_to']?.event_id));

    screen.destroy?.();
  } finally {
    globalThis.fetch = prevFetch;
    resetMatrixSyncState();
    resetConnectionStoreForTests();
    resetAuthStoreForTests();
    resetMemoryStorageForTests();
    dom.cleanup?.();
  }
});

test('Matrix Messenger: optimistic local echo, WeeChat slash commands (/me, /topic, /invite, /leave), and typing', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  resetAuthStoreForTests();
  resetMatrixSyncState();

  await upsertSocialAccount(
    {
      id: 'matrix:slash_test_1',
      platform: 'matrix',
      instanceUrl: 'https://matrix.inference.coop',
      serviceUrl: 'https://matrix.inference.coop',
      userId: '@grendel:inference.coop',
      handle: '@grendel:inference.coop',
      acct: '@grendel:inference.coop',
      displayName: 'Grendel',
    },
    { accessToken: 'mdat_slash', refreshToken: 'mref_slash', deviceId: 'DEVSL1' }
  );

  const calls = [];
  let releaseSend = null;

  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    const method = (init.method || 'GET').toUpperCase();
    const body = init.body && typeof init.body === 'string' ? JSON.parse(init.body) : null;
    calls.push({ u, method, body });
    if (u.includes('/_matrix/client/v3/sync')) {
      return jsonResponse({
        next_batch: 'b_sl_1',
        rooms: {
          join: {
            '!slroom:inference.coop': {
              state: { events: [{ type: 'm.room.name', content: { name: 'Slash Lab' } }] },
              timeline: { events: [] },
              unread_notifications: { notification_count: 0 },
            },
          },
        },
      });
    }
    if (u.includes('/messages')) {
      return jsonResponse({ chunk: [] });
    }
    if (u.includes('/joined_members')) {
      return jsonResponse({ joined: {} });
    }
    if (u.includes('/send/m.room.message/') && method === 'PUT') {
      if (body?.body === 'Optimistic hello') {
        await new Promise((resolve) => { releaseSend = resolve; });
      }
      return jsonResponse({ event_id: '$ev_ok' });
    }
    return jsonResponse({});
  };

  try {
    const host = dom.document.createElement('div');
    dom.document.body.appendChild(host);
    const screen = mountMessagesScreen(host, { initialTab: 'direct' });
    await new Promise((r) => setTimeout(r, 60));

    const roomRow = Array.from(host.querySelectorAll('.convo-row--human')).find((r) => r.textContent.includes('Slash Lab'));
    roomRow.click();
    await new Promise((r) => setTimeout(r, 60));

    const input = host.querySelector('#human-dm-input');
    const form = host.querySelector('.human-dm-reply-form');

    // Trigger debounced typing notification + optimistic local echo
    input.value = 'Optimistic hello';
    input.dispatchEvent(new Event('input', { bubbles: true }));
    form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    await new Promise((r) => setTimeout(r, 25));

    // Pending echo bubble rendered immediately before server responds
    assert.ok(host.querySelector('.message-row.is-pending-echo'));
    assert.equal(input.value, '');
    releaseSend?.();
    await new Promise((r) => setTimeout(r, 50));

    // /me, /topic, /invite, /leave
    for (const cmd of ['/me waves hello', '/topic Sprint 42', '/invite @bob:inference.coop', '/leave']) {
      input.value = cmd;
      form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      await new Promise((r) => setTimeout(r, 50));
    }

    assert.ok(calls.some((c) => c.u.includes('/typing/') && c.body?.typing === true));
    assert.ok(calls.some((c) => c.u.includes('/send/m.room.message/') && c.body?.msgtype === 'm.emote' && c.body?.body === 'waves hello'));
    assert.ok(calls.some((c) => c.u.includes('/state/m.room.topic') && c.body?.topic === 'Sprint 42'));
    assert.ok(calls.some((c) => c.u.includes('/invite') && c.body?.user_id === '@bob:inference.coop'));
    assert.ok(calls.some((c) => c.u.includes('/leave') && c.method === 'POST'));

    screen.destroy?.();
  } finally {
    globalThis.fetch = prevFetch;
    resetMatrixSyncState();
    resetConnectionStoreForTests();
    resetAuthStoreForTests();
    resetMemoryStorageForTests();
    dom.cleanup?.();
  }
});

test('Matrix Messenger: E2EE room decrypts Megolm timeline and sends encrypted m.room.encrypted via lazy matrixCrypto.js', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  resetAuthStoreForTests();
  resetMatrixSyncState();

  const cryptoMod = await import('#fediverse/queries/matrixCrypto.js');
  cryptoMod.clearMatrixCryptoMemoryCache();

  const acctId = 'matrix:e2ee_ui_test_1';
  await upsertSocialAccount(
    {
      id: acctId,
      platform: 'matrix',
      instanceUrl: 'https://matrix.inference.coop',
      serviceUrl: 'https://matrix.inference.coop',
      userId: '@grendel:inference.coop',
      handle: '@grendel:inference.coop',
      acct: '@grendel:inference.coop',
      displayName: 'Grendel',
    },
    { accessToken: 'mdat_e2ee', refreshToken: 'mref_e2ee', deviceId: 'DEVE2EE1' }
  );

  // Pre-seed sender's Megolm session & an incoming encrypted event
  let vaultState = await cryptoMod.ensureMatrixDeviceIdentity({
    accountId: acctId,
    userId: '@grendel:inference.coop',
    deviceId: 'DEVE2EE1',
    persist: false,
  });
  const encRes = await cryptoMod.encryptMegolmEvent(vaultState, {
    roomId: '!secroom:inference.coop',
    deviceId: 'DEVE2EE1',
    plaintextType: 'm.room.message',
    plaintextContent: { msgtype: 'm.text', body: 'Secret Megolm hello!' },
  });
  await cryptoMod.importInboundMegolmSession(vaultState, {
    roomId: '!secroom:inference.coop',
    senderKey: encRes.content.sender_key,
    sessionId: encRes.content.session_id,
    sessionKey: encRes.roomKeyPayload.session_key,
  });

  const encryptedSends = [];
  const incomingEvent = {
    event_id: '$ev_enc_1',
    type: 'm.room.encrypted',
    sender: '@alice:inference.coop',
    origin_server_ts: 1700000010000,
    content: encRes.content,
  };

  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    const method = (init.method || 'GET').toUpperCase();
    if (u.includes('/api/social/matrix/e2ee')) {
      if (method === 'PUT') {
        const parsed = JSON.parse(init.body);
        vaultState = parsed.state;
        return jsonResponse({ ok: true });
      }
      return jsonResponse({ state: vaultState });
    }
    if (u.includes('/_matrix/client/v3/sync')) {
      return jsonResponse({
        next_batch: 'b_e2ee_1',
        rooms: {
          join: {
            '!secroom:inference.coop': {
              state: {
                events: [
                  { type: 'm.room.name', content: { name: 'Secret Vault Room' } },
                  { type: 'm.room.encryption', content: { algorithm: 'm.megolm.v1.aes-sha2' } },
                ],
              },
              timeline: { events: [incomingEvent] },
              unread_notifications: { notification_count: 0 },
            },
          },
        },
      });
    }
    if (u.includes('/messages')) {
      return jsonResponse({ chunk: [incomingEvent] });
    }
    if (u.includes('/joined_members')) {
      return jsonResponse({ joined: { '@grendel:inference.coop': { display_name: 'Grendel' } } });
    }
    if (u.includes('/keys/query')) {
      return jsonResponse({ device_keys: {} });
    }
    if (u.includes('/send/m.room.encrypted/') && method === 'PUT') {
      const payload = JSON.parse(init.body);
      encryptedSends.push(payload);
      return jsonResponse({ event_id: '$ev_enc_out_1' });
    }
    return jsonResponse({});
  };

  try {
    const host = dom.document.createElement('div');
    dom.document.body.appendChild(host);
    const screen = mountMessagesScreen(host, { initialTab: 'direct' });
    await new Promise((r) => setTimeout(r, 70));

    const roomRow = Array.from(host.querySelectorAll('.convo-row--human')).find((r) => r.textContent.includes('Secret Vault Room'));
    assert.ok(roomRow);
    roomRow.click();
    await new Promise((r) => setTimeout(r, 90));

    // Pill shows Matrix · E2EE and decrypted Megolm message renders
    assert.equal(host.querySelector('.dm-network-pill')?.textContent, 'Matrix · E2EE');
    assert.ok((host.textContent || '').includes('Secret Megolm hello!'));

    // Sending a message in E2EE room encrypts with Megolm (never plaintext!)
    const input = host.querySelector('#human-dm-input');
    input.value = 'Top secret reply';
    host.querySelector('.human-dm-reply-form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    await new Promise((r) => setTimeout(r, 90));

    assert.equal(encryptedSends.length, 1);
    assert.equal(encryptedSends[0].algorithm, 'm.megolm.v1.aes-sha2');
    assert.ok(encryptedSends[0].ciphertext && !JSON.stringify(encryptedSends[0]).includes('Top secret reply'));

    // Verify outbound ciphertext decrypts back cleanly
    const dec = await cryptoMod.decryptMegolmEvent(vaultState, {
      event_id: '$ev_enc_out_1',
      type: 'm.room.encrypted',
      content: encryptedSends[0],
    }, '!secroom:inference.coop');
    assert.equal(dec.content.body, 'Top secret reply');

    screen.destroy?.();
  } finally {
    globalThis.fetch = prevFetch;
    cryptoMod.clearMatrixCryptoMemoryCache();
    resetMatrixSyncState();
    resetConnectionStoreForTests();
    resetAuthStoreForTests();
    resetMemoryStorageForTests();
    dom.cleanup?.();
  }
});

test('Matrix token rotation: backendManaged refresh never clobbers rotated refreshToken via stale PUT and shares live token across filter + sync', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  resetMemoryStorageForTests();
  resetAuthStoreForTests();
  resetConnectionStoreForTests();
  resetMatrixSyncState();

  const { loginMatrixWithSecret, listMatrixConversations } = await import('#fediverse/queries/matrix.js');
  const { getAuthenticatedAccount, updateAccountTokens, upsertSocialAccount } = await import('#fediverse/state/authStore.js');

  connectionStore.set({
    mode: 'online',
    nodeUrl: 'http://127.0.0.1:5000',
  });

  let loginBody = null;
  const accountPuts = [];
  let backendRefreshCalls = 0;
  const seenMatrixAuthHeaders = [];

  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    if (u.endsWith('/_matrix/client/versions')) {
      return jsonResponse({ versions: ['v1.11'] });
    }
    if (u.endsWith('/_matrix/client/v3/login')) {
      loginBody = JSON.parse(init.body || '{}');
      return jsonResponse({
        access_token: 'mdat_pw_1',
        refresh_token: 'mref_pw_1',
        device_id: 'DEV1',
      });
    }
    if (u.endsWith('/_matrix/client/v3/account/whoami')) {
      return jsonResponse({ user_id: '@davy:matrix.org', device_id: 'DEV1' });
    }
    if (u.includes('/_matrix/client/v3/profile/')) {
      return jsonResponse({ displayname: 'Davy' });
    }
    if (u.includes('/api/social/accounts/') && init.method === 'PUT') {
      const body = JSON.parse(init.body || '{}');
      accountPuts.push(body);
      return jsonResponse(body);
    }
    if (u.endsWith('/api/social/matrix/refresh')) {
      backendRefreshCalls += 1;
      return jsonResponse({
        ok: true,
        refreshed: 1,
        needs_reconnect: false,
        accounts: [
          {
            id: 'acct_mx_1',
            accessToken: 'mdat_fresh_2',
            refreshToken: 'mref_rotated_2',
            updatedAt: Date.now() + 1000,
            cached: false,
          },
        ],
      });
    }
    if (u.includes('/_matrix/client/v3/user/') && u.endsWith('/filter')) {
      const auth = init.headers?.Authorization || init.headers?.get?.('Authorization') || '';
      seenMatrixAuthHeaders.push({ step: 'filter', auth });
      if (auth === 'Bearer mdat_expired_1') {
        return jsonResponse({ errcode: 'M_UNKNOWN_TOKEN', error: 'Token expired' }, 401);
      }
      return jsonResponse({ filter_id: 'flt_99' });
    }
    if (u.includes('/_matrix/client/v3/sync')) {
      const auth = init.headers?.Authorization || init.headers?.get?.('Authorization') || '';
      seenMatrixAuthHeaders.push({ step: 'sync', auth });
      if (auth !== 'Bearer mdat_fresh_2') {
        return jsonResponse({ errcode: 'M_UNKNOWN_TOKEN', error: 'Used stale token on sync' }, 401);
      }
      return jsonResponse({ next_batch: 's_2', rooms: { join: {}, invite: {} } });
    }
    return jsonResponse({});
  };

  try {
    // 1. Password login requests renewable refresh_token: true
    const pwRes = await loginMatrixWithSecret({ homeserverInput: '@davy:matrix.org', secret: 'hunter2password' });
    assert.equal(loginBody?.refresh_token, true);
    assert.equal(pwRes.secrets.refreshToken, 'mref_pw_1');

    // 2. Backend-managed token rotation updates local secrets with new refreshToken WITHOUT issuing a stale PUT back to server
    await upsertSocialAccount(
      {
        id: 'acct_mx_1',
        platform: 'matrix',
        instanceUrl: 'https://matrix.inference.coop',
        serviceUrl: 'https://matrix.inference.coop',
        handle: '@davy:inference.coop',
        acct: '@davy:inference.coop',
        userId: '@davy:inference.coop',
      },
      {
        accessToken: 'mdat_expired_1',
        refreshToken: 'mref_old_1',
        tokenEndpoint: 'https://auth.inference.coop/oauth2/token',
        clientId: 'cid_coop',
      }
    );
    accountPuts.length = 0;

    await listMatrixConversations({
      homeserverUrl: 'https://matrix.inference.coop',
      userId: '@davy:inference.coop',
      accountId: 'acct_mx_1',
      accessToken: 'mdat_expired_1',
      refreshToken: 'mref_old_1',
      tokenEndpoint: 'https://auth.inference.coop/oauth2/token',
      clientId: 'cid_coop',
      onSessionRefreshed: (tok) => updateAccountTokens('acct_mx_1', tok),
    });

    // No redundant PUT /api/social/accounts/acct_mx_1 overwrote the server's rotated refresh token!
    assert.equal(accountPuts.length, 0);
    // /sync immediately used mdat_fresh_2 without failing 401 a second time!
    const syncCalls = seenMatrixAuthHeaders.filter((c) => c.step === 'sync');
    assert.equal(syncCalls.length, 1);
    assert.equal(syncCalls[0].auth, 'Bearer mdat_fresh_2');

    const stored = await getAuthenticatedAccount('matrix', 'acct_mx_1');
    assert.equal(stored?.secrets?.accessToken, 'mdat_fresh_2');
    assert.equal(stored?.secrets?.refreshToken, 'mref_rotated_2');
  } finally {
    globalThis.fetch = prevFetch;
    resetMatrixSyncState();
    resetConnectionStoreForTests();
    resetAuthStoreForTests();
    resetMemoryStorageForTests();
    dom.cleanup?.();
  }
});

test('Matrix chat images open in the unified image lightbox on click and upgrade to full resolution', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  const prevCreateObjUrl = URL.createObjectURL;
  const prevRevokeObjUrl = URL.revokeObjectURL;
  resetMemoryStorageForTests();
  resetAuthStoreForTests();
  resetConnectionStoreForTests();
  resetMatrixSyncState();

  let blobSeq = 0;
  URL.createObjectURL = () => `blob:http://127.0.0.1:5000/mx-img-${++blobSeq}`;
  URL.revokeObjectURL = () => {};

  const mediaRequests = [];
  await upsertSocialAccount(
    {
      id: 'acct_mx_img',
      platform: 'matrix',
      instanceUrl: 'https://matrix.inference.coop',
      serviceUrl: 'https://matrix.inference.coop',
      userId: '@davy:inference.coop',
      acct: '@davy:inference.coop',
      displayName: 'Davy',
    },
    { accessToken: 'mdat_img_tok' }
  );

  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u.includes('/_matrix/client/v3/sync')) {
      return jsonResponse({
        next_batch: 's_img_1',
        rooms: {
          join: {
            '!photos:inference.coop': {
              state: { events: [{ type: 'm.room.name', content: { name: 'Photos' } }] },
              timeline: {
                events: [
                  {
                    event_id: '$ev_photo_1',
                    type: 'm.room.message',
                    sender: '@alice:inference.coop',
                    origin_server_ts: 1700000200000,
                    content: {
                      msgtype: 'm.image',
                      body: 'sunset.png',
                      url: 'mxc://inference.coop/sunset123',
                      info: { mimetype: 'image/png' },
                    },
                  },
                ],
              },
              unread_notifications: { notification_count: 0 },
            },
          },
        },
      });
    }
    if (u.includes('/joined_members')) {
      return jsonResponse({
        joined: {
          '@davy:inference.coop': { display_name: 'Davy' },
          '@alice:inference.coop': { display_name: 'Alice' },
        },
      });
    }
    if (u.includes('/_matrix/client/v3/rooms/') && u.includes('/messages')) {
      return jsonResponse({
        chunk: [
          {
            event_id: '$ev_photo_1',
            type: 'm.room.message',
            sender: '@alice:inference.coop',
            origin_server_ts: 1700000200000,
            content: {
              msgtype: 'm.image',
              body: 'sunset.png',
              url: 'mxc://inference.coop/sunset123',
              info: { mimetype: 'image/png' },
            },
          },
        ],
      });
    }
    if (u.includes('/_matrix/client/v1/media/thumbnail/') || u.includes('/_matrix/client/v1/media/download/')) {
      mediaRequests.push(u);
      return new Response(new Uint8Array([137, 80, 78, 71]), {
        status: 200,
        headers: { 'content-type': 'image/png' },
      });
    }
    return jsonResponse({});
  };

  let screen = null;
  try {
    const host = dom.document.createElement('div');
    dom.document.body.appendChild(host);
    screen = mountMessagesScreen(host, { initialTab: 'direct' });
    await new Promise((r) => setTimeout(r, 60));

    const roomRow = Array.from(host.querySelectorAll('.convo-row--human')).find((r) => r.textContent.includes('Photos'));
    assert.ok(roomRow, 'Matrix Photos room should render');
    roomRow.click();
    await new Promise((r) => setTimeout(r, 80));

    const imgCard = host.querySelector('.dm-message-media.attachment-media-strip .message-image-container');
    assert.ok(imgCard, 'Matrix image should render inside a program-style message-image-container card');
    assert.ok(imgCard.querySelector('.image-actions-overlay .dm-image-download-btn'), 'Card includes Save image hover action');
    assert.ok(imgCard.querySelector('.image-actions-overlay .dm-image-open-tab-btn'), 'Card includes Open in Browser tab hover action');
    const img = imgCard.querySelector('img.dm-media-img');
    assert.ok(img, 'Matrix image should render with interactive dm-media-img class');
    assert.equal(img.getAttribute('role'), 'button');
    const thumbSrc = img.src;
    assert.ok(thumbSrc.startsWith('blob:http://127.0.0.1:5000/mx-img-'));

    img.click();
    await new Promise((r) => setTimeout(r, 60));

    const openDialogs = dom.document.querySelectorAll('#media-lightbox-dialog, #sanctuary-lightbox-dialog');
    assert.equal(openDialogs.length, 1, 'Clicking Matrix image must open exactly ONE lightbox (never dual preview)');
    const lightbox = openDialogs[0];
    assert.ok(lightbox, 'Clicking Matrix image must open the image viewer lightbox');
    const lightboxImg = lightbox.querySelector('img');
    assert.ok(lightboxImg, 'Lightbox should render the image');
    assert.ok(
      mediaRequests.some((u) => u.includes('/media/download/')),
      'Opening thumbnail Matrix image in lightbox should fetch full-resolution download'
    );
    assert.notEqual(lightboxImg.src, thumbSrc, 'Lightbox image upgrades from thumbnail to full-res blob URL');
  } finally {
    screen?.destroy?.();
    globalThis.fetch = prevFetch;
    URL.createObjectURL = prevCreateObjUrl;
    URL.revokeObjectURL = prevRevokeObjUrl;
    resetMatrixSyncState();
    resetConnectionStoreForTests();
    resetAuthStoreForTests();
    resetMemoryStorageForTests();
    dom.cleanup?.();
  }
});
