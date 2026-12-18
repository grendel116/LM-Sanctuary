import assert from 'node:assert/strict';
import test from 'node:test';

import {
  clearThreadsInsightsCacheForTests,
  getThreadsConversation,
  getThreadsPostsInsightsBatch,
} from '#fediverse/queries/threads.js';
import {
  applyKnownMetrics,
  getNetworkMetrics,
  recordNetworkMetrics,
  resetMetricsLedgerForTests,
} from '#fediverse/state/metricsLedger.js';
import {
  connectionStore,
  resetConnectionStoreForTests,
} from '#shell/state/connectionStore.js';
import { resetMemoryStorageForTests } from '#shell/storage/nativeStore.js';

test('applyKnownMetrics upgrades stale non-zero Threads counts from ledger', () => {
  resetMemoryStorageForTests();
  resetMetricsLedgerForTests();

  recordNetworkMetrics('threads:th_55', { likes: 5, replies: 3, reposts: 2 });

  const staleProfilePost = {
    id: 'mastodon:m_55',
    protocol: 'mastodon',
    metrics: { likes: 2, replies: 1, reposts: 0 },
    _meta: {
      mastodon: { statusId: 'm_55' },
      linkedIds: { mastodonStatusId: 'm_55', threadsPostId: 'th_55' },
      metricsBreakdown: {
        mastodon: { likes: 1, replies: 1, reposts: 0 },
        threads: { likes: 1, replies: 0, reposts: 0 },
      },
    },
  };

  const upgraded = applyKnownMetrics(staleProfilePost);
  assert.deepEqual(upgraded._meta.metricsBreakdown.threads, { likes: 5, replies: 3, reposts: 2 });
  assert.deepEqual(upgraded.metrics, { likes: 6, replies: 4, reposts: 2 });
});

test('getThreadsPostsInsightsBatch chunks >25 IDs and falls back to per-post insights for partial batch misses', async () => {
  clearThreadsInsightsCacheForTests();
  resetConnectionStoreForTests();
  connectionStore.set({ mode: 'online', nodeUrl: 'http://127.0.0.1:5000' });

  const prevFetch = globalThis.fetch;
  const batchSizes = [];
  const fallbackIds = [];
  try {
    globalThis.fetch = async (url, init = {}) => {
      const u = String(url);
      if (u.includes('/api/social/threads-insights-batch')) {
        const body = JSON.parse(init.body || '{}');
        const ids = body.postIds || [];
        batchSizes.push(ids.length);
        const results = {};
        for (const id of ids) {
          // Simulate a partial batch miss for th_3
          if (id === 'th_3') continue;
          results[id] = { likes: 2, replies: 1, reposts: 0 };
        }
        return new Response(JSON.stringify({ results }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        });
      }
      if (u.includes('/api/social/threads-proxy')) {
        const body = JSON.parse(init.body || '{}');
        const m = String(body.url || '').match(/\/(th_\d+)\/insights/);
        if (m) fallbackIds.push(m[1]);
        return new Response(
          JSON.stringify({
            status: 200,
            body: {
              data: [
                { name: 'likes', values: [{ value: 9 }] },
                { name: 'replies', values: [{ value: 4 }] },
                { name: 'reposts', values: [{ value: 1 }] },
                { name: 'quotes', values: [{ value: 2 }] },
              ],
            },
          }),
          { status: 200, headers: { 'content-type': 'application/json' } }
        );
      }
      return new Response('{}', { status: 404 });
    };

    const allIds = Array.from({ length: 32 }, (_, i) => `th_${i + 1}`);
    const out = await getThreadsPostsInsightsBatch({ postIds: allIds, accessToken: 'tok_test' });

    assert.deepEqual(batchSizes, [25, 7], 'Must chunk 32 post IDs into batches of 25 + 7 without truncating');
    assert.deepEqual(fallbackIds, ['th_3'], 'Must retry only the missing post ID from partial batch response');
    assert.equal(Object.keys(out).length, 32);
    assert.deepEqual(out.th_3, { likes: 9, replies: 4, reposts: 3 });
    assert.deepEqual(out.th_32, { likes: 2, replies: 1, reposts: 0 });
  } finally {
    globalThis.fetch = prevFetch;
    clearThreadsInsightsCacheForTests();
    resetConnectionStoreForTests();
  }
});

test('getThreadsConversation paginates across multiple pages via paging.cursors.after', async () => {
  const seenUrls = [];
  const fetchImpl = async (url) => {
    const u = String(url);
    seenUrls.push(u);
    if (!u.includes('after=')) {
      return new Response(
        JSON.stringify({
          data: [{ id: 'r1', text: 'first' }],
          paging: { cursors: { after: 'cur_2' }, next: 'https://graph.threads.net/next' },
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    return new Response(
      JSON.stringify({
        data: [{ id: 'r2', text: 'second' }],
        paging: {},
      }),
      { status: 200, headers: { 'content-type': 'application/json' } }
    );
  };

  const res = await getThreadsConversation({ postId: 'th_root', accessToken: 'tok_test', fetchImpl });
  assert.equal(seenUrls.length, 2);
  assert.deepEqual(res.data.map((r) => r.id), ['r1', 'r2']);
});
