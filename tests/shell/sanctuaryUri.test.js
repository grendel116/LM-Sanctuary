import test from 'node:test';
import assert from 'node:assert/strict';

import {
  NEWTAB_URL,
  buildSanctuaryUri,
  isSanctuaryUri,
  parseSanctuaryUri,
} from '#shell/core/sanctuaryUri.js';
import {
  resolveAddressBarInput,
  stripTrackingParams,
} from '#browser/core/urlPrivacy.js';

test('parseSanctuaryUri parses valid closed-grammar URIs and rejects traversal/malformed inputs', () => {
  assert.deepEqual(parseSanctuaryUri('sanctuary://newtab'), {
    kind: 'newtab',
    uri: NEWTAB_URL,
  });
  assert.deepEqual(parseSanctuaryUri('sanctuary://form/core:anim_paddle_right'), {
    kind: 'form',
    id: 'core:anim_paddle_right',
    uri: 'sanctuary://form/core:anim_paddle_right',
  });
  assert.deepEqual(parseSanctuaryUri('sanctuary://post/sanc_1234-abc'), {
    kind: 'post',
    id: 'sanc_1234-abc',
    uri: 'sanctuary://post/sanc_1234-abc',
  });

  const sha = 'a'.repeat(64);
  assert.deepEqual(parseSanctuaryUri(`sanctuary://media/${sha}.png`), {
    kind: 'media',
    hash: sha,
    ext: '.png',
    uri: `sanctuary://media/${sha}.png`,
  });
  assert.deepEqual(parseSanctuaryUri('sanctuary://thread/sebile/default'), {
    kind: 'thread',
    programId: 'sebile',
    sessionId: 'default',
    uri: 'sanctuary://thread/sebile/default',
  });

  // Invalid / traversal / unknown scheme
  assert.equal(parseSanctuaryUri('https://example.com'), null);
  assert.equal(parseSanctuaryUri('sanctuary://form/../etc/passwd'), null);
  assert.equal(parseSanctuaryUri('sanctuary://media/not-a-sha'), null);
  assert.equal(parseSanctuaryUri('sanctuary://unknown/123'), null);
  assert.equal(parseSanctuaryUri('sanctuary://thread/sebile/a/b/c'), null);
  assert.equal(isSanctuaryUri('sanctuary://form/core:1'), true);
  assert.equal(isSanctuaryUri('http://127.0.0.1:5000'), false);
});

test('buildSanctuaryUri round-trips and throws on invalid targets', () => {
  assert.equal(buildSanctuaryUri('form', 'core:anim_paddle_right'), 'sanctuary://form/core:anim_paddle_right');
  assert.equal(buildSanctuaryUri('thread', { programId: 'sebile', sessionId: 's1' }), 'sanctuary://thread/sebile/s1');
  assert.throws(() => buildSanctuaryUri('media', 'bad'), RangeError);
  assert.throws(() => buildSanctuaryUri('bogus', '1'), RangeError);
});

test('urlPrivacy preserves sanctuary:// URIs in stripTrackingParams and resolveAddressBarInput', () => {
  const formUri = 'sanctuary://form/core:anim_paddle_right';
  assert.equal(stripTrackingParams(formUri), formUri);
  const resolved = resolveAddressBarInput(formUri);
  assert.equal(resolved.kind, 'sanctuary_uri');
  assert.equal(resolved.url, formUri);
  assert.equal(resolved.parsed.kind, 'form');
  assert.equal(resolved.parsed.id, 'core:anim_paddle_right');
});
