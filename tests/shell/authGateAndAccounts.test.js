import assert from 'node:assert/strict';
import { test } from 'node:test';

import { installMockDom } from '#mocks/mockDom.js';
import { mountAuthGate } from '#shell/components/AuthGate.js';
import { extractActivityPubInstance, mountAccountsPanel } from '#shell/components/UserModal.js';
import { openSettingsModal } from '#shell/components/SettingsModal.js';
import { ensureInstalledModulesRegistered } from '#shell/kernel/bootstrapModules.js';
import { connectionStore } from '#shell/state/connectionStore.js';
import { resetVaultStoreForTests, vaultStore } from '#shell/state/vaultStore.js';
import { authStore, resetAuthStoreForTests } from '#fediverse/state/authStore.js';

test('extractActivityPubInstance parses handles and server origins without Mastodon default', () => {
  assert.equal(extractActivityPubInstance('you@fosstodon.org'), 'fosstodon.org');
  assert.equal(extractActivityPubInstance('@alice@pixelfed.social'), 'pixelfed.social');
  assert.equal(extractActivityPubInstance('https://gts.example.org/'), 'https://gts.example.org');
  assert.equal(extractActivityPubInstance(''), '');
});

test('AuthGate uses Heart logo and Vault-as-Identity (Create Sanctuary or Sign in with Password)', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  const calls = [];
  let signedInPayload = null;

  try {
    connectionStore.set({ mode: 'online', nodeUrl: 'http://127.0.0.1:5000' });
    resetVaultStoreForTests();
    ensureInstalledModulesRegistered();

    globalThis.fetch = async (url, init = {}) => {
      const u = String(url);
      calls.push({ url: u, method: init.method || 'GET', body: init.body ? JSON.parse(init.body) : null });
      if (u.includes('/api/auth/signin')) {
        return new Response(JSON.stringify({
          initialized: true,
          unlocked: true,
          signedIn: true,
          vaultIdHint: 'sanctuary:a1b2-c3d4-e5f6-7890',
          displayNameHint: 'Davy',
          vaultMode: 'keepassxc',
          staleEncryptedFiles: [],
          identity: {
            anchored: true,
            vaultId: 'sanctuary:a1b2-c3d4-e5f6-7890',
            displayName: 'Davy',
            email: '',
          },
          vault: { initialized: true, database_unlocked: true, vault_mode: 'keepassxc' },
        }), { status: 200, headers: { 'content-type': 'application/json' } });
      }
      return new Response(JSON.stringify({ accounts: [] }), { status: 200, headers: { 'content-type': 'application/json' } });
    };

    // 1. Uninitialized state asks only for Your Name + Password (zero domain/server fields)
    const createGate = mountAuthGate(dom.document.body, {
      initialStatus: { initialized: false, unlocked: false, signedIn: false },
      doc: dom.document,
    });
    assert.ok(createGate.el.innerHTML.includes('M12 21.35'), 'AuthGate renders Sanctuary heart logo');
    assert.ok(createGate.el.querySelector('#auth-signup-name'));
    assert.ok(createGate.el.querySelector('#auth-signup-password'));
    assert.equal(createGate.el.querySelector('#auth-signup-domain'), null, 'No domain required to create Sanctuary');
    assert.equal(createGate.el.textContent.toLowerCase().includes('skip'), false);
    createGate.destroy();

    // 2. Locked state greets user by displayNameHint, shows vaultIdHint, and unlocks with Password
    const signInGate = mountAuthGate(dom.document.body, {
      initialStatus: {
        initialized: true,
        unlocked: false,
        signedIn: false,
        displayNameHint: 'Davy',
        vaultIdHint: 'sanctuary:a1b2-c3d4-e5f6-7890',
      },
      doc: dom.document,
      onAuthenticated: (st) => {
        signedInPayload = st;
      },
    });
    assert.equal(signInGate.el.querySelector('#auth-gate-title')?.textContent, 'Davy');
    assert.equal(signInGate.el.textContent.includes('Welcome back'), false);
    assert.ok(signInGate.el.textContent.includes('sanctuary:a1b2-c3d4-e5f6-7890'));
    const pwInput = signInGate.el.querySelector('#auth-gate-password');
    pwInput.value = 'vault-master-password-123';
    signInGate.el.querySelector('form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    // Immediately while unlocking, input and button must be disabled
    assert.equal(signInGate.el.querySelector('#auth-gate-password')?.disabled, true);
    assert.equal(signInGate.el.querySelector('.auth-gate-submit')?.disabled, true);
    assert.equal(signInGate.el.querySelector('.auth-gate-submit')?.textContent, 'Unlocking…');
    await new Promise((r) => setTimeout(r, 30));

    const signinCall = calls.find((c) => c.url.includes('/api/auth/signin'));
    assert.ok(signinCall, 'AuthGate posts password to /api/auth/signin');
    assert.deepEqual(signinCall.body, { password: 'vault-master-password-123' });
    assert.equal(signedInPayload?.signedIn, true);
    assert.equal(vaultStore.get().vaultId, 'sanctuary:a1b2-c3d4-e5f6-7890');
    assert.equal(vaultStore.get().displayName, 'Davy');
  } finally {
    globalThis.fetch = prevFetch;
    resetVaultStoreForTests();
    dom.restore();
  }
});

