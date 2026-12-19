import test from 'node:test';
import assert from 'node:assert/strict';

import { installMockDom } from '#mocks/mockDom.js';
import {
  TASTE_HIDE_THRESHOLD,
  rankFeedItems,
  scorePersonalTasteLexical,
} from '#fediverse/core/feedRanker.js';
import { fetchDiscoveryInstanceTimeline } from '#fediverse/queries/feedHarvester.js';
import {
  applyPostInterestFeedback,
  commitFoldedTasteArchive,
  feedStore,
  recordBehavioralSignal,
  resetFeedStoreForTests,
} from '#fediverse/state/feedStore.js';

test('TASTE_HIDE_THRESHOLD is exported as aggressive -0.22', () => {
  assert.equal(TASTE_HIDE_THRESHOLD, -0.22);
});

test('rankFeedItems aggressively filters negative Discovery posts and promotes positive ones', () => {
  const now = Date.parse('2026-12-18T22:00:00Z');
  const items = [
    {
      id: 'post_neg_disc',
      protocol: 'mastodon',
      content_text: 'Generic crypto hype pump thread',
      date_published: '2026-12-18T21:55:00Z',
      author: { id: 'a1', handle: 'hype@example.org', name: 'Hype' },
      _meta: { feedSource: 'discovery' },
    },
    {
      id: 'post_neg_following',
      protocol: 'mastodon',
      content_text: 'Followed friend talking about crypto regulation',
      date_published: '2026-12-18T21:50:00Z',
      author: { id: 'a2', handle: 'friend@example.org', name: 'Friend' },
      _meta: { feedSource: 'following' },
    },
    {
      id: 'post_neutral_new',
      protocol: 'mastodon',
      content_text: 'Regular afternoon status update with neutral topic',
      date_published: '2026-12-18T21:59:00Z',
      author: { id: 'a3', handle: 'neutral@example.org', name: 'Neutral' },
      _meta: { feedSource: 'discovery' },
    },
    {
      id: 'post_pos_older',
      protocol: 'mastodon',
      content_text: 'Deep dive on open source Rust graphics shaders and terrain rendering',
      date_published: '2026-12-18T12:00:00Z',
      author: { id: 'a4', handle: 'builder@example.org', name: 'Builder' },
      _meta: { feedSource: 'discovery' },
    },
  ];
  const ranked = rankFeedItems(items, null, {
    nowMs: now,
    streamMode: 'feed',
    tasteScores: {
      post_neg_disc: -0.28,
      post_neg_following: -0.6,
      post_neutral_new: 0,
      post_pos_older: 0.72,
    },
  });
  const ids = ranked.map((i) => i.id);
  assert.equal(ids.includes('post_neg_disc'), false, 'Negatively ranked Discovery post must be filtered out');
  assert.equal(ids.includes('post_neg_following'), true, 'Following posts are never hidden by Discovery taste filter');
  assert.equal(ids[0], 'post_pos_older', 'Strongly positive Discovery post promotes to top over newer neutral post');
});

