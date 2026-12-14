import test from 'node:test';
import assert from 'node:assert/strict';

import { installMockDom } from '#mocks/mockDom.js';
import { mountMessagesScreen } from '#fediverse/app/messages.js';
import { resetAuthStoreForTests, upsertSocialAccount } from '#fediverse/state/authStore.js';

function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

async function setupAccounts() {
  resetAuthStoreForTests();
  await upsertSocialAccount(
    {
      id: 'fedi_dm_1',
      platform: 'fediverse',
      instanceUrl: 'https://mastodon.social',
      userId: 'u_me',
      handle: 'me',
      acct: 'me@mastodon.social',
    },
    { accessToken: 'tok_fedi' }
  );
  await upsertSocialAccount(
    {
      id: 'bsky_dm_1',
      platform: 'bluesky',
      serviceUrl: 'https://pds.example.com',
      did: 'did:plc:me',
      handle: 'me.bsky.social',
      acct: 'me.bsky.social',
    },
    { accessJwt: 'jwt_bsky', refreshJwt: 'ref_bsky' }
  );
}

test('Direct Messages: local suggestions, unread badges, mark-as-read, getLog polling, and Mastodon-only media upload', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;

  let bskyLogs = [];
  let bskyCursor = 'c1';
  let bskyConvosList = [
    {
      id: 'b_convo_1',
      status: 'accepted',
      unreadCount: 2,
      members: [
        { did: 'did:plc:me', handle: 'me.bsky.social', displayName: 'Me' },
        { did: 'did:plc:alice', handle: 'alice.bsky.social', displayName: 'Alice' },
      ],
      lastMessage: { text: 'Hey from Bluesky' },
    },
  ];
  let listConvosCount = 0;
  let updateReadCalls = [];
  let fediReadCalls = [];
  let uploadCalls = 0;
  let statusPayloads = [];

  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    const method = (init.method || 'GET').toUpperCase();
    if (u.includes('/api/v1/conversations/') && u.endsWith('/read') && method === 'POST') {
      fediReadCalls.push(u);
      return jsonResponse({ id: 'f_convo_1', unread: false });
    }
    if (u.includes('/api/v1/conversations')) {
      return jsonResponse([
        {
          id: 'f_convo_1',
          unread: true,
          accounts: [
            {
              id: 'u_bob',
              username: 'bob',
              acct: 'bob@mastodon.social',
              display_name: 'Bob',
              avatar: '',
            },
          ],
          last_status: {
            id: 'st_1',
            visibility: 'direct',
            content: '<p>I&#39;m here from Mastodon</p>',
            created_at: '2026-11-25T10:00:00.000Z',
            account: { id: 'u_bob', acct: 'bob@mastodon.social', username: 'bob', display_name: 'Bob' },
          },
        },
        {
          id: 'f_convo_public_thread',
          unread: false,
          accounts: [
            {
              id: 'u_dan',
              username: 'danaukes',
              acct: 'danaukes@mastodon.social',
              display_name: 'Dan Aukes',
              avatar: '',
            },
          ],
          last_status: {
            id: 'st_comment_reply',
            visibility: 'direct',
            in_reply_to_id: 'st_public_root',
            content: '<p>@danaukes I&#39;m replying in a public comment thread</p>',
            created_at: '2026-11-25T09:00:00.000Z',
            account: { id: 'u_me', acct: 'me@mastodon.social', username: 'me', display_name: 'Me' },
          },
        },
      ]);
    }
    if (u.includes('/api/v1/statuses/st_comment_reply/context')) {
      return jsonResponse({
        ancestors: [
          {
            id: 'st_public_root',
            visibility: 'public',
            content: '<p>Public thread root</p>',
            created_at: '2026-11-25T08:00:00.000Z',
            account: { id: 'u_dan', acct: 'danaukes@mastodon.social', username: 'danaukes', display_name: 'Dan Aukes' },
          },
        ],
        descendants: [],
      });
    }
    if (u.includes('/api/v1/statuses/st_1/context')) {
      return jsonResponse({ ancestors: [], descendants: [] });
    }
    if (u.includes('/api/v2/media') && method === 'POST') {
      uploadCalls += 1;
      return jsonResponse({ id: 'm_up_1', url: 'https://mastodon.social/media/1.png', type: 'image' });
    }
    if (u.includes('/api/v1/statuses') && method === 'POST') {
      statusPayloads.push(JSON.parse(init.body || '{}'));
      return jsonResponse({
        id: 'st_2',
        content: '<p>pic</p>',
        created_at: '2026-11-25T10:01:00.000Z',
        media_attachments: [{ id: 'm_up_1', url: 'https://mastodon.social/media/1.png', type: 'image' }],
        account: { id: 'u_me', acct: 'me@mastodon.social', username: 'me', display_name: 'Me' },
      });
    }
    if (u.includes('/xrpc/chat.bsky.convo.listConvos')) {
      listConvosCount += 1;
      return jsonResponse({ convos: bskyConvosList });
    }
    if (u.includes('/xrpc/chat.bsky.convo.getLog')) {
      return jsonResponse({ cursor: bskyCursor, logs: bskyLogs });
    }
    if (u.includes('/xrpc/chat.bsky.convo.updateRead') && method === 'POST') {
      updateReadCalls.push(JSON.parse(init.body || '{}'));
      return jsonResponse({ convo: { id: 'b_convo_1', unreadCount: 0 } });
    }
    if (u.includes('/xrpc/chat.bsky.convo.getMessages')) {
      return jsonResponse({ messages: [] });
    }
    return jsonResponse({});
  };

  let ctrl = null;
  try {
    await setupAccounts();
    const host = dom.document.createElement('div');
    dom.document.body.appendChild(host);
    ctrl = mountMessagesScreen(host, {
      onOpenCompose: () => {},
      onOpenAccounts: () => {},
    });
    await new Promise((r) => setTimeout(r, 40));

    // 1. Unread badges rendered inside avatarWrap; HTML entities decoded; public comment threads excluded
    const humanRows = Array.from(host.querySelectorAll('.convo-row--human'));
    assert.equal(humanRows.length, 2);
    assert.ok(humanRows.some((r) => r.textContent.includes("I'm here from Mastodon")));
    assert.ok(!humanRows.some((r) => r.textContent.includes('&#39;') || r.textContent.includes('Dan Aukes')));
    assert.ok(humanRows.every((r) => r.classList.contains('is-unread')));
    assert.ok(humanRows.every((r) => r.querySelector('.convo-avatar-wrap .convo-badge')));

    // 2. Local handle suggestions match both Bluesky (handle/displayName) and Fediverse
    const handleInput = host.querySelector('input[aria-label="Recipient handle"]');
    assert.ok(handleInput);
    handleInput.dispatchEvent(new Event('focus'));
    handleInput.value = 'ali';
    handleInput.dispatchEvent(new Event('input'));
    await new Promise((r) => setTimeout(r, 270));
    let suggestText = Array.from(host.querySelectorAll('.search-suggest-item')).map((el) => el.textContent).join(' | ');
    assert.ok(suggestText.includes('Alice') && suggestText.includes('@alice.bsky.social'), suggestText);

    handleInput.value = 'bob';
    handleInput.dispatchEvent(new Event('input'));
    await new Promise((r) => setTimeout(r, 270));
    suggestText = Array.from(host.querySelectorAll('.search-suggest-item')).map((el) => el.textContent).join(' | ');
    assert.ok(suggestText.includes('Bob') && suggestText.includes('@bob@mastodon.social'), suggestText);

    // 3. Delta polling via getLog skips listConvos when logs are empty, refreshes when non-empty
    const countBefore = listConvosCount;
    await ctrl.pollNow();
    assert.equal(listConvosCount, countBefore);

    bskyCursor = 'c2';
    bskyLogs = [{ $type: 'chat.bsky.convo.defs#logCreateMessage', convoId: 'b_convo_2' }];
    bskyConvosList = [
      ...bskyConvosList,
      {
        id: 'b_convo_2',
        status: 'accepted',
        unreadCount: 1,
        members: [
          { did: 'did:plc:me', handle: 'me.bsky.social', displayName: 'Me' },
          { did: 'did:plc:carol', handle: 'carol.bsky.social', displayName: 'Carol' },
        ],
        lastMessage: { text: 'New DM' },
      },
    ];
    await ctrl.pollNow();
    assert.equal(listConvosCount, countBefore + 1);
    assert.equal(host.querySelectorAll('.convo-row--human').length, 3);

    // 4. Clicking Bluesky unread row marks read and sends updateRead; Bluesky DM has no Attach media
    const bskyRow = Array.from(host.querySelectorAll('.convo-row--human')).find((r) => r.textContent.includes('Alice'));
    bskyRow.click();
    await new Promise((r) => setTimeout(r, 30));
    assert.equal(updateReadCalls.length, 1);
    assert.equal(updateReadCalls[0].convoId, 'b_convo_1');
    assert.equal(host.querySelector('[aria-label="Attach media"]'), null);

    // Go back, verify badge cleared, open Fediverse row, verify /read + Mastodon media attach
    host.querySelector('.back-nav-btn')?.click();
    await new Promise((r) => setTimeout(r, 20));
    const refreshedBskyRow = Array.from(host.querySelectorAll('.convo-row--human')).find((r) => r.textContent.includes('Alice'));
    assert.equal(refreshedBskyRow.classList.contains('is-unread'), false);

    const fediRow = Array.from(host.querySelectorAll('.convo-row--human')).find((r) => r.textContent.includes('Bob'));
    fediRow.click();
    await new Promise((r) => setTimeout(r, 30));
    assert.equal(fediReadCalls.length, 1);

    const attachBtn = host.querySelector('[aria-label="Attach media"]');
    assert.ok(attachBtn);
    const fileIn = host.querySelector('input[type="file"]');
    assert.ok(fileIn);
    const fakeFile = new File(['abc'], 'photo.png', { type: 'image/png' });
    Object.defineProperty(fileIn, 'files', { value: [fakeFile], configurable: true });
    fileIn.dispatchEvent(new Event('change'));

    const form = host.querySelector('.human-dm-reply-form');
    form.dispatchEvent(new Event('submit', { cancelable: true }));
    await new Promise((r) => setTimeout(r, 40));

    assert.equal(uploadCalls, 1);
    assert.equal(statusPayloads.length, 1);
    assert.equal(statusPayloads[0].visibility, 'direct');
    assert.deepEqual(statusPayloads[0].media_ids, ['m_up_1']);
  } finally {
    ctrl?.destroy?.();
    globalThis.fetch = prevFetch;
    resetAuthStoreForTests();
    dom.restore();
  }
});