test('mountAccountsPanel renders Vault Identity hero + equal optional Connected Protocols without Mastodon lock-in', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  try {
    connectionStore.set({ mode: 'online', nodeUrl: 'http://127.0.0.1:5000' });
    resetVaultStoreForTests();
    resetAuthStoreForTests();
    ensureInstalledModulesRegistered();

    vaultStore.set({
      vaultId: 'sanctuary:a1b2-c3d4-e5f6-7890',
      displayName: 'Davy Rhodes',
      primaryEmail: '',
      vaultLocked: false,
      authStatus: {
        initialized: true,
        unlocked: true,
        signedIn: true,
        vaultIdHint: 'sanctuary:a1b2-c3d4-e5f6-7890',
        displayNameHint: 'Davy Rhodes',
        identity: {
          anchored: true,
          vaultId: 'sanctuary:a1b2-c3d4-e5f6-7890',
          displayName: 'Davy Rhodes',
          email: '',
        },
      },
    });
    authStore.set({ accounts: [], vaultLocked: false });

    globalThis.fetch = async (url) => {
      const u = String(url);
      if (u.includes('/api/auth/status')) {
        return new Response(JSON.stringify({
          initialized: true,
          unlocked: true,
          signedIn: true,
          vaultIdHint: 'sanctuary:a1b2-c3d4-e5f6-7890',
          displayNameHint: 'Davy Rhodes',
          identity: {
            anchored: true,
            vaultId: 'sanctuary:a1b2-c3d4-e5f6-7890',
            displayName: 'Davy Rhodes',
            email: '',
          },
        }), { status: 200, headers: { 'content-type': 'application/json' } });
      }
      return new Response(JSON.stringify({}), { status: 200, headers: { 'content-type': 'application/json' } });
    };

    const host = dom.document.createElement('div');
    dom.document.body.appendChild(host);
    const handle = mountAccountsPanel(host);
    await new Promise((r) => setTimeout(r, 20));

    const text = host.textContent;
    assert.ok(text.includes('Davy Rhodes'), 'Hero displays sovereign displayName');
    assert.ok(text.includes('sanctuary:a1b2-c3d4-e5f6-7890'), 'Hero displays Vault ID');
    assert.ok(text.includes('Sign Out'), 'Hero provides Sign Out action');
    assert.ok(text.includes('Connected Protocols'));
    assert.equal(host.querySelector('[data-protocol="email"]'), null, 'Email protocol completely stripped');
    assert.ok(text.includes('ActivityPub'));
    assert.ok(text.includes('Matrix'));
    assert.equal(text.includes('Mastodon (Primary Home)'), false, 'Mastodon Primary Home label removed');
    assert.equal(text.includes('Connect Mastodon'), false, 'Connect Mastodon CTA removed');
    assert.equal(text.includes('Credential Vault (.kdbx)'), false, 'No technical .kdbx card cluttering Accounts');

    // Forms are hidden by default until user clicks Connect on a protocol row
    assert.equal(host.querySelector('#user-ap-instance'), null);
    const apItem = host.querySelector('[data-protocol="fediverse"]');
    assert.ok(apItem);
    apItem.querySelector('button').click();
    assert.ok(host.querySelector('#user-ap-instance'), 'Clicking Connect expands ActivityPub drawer');

    handle.destroy();
  } finally {
    globalThis.fetch = prevFetch;
    resetAuthStoreForTests();
    resetVaultStoreForTests();
    dom.restore();
  }
});

test('SettingsModal Accounts tab shows Vault Identity, Connected Protocols, and Boundaries together on one view', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  try {
    connectionStore.set({ mode: 'dormant' });
    resetVaultStoreForTests();
    resetAuthStoreForTests();
    ensureInstalledModulesRegistered();
    globalThis.fetch = async () => new Response(JSON.stringify({}), { status: 200, headers: { 'content-type': 'application/json' } });

    const modal = openSettingsModal({ initialTab: 'accounts' });
    await new Promise((r) => setTimeout(r, 20));

    assert.equal(modal.card.querySelector('.accounts-subtabs'), null);
    assert.ok(modal.card.textContent.includes('Connected Protocols'));
    assert.ok(modal.card.textContent.includes('Boundaries'));
    assert.ok(modal.card.textContent.includes('Keyword Filters'));
    assert.ok(modal.card.textContent.includes('Public Discovery'));
    assert.equal(modal.card.textContent.includes('Privacy & Safety'), false);

    modal.close();
  } finally {
    globalThis.fetch = prevFetch;
    resetAuthStoreForTests();
    resetVaultStoreForTests();
    dom.restore();
  }
});
