import test from 'node:test';
import assert from 'node:assert/strict';

import {
  SAS_EMOJI_TABLE,
  advanceMegolmRatchet,
  buildKeysUploadPayload,
  canonicalMatrixJson,
  clearMatrixCryptoMemoryCache,
  createOutboundMegolmSession,
  decodeBase64Url,
  decodeUnpaddedBase64,
  decryptMatrixAttachment,
  decryptMegolmEvent,
  decryptOlmToDevice,
  deleteVaultMatrixCryptoState,
  deriveSasDecimals,
  deriveSasEmojis,
  encodeBase64Url,
  encodeUnpaddedBase64,
  encryptMatrixAttachment,
  encryptMegolmEvent,
  encryptOlmNormalToDevice,
  encryptOlmPreKeyToDevice,
  ensureMatrixDeviceIdentity,
  generateOneTimeKeys,
  importInboundMegolmSession,
  loadVaultMatrixCryptoState,
  packMegolmSessionExportKey,
  saveVaultMatrixCryptoState,
  signMatrixJson,
  verifyMatrixJsonSignature,
} from '#fediverse/queries/matrixCrypto.js';

test('Base64, Base64url, Canonical Matrix JSON, and Ed25519 signing follow Matrix spec', async () => {
  // All byte values 0..255 + large payload (> 64 KiB) without stack overflow
  const allBytes = Uint8Array.from({ length: 256 }, (_, i) => i);
  const b64 = encodeUnpaddedBase64(allBytes);
  assert.ok(!b64.includes('='), 'unpadded base64 must strip =');
  assert.deepEqual(decodeUnpaddedBase64(b64), allBytes);

  const b64u = encodeBase64Url(allBytes);
  assert.ok(!b64u.includes('+') && !b64u.includes('/') && !b64u.includes('='));
  assert.deepEqual(decodeBase64Url(b64u), allBytes);

  const big = new Uint8Array(90000);
  for (let i = 0; i < big.length; i += 1) big[i] = (i * 37) & 0xff;
  assert.deepEqual(decodeUnpaddedBase64(encodeUnpaddedBase64(big)), big);
  assert.throws(() => decodeUnpaddedBase64('abc$def'));
  assert.throws(() => decodeUnpaddedBase64('a'));

  // Matrix Canonical JSON: lexicographic key sort + top-level signatures/unsigned stripping
  const sample = {
    unsigned: { age: 42 },
    z: [3, 2, 1],
    a: { d: true, b: null, c: -0 },
    auth: 'ok',
    signatures: { '@old:hs': { 'ed25519:OLD': 'sig' } },
  };
  assert.equal(
    canonicalMatrixJson(sample),
    '{"a":{"b":null,"c":0,"d":true},"auth":"ok","z":[3,2,1]}'
  );
  // Nested signatures/unsigned inside sub-objects must NOT be stripped
  assert.equal(
    canonicalMatrixJson({ content: { signatures: 1, unsigned: 2 } }),
    '{"content":{"signatures":1,"unsigned":2}}'
  );
  assert.throws(() => canonicalMatrixJson({ bad: 1.5 }));
  assert.throws(() => canonicalMatrixJson({ bad: Number.NaN }));

  // Ed25519 signing and verification
  const kp = await globalThis.crypto.subtle.generateKey({ name: 'Ed25519' }, true, ['sign', 'verify']);
  const pubRaw = new Uint8Array(await globalThis.crypto.subtle.exportKey('raw', kp.publicKey));
  const privJwk = await globalThis.crypto.subtle.exportKey('jwk', kp.privateKey);

  const signed = await signMatrixJson(
    { device_id: 'DEV1', user_id: '@alice:example.org', unsigned: { info: 'ignored' } },
    { userId: '@alice:example.org', keyId: 'DEV1', privateKey: privJwk }
  );
  assert.ok(signed.signatures['@alice:example.org']['ed25519:DEV1']);
  assert.equal(
    await verifyMatrixJsonSignature(signed, {
      userId: '@alice:example.org',
      keyId: 'ed25519:DEV1',
      publicKey: encodeUnpaddedBase64(pubRaw),
    }),
    true
  );

  // Modifying unsigned leaves signature valid; modifying a signed field invalidates it
  assert.equal(
    await verifyMatrixJsonSignature(
      { ...signed, unsigned: { info: 'changed' } },
      { userId: '@alice:example.org', keyId: 'DEV1', publicKey: pubRaw }
    ),
    true
  );
  assert.equal(
    await verifyMatrixJsonSignature(
      { ...signed, device_id: 'TAMPERED' },
      { userId: '@alice:example.org', keyId: 'DEV1', publicKey: pubRaw }
    ),
    false
  );
});