test('FIFO eviction past 40 positive posts folds lexical tokens and queues vector archive without losing taste', async () => {
  const dom = installMockDom();
  resetFeedStoreForTests();
  try {
    await recordBehavioralSignal(
      {
        id: 'pos_evicted_0',
        protocol: 'mastodon',
        content_text: 'Detailed guide to permaculture mycology and oyster mushroom cultivation',
        date_published: '2026-12-18T10:00:00Z',
        author: { id: 'u0', handle: 'myco@example.org', name: 'Myco' },
      },
      'interested'
    );
    for (let i = 1; i <= 40; i += 1) {
      await recordBehavioralSignal(
        {
          id: `pos_fill_${i}`,
          protocol: 'mastodon',
          content_text: `Building modular open source desktop software iteration number ${i} today`,
          date_published: '2026-12-18T11:00:00Z',
          author: { id: `u${i}`, handle: `dev${i}@example.org`, name: `Dev ${i}` },
        },
        'like'
      );
    }

    const tm = feedStore.get().tasteMemory;
    assert.equal(tm.positive.length, 40, 'Active positive exemplar window stays capped at 40');
    assert.equal(tm.positive.some((e) => e.id === 'pos_evicted_0'), false, 'Oldest exemplar was pushed out');
    assert.equal(tm.archived.posCount, 1, 'Archived positive count tracks evicted post');
    assert.equal(tm.archived.pendingPositive.length, 1, 'Evicted post queued for backend vector folding');
    assert.equal(tm.archived.pendingPositive[0].id, 'mastodon:pos_evicted_0');

    const preservedScore = scorePersonalTasteLexical(
      { content_text: 'Starting an oyster mushroom mycology permaculture bed this spring' },
      tm
    );
    assert.ok(preservedScore > 0.2, `Expected evicted topic to retain positive lexical score, got ${preservedScore}`);

    commitFoldedTasteArchive(
      { modelId: 'BAAI/bge-small-en-v1.5', posVector: [0.5, 0.5], posWeightSum: 1.4, negVector: null, negWeightSum: 0 },
      { flushedPosIds: ['mastodon:pos_evicted_0'] }
    );
    const afterCommit = feedStore.get().tasteMemory.archived;
    assert.equal(afterCommit.pendingPositive.length, 0, 'Pending evictions drained after vector fold commit');
    assert.equal(afterCommit.modelId, 'BAAI/bge-small-en-v1.5');
    assert.deepEqual(afterCommit.posVector, [0.5, 0.5]);
  } finally {
    resetFeedStoreForTests();
    dom.restore?.();
  }
});

test('fetchDiscoveryInstanceTimeline falls back to local timeline when trends returns empty', async () => {
  const requestedUrls = [];
  const sampleStatus = {
    id: '113500000000000001',
    created_at: '2026-11-25T20:00:00.000Z',
    content: '<p>Hello from seattle.pink local timeline</p>',
    url: 'https://seattle.pink/@alice/113500000000000001',
    uri: 'https://seattle.pink/users/alice/statuses/113500000000000001',
    account: {
      id: '1',
      username: 'alice',
      acct: 'alice',
      display_name: 'Alice',
      url: 'https://seattle.pink/@alice',
      avatar: 'https://seattle.pink/avatars/alice.png',
    },
    media_attachments: [],
    mentions: [],
    tags: [],
    reblogs_count: 1,
    favourites_count: 2,
    replies_count: 0,
  };

  const fetchImpl = async (url) => {
    const urlStr = String(url);
    requestedUrls.push(urlStr);
    if (urlStr.includes('/api/v1/trends/statuses')) {
      return new Response('[]', { status: 200, headers: { 'content-type': 'application/json' } });
    }
    if (urlStr.includes('/api/v1/timelines/public') && urlStr.includes('local=true')) {
      return new Response(JSON.stringify([sampleStatus]), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    return new Response('[]', { status: 404, headers: { 'content-type': 'application/json' } });
  };

  const res = await fetchDiscoveryInstanceTimeline({
    host: 'seattle.pink',
    stream: 'trends',
    fetchImpl,
  });

  assert.equal(res.items.length, 1);
  assert.equal(res.items[0].id, '113500000000000001');
  assert.ok(requestedUrls.some((u) => u.includes('/api/v1/trends/statuses')));
  assert.ok(requestedUrls.some((u) => u.includes('/api/v1/timelines/public') && u.includes('local=true')));
});

test('applyPostInterestFeedback dispatches sanctuary:taste-changed for not_interested', async () => {
  const dom = installMockDom();
  const dispatched = [];
  const origDispatch = globalThis.dispatchEvent;
  globalThis.dispatchEvent = (evt) => {
    dispatched.push(evt?.type);
    return typeof origDispatch === 'function' ? origDispatch.call(globalThis, evt) : true;
  };

  try {
    await applyPostInterestFeedback(
      {
        id: 'bsky:at://did:plc:sportsfan/app.bsky.feed.post/123',
        protocol: 'bluesky',
        content_text: 'Big Seahawks football game touchdown tonight in Seattle!',
        date_published: '2026-11-25T20:00:00.000Z',
        author: {
          id: 'did:plc:sportsfan',
          handle: 'sportsfan.bsky.social',
          name: 'Sports Fan',
        },
      },
      'not_interested'
    );
    assert.ok(dispatched.includes('sanctuary:taste-changed'));
  } finally {
    globalThis.dispatchEvent = origDispatch;
    dom.restore?.();
  }
});
