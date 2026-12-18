/**
 * MessagesModule Unified Communication Hub:
 * - Email (Self-hosted Stalwart / IMAP + SMTP threaded conversations & folders)
 * - DMs/Rooms (Matrix via registered fediverse.ui service)
 * - Message threads (ActivityPub DMs via registered fediverse.ui service)
 * - Programs slot (injected by sanctuary via moduleRegistry)
 */

import {
  fetchEmailThread,
  fetchEmailThreads,
  getEmailAttachmentDownloadUrl,
  updateEmailMessageFlags,
} from '#messages/queries/mailClient.js';
import { openEmailComposerModal } from '#messages/components/EmailComposerModal.js';
import { renderSanitizedHtml } from '#shell/core/sanitizeHtml.js';
import { getService } from '#shell/kernel/moduleRegistry.js';
import { onSanctuaryEvent } from '#shell/state/connectionStore.js';

const EMAIL_FOLDERS = Object.freeze(['INBOX', 'Sent', 'Drafts', 'Archive', 'Trash']);

function formatShortDate(iso) {
  if (!iso) return '';
  const ts = Date.parse(iso);
  if (!Number.isFinite(ts)) return '';
  try {
    const d = new Date(ts);
    const now = new Date();
    if (d.toDateString() === now.toDateString()) {
      return d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
    }
    return d.toLocaleDateString([], { month: 'short', day: 'numeric' });
  } catch {
    return '';
  }
}

