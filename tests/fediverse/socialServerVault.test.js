import test from 'node:test';
import assert from 'node:assert/strict';

import {
  authStore,
  getAccountCredentials,
  hydrateAuthStore,
  removeSocialAccount,
  resetAuthStoreForTests,
  syncSocialAccountsWithServer,
  updateAccountTokens,
  upsertSocialAccount,
} from '#fediverse/state/authStore.js';
import { connectionStore, resetConnectionStoreForTests } from '#sanctuary/state/connection.js';
import { resetMemoryStorageForTests, storeGet } from '#shell/storage/kvStorage.js';
import { getLocalModeratedAccounts, kvGet, kvSet, saveLocalModeratedAccounts, saveVaultSecret } from '#shell/storage/nativeStore.js';

test('Sanctuary server sync shares social accounts and token updates without app credentials', async () => {
  resetMemoryStorageForTests();
  resetAuthStoreForTests();
  resetConnectionStoreForTests();

  await upsertSocialAccount(
    { id: 'fediverse:local', platform: 'fediverse', instanceUrl: 'https://mastodon.social', handle: 'local@mastodon.social' },
    { accessToken: 'local-access' }
  );
  connectionStore.set({
    mode: 'online',
    nodeUrl: 'http://127.0.0.1:5000',
    authHeaders: { Authorization: 'Basic dXNlcjpwYXNz' },
  });

  const remoteRecord = {
    meta: { id: 'matrix:remote', platform: 'matrix', handle: '@remote:matrix.org', updatedAt: 1 },
    secrets: { accessToken: 'remote-access' },
  };
  const legacyThreadsRecord = {
    meta: { id: 'threads:legacy', platform: 'threads', handle: 'legacy_threads', updatedAt: 1 },
    secrets: { accessToken: 'legacy-threads-tok' },
  };
  const legacyBlueskyRecord = {
    meta: { id: 'bluesky:legacy', platform: 'bluesky', handle: 'legacy.bsky.social', updatedAt: 1 },
    secrets: { accessJwt: 'legacy-bsky-jwt' },
  };
  const calls = [];
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options = {}) => {
    const method = options.method || 'GET';
    const urlStr = String(url);
    if (urlStr.includes('/api/user_profiles/sync_mastodon')) {
      return new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    calls.push({ url: urlStr, method, body: options.body ? JSON.parse(options.body) : null });
    if (method === 'GET') {
      return new Response(JSON.stringify({ accounts: [remoteRecord, legacyThreadsRecord, legacyBlueskyRecord] }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    if (method === 'PUT') {
      return new Response(JSON.stringify(options.body ? JSON.parse(options.body) : {}), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    if (method === 'DELETE') {
      return new Response(null, { status: 204 });
    }
    throw new Error(`Unexpected request method ${method}`);
  };

  try {
    assert.equal(await syncSocialAccountsWithServer(), true);
    assert.deepEqual(
      authStore.get().accounts.map((account) => account.id).sort(),
      ['fediverse:local', 'matrix:remote']
    );
    assert.equal((await getAccountCredentials('matrix:remote')).accessToken, 'remote-access');
    assert.equal(calls[1].method, 'PUT');
    assert.equal(calls[1].body.secrets.accessToken, 'local-access');

    await updateAccountTokens('matrix:remote', { accessToken: 'rotated-access' });
    assert.equal(calls[2].method, 'PUT');
    assert.equal(calls[2].body.secrets.accessToken, 'rotated-access');

    await removeSocialAccount('matrix:remote');
    assert.equal(calls[3].method, 'DELETE');
    assert.equal(await getAccountCredentials('matrix:remote'), null);
  } finally {
    globalThis.fetch = originalFetch;
    resetConnectionStoreForTests();
    resetAuthStoreForTests();
    resetMemoryStorageForTests();
  }
});

test('server-synced credentials stay memory-only and reload from the server without Web Crypto', async () => {
  resetMemoryStorageForTests();
  resetAuthStoreForTests();
  resetConnectionStoreForTests();
  connectionStore.set({
    mode: 'offline',
    nodeUrl: 'http://100.120.44.39:5000',
  });

  const cryptoDescriptor = Object.getOwnPropertyDescriptor(globalThis, 'crypto');
  Object.defineProperty(globalThis, 'crypto', {
    configurable: true,
    enumerable: cryptoDescriptor?.enumerable || false,
    writable: true,
    value: { getRandomValues() {} },
  });

  let serverRecord = {
    meta: { id: 'fediverse:remote-http', platform: 'fediverse', instanceUrl: 'https://mastodon.social', handle: 'remote@mastodon.social', updatedAt: 1 },
    secrets: { accessToken: 'initial-token', clientSecret: 'cs-token' },
  };
  const methods = [];
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (_url, options = {}) => {
    const method = options.method || 'GET';
    methods.push(method);
    if (method === 'GET') {
      return new Response(JSON.stringify({ accounts: [serverRecord] }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    if (method === 'PUT') {
      serverRecord = JSON.parse(options.body);
      return new Response(JSON.stringify(serverRecord), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    throw new Error(`Unexpected request method ${method}`);
  };

  try {
    assert.equal(await syncSocialAccountsWithServer(), true);
    assert.equal((await getAccountCredentials('fediverse:remote-http')).accessToken, 'initial-token');
    assert.equal(await storeGet('social_vault', 'fediverse:remote-http'), null);

    await updateAccountTokens('fediverse:remote-http', { accessToken: 'rotated-token' });
    assert.equal(serverRecord.secrets.accessToken, 'rotated-token');

    resetAuthStoreForTests();
    await hydrateAuthStore();
    assert.equal(await syncSocialAccountsWithServer(), true);
    assert.equal((await getAccountCredentials('fediverse:remote-http')).accessToken, 'rotated-token');
    assert.deepEqual(methods, ['GET', 'PUT', 'GET']);
  } finally {
    globalThis.fetch = originalFetch;
    if (cryptoDescriptor) {
      Object.defineProperty(globalThis, 'crypto', cryptoDescriptor);
    } else {
      delete globalThis.crypto;
    }
    resetConnectionStoreForTests();
    resetAuthStoreForTests();
    resetMemoryStorageForTests();
  }
});

test('social account deletions queue while the server is unavailable and replay after recovery', async () => {
  resetMemoryStorageForTests();
  resetAuthStoreForTests();
  resetConnectionStoreForTests();

  const accountId = 'fediverse:removed';
  await upsertSocialAccount(
    { id: accountId, platform: 'fediverse', instanceUrl: 'https://mastodon.social', handle: 'removed@mastodon.social' },
    { accessToken: 'removed-token' }
  );
  connectionStore.set({
    mode: 'online',
    nodeUrl: 'http://127.0.0.1:5000',
    authHeaders: { Authorization: 'Basic dXNlcjpwYXNz' },
  });

  const calls = [];
  let serverReady = false;
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (_url, options = {}) => {
    const method = options.method || 'GET';
    calls.push(method);
    if (!serverReady) {
      return new Response(JSON.stringify({
        error: 'Social vault temporarily unavailable.',
      }), {
        status: 503,
        headers: { 'content-type': 'application/json' },
      });
    }
    if (method === 'DELETE') return new Response(null, { status: 204 });
    if (method === 'GET') {
      return new Response(JSON.stringify({ accounts: [] }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    throw new Error(`Unexpected request method ${method}`);
  };

  try {
    await removeSocialAccount(accountId);
    assert.equal(await getAccountCredentials(accountId), null);
    serverReady = true;
    assert.equal(await syncSocialAccountsWithServer(), true);
    assert.deepEqual(calls, ['DELETE', 'DELETE', 'GET']);
  } finally {
    globalThis.fetch = originalFetch;
    resetConnectionStoreForTests();
    resetAuthStoreForTests();
    resetMemoryStorageForTests();
  }
});

test('hydrateAuthStore silently purges legacy Threads and Bluesky accounts and secrets', async () => {
  resetMemoryStorageForTests();
  resetAuthStoreForTests();
  resetConnectionStoreForTests();

  await kvSet('social_accounts_meta', [
    { id: 'fediverse:keep', platform: 'fediverse', instanceUrl: 'https://mastodon.social', handle: 'keep@mastodon.social' },
    { id: 'threads:legacy_1', platform: 'threads', handle: 'legacy_threads' },
    { id: 'bluesky:legacy_1', platform: 'bluesky', handle: 'legacy.bsky.social' },
  ]);
  await kvSet('social_active_accounts', {
    activeFediverseId: 'fediverse:keep',
    activeBlueskyId: 'bluesky:legacy_1',
    activeMatrixId: null,
    activeThreadsId: 'threads:legacy_1',
  });
  await saveVaultSecret('threads:legacy_1', { accessToken: 'old_threads_tok' });
  await saveVaultSecret('bluesky:legacy_1', { refreshJwt: 'old_bsky_ref' });
  await saveVaultSecret('fediverse:keep', { accessToken: 'keep_tok' });

  try {
    await hydrateAuthStore();
    const state = authStore.get();
    assert.deepEqual(state.accounts.map((a) => a.id), ['fediverse:keep']);
    assert.equal(await getAccountCredentials('threads:legacy_1'), null);
    assert.equal(await getAccountCredentials('bluesky:legacy_1'), null);
    assert.deepEqual(await getAccountCredentials('fediverse:keep'), { accessToken: 'keep_tok' });
    const cleanedMeta = await kvGet('social_accounts_meta');
    assert.deepEqual(cleanedMeta.map((a) => a.id), ['fediverse:keep']);
  } finally {
    resetConnectionStoreForTests();
    resetAuthStoreForTests();
    resetMemoryStorageForTests();
  }
});

test('getLocalModeratedAccounts and saveLocalModeratedAccounts strip and auto-purge legacy Bluesky and Threads entries', async () => {
  resetMemoryStorageForTests();
  try {
    await kvSet('local_moderated_accounts_v1', {
      mutes: [
        { id: 'm1', acct: 'keep@mastodon.social', protocol: 'mastodon', canonicalActor: 'mastodon:keep@mastodon.social' },
        { id: 'did:plc:abc', acct: 'old.bsky.social', protocol: 'bluesky', canonicalActor: 'bluesky:old.bsky.social' },
        { id: 'threads:123', acct: 'old_threads', protocol: 'threads', canonicalActor: 'threads:old_threads' },
      ],
      blocks: [
        { id: 'b1', acct: 'blocked@fosstodon.org', protocol: 'mastodon', canonicalActor: 'mastodon:blocked@fosstodon.org' },
        { id: 'did:plc:xyz', acct: 'blocked.bsky.social', protocol: 'mastodon', canonicalActor: 'mastodon:blocked.bsky.social' },
      ],
    });

    const cleaned = await getLocalModeratedAccounts();
    assert.deepEqual(cleaned.mutes.map((m) => m.acct), ['keep@mastodon.social']);
    assert.deepEqual(cleaned.blocks.map((b) => b.acct), ['blocked@fosstodon.org']);

    const persisted = await kvGet('local_moderated_accounts_v1');
    assert.deepEqual(persisted.mutes.map((m) => m.acct), ['keep@mastodon.social']);
    assert.deepEqual(persisted.blocks.map((b) => b.acct), ['blocked@fosstodon.org']);

    const saved = await saveLocalModeratedAccounts({
      mutes: [
        { id: 'm2', acct: 'valid@hachyderm.io' },
        { id: 'did:plc:new', acct: 'nope.bsky.social', protocol: 'bluesky' },
      ],
    });
    assert.deepEqual(saved.mutes.map((m) => m.acct), ['valid@hachyderm.io']);
  } finally {
    resetMemoryStorageForTests();
  }
});