test('Vault persistence cache, fail-closed 503 eviction, and device keys upload payload', async () => {
  clearMatrixCryptoMemoryCache();
  const serverDb = new Map();
  let vaultLocked = false;
  let getCount = 0;
  let putCount = 0;

  const mockFetch = async (url, init = {}) => {
    const method = init.method || 'GET';
    const parsed = new URL(url, 'http://127.0.0.1:5000');
    if (vaultLocked) {
      return new Response(JSON.stringify({ error: 'Vault locked', locked: true }), {
        status: 503,
        headers: { 'content-type': 'application/json' },
      });
    }
    if (method === 'GET') {
      getCount += 1;
      const id = parsed.searchParams.get('account_id');
      return new Response(JSON.stringify({ state: serverDb.get(id) ?? null }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    if (method === 'PUT') {
      putCount += 1;
      const body = JSON.parse(init.body);
      serverDb.set(body.account_id, JSON.parse(JSON.stringify(body.state)));
      return new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    if (method === 'DELETE') {
      const id = parsed.searchParams.get('account_id');
      const deleted = serverDb.delete(id);
      return new Response(JSON.stringify({ ok: true, deleted }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    throw new Error(`Unexpected method ${method}`);
  };

  const state = await ensureMatrixDeviceIdentity({
    accountId: 'matrix:alice01',
    userId: '@alice:inference.coop',
    deviceId: 'ALICEDEV',
    oneTimeKeyCount: 4,
    fetchImpl: mockFetch,
  });
  assert.equal(getCount, 1);
  assert.equal(putCount, 1);

  // Subsequent load hits in-memory cache without an extra HTTP GET
  const cached = await loadVaultMatrixCryptoState('matrix:alice01', { fetchImpl: mockFetch });
  assert.equal(getCount, 1);
  assert.equal(cached.deviceKeys.ed25519Public, state.deviceKeys.ed25519Public);

  // Additional OTKs + /_matrix/client/v3/keys/upload payload signature verification
  const moreOtks = await generateOneTimeKeys(state, 2);
  assert.equal(Object.keys(moreOtks).length, 2);
  await saveVaultMatrixCryptoState('matrix:alice01', state, { fetchImpl: mockFetch });

  const upload = buildKeysUploadPayload(state);
  assert.equal(upload.device_keys.user_id, '@alice:inference.coop');
  assert.equal(upload.device_keys.device_id, 'ALICEDEV');
  assert.equal(
    await verifyMatrixJsonSignature(upload.device_keys, {
      userId: '@alice:inference.coop',
      keyId: 'ALICEDEV',
      publicKey: state.deviceKeys.ed25519Public,
    }),
    true
  );
  assert.equal(Object.keys(upload.one_time_keys).length, 6);
  for (const [k, otkObj] of Object.entries(upload.one_time_keys)) {
    assert.ok(k.startsWith('signed_curve25519:'));
    assert.equal(
      await verifyMatrixJsonSignature(otkObj, {
        userId: '@alice:inference.coop',
        keyId: 'ALICEDEV',
        publicKey: state.deviceKeys.ed25519Public,
      }),
      true
    );
  }

  // Vault lock (HTTP 503) evicts memory cache and fails closed
  vaultLocked = true;
  await assert.rejects(
    () => loadVaultMatrixCryptoState('matrix:alice01', { forceRefresh: true, fetchImpl: mockFetch }),
    (err) => err.status === 503
  );
  // Even without forceRefresh, cache was evicted on 503 so next load still fails closed
  await assert.rejects(
    () => loadVaultMatrixCryptoState('matrix:alice01', { fetchImpl: mockFetch }),
    (err) => err.status === 503
  );

  vaultLocked = false;
  const reloaded = await loadVaultMatrixCryptoState('matrix:alice01', { fetchImpl: mockFetch });
  assert.equal(reloaded.deviceKeys.curve25519Public, state.deviceKeys.curve25519Public);
  await deleteVaultMatrixCryptoState('matrix:alice01', { fetchImpl: mockFetch });
  assert.equal(await loadVaultMatrixCryptoState('matrix:alice01', { fetchImpl: mockFetch }), null);
});

test('Megolm 4-part hash ratchet jump-ahead matches step-by-step across 2^8 and 2^16 boundaries', async () => {
  const initial = new Uint8Array(128);
  globalThis.crypto.getRandomValues(initial);

  // Step 1-by-1 from 253 -> 514 (crosses 256 and 512) and compare with direct jump-ahead
  let stepped = initial.slice();
  for (let i = 253; i < 514; i += 1) {
    stepped = await advanceMegolmRatchet(stepped, i, i + 1);
  }
  const jumped = await advanceMegolmRatchet(initial, 253, 514);
  assert.deepEqual(jumped, stepped);

  // Cross 2^16 boundary: 65534 -> 65538
  let stepped16 = initial.slice();
  for (let i = 65534; i < 65538; i += 1) {
    stepped16 = await advanceMegolmRatchet(stepped16, i, i + 1);
  }
  const jumped16 = await advanceMegolmRatchet(initial, 65534, 65538);
  assert.deepEqual(jumped16, stepped16);
});

test('Megolm encrypt/decrypt, v1/v2 session import, forward secrecy, and cross-room replay defense', async () => {
  clearMatrixCryptoMemoryCache();
  const alice = await ensureMatrixDeviceIdentity({
    accountId: 'matrix:megolm_alice',
    userId: '@alice:example.org',
    deviceId: 'ADEV',
    persist: false,
  });
  const bob = await ensureMatrixDeviceIdentity({
    accountId: 'matrix:megolm_bob',
    userId: '@bob:example.org',
    deviceId: 'BDEV',
    persist: false,
  });
  const carol = await ensureMatrixDeviceIdentity({
    accountId: 'matrix:megolm_carol',
    userId: '@carol:example.org',
    deviceId: 'CDEV',
    persist: false,
  });

  const roomId = '!sanctuary:example.org';
  const msg0 = await encryptMegolmEvent(alice, {
    roomId,
    deviceId: 'ADEV',
    plaintextType: 'm.room.message',
    plaintextContent: { msgtype: 'm.text', body: 'Hello from index 0!' },
  });
  const msg1 = await encryptMegolmEvent(alice, {
    roomId,
    deviceId: 'ADEV',
    plaintextType: 'm.room.message',
    plaintextContent: { msgtype: 'm.text', body: 'Second message at index 1' },
  });

  assert.equal(msg0.type, 'm.room.encrypted');
  assert.equal(msg0.content.algorithm, 'm.megolm.v1.aes-sha2');
  assert.equal(msg0.content.session_id, msg1.content.session_id);

  // Import v2 (0x02) session key at index 0 for Bob -> decrypts out-of-order (msg1 then msg0)
  await importInboundMegolmSession(bob, {
    roomId,
    senderKey: alice.deviceKeys.curve25519Public,
    sessionId: msg0.roomKeyPayload.session_id,
    sessionKey: msg0.roomKeyPayload.session_key,
  });

  // Simulate full JSON vault serialization/deserialization of Bob's state
  const bobReloaded = JSON.parse(JSON.stringify(bob));
  const dec1 = await decryptMegolmEvent(bobReloaded, msg1, roomId);
  assert.deepEqual(dec1, {
    type: 'm.room.message',
    content: { msgtype: 'm.text', body: 'Second message at index 1' },
    senderKey: alice.deviceKeys.curve25519Public,
    sessionId: msg1.content.session_id,
    verified: true,
  });
  const dec0 = await decryptMegolmEvent(bobReloaded, msg0, roomId);
  assert.equal(dec0.content.body, 'Hello from index 0!');

  // Import msg1's session key (index 1) for Carol -> Carol can decrypt msg1, CANNOT decrypt msg0 (forward secrecy)
  await importInboundMegolmSession(carol, {
    roomId,
    senderKey: alice.deviceKeys.curve25519Public,
    sessionId: msg1.roomKeyPayload.session_id,
    sessionKey: msg1.roomKeyPayload.session_key,
  });
  assert.equal((await decryptMegolmEvent(carol, msg1, roomId)).content.body, 'Second message at index 1');
  await assert.rejects(() => decryptMegolmEvent(carol, msg0, roomId), /precedes session firstKnownIndex/);

  // Test version 0x01 outbound export format import
  const outboundSess = await createOutboundMegolmSession(roomId);
  const v1ExportKey = packMegolmSessionExportKey(
    0,
    outboundSess.ratchet,
    outboundSess.signingKey.publicKeyBytes
  );
  const importedV1 = await importInboundMegolmSession(carol, {
    roomId,
    senderKey: alice.deviceKeys.curve25519Public,
    sessionId: outboundSess.sessionId,
    sessionKey: v1ExportKey,
    forwardingChains: [alice.deviceKeys.curve25519Public],
  });
  assert.equal(importedV1.sessionId, outboundSess.sessionId);
  assert.equal(importedV1.verified, false);

  // Cross-room replay MUST fail even if session is copied under a forged roomId
  const evilRoom = '!other:example.org';
  await importInboundMegolmSession(bobReloaded, {
    roomId: evilRoom,
    senderKey: alice.deviceKeys.curve25519Public,
    sessionId: msg0.roomKeyPayload.session_id,
    sessionKey: msg0.roomKeyPayload.session_key,
  });
  await assert.rejects(
    () => decryptMegolmEvent(bobReloaded, msg0, evilRoom),
    /cross-room replay/i
  );

  // Tampering with ciphertext bytes MUST fail Ed25519 signature verification
  const ctRaw = decodeUnpaddedBase64(msg0.content.ciphertext);
  ctRaw[10] ^= 0xff;
  await assert.rejects(
    () => decryptMegolmEvent(
      bobReloaded,
      { ...msg0, content: { ...msg0.content, ciphertext: encodeUnpaddedBase64(ctRaw) } },
      roomId
    ),
    /signature/i
  );
});

test('Olm 3DH + Double Ratchet to_device key exchange automatically imports Megolm room keys', async () => {
  clearMatrixCryptoMemoryCache();
  const alice = await ensureMatrixDeviceIdentity({
    accountId: 'matrix:olm_alice',
    userId: '@alice:inference.coop',
    deviceId: 'ALICE01',
    oneTimeKeyCount: 2,
    persist: false,
  });
  const bob = await ensureMatrixDeviceIdentity({
    accountId: 'matrix:olm_bob',
    userId: '@bob:inference.coop',
    deviceId: 'BOB01',
    oneTimeKeyCount: 2,
    persist: false,
  });

  const bobUpload = buildKeysUploadPayload(bob);
  const [claimedOtkName, claimedSignedOtk] = Object.entries(bobUpload.one_time_keys)[0];
  assert.ok(claimedOtkName.startsWith('signed_curve25519:'));
  const otkCountBefore = Object.keys(bob.oneTimeKeys).length;

  // Alice encrypts a Megolm message in an encrypted DM room
  const roomId = '!dm_room:inference.coop';
  const encryptedRoomEvent = await encryptMegolmEvent(alice, {
    roomId,
    deviceId: 'ALICE01',
    plaintextType: 'm.room.message',
    plaintextContent: { msgtype: 'm.text', body: 'End-to-end encrypted via Olm + Megolm!' },
  });

  // Alice sends m.room_key to Bob's device using Olm PreKey message
  const olmPreKeyEvent = await encryptOlmPreKeyToDevice(alice, {
    recipientUserId: '@bob:inference.coop',
    recipientDeviceId: 'BOB01',
    recipientCurve25519Key: bob.deviceKeys.curve25519Public,
    recipientEd25519Key: bob.deviceKeys.ed25519Public,
    oneTimeKey: claimedSignedOtk,
    payload: encryptedRoomEvent.roomKeyPayload,
  });

  assert.equal(olmPreKeyEvent.content.algorithm, 'm.olm.v1.curve25519-aes-sha2');
  assert.equal(olmPreKeyEvent.content.ciphertext[bob.deviceKeys.curve25519Public].type, 0);

  // Bob decrypts to_device Olm event -> consumes OTK + auto-imports m.room_key into bob's state
  const decryptedToDevice = await decryptOlmToDevice(bob, {
    ...olmPreKeyEvent,
    sender: '@alice:inference.coop',
  });
  assert.equal(decryptedToDevice.type, 'm.room_key');
  assert.equal(decryptedToDevice.importedSessionId, encryptedRoomEvent.content.session_id);
  assert.equal(Object.keys(bob.oneTimeKeys).length, otkCountBefore - 1);

  // Bob now decrypts Alice's Megolm room event directly!
  const bobPlain = await decryptMegolmEvent(bob, encryptedRoomEvent, roomId);
  assert.equal(bobPlain.content.body, 'End-to-end encrypted via Olm + Megolm!');
  assert.equal(bobPlain.verified, true);

  // Bob sends an Olm Normal Message (type 1) reply back to Alice advancing Double Ratchet
  const bobReplyOlm = await encryptOlmNormalToDevice(bob, {
    recipientUserId: '@alice:inference.coop',
    recipientCurve25519Key: alice.deviceKeys.curve25519Public,
    recipientEd25519Key: alice.deviceKeys.ed25519Public,
    type: 'm.dummy',
    content: { ack: true },
  });
  assert.equal(bobReplyOlm.content.ciphertext[alice.deviceKeys.curve25519Public].type, 1);

  const aliceReceivedReply = await decryptOlmToDevice(alice, {
    ...bobReplyOlm,
    sender: '@bob:inference.coop',
  });
  assert.equal(aliceReceivedReply.type, 'm.dummy');
  assert.deepEqual(aliceReceivedReply.content, { ack: true });

  // Alice's next message to Bob now uses Normal Message (type 1) on the ratcheted session
  const aliceFollowUp = await encryptOlmNormalToDevice(alice, {
    recipientUserId: '@bob:inference.coop',
    recipientCurve25519Key: bob.deviceKeys.curve25519Public,
    recipientEd25519Key: bob.deviceKeys.ed25519Public,
    type: 'm.dummy',
    content: { step: 2 },
  });
  assert.equal(aliceFollowUp.content.ciphertext[bob.deviceKeys.curve25519Public].type, 1);
  const bobFollowUp = await decryptOlmToDevice(bob, aliceFollowUp);
  assert.deepEqual(bobFollowUp.content, { step: 2 });

  // Forged OTK signature MUST be rejected by encryptOlmPreKeyToDevice
  await assert.rejects(
    () => encryptOlmPreKeyToDevice(alice, {
      recipientUserId: '@bob:inference.coop',
      recipientDeviceId: 'BOB01',
      recipientCurve25519Key: bob.deviceKeys.curve25519Public,
      recipientEd25519Key: alice.deviceKeys.ed25519Public, // wrong Ed25519 key
      oneTimeKey: claimedSignedOtk,
      payload: encryptedRoomEvent.roomKeyPayload,
    }),
    /Invalid Ed25519 signature/
  );
});

test('Encrypted attachments (m.EncryptedFile v2) round-trip and verify SHA-256 before decrypting', async () => {
  const original = new TextEncoder().encode('Confidential Matrix attachment payload 🗝️');
  const { encryptedBlob, encryptedBytes, fileInfo } = await encryptMatrixAttachment(
    new Blob([original], { type: 'text/plain' })
  );

  assert.equal(fileInfo.v, 'v2');
  assert.equal(fileInfo.key.kty, 'oct');
  assert.equal(fileInfo.key.alg, 'A256CTR');
  assert.deepEqual(fileInfo.key.key_ops, ['encrypt', 'decrypt']);
  assert.equal(fileInfo.key.ext, true);
  assert.ok(!fileInfo.key.k.includes('='));
  assert.ok(!fileInfo.iv.includes('='));
  assert.ok(!fileInfo.hashes.sha256.includes('='));

  // Lower 8 bytes of IV must be zero counter per Matrix EncryptedFile v2 spec
  const ivBytes = decodeUnpaddedBase64(fileInfo.iv);
  assert.equal(ivBytes.length, 16);
  assert.deepEqual(ivBytes.subarray(8, 16), new Uint8Array(8));

  const decrypted = await decryptMatrixAttachment(encryptedBlob, fileInfo);
  assert.deepEqual(decrypted, original);

  // Tamper 1 bit of ciphertext -> MUST fail SHA-256 check BEFORE decrypting
  const tampered = encryptedBytes.slice();
  tampered[0] ^= 0x01;
  await assert.rejects(
    () => decryptMatrixAttachment(tampered, fileInfo),
    /SHA-256 hash mismatch/
  );
});

test('7-Emoji and 3-Decimal SAS verification (m.key.verification.sas.v1) match across peers', async () => {
  assert.equal(SAS_EMOJI_TABLE.length, 64);
  assert.deepEqual(SAS_EMOJI_TABLE[0], { index: 0, emoji: '🐶', name: 'Dog' });
  assert.deepEqual(SAS_EMOJI_TABLE[63], { index: 63, emoji: '📌', name: 'Pin' });

  const aliceKp = await globalThis.crypto.subtle.generateKey({ name: 'X25519' }, true, ['deriveBits']);
  const bobKp = await globalThis.crypto.subtle.generateKey({ name: 'X25519' }, true, ['deriveBits']);
  const mitmKp = await globalThis.crypto.subtle.generateKey({ name: 'X25519' }, true, ['deriveBits']);

  const alicePub = encodeUnpaddedBase64(await globalThis.crypto.subtle.exportKey('raw', aliceKp.publicKey));
  const bobPub = encodeUnpaddedBase64(await globalThis.crypto.subtle.exportKey('raw', bobKp.publicKey));

  const aliceShared = new Uint8Array(
    await globalThis.crypto.subtle.deriveBits({ name: 'X25519', public: bobKp.publicKey }, aliceKp.privateKey, 256)
  );
  const bobShared = new Uint8Array(
    await globalThis.crypto.subtle.deriveBits({ name: 'X25519', public: aliceKp.publicKey }, bobKp.privateKey, 256)
  );
  const mitmShared = new Uint8Array(
    await globalThis.crypto.subtle.deriveBits({ name: 'X25519', public: mitmKp.publicKey }, aliceKp.privateKey, 256)
  );

  const sasInfo = `MATRIX_KEY_VERIFICATION_SAS|@alice:ex|ADEV|${alicePub}|@bob:ex|BDEV|${bobPub}|txn_99`;
  const aliceEmojis = await deriveSasEmojis({
    ourPublicKey: alicePub,
    theirPublicKey: bobPub,
    sharedSecretBytes: aliceShared,
    sasInfo,
  });
  const bobEmojis = await deriveSasEmojis({
    ourPublicKey: bobPub,
    theirPublicKey: alicePub,
    sharedSecretBytes: bobShared,
    sasInfo,
  });
  const mitmEmojis = await deriveSasEmojis({
    ourPublicKey: alicePub,
    theirPublicKey: bobPub,
    sharedSecretBytes: mitmShared,
    sasInfo,
  });

  assert.equal(aliceEmojis.length, 7);
  assert.deepEqual(aliceEmojis, bobEmojis);
  assert.notDeepEqual(aliceEmojis, mitmEmojis);

  const decimalsA = await deriveSasDecimals({
    ourPublicKey: alicePub,
    theirPublicKey: bobPub,
    sharedSecretBytes: aliceShared,
    sasInfo,
  });
  const decimalsB = await deriveSasDecimals({
    ourPublicKey: bobPub,
    theirPublicKey: alicePub,
    sharedSecretBytes: bobShared,
    sasInfo,
  });
  assert.equal(decimalsA.length, 3);
  assert.deepEqual(decimalsA, decimalsB);
  for (const d of decimalsA) {
    assert.ok(Number.isInteger(d) && d >= 1000 && d <= 9191);
  }
});
