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
}

test('Direct Messages: local suggestions, unread badges, mark-as-read, polling, and Mastodon media upload', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;

  let fediConvosList = [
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
  ];
  let fediReadCalls = [];
  let uploadCalls = 0;
  let statusPayloads = [];

  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    const method = (init.method || 'GET').toUpperCase();
    if (u.includes('/api/v1/conversations/') && u.endsWith('/read') && method === 'POST') {
      fediReadCalls.push(u);
      fediConvosList = fediConvosList.map((c) => (c.id === 'f_convo_1' ? { ...c, unread: false } : c));
      return jsonResponse({ id: 'f_convo_1', unread: false });
    }
    if (u.includes('/api/v1/conversations')) {
      return jsonResponse(fediConvosList);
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
    if (u.includes('/api/v1/statuses/st_1/context') || u.includes('/api/v1/statuses/st_carol/context')) {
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
    assert.equal(humanRows.length, 1);
    assert.ok(humanRows.some((r) => r.textContent.includes("I'm here from Mastodon")));
    assert.ok(!humanRows.some((r) => r.textContent.includes('&#39;') || r.textContent.includes('Dan Aukes')));
    assert.ok(humanRows.every((r) => r.classList.contains('is-unread')));
    assert.ok(humanRows.every((r) => r.querySelector('.convo-avatar-wrap .convo-badge')));

    // 2. Local handle suggestions match Fediverse contacts
    const handleInput = host.querySelector('input[aria-label="Recipient handle"]');
    assert.ok(handleInput);
    handleInput.dispatchEvent(new Event('focus'));
    handleInput.value = 'bob';
    handleInput.dispatchEvent(new Event('input'));
    await new Promise((r) => setTimeout(r, 270));
    const suggestText = Array.from(host.querySelectorAll('.search-suggest-item')).map((el) => el.textContent).join(' | ');
    assert.ok(suggestText.includes('Bob') && suggestText.includes('@bob@mastodon.social'), suggestText);

    // 3. Polling refreshes Fediverse conversation list when new DMs arrive
    fediConvosList = [
      ...fediConvosList,
      {
        id: 'f_convo_2',
        unread: true,
        accounts: [
          {
            id: 'u_carol',
            username: 'carol',
            acct: 'carol@mastodon.social',
            display_name: 'Carol',
            avatar: '',
          },
        ],
        last_status: {
          id: 'st_carol',
          visibility: 'direct',
          content: '<p>New Mastodon DM</p>',
          created_at: '2026-11-25T10:05:00.000Z',
          account: { id: 'u_carol', acct: 'carol@mastodon.social', username: 'carol', display_name: 'Carol' },
        },
      },
    ];
    await ctrl.pollNow();
    assert.equal(host.querySelectorAll('.convo-row--human').length, 2);

    // 4. Opening Fediverse unread row marks read, clears badge, and supports media upload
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

    host.querySelector('.back-nav-btn')?.click();
    await new Promise((r) => setTimeout(r, 20));
    const refreshedFediRow = Array.from(host.querySelectorAll('.convo-row--human')).find((r) => r.textContent.includes('Bob'));
    assert.equal(refreshedFediRow.classList.contains('is-unread'), false);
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

test('Direct Messages: renders profile pictures, usernames, and toggles reactions on Fediverse DMs', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;

  let fediFavourited = false;
  let fediFavCount = 1;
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
