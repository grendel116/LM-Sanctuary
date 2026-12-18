import test from 'node:test';
import assert from 'node:assert/strict';

import { installMockDom } from '#mocks/mockDom.js';
import {
  dispatchIntent,
  getModule,
  getPane,
  getService,
  hasCapability,
  registerModule,
  resetModuleRegistryForTests,
} from '#shell/kernel/moduleRegistry.js';
import { connectionStore, onSanctuaryEvent, resetConnectionStoreForTests } from '#shell/state/connectionStore.js';
import { moduleManifest as messagesModule } from '#messages/module.js';
import { bindMessagesModuleHost } from '#messages/queries/mailClient.js';
import { mountMessagesHubScreen } from '#messages/app/messagesHub.js';
import { mountIdentityAndEmailSection } from '#messages/components/EmailOnboardingCard.js';
import { mountActivityScreen } from '#fediverse/app/activity.js';
import {
  activityStore,
  refreshActivityNotifications,
  resetActivityStoreForTests,
} from '#fediverse/state/activityStore.js';
import { resetAuthStoreForTests } from '#fediverse/state/authStore.js';
import { resetMemoryStorageForTests } from '#shell/storage/kvStorage.js';

test('MessagesModule registers in moduleRegistry, renders threaded Email hub, and routes Activity mail alerts into MessagesModule', async () => {
  const dom = installMockDom();
  resetModuleRegistryForTests();
  resetMemoryStorageForTests();
  resetAuthStoreForTests();
  resetActivityStoreForTests();
  resetConnectionStoreForTests();
  connectionStore.set({ mode: 'online', nodeUrl: 'http://127.0.0.1:5000' });

  const requests = [];
  const routedThreads = [];
  const offOpen = onSanctuaryEvent('sanctuary:open-messages-thread', (ev) => routedThreads.push(ev?.detail || ev));

  try {
    registerModule(messagesModule);
    assert.ok(getModule('messages'));
    assert.ok(getPane('messages.hub'));
    assert.equal(hasCapability('messages.hub'), true);
    assert.equal(hasCapability('messages.email'), true);
    assert.equal(hasCapability('identity.anchor'), true);
    assert.ok(getService('messages.ui'));
    assert.ok(getService('messages.mail'));

    const sampleThread = {
      threadId: 'thr_welcome_1',
      folder: 'INBOX',
      subject: 'Welcome to Self-Hosted Mail',
      participants: [{ name: 'Alice', email: 'alice@example.org' }],
      snippet: 'Your mailbox is live!',
      unreadCount: 1,
      messageCount: 1,
      hasAttachments: true,
      latestDate: '2026-12-18T12:00:00Z',
      latestTimestampMs: Date.parse('2026-12-18T12:00:00Z'),
      latestUid: '42',
      from: { name: 'Alice', email: 'alice@example.org' },
      messages: [
        {
          uid: '42',
          folder: 'INBOX',
          messageId: '<m42@example.org>',
          subject: 'Welcome to Self-Hosted Mail',
          from: { name: 'Alice', email: 'alice@example.org' },
          to: [{ name: 'Davy', email: 'davy@sanctuary.social' }],
          date: '2026-12-18T12:00:00Z',
          read: false,
          textBody: 'Your mailbox is live!',
          htmlBody: '<p>Your mailbox is <strong>live</strong>!</p>',
          attachments: [{ partId: '2', filename: 'guide.pdf', contentType: 'application/pdf', size: 4096 }],
        },
      ],
    };

    bindMessagesModuleHost({
      transport: {
        nodeUrlFor: (p) => `http://127.0.0.1:5000${p}`,
        request: async (path, opts = {}) => {
          requests.push({ path, opts });
          if (path.startsWith('/api/messages/email/threads')) {
            return {
              connected: true,
              email: 'davy@sanctuary.social',
              folder: 'INBOX',
              threads: [sampleThread],
              unreadTotal: 1,
              syncedAt: Date.now(),
            };
          }
          if (path.startsWith('/api/messages/email/messages/42') && opts.method === 'PATCH') {
            return { ok: true, uid: '42', read: true };
          }
          if (path.startsWith('/api/messages/alerts')) {
            return {
              connected: true,
              email: 'davy@sanctuary.social',
              alerts: [
                {
                  id: 'email:alert:thr_welcome_1',
                  protocol: 'email',
                  kind: 'email',
                  threadId: 'thr_welcome_1',
                  folder: 'INBOX',
                  subject: 'Welcome to Self-Hosted Mail',
                  snippet: 'Your mailbox is live!',
                  unreadCount: 1,
                  date: '2026-12-18T12:00:00Z',
                  timestampMs: Date.parse('2026-12-18T12:00:00Z'),
                  from: { name: 'Alice', email: 'alice@example.org' },
                },
              ],
            };
          }
          if (path === '/api/messages/identity') {
            return {
              anchored: true,
              email: 'davy@sanctuary.social',
              linkedAccounts: {
                fediverse: [{ id: 'fediverse:davy', handle: 'davy@fosstodon.org' }],
                matrix: [{ id: 'matrix:davy', handle: '@davy:inference.coop' }],
              },
            };
          }
          if (path === '/api/messages/email/provision' && opts.method === 'POST') {
            return {
              provisioned: true,
              account: { id: 'email:davy@sanctuary.social', email: 'davy@sanctuary.social' },
              identity: {
                anchored: true,
                email: 'davy@sanctuary.social',
                linkedAccounts: { fediverse: [], matrix: [] },
              },
            };
          }
          return {};
        },
      },
    });

    // 1. Mount MessagesModule Hub and open threaded Email reader (no separate top protocol pill bar)
    const hubHost = dom.document.createElement('div');
    dom.document.body.appendChild(hubHost);
    const hubHandle = mountMessagesHubScreen(hubHost);
    await new Promise((r) => setTimeout(r, 30));

    assert.equal(hubHost.querySelector('.messages-filter-pill'), null, 'No separate protocol tab pills on top');
    const threadRow = hubHost.querySelector('.email-thread-row[data-thread-id="thr_welcome_1"]');
    assert.ok(threadRow, 'Expected Email thread row to render');

    threadRow.click();
    await new Promise((r) => setTimeout(r, 30));
    assert.ok(hubHost.querySelector('.messages-email-reader'), 'Clicking thread must open threaded Email reader');
    assert.ok(hubHost.textContent.includes('Welcome to Self-Hosted Mail'));
    assert.ok(hubHost.textContent.includes('guide.pdf'));
    assert.ok(
      requests.some((r) => r.path === '/api/messages/email/messages/42' && r.opts.method === 'PATCH' && r.opts.json?.read === true),
      'Opening an unread Email thread must mark it read via PATCH'
    );
    hubHandle.destroy();

    // 2. Mount clean Email onboarding form (no Anchored / Primary Home Identity card clutter)
    const onboardHost = dom.document.createElement('div');
    dom.document.body.appendChild(onboardHost);
    const onboardHandle = mountIdentityAndEmailSection(onboardHost);
    await new Promise((r) => setTimeout(r, 30));
    assert.equal(onboardHost.textContent.includes('Anchored'), false);
    assert.equal(onboardHost.textContent.includes('Primary Home Identity'), false);
    assert.equal(onboardHost.querySelector('#mail-imap-email')?.value, 'davy@sanctuary.social');
    onboardHandle.destroy();

    // 3. Activity passive mail alert links directly into MessagesModule via messages.openThread intent
    await refreshActivityNotifications({ limit: 20, background: true });
    assert.equal(activityStore.get().items.length, 1);
    const actHost = dom.document.createElement('div');
    dom.document.body.appendChild(actHost);
    const actHandle = mountActivityScreen(actHost);
    await new Promise((r) => setTimeout(r, 30));
    assert.ok(actHost.textContent.includes('Mail (1)'));
    const snippetBtn = actHost.querySelector('.activity-snippet');
    assert.ok(snippetBtn);
    snippetBtn.click();
    await new Promise((r) => setTimeout(r, 20));
    assert.equal(routedThreads.length, 1);
    assert.equal(routedThreads[0].protocol, 'email');
    assert.equal(routedThreads[0].threadId, 'thr_welcome_1');

    // Direct intent dispatch works identically
    const intentRes = await dispatchIntent('messages.openThread', { protocol: 'email', threadId: 'thr_welcome_1', folder: 'INBOX' });
    assert.equal(intentRes.handled, true);
    actHandle.destroy();
  } finally {
    offOpen();
    bindMessagesModuleHost(null);
    resetConnectionStoreForTests();
    resetModuleRegistryForTests();
    resetActivityStoreForTests();
    resetAuthStoreForTests();
    resetMemoryStorageForTests();
    dom.restore();
  }
});
