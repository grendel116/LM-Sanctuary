import test from 'node:test';
import assert from 'node:assert/strict';

import { installMockDom } from '#mocks/mockDom.js';
import { mountMessagesScreen, resolveDirectConversationTarget } from '#fediverse/app/messages.js';
import {
  completeMatrixOidcFlow,
  isMatrixHandleOrRoom,
  listMatrixConversations,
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
    assert.match(host2.textContent, /Matrix session token is missing from the vault/);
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
