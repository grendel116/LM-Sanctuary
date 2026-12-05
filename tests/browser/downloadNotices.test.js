/* SPDX-License-Identifier: AGPL-3.0-or-later */
import test from 'node:test';
import assert from 'node:assert/strict';

import {
  applyDownloadEvent,
  formatDownloadBytes,
  isFinishedDownloadState,
} from '../../packages/browser/web/core/downloadNotices.js';

function eventsToNotices(events) {
  const notices = new Map();
  for (const evt of events) applyDownloadEvent(evt, notices);
  return notices;
}

test('download-started creates a progress notice', () => {
  const notices = eventsToNotices([
    { type: 'download-started', key: '/tmp/file.zip', filename: 'file.zip', url: 'https://x/y.zip', pct: 0 },
  ]);
  assert.equal(notices.size, 1);
  const n = notices.get('/tmp/file.zip');
  assert.equal(n.state, 'progress');
  assert.equal(n.filename, 'file.zip');
  assert.equal(n.pct, 0);
});

test('download-updated merges pct and bytes into existing notice', () => {
  const notices = eventsToNotices([
    { type: 'download-started', key: 'k', filename: 'f.bin' },
    { type: 'download-updated', key: 'k', pct: 42, currentBytes: 4200, totalBytes: 10000, state: 'progress' },
  ]);
  const n = notices.get('k');
  assert.equal(n.pct, 42);
  assert.equal(n.currentBytes, 4200);
  assert.equal(n.totalBytes, 10000);
  assert.equal(n.filename, 'f.bin');
});

test('transitions to done / failed / canceled are terminal states', () => {
  assert.ok(isFinishedDownloadState('done'));
  assert.ok(isFinishedDownloadState('failed'));
  assert.ok(isFinishedDownloadState('canceled'));
  assert.ok(!isFinishedDownloadState('progress'));

  for (const state of ['done', 'failed', 'canceled']) {
    const notices = eventsToNotices([
      { type: 'download-started', key: 'k', filename: 'f.bin' },
      { type: 'download-updated', key: 'k', state, pct: state === 'done' ? undefined : 10 },
    ]);
    assert.equal(notices.get('k').state, state);
    if (state === 'done') assert.equal(notices.get('k').pct, 100);
  }
});

test('pct is clamped and unknown events are ignored', () => {
  const notices = eventsToNotices([
    { type: 'download-started', key: 'k', filename: 'f' },
    { type: 'download-updated', key: 'k', pct: 187 },
    { type: 'location-change', tabId: 't', url: 'https://x' },
    { type: 'download-started' },
  ]);
  assert.equal(notices.get('k').pct, 100);
  assert.equal(notices.size, 1);
});

test('at most five notices tracked, oldest evicted', () => {
  const notices = eventsToNotices(
    Array.from({ length: 8 }, (_, i) => ({ type: 'download-started', key: `k${i}`, filename: `f${i}` }))
  );
  assert.equal(notices.size, 5);
  assert.ok(!notices.has('k0'));
  assert.ok(notices.has('k7'));
});

test('formatDownloadBytes formats human units', () => {
  assert.equal(formatDownloadBytes(512), '512 B');
  assert.equal(formatDownloadBytes(1024), '1.0 KB');
  assert.equal(formatDownloadBytes(1536 * 1024), '1.5 MB');
  assert.equal(formatDownloadBytes(null), '');
});

test('SanctuaryWindowHost registers 1-arg Downloads.sys.mjs view and emits download-started/updated', async () => {
  let registeredView = null;
  const emitted = [];
  const prevCu = globalThis.ChromeUtils;
  const prevServices = globalThis.Services;
  globalThis.ChromeUtils = {
    defineESModuleGetters(target) {
      target.Downloads = {
        PUBLIC: 0,
        PRIVATE: 1,
        async getList() {
          return {
            addView(view) {
              registeredView = view;
            },
            removeView(view) {
              if (registeredView === view) registeredView = null;
            },
          };
        },
      };
      target.PrivateBrowsingUtils = { isWindowPrivate: () => false };
    },
  };
  globalThis.Services = {
    obs: { addObserver() {}, removeObserver() {} },
    wm: { getEnumerator: () => ({ hasMoreElements: () => false }) },
  };
  try {
    const { SanctuaryWindowHost } = await import(
      '../../packages/browser/gecko/chrome/browser/components/sanctuary/SanctuaryWindowHost.sys.mjs'
    );
    const mkEl = () => ({ style: {}, classList: { add() {}, remove() {} }, setAttribute() {}, addEventListener() {}, append() {} });
    const fakeDoc = {
      addEventListener() {},
      removeEventListener() {},
      getElementById: () => null,
      querySelector: () => null,
      querySelectorAll: () => [],
      createElement: mkEl,
      createElementNS: mkEl,
      head: { append() {}, appendChild() {} },
      documentElement: { setAttribute() {}, removeAttribute() {}, appendChild() {} },
    };
    const fakeWin = {
      document: fakeDoc,
      addEventListener() {},
      removeEventListener() {},
      gBrowser: {
        tabs: [{ linkedBrowser: { currentURI: { spec: 'http://127.0.0.1:5000/' } } }],
        selectedTab: null,
        addTabsProgressListener() {},
        addEventListener() {},
        tabContainer: { addEventListener() {} },
      },
    };
    fakeWin.gBrowser.selectedTab = fakeWin.gBrowser.tabs[0];
    const mockParentActor = {
      browsingContext: { top: { embedderElement: fakeWin.gBrowser.tabs[0].linkedBrowser } },
      sendAsyncMessage: (_name, payload) => emitted.push(payload),
    };
    SanctuaryWindowHost.mount(fakeWin);
    SanctuaryWindowHost.syncLayout(fakeWin, mockParentActor, { active: false, panes: [] });
    await new Promise((r) => setTimeout(r, 15));
    assert.ok(registeredView, 'Downloads view should be registered');
    const dl = {
      target: { path: 'C:\\Users\\Davy\\Downloads\\archive.zip' },
      source: { url: 'https://example.com/archive.zip' },
      hasProgress: true,
      currentBytes: 512,
      totalBytes: 1024,
      succeeded: false,
      error: null,
      canceled: false,
    };
    registeredView.onDownloadAdded(dl);
    dl.currentBytes = 1024;
    dl.succeeded = true;
    registeredView.onDownloadChanged(dl);

    assert.equal(emitted.length, 2);
    assert.equal(emitted[0].type, 'download-started');
    assert.equal(emitted[0].filename, 'archive.zip');
    assert.equal(emitted[0].state, 'progress');
    assert.equal(emitted[1].type, 'download-updated');
    assert.equal(emitted[1].state, 'done');
    assert.equal(emitted[1].pct, 100);
  } finally {
    globalThis.ChromeUtils = prevCu;
    globalThis.Services = prevServices;
  }
});
