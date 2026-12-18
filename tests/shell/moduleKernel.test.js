import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

import { MockDocument } from '#mocks/mockDom.js';
import { createMockHostApi } from './createMockHostApi.js';
import {
  canHandleIntent,
  createShellHostApi,
  dispatchIntent,
  getPane,
  getPanes,
  getSlotItems,
  hasCapability,
  hasModule,
  listModules,
  registerModule,
  resetModuleRegistryForTests,
  unregisterModule,
  validateModuleManifest,
} from '#shell/kernel/moduleRegistry.js';
import { createPaneHost } from '#shell/kernel/paneHost.js';
import {
  ensureInstalledModulesRegistered,
  getDiscoveredModules,
  setIsolatedModuleModeForTests,
} from '#shell/kernel/bootstrapModules.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, '..', '..');

function walkJsFiles(dir, out = []) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) walkJsFiles(full, out);
    else if (entry.isFile() && entry.name.endsWith('.js')) out.push(full);
  }
  return out;
}

test('Repo-wide JS module boundary: zero static or dynamic peer imports across all packages/*/web/', () => {
  const pkgNames = ['shell', 'browser', 'fediverse', 'messages', 'oasis', 'sanctuary'];
  const importRe = /(?:from|import\s*\()\s*['"]#(sanctuary|fediverse|messages|browser|oasis)\//g;
  const violations = [];

  for (const pkg of pkgNames) {
    const webDir = path.join(REPO_ROOT, 'packages', pkg, 'web');
    if (!fs.existsSync(webDir)) continue;
    for (const file of walkJsFiles(webDir)) {
      const src = fs.readFileSync(file, 'utf8');
      for (const match of src.matchAll(importRe)) {
        const targetPkg = match[1];
        if (targetPkg !== pkg) {
          violations.push(`${path.relative(REPO_ROOT, file)} imports #${targetPkg}/`);
        }
      }
    }
  }
  assert.deepEqual(
    violations,
    [],
    `Found forbidden peer-to-peer JS imports:\n${violations.join('\n')}`
  );
});

test('validateModuleManifest fails loud on invalid module contracts', () => {
  assert.throws(() => validateModuleManifest(null), TypeError);
  assert.throws(() => validateModuleManifest({ id: 'shell', title: 'Shell' }), TypeError);
  assert.throws(() => validateModuleManifest({ id: 'demo', title: '' }), TypeError);
  assert.throws(
    () => validateModuleManifest({ id: 'demo', title: 'Demo', panes: [{ id: 'demo.main' }] }),
    TypeError
  );
});

test('moduleRegistry supports isolated registration, intents, slots, and clean unregistration', async () => {
  setIsolatedModuleModeForTests(true);
  try {
    assert.equal(listModules().length, 0);
    assert.equal(canHandleIntent('demo.ping'), false);

    let onRegisterHost = null;
    await registerModule({
      id: 'demo',
      title: 'Demo Module',
      capabilities: ['demo.cap'],
      panes: [
        {
          id: 'demo.main',
          title: 'Demo',
          defaultPlacement: 'primary',
          order: 5,
          mount(el) {
            el.dataset.mounted = 'true';
            return { destroy() { el.dataset.mounted = 'false'; } };
          },
        },
      ],
      slots: [
        { slot: 'messageDirectoryTab', id: 'demo.tab', label: 'Demo Tab', order: 10 },
      ],
      intents: {
        'demo.ping': (payload) => ({ pong: payload.n + 1 }),
      },
      onRegister(host) {
        onRegisterHost = host;
      },
    });

    assert.equal(hasModule('demo'), true);
    assert.equal(hasCapability('demo.cap'), true);
    assert.ok(onRegisterHost?.intents?.dispatch);
    assert.equal(getSlotItems('messageDirectoryTab').length, 1);

    const res = await dispatchIntent('demo.ping', { n: 41 });
    assert.deepEqual(res, { handled: true, intent: 'demo.ping', result: { pong: 42 } });

    const missing = await dispatchIntent('nonexistent.intent', {});
    assert.equal(missing.handled, false);

    assert.equal(unregisterModule('demo'), true);
    assert.equal(hasModule('demo'), false);
    assert.equal(canHandleIntent('demo.ping'), false);
    assert.equal(getSlotItems('messageDirectoryTab').length, 0);
  } finally {
    setIsolatedModuleModeForTests(false);
    ensureInstalledModulesRegistered();
  }
});

test('createPaneHost drives mount, suspend/resume for keepAlive, destroy for non-keepAlive, resize, navigate, and serialize', async () => {
  const prevDoc = globalThis.document;
  const doc = new MockDocument();
  globalThis.document = doc;
  setIsolatedModuleModeForTests(true);
  try {
    const events = [];
    await registerModule({
      id: 'alpha',
      title: 'Alpha',
      panes: [
        {
          id: 'alpha.keepalive',
          title: 'KeepAlive',
          defaultPlacement: 'primary',
          keepAlive: true,
          mount(el, _host, params) {
            events.push(`mount:keepalive:${params.seed || ''}`);
            el.dataset.active = '1';
            return {
              suspend: () => events.push('suspend:keepalive'),
              resume: () => events.push('resume:keepalive'),
              resize: (r) => events.push(`resize:${r.width}x${r.height}`),
              navigate: (p) => events.push(`nav:${p.target}`),
              serializeState: () => ({ ok: true }),
              destroy: () => events.push('destroy:keepalive'),
            };
          },
        },
        {
          id: 'alpha.ephemeral',
          title: 'Ephemeral',
          defaultPlacement: 'primary',
          keepAlive: false,
          mount() {
            events.push('mount:ephemeral');
            return { destroy: () => events.push('destroy:ephemeral') };
          },
        },
      ],
    });

    const host = createPaneHost({ getPane, getHostApi: () => createShellHostApi() });
    const c1 = doc.createElement('div');
    const c2 = doc.createElement('div');

    const p1 = host.mountPane('alpha.keepalive', c1, { initParams: { seed: 'a' } });
    host.resizePane(p1.instanceId, { width: 640, height: 480 });
    host.navigatePane(p1.instanceId, { target: 'page-2' });

    // Mounting sibling in same slot suspends keepAlive pane rather than destroying it
    const p2 = host.mountPane('alpha.ephemeral', c2);
    assert.equal(p1.suspended, true);
    assert.equal(p1.destroyed, false);

    // Re-activating keepAlive pane destroys ephemeral sibling and resumes keepAlive pane
    host.activatePane(p1.instanceId);
    assert.equal(p2.destroyed, true);
    assert.equal(p1.suspended, false);

    const snapshot = host.serializeLayout();
    assert.equal(snapshot.length, 1);
    assert.deepEqual(snapshot[0].state, { ok: true });

    host.destroyAll();
    assert.equal(p1.destroyed, true);
    assert.deepEqual(events, [
      'mount:keepalive:a',
      'resize:640x480',
      'nav:page-2',
      'mount:ephemeral',
      'suspend:keepalive',
      'destroy:ephemeral',
      'resume:keepalive',
      'destroy:keepalive',
    ]);
  } finally {
    globalThis.document = prevDoc;
    setIsolatedModuleModeForTests(false);
    resetModuleRegistryForTests();
    ensureInstalledModulesRegistered();
  }
});

test('Presence discovery registers all 5 installed frontend modules and sanctuary messageDirectoryTab slot', () => {
  ensureInstalledModulesRegistered();
  const discoveredIds = getDiscoveredModules().map((m) => m.id).sort();
  assert.deepEqual(discoveredIds, ['browser', 'fediverse', 'messages', 'oasis', 'sanctuary']);

  const paneIds = getPanes().map((p) => p.id);
  assert.ok(paneIds.includes('browser.navigator'));
  assert.ok(paneIds.includes('fediverse.home'));
  assert.ok(paneIds.includes('messages.hub'));
  assert.ok(paneIds.includes('oasis.viewport'));
  assert.ok(paneIds.includes('sanctuary.assistant'));

  const msgTabs = getSlotItems('messageDirectoryTab');
  assert.equal(msgTabs.some((t) => t.id === 'sanctuary.programs'), true);
});

test('Isolated module mount: MessagesModule hides Programs tab when Sanctuary is not installed, and shows it once Sanctuary registers', async () => {
  const prevDoc = globalThis.document;
  const doc = new MockDocument();
  globalThis.document = doc;
  const fediManifest = getDiscoveredModules().find((m) => m.id === 'fediverse');
  const messagesManifest = getDiscoveredModules().find((m) => m.id === 'messages');
  const sanctuaryManifest = getDiscoveredModules().find((m) => m.id === 'sanctuary');
  assert.ok(fediManifest && messagesManifest && sanctuaryManifest);

  setIsolatedModuleModeForTests(true);
  try {
    // 1. Mount Messages + Fediverse without Sanctuary
    await registerModule(fediManifest);
    await registerModule(messagesManifest);
    const mockHost = createMockHostApi();
    const paneHost = createPaneHost({ getPane, getHostApi: () => mockHost });
    const hostEl1 = doc.createElement('div');
    const rec1 = paneHost.mountPane('messages.hub', hostEl1, { hostApi: mockHost });
    const progBtnAlone = hostEl1.querySelector('[data-messages-tab="programs"]');
    assert.ok(progBtnAlone, 'Programs tab button exists in DOM');
    assert.equal(progBtnAlone.hidden, true, 'Programs tab must stay hidden when Sanctuary is not installed');
    paneHost.destroyPane(rec1.instanceId);

    // 2. Register Sanctuary alongside Messages -> messageDirectoryTab slot activates Programs tab
    await registerModule(sanctuaryManifest);
    const hostEl2 = doc.createElement('div');
    const rec2 = paneHost.mountPane('messages.hub', hostEl2, { hostApi: mockHost });
    const progBtnWithSanctuary = hostEl2.querySelector('[data-messages-tab="programs"]');
    assert.equal(progBtnWithSanctuary.hidden, false, 'Programs tab must appear when Sanctuary registers messageDirectoryTab');
    paneHost.destroyAll();
  } finally {
    globalThis.document = prevDoc;
    setIsolatedModuleModeForTests(false);
    resetModuleRegistryForTests();
    ensureInstalledModulesRegistered();
  }
});
