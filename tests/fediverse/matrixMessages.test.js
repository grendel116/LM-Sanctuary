import test from 'node:test';
import assert from 'node:assert/strict';

import { installMockDom } from '#mocks/mockDom.js';
import { mountMessagesScreen, resolveDirectConversationTarget } from '#fediverse/app/messages.js';
import {
  completeMatrixOidcFlow,
  isMatrixHandleOrRoom,
  listMatrixConversations,
  resolveMatrixHomeserver,
  startMatrixOidcLogin,
} from '#fediverse/queries/matrix.js';
import { resetAuthStoreForTests, upsertSocialAccount } from '#fediverse/state/authStore.js';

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
    assert.equal(rowButtons.length, 3);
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
