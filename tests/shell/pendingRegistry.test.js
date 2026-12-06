import test from 'node:test';
import assert from 'node:assert/strict';

import {
  clearPendingSourcesForTests,
  listAllPending,
  registerPendingSource,
  retryPendingItem,
} from '#shell/state/pendingRegistry.js';

test('pendingRegistry aggregates independent sources and dispatches per-source retries', async () => {
  clearPendingSourcesForTests();
  const retried = [];
  const unsubA = registerPendingSource({
    id: 'sanctuary-chat',
    label: 'Sanctuary Chat',
    list: () => [{ id: 'turn_1', kind: 'chat_turn' }],
    retry: (id) => {
      retried.push(['sanctuary-chat', id]);
      return true;
    },
  });
  const unsubB = registerPendingSource({
    id: 'fediverse-deletions',
    label: 'Fediverse',
    list: async () => [{ id: 'del_1', kind: 'delete' }],
    retry: async (id) => {
      retried.push(['fediverse-deletions', id]);
      return true;
    },
  });

  try {
    const items = await listAllPending();
    assert.equal(items.length, 2);
    assert.deepEqual(
      items.map((x) => [x.sourceId, x.id]),
      [['sanctuary-chat', 'turn_1'], ['fediverse-deletions', 'del_1']]
    );

    assert.equal(await retryPendingItem('fediverse-deletions', 'del_1'), true);
    assert.equal(await retryPendingItem('missing-source', 'x'), false);
    assert.deepEqual(retried, [['fediverse-deletions', 'del_1']]);
  } finally {
    unsubA();
    unsubB();
    clearPendingSourcesForTests();
  }
});