test('Messages Direct tab does not re-render on a health-poll tick that changes only lastCheckedAt', async () => {
  const dom = installMockDom();
  const { connectionStore } = await import('#sanctuary/state/connection.js');
  let ctrl = null;
  try {
    resetAuthStoreForTests();
    const host = dom.document.createElement('div');
    dom.document.body.appendChild(host);
    ctrl = mountMessagesScreen(host, { onOpenCompose: () => {}, onOpenAccounts: () => {} });
    await new Promise((r) => setTimeout(r, 40));

    const pane = host.querySelector('.messages-direct-pane');
    assert.ok(pane);
    connectionStore.set({ lastCheckedAt: Date.now() + 1, programs: [...connectionStore.get().programs], generatingSessions: [] });
    assert.equal(host.querySelector('.messages-direct-pane'), pane, 'pane must survive a no-op health tick');

    connectionStore.set({ activeProgram: 'changed_prog' });
    assert.notEqual(host.querySelector('.messages-direct-pane'), pane, 'real change still re-renders');
  } finally {
    ctrl?.destroy?.();
    dom.restore?.();
  }
});

test('Direct Messages: renders profile pictures, usernames, and toggles reactions on Bluesky and Fediverse DMs', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;

  let bskyMessages = [
    {
      id: 'b_msg_2',
      sender: { did: 'did:plc:me' },
      text: 'How are things?',
      sentAt: '2026-11-25T10:02:00.000Z',
      reactions: [{ value: '❤️', sender: { did: 'did:plc:alice' } }],
    },
    {
      id: 'b_msg_1',
      sender: { did: 'did:plc:alice' },
      text: 'Hey from Bluesky',
      sentAt: '2026-11-25T10:00:00.000Z',
      reactions: [{ value: '❤️', sender: { did: 'did:plc:me' } }],
    },
  ];
  let fediFavourited = false;
  let fediFavCount = 1;
  const bskyAddCalls = [];
  const bskyRemoveCalls = [];
  const fediFavActions = [];

  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    const method = (init.method || 'GET').toUpperCase();
    if (u.includes('/api/v1/conversations')) {
      return jsonResponse([
        {
          id: 'f_convo_react',
          unread: false,
          accounts: [
            {
              id: 'u_bob',
              username: 'bob',
              acct: 'bob@mastodon.social',
              display_name: 'Bob',
              avatar: 'https://cdn.example/bob.png',
            },
          ],
          last_status: {
            id: 'st_react_1',
            visibility: 'direct',
            content: '<p>Fediverse DM check</p>',
            created_at: '2026-11-25T10:00:00.000Z',
            favourites_count: fediFavCount,
            favourited: fediFavourited,
            account: {
              id: 'u_bob',
              acct: 'bob@mastodon.social',
              username: 'bob',
              display_name: 'Bob',
              avatar: 'https://cdn.example/bob.png',
            },
          },
        },
      ]);
    }
    if (u.includes('/api/v1/statuses/st_react_1/context')) {
      return jsonResponse({ ancestors: [], descendants: [] });
    }
    if (u.includes('/api/v1/statuses/st_react_1/favourite') && method === 'POST') {
      fediFavActions.push('favourite');
      fediFavourited = true;
      fediFavCount = 2;
      return jsonResponse({
        id: 'st_react_1',
        visibility: 'direct',
        content: '<p>Fediverse DM check</p>',
        created_at: '2026-11-25T10:00:00.000Z',
        favourites_count: fediFavCount,
        favourited: fediFavourited,
        account: {
          id: 'u_bob',
          acct: 'bob@mastodon.social',
          username: 'bob',
          display_name: 'Bob',
          avatar: 'https://cdn.example/bob.png',
        },
      });
    }
    if (u.includes('/api/v1/statuses/st_react_1/unfavourite') && method === 'POST') {
      fediFavActions.push('unfavourite');
      fediFavourited = false;
      fediFavCount = 1;
      return jsonResponse({
        id: 'st_react_1',
        visibility: 'direct',
        content: '<p>Fediverse DM check</p>',
        created_at: '2026-11-25T10:00:00.000Z',
        favourites_count: fediFavCount,
        favourited: fediFavourited,
        account: {
          id: 'u_bob',
          acct: 'bob@mastodon.social',
          username: 'bob',
          display_name: 'Bob',
          avatar: 'https://cdn.example/bob.png',
        },
      });
    }
    if (u.includes('/xrpc/chat.bsky.convo.listConvos')) {
      return jsonResponse({
        convos: [
          {
            id: 'b_convo_react',
            status: 'accepted',
            unreadCount: 0,
            members: [
              { did: 'did:plc:me', handle: 'me.bsky.social', displayName: 'Me', avatar: 'https://cdn.example/me.jpg' },
              { did: 'did:plc:alice', handle: 'alice.bsky.social', displayName: 'Alice', avatar: 'https://cdn.example/alice.jpg' },
            ],
            lastMessage: { text: 'How are things?' },
          },
        ],
      });
    }
    if (u.includes('/xrpc/chat.bsky.convo.getLog')) {
      return jsonResponse({ cursor: 'c1', logs: [] });
    }
    if (u.includes('/xrpc/chat.bsky.convo.getMessages')) {
      return jsonResponse({ messages: bskyMessages });
    }
    if (u.includes('/xrpc/chat.bsky.convo.addReaction') && method === 'POST') {
      const payload = JSON.parse(init.body || '{}');
      bskyAddCalls.push(payload);
      bskyMessages = bskyMessages.map((m) => (
        m.id === payload.messageId
          ? { ...m, reactions: [...(m.reactions || []), { value: payload.value, sender: { did: 'did:plc:me' } }] }
          : m
      ));
      return jsonResponse({ message: { id: payload.messageId } });
    }
    if (u.includes('/xrpc/chat.bsky.convo.removeReaction') && method === 'POST') {
      const payload = JSON.parse(init.body || '{}');
      bskyRemoveCalls.push(payload);
      bskyMessages = bskyMessages.map((m) => (
        m.id === payload.messageId
          ? {
              ...m,
              reactions: (m.reactions || []).filter(
                (r) => !(r.value === payload.value && r.sender?.did === 'did:plc:me')
              ),
            }
          : m
      ));
      return jsonResponse({ message: { id: payload.messageId } });
    }
    return jsonResponse({});
  };

  let ctrl = null;
  try {
    await setupAccounts();
    const host = dom.document.createElement('div');
    dom.document.body.appendChild(host);
    ctrl = mountMessagesScreen(host, {
      onOpenCompose: () => {},
      onOpenAccounts: () => {},
    });
    await new Promise((r) => setTimeout(r, 40));

    // Open Bluesky DM thread
    const bskyRow = Array.from(host.querySelectorAll('.convo-row--human')).find((r) => r.textContent.includes('Alice'));
    bskyRow.click();
    await new Promise((r) => setTimeout(r, 40));

    const peerRow = host.querySelector('.message-row.program-row');
    const userRow = host.querySelector('.message-row.user-row');
    assert.ok(peerRow && userRow);
    assert.equal(peerRow.querySelector('.avatar')?.src, 'https://cdn.example/alice.jpg');
    assert.equal(userRow.querySelector('.avatar')?.src, 'https://cdn.example/me.jpg');
    assert.equal(peerRow.querySelector('.dm-sender-label')?.textContent, 'Alice');
    assert.equal(peerRow.querySelector('.dm-sender-handle')?.textContent, '@alice.bsky.social');
    assert.equal(userRow.querySelector('.dm-sender-label')?.textContent, 'Me');
    assert.equal(userRow.querySelector('.dm-sender-handle')?.textContent, '@me.bsky.social');

    // Add 👍 reaction to own message via reaction picker
    const addBtn = userRow.querySelector('.dm-reaction-add-btn');
    assert.ok(addBtn);
    addBtn.click();
    const thumbPickerBtn = Array.from(userRow.querySelectorAll('.dm-reaction-picker-btn')).find((b) => b.textContent === '👍');
    assert.ok(thumbPickerBtn);
    thumbPickerBtn.click();
    await new Promise((r) => setTimeout(r, 40));

    assert.equal(bskyAddCalls.length, 1);
    assert.deepEqual(bskyAddCalls[0], { convoId: 'b_convo_react', messageId: 'b_msg_2', value: '👍' });

    // Toggle off active ❤️ reaction on peer message
    const activeHeartChip = host.querySelector('.message-row.program-row .dm-reaction-chip.is-active');
    assert.ok(activeHeartChip);
    activeHeartChip.click();
    await new Promise((r) => setTimeout(r, 40));

    assert.equal(bskyRemoveCalls.length, 1);
    assert.deepEqual(bskyRemoveCalls[0], { convoId: 'b_convo_react', messageId: 'b_msg_1', value: '❤️' });

    // Switch back and open Fediverse DM thread
    host.querySelector('.back-nav-btn')?.click();
    await new Promise((r) => setTimeout(r, 20));
    const fediRow = Array.from(host.querySelectorAll('.convo-row--human')).find((r) => r.textContent.includes('Bob'));
    fediRow.click();
    await new Promise((r) => setTimeout(r, 40));

    const fediMsgRow = host.querySelector('.message-row.program-row');
    assert.equal(fediMsgRow.querySelector('.avatar')?.src, 'https://cdn.example/bob.png');
    assert.equal(fediMsgRow.querySelector('.dm-sender-label')?.textContent, 'Bob');
    assert.equal(fediMsgRow.querySelector('.dm-sender-handle')?.textContent, '@bob@mastodon.social');
    const heartChip = fediMsgRow.querySelector('.dm-reaction-chip');
    assert.ok(heartChip);
    assert.equal(heartChip.querySelector('.dm-reaction-count')?.textContent, '1');
    heartChip.click();
    await new Promise((r) => setTimeout(r, 40));

    const updatedChip = host.querySelector('.message-row.program-row .dm-reaction-chip.is-active');
    assert.ok(updatedChip);
    assert.equal(updatedChip.querySelector('.dm-reaction-count')?.textContent, '2');
    updatedChip.click();
    await new Promise((r) => setTimeout(r, 40));
    assert.deepEqual(fediFavActions, ['favourite', 'unfavourite']);
  } finally {
    ctrl?.destroy?.();
    globalThis.fetch = prevFetch;
    resetAuthStoreForTests();
    dom.restore?.();
  }
});