export function mountMessagesHubScreen(containerEl, params = {}) {
  const doc = containerEl?.ownerDocument || globalThis.document;
  if (!doc || !containerEl) return { destroy() {} };

  let destroyed = false;
  let activeFolder = EMAIL_FOLDERS.includes(params.initialFolder) ? params.initialFolder : 'INBOX';
  let activeEmailThread = null;
  let emailState = {
    connected: false,
    email: '',
    threads: [],
    unreadTotal: 0,
    loading: false,
    error: '',
    syncedAt: 0,
  };
  let subDirectHandle = null;
  let activeTopTab = params.initialTab === 'programs' ? 'programs' : 'direct';

  const root = doc.createElement('div');
  root.className = 'messages-hub-root';

  const emailHost = doc.createElement('div');
  emailHost.className = 'messages-email-host';

  const directHost = doc.createElement('div');
  directHost.className = 'messages-direct-host';

  root.append(emailHost, directHost);
  containerEl.replaceChildren(root);

  function renderEmailThreadReader(thread) {
    emailHost.replaceChildren();

    const wrap = doc.createElement('div');
    wrap.className = 'messages-email-reader';
    wrap.style.padding = '12px 14px';
    wrap.style.display = 'flex';
    wrap.style.flexDirection = 'column';
    wrap.style.gap = '12px';

    const topRow = doc.createElement('div');
    topRow.style.display = 'flex';
    topRow.style.alignItems = 'center';
    topRow.style.justifyContent = 'space-between';
    topRow.style.gap = '8px';

    const backBtn = doc.createElement('button');
    backBtn.type = 'button';
    backBtn.className = 'btn-sleek-pill';
    backBtn.textContent = '← Back';
    backBtn.addEventListener('click', () => {
      activeEmailThread = null;
      renderEmailArea();
    });

    const latestMsg = (thread.messages || []).at(-1) || {};
    const actionBar = doc.createElement('div');
    actionBar.style.display = 'flex';
    actionBar.style.gap = '6px';
    actionBar.style.flexWrap = 'wrap';

    const replyBtn = doc.createElement('button');
    replyBtn.type = 'button';
    replyBtn.className = 'btn-sleek-pill';
    replyBtn.textContent = 'Reply';
    replyBtn.addEventListener('click', () => {
      const senderEmail = latestMsg.from?.email || '';
      const subj = String(thread.subject || '').startsWith('Re:') ? thread.subject : `Re: ${thread.subject || ''}`;
      const refs = [...new Set([...(latestMsg.references || []), latestMsg.messageId].filter(Boolean))];
      openEmailComposerModal({
        title: 'Reply',
        to: senderEmail ? [senderEmail] : [],
        subject: subj,
        inReplyTo: latestMsg.messageId || '',
        references: refs,
        onSent: () => void loadEmailThreads({ sync: true }),
      });
    });

    const replyAllBtn = doc.createElement('button');
    replyAllBtn.type = 'button';
    replyAllBtn.className = 'btn-sleek-pill';
    replyAllBtn.textContent = 'Reply All';
    replyAllBtn.addEventListener('click', () => {
      const own = String(emailState.email || '').toLowerCase();
      const allTo = [latestMsg.from?.email, ...(latestMsg.to || []).map((p) => p.email)]
        .filter((e) => e && e.toLowerCase() !== own);
      const allCc = (latestMsg.cc || []).map((p) => p.email).filter((e) => e && e.toLowerCase() !== own);
      const subj = String(thread.subject || '').startsWith('Re:') ? thread.subject : `Re: ${thread.subject || ''}`;
      const refs = [...new Set([...(latestMsg.references || []), latestMsg.messageId].filter(Boolean))];
      openEmailComposerModal({
        title: 'Reply All',
        to: [...new Set(allTo)],
        cc: [...new Set(allCc)],
        subject: subj,
        inReplyTo: latestMsg.messageId || '',
        references: refs,
        onSent: () => void loadEmailThreads({ sync: true }),
      });
    });

    const fwdBtn = doc.createElement('button');
    fwdBtn.type = 'button';
    fwdBtn.className = 'btn-sleek-pill';
    fwdBtn.textContent = 'Forward';
    fwdBtn.addEventListener('click', () => {
      const subj = String(thread.subject || '').startsWith('Fwd:') ? thread.subject : `Fwd: ${thread.subject || ''}`;
      const quoted = `\n\n---------- Forwarded message ----------\nFrom: ${latestMsg.from?.name || ''} <${latestMsg.from?.email || ''}>\nSubject: ${thread.subject || ''}\n\n${latestMsg.textBody || ''}`;
      openEmailComposerModal({
        title: 'Forward Email',
        subject: subj,
        bodyText: quoted,
        onSent: () => void loadEmailThreads({ sync: true }),
      });
    });

    const unreadBtn = doc.createElement('button');
    unreadBtn.type = 'button';
    unreadBtn.className = 'btn-sleek-pill';
    unreadBtn.textContent = latestMsg.read ? 'Mark Unread' : 'Mark Read';
    unreadBtn.addEventListener('click', async () => {
      if (!latestMsg.uid) return;
      await updateEmailMessageFlags(latestMsg.uid, {
        folder: thread.folder || activeFolder,
        read: !latestMsg.read,
      }).catch(() => {});
      latestMsg.read = !latestMsg.read;
      void loadEmailThreads({ sync: false });
      renderEmailThreadReader(thread);
    });

    const archiveBtn = doc.createElement('button');
    archiveBtn.type = 'button';
    archiveBtn.className = 'btn-sleek-pill';
    archiveBtn.textContent = 'Archive';
    archiveBtn.addEventListener('click', async () => {
      if (!latestMsg.uid) return;
      await updateEmailMessageFlags(latestMsg.uid, {
        folder: thread.folder || activeFolder,
        action: 'archive',
      }).catch(() => {});
      activeEmailThread = null;
      await loadEmailThreads({ sync: false });
    });

    const delBtn = doc.createElement('button');
    delBtn.type = 'button';
    delBtn.className = 'btn-sleek-pill';
    delBtn.textContent = 'Delete';
    delBtn.addEventListener('click', async () => {
      if (!latestMsg.uid) return;
      await updateEmailMessageFlags(latestMsg.uid, {
        folder: thread.folder || activeFolder,
        action: 'delete',
      }).catch(() => {});
      activeEmailThread = null;
      await loadEmailThreads({ sync: false });
    });

    actionBar.append(replyBtn, replyAllBtn, fwdBtn, unreadBtn, archiveBtn, delBtn);
    topRow.append(backBtn, actionBar);

    const subjEl = doc.createElement('h3');
    subjEl.style.margin = '4px 0';
    subjEl.textContent = thread.subject || '(No subject)';
    wrap.append(topRow, subjEl);

    for (const msg of thread.messages || []) {
      const card = doc.createElement('article');
      card.className = 'form-card-container email-message-card';
      card.style.padding = '12px';

      const head = doc.createElement('div');
      head.style.display = 'flex';
      head.style.justifyContent = 'space-between';
      head.style.gap = '8px';
      head.style.marginBottom = '8px';

      const fromEl = doc.createElement('strong');
      fromEl.textContent = msg.from?.name && msg.from?.email
        ? `${msg.from.name} <${msg.from.email}>`
        : (msg.from?.email || msg.from?.name || 'Unknown');
      const dateEl = doc.createElement('span');
      dateEl.className = 'classic-card-subtext';
      dateEl.textContent = formatShortDate(msg.date);
      head.append(fromEl, dateEl);

      const body = doc.createElement('div');
      body.className = 'email-message-body';
      if (msg.htmlBody) {
        renderSanitizedHtml(body, msg.htmlBody);
      } else {
        body.style.whiteSpace = 'pre-wrap';
        body.textContent = msg.textBody || '';
      }

      card.append(head, body);

      if (Array.isArray(msg.attachments) && msg.attachments.length > 0) {
        const attWrap = doc.createElement('div');
        attWrap.className = 'moderation-filter-chips';
        attWrap.style.marginTop = '8px';
        for (const att of msg.attachments) {
          const link = doc.createElement('a');
          link.className = 'moderation-filter-chip';
          link.href = getEmailAttachmentDownloadUrl(msg.uid, att.partId, msg.folder || activeFolder);
          link.target = '_blank';
          link.rel = 'noopener noreferrer';
          link.textContent = `${att.filename} (${Math.max(1, Math.round((att.size || 0) / 1024))} KB)`;
          attWrap.appendChild(link);
        }
        card.appendChild(attWrap);
      }

      wrap.appendChild(card);
    }

    emailHost.appendChild(wrap);
  }

  function renderEmailArea() {
    if (activeTopTab === 'programs' || (!emailState.connected && !activeEmailThread)) {
      emailHost.hidden = true;
      emailHost.replaceChildren();
      directHost.hidden = false;
      return;
    }

    emailHost.hidden = false;
    if (activeEmailThread) {
      directHost.hidden = true;
      renderEmailThreadReader(activeEmailThread);
      return;
    }

    directHost.hidden = false;
    emailHost.replaceChildren();
    const wrap = doc.createElement('div');
    wrap.style.padding = '10px 14px';

    const headerRow = doc.createElement('div');
    headerRow.style.display = 'flex';
    headerRow.style.alignItems = 'center';
    headerRow.style.justifyContent = 'space-between';
    headerRow.style.gap = '8px';
    headerRow.style.marginBottom = '8px';
    headerRow.style.flexWrap = 'wrap';

    const folderSelect = doc.createElement('select');
    folderSelect.className = 'onboarding-input glass-select';
    folderSelect.setAttribute('aria-label', 'Email folder');
    folderSelect.style.width = 'auto';
    folderSelect.style.minWidth = '110px';
    for (const f of EMAIL_FOLDERS) {
      const opt = doc.createElement('option');
      opt.value = f;
      opt.textContent = f;
      opt.selected = activeFolder === f;
      folderSelect.appendChild(opt);
    }
    folderSelect.addEventListener('change', () => {
      activeFolder = folderSelect.value;
      void loadEmailThreads({ folder: activeFolder, sync: false });
    });

    const mailActions = doc.createElement('div');
    mailActions.style.display = 'flex';
    mailActions.style.gap = '6px';
    const composeBtn = doc.createElement('button');
    composeBtn.type = 'button';
    composeBtn.className = 'btn-sleek-pill';
    composeBtn.textContent = '+ Email';
    composeBtn.addEventListener('click', () => {
      openEmailComposerModal({
        onSent: () => void loadEmailThreads({ sync: true }),
        onDraftSaved: () => void loadEmailThreads({ folder: 'Drafts', sync: true }),
      });
    });
    const syncBtn = doc.createElement('button');
    syncBtn.type = 'button';
    syncBtn.className = 'btn-sleek-pill';
    syncBtn.textContent = emailState.loading ? 'Syncing…' : 'Sync Mail';
    syncBtn.disabled = emailState.loading;
    syncBtn.addEventListener('click', () => void loadEmailThreads({ sync: true }));
    mailActions.append(composeBtn, syncBtn);

    headerRow.append(folderSelect, mailActions);
    wrap.appendChild(headerRow);

    if (emailState.error) {
      const errEl = doc.createElement('p');
      errEl.className = 'classic-card-subtext';
      errEl.textContent = emailState.error;
      wrap.appendChild(errEl);
    }

    const shown = emailState.threads || [];
    if (shown.length === 0) {
      const empty = doc.createElement('p');
      empty.className = 'empty-state';
      empty.textContent = emailState.loading ? 'Syncing mailbox…' : `No messages in ${activeFolder}.`;
      wrap.appendChild(empty);
    } else {
      const stack = doc.createElement('div');
      stack.className = 'messages-email-list';
      stack.style.display = 'flex';
      stack.style.flexDirection = 'column';
      stack.style.gap = '6px';

      for (const thr of shown) {
        const row = doc.createElement('button');
        row.type = 'button';
        row.className = `convo-row email-thread-row${thr.unreadCount > 0 ? ' is-unread' : ''}`;
        row.dataset.threadId = thr.threadId;
        row.style.width = '100%';
        row.style.textAlign = 'left';
        row.style.display = 'flex';
        row.style.flexDirection = 'column';
        row.style.gap = '2px';
        row.style.padding = '10px 12px';

        const top = doc.createElement('div');
        top.style.display = 'flex';
        top.style.justifyContent = 'space-between';
        top.style.gap = '8px';
        const senderEl = doc.createElement('strong');
        senderEl.textContent = `${thr.from?.name || thr.from?.email || 'Sender'}${thr.messageCount > 1 ? ` (${thr.messageCount})` : ''}`;
        const metaRight = doc.createElement('span');
        metaRight.className = 'classic-card-subtext';
        metaRight.textContent = `${thr.unreadCount > 0 ? '● ' : ''}Email · ${formatShortDate(thr.latestDate)}`;
        top.append(senderEl, metaRight);

        const subjEl = doc.createElement('div');
        subjEl.style.fontWeight = thr.unreadCount > 0 ? '600' : '500';
        subjEl.textContent = thr.subject || '(No subject)';

        const snipEl = doc.createElement('div');
        snipEl.className = 'classic-card-subtext';
        snipEl.textContent = thr.snippet || '';

        row.append(top, subjEl, snipEl);
        row.addEventListener('click', () => void openEmailThread({ threadId: thr.threadId, folder: thr.folder || activeFolder }));
        stack.appendChild(row);
      }
      wrap.appendChild(stack);
    }

    emailHost.appendChild(wrap);
  }

  function renderLayout() {
    if (destroyed) return;
    renderEmailArea();
  }

  async function loadEmailThreads({ folder = activeFolder, sync = false } = {}) {
    if (destroyed) return;
    emailState.loading = true;
    emailState.error = '';
    renderEmailArea();
    try {
      const res = await fetchEmailThreads({ folder, sync });
      if (destroyed) return;
      emailState = {
        connected: Boolean(res?.connected),
        email: res?.email || '',
        threads: Array.isArray(res?.threads) ? res.threads : [],
        unreadTotal: Number(res?.unreadTotal || 0),
        loading: false,
        error: res?.warning || '',
        syncedAt: Number(res?.syncedAt || Date.now()),
      };
    } catch (err) {
      if (destroyed) return;
      emailState.loading = false;
      emailState.error = err?.message || '';
    }
    renderLayout();
  }

  async function openEmailThread({ threadId, folder = activeFolder } = {}) {
    if (!threadId || destroyed) return;
    activeTopTab = 'direct';
    activeFolder = EMAIL_FOLDERS.includes(folder) ? folder : activeFolder;
    let found = (emailState.threads || []).find((t) => t.threadId === threadId) || null;
    if (!found) {
      const res = await fetchEmailThread(threadId, { folder: activeFolder }).catch(() => null);
      found = res?.thread || null;
    }
    if (destroyed) return;
    activeEmailThread = found;
    renderLayout();

    // Mark latest unread message as read automatically when opening thread
    const unreadMsgs = (found?.messages || []).filter((m) => !m.read && m.uid);
    for (const m of unreadMsgs) {
      void updateEmailMessageFlags(m.uid, { folder: activeFolder, read: true })
        .then(() => {
          m.read = true;
          if (found) found.unreadCount = Math.max(0, (found.unreadCount || 1) - 1);
        })
        .catch(() => {});
    }
  }

  // Mount Matrix + ActivityPub DMs + Programs slot via registered fediverse.ui service (zero peer imports)
  const fediUi = getService('fediverse.ui', null);
  if (typeof fediUi?.mountMessagesScreen === 'function') {
    subDirectHandle = fediUi.mountMessagesScreen(directHost, {
      ...params,
      onTabChange: (tab) => {
        activeTopTab = tab;
        renderLayout();
      },
    });
  }

  const offIdentity = onSanctuaryEvent('sanctuary:identity-updated', () => {
    void loadEmailThreads({ sync: true });
  });

  renderLayout();
  void loadEmailThreads({ sync: false });

  if (params.initialProtocol === 'email' && params.initialThreadId) {
    void openEmailThread({ threadId: params.initialThreadId, folder: activeFolder });
  }

  return {
    destroy() {
      destroyed = true;
      offIdentity();
      subDirectHandle?.destroy?.();
      containerEl.replaceChildren();
    },
    setTab(tab) {
      activeTopTab = tab === 'programs' ? 'programs' : 'direct';
      subDirectHandle?.setTab?.(tab);
      renderLayout();
    },
    openEmailThread,
    openDirectRecipient(target) {
      activeTopTab = 'direct';
      activeEmailThread = null;
      if (target?.protocol === 'email' && target?.email) {
        openEmailComposerModal({ to: [target.email] });
        return;
      }
      renderLayout();
      return subDirectHandle?.openDirectRecipient?.(target);
    },
  };
}
