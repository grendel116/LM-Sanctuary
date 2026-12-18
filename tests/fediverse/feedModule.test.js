import test from 'node:test';
import assert from 'node:assert/strict';

import {
  dispatchIntent,
  getModule,
  getService,
  getShellHostApi,
  hasCapability,
  registerModule,
  resetModuleRegistryForTests,
} from '#shell/kernel/moduleRegistry.js';
import {
  FeedModule,
  bindFeedModuleHost,
  fetchCommonsFeed,
  fetchCommonsInstances,
  saveCommonsOverrides,
} from '#fediverse/feedModule.js';
import { moduleManifest as fediverseModule } from '#fediverse/module.js';

test('FeedModule registers in moduleRegistry with feed.commons capability, service, and host transport binding', async () => {
  resetModuleRegistryForTests();
  try {
    const reqCalls = [];
    registerModule(fediverseModule);
    assert.ok(getModule('fediverse'));
    assert.equal(hasCapability('feed.commons'), true);

    const svc = getService('fediverse.commons');
    assert.equal(svc.FeedModule, FeedModule);
    assert.equal(FeedModule.getHost(), getShellHostApi());

    // Override host transport with a mock to verify FeedModule routes through host.transport.request
    bindFeedModuleHost({
      transport: {
        request: async (path, opts = {}) => {
          reqCalls.push({ path, opts });
          if (path.startsWith('/api/fediverse/instances/overrides') && opts.method === 'PUT') {
            return { include: opts.json.include || [], exclude: opts.json.exclude || [] };
          }
          if (path.startsWith('/api/fediverse/instances')) {
            return {
              instances: [{ domain: 'fosstodon.org', software: 'mastodon', monthlyActiveUsers: 12000 }],
              totalCount: 1,
              overrides: { include: ['fosstodon.org'], exclude: [] },
              cache: { fetchedAt: 1000, expiresAt: 999999, stale: false, source: 'cache' },
            };
          }
          if (path.startsWith('/api/fediverse/commons')) {
            return {
              items: [
                {
                  id: 'mastodon:ap_1',
                  protocol: 'mastodon',
                  url: 'https://fosstodon.org/@alice/ap_1',
                  content_html: '<p>Hello ActivityPub commons</p>',
                  content_text: 'Hello ActivityPub commons',
                  date_published: '2026-12-18T12:00:00Z',
                  author: { id: 'u1', name: 'Alice', handle: 'alice@fosstodon.org' },
                  attachments: [],
                  metrics: { replies: 1, reposts: 2, likes: 3 },
                  _meta: {
                    feedSource: 'commons',
                    commonsInstance: 'fosstodon.org',
                    mastodon: { statusId: 'ap_1', instanceUrl: 'https://fosstodon.org' },
                  },
                },
              ],
              sampledInstances: ['fosstodon.org'],
              poolSize: 1,
              stale: false,
              warnings: [],
            };
          }
          throw new Error(`Unexpected path: ${path}`);
        },
      },
    });

    const pool = await fetchCommonsInstances();
    assert.equal(pool.totalCount, 1);
    assert.equal(pool.instances[0].domain, 'fosstodon.org');

    const refreshed = await dispatchIntent('fediverse.refreshCommons');
    assert.equal(refreshed.handled, true);
    assert.equal(refreshed.result.totalCount, 1);
    assert.ok(reqCalls.some((c) => c.path === '/api/fediverse/instances?refresh=1'));

    const savedOverrides = await saveCommonsOverrides({
      include: ['pixelfed.social'],
      exclude: ['noisy.example'],
    });
    assert.deepEqual(savedOverrides, { include: ['pixelfed.social'], exclude: ['noisy.example'] });

    const feed = await fetchCommonsFeed({ limit: 20, sample: 4, media: 'image', onlyMedia: true });
    assert.equal(feed.items.length, 1);
    assert.equal(feed.items[0].protocol, 'mastodon');
    assert.equal(feed.items[0].content_text, 'Hello ActivityPub commons');
    assert.deepEqual(feed.sampledInstances, ['fosstodon.org']);
    assert.ok(
      reqCalls.some((c) => c.path.includes('/api/fediverse/commons?') && c.path.includes('media=image') && c.path.includes('only_media=1'))
    );
  } finally {
    bindFeedModuleHost(null);
    resetModuleRegistryForTests();
  }
});
