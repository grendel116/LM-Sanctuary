import { createClassicModalDialog } from '#shell/components/SanctuaryDialog.js';
import { getEntry, isVaultLockedError, saveEntry } from '#shell/queries/codexClient.js';
import { mountCodexInspector } from '#shell/components/CodexInspector.js';
import { createCodexIconSpan } from '#shell/constants/codexIcons.js';
import { mountCodexEntrySurface } from '#shell/app/codex.js';
import { onSanctuaryEvent } from '#sanctuary/state/connection.js';

const KIND_LABELS = Object.freeze({
  article: 'Article',
  bookmark: 'Bookmark',
  program_card: 'Program Card',
  journal: 'Journal',
  lore_entry: 'Lore Entry',
  quest: 'Quest',
  databank_doc: 'Data Bank Document',
  saved_post: 'Saved Post',
  social_draft: 'Social Draft',
  oasis_form: 'Oasis Form',
  oasis_script: 'Oasis Script',
  map: 'Atlas Map',
  board: 'Canvas Board',
});

/**
 * Create a unified Sanctuary Classic Modal for any CodexEntry (from Chat, Browser, Fediverse, Oasis, Programs).
 * @param {object} [opts]
 * @param {string} [opts.entryId]
 * @param {string} [opts.kind]
 * @param {'page' | 'details'} [opts.initialTab]
 * @param {string} [opts.titleInputId]
 * @param {(entry: object) => void} [opts.onSaved]
 * @param {(newTitle: string, currentEntry: object) => Promise<string | null>} [opts.onRenameTitle]
 */
export function createCodexEntryModal({
  entryId,
  kind = 'article',
  initialTab = 'page',
  titleInputId = '',
  onSaved,
  onRenameTitle,
} = {}) {
  const doc = globalThis.document;
  let activeTab = initialTab === 'details' ? 'details' : 'page';
  let vaultLocked = false;
  let closed = false;
  let activeEntryId = entryId;
  let originalTitle = '';
  let entry = null;
  let backlinks = [];
  let editor = null;
  let inspector = null;
  let offVaultChanged = null;

  const modal = createClassicModalDialog({
    id: 'codex-entry-modal',
    maxWidth: '660px',
    onClose: () => {
      closed = true;
      offVaultChanged?.();
      editor?.destroy?.();
      inspector?.destroy?.();
      modal.dialog.remove();
    },
  });

  const heading = doc.createElement('h3');
  heading.id = modal.titleId;
  heading.className = 'classic-modal-title codex-modal-title-row';

  const titleInput = doc.createElement('input');
  titleInput.type = 'text';
  if (titleInputId) titleInput.id = titleInputId;
  titleInput.className = 'codex-inline-title';
  titleInput.value = 'Codex Entry';
  titleInput.setAttribute('aria-label', 'Entry title');

  heading.append(
    createCodexIconSpan(doc, kind, { size: 20, stroke: 'var(--primary-accent)', strokeWidth: 2.1 }),
    titleInput
  );

  const descEl = doc.createElement('p');
  descEl.className = 'classic-modal-desc';
  descEl.textContent = KIND_LABELS[kind] || 'Codex Entry';

  const scrollBody = doc.createElement('div');
  scrollBody.className = 'classic-modal-scroll-body codex-modal-body';

  modal.card.append(heading, descEl, scrollBody);

  async function persist(next) {
    if (vaultLocked || !next?.id) return;
    entry = next;
    try {
      const saved = await saveEntry(next.id, next);
      if (saved?.entry) entry = saved.entry;
      onSaved?.(entry);
    } catch (err) {
      if (isVaultLockedError(err)) {
        vaultLocked = true;
        renderHeader();
        renderBody();
      }
    }
  }

  titleInput.addEventListener('change', async () => {
    if (vaultLocked || !entry) return;
    const nextTitle = titleInput.value.trim() || entry.id;
    titleInput.value = nextTitle;
    if (typeof onRenameTitle === 'function' && nextTitle !== originalTitle) {
      const nextId = await onRenameTitle(nextTitle, entry);
      if (nextId) {
        activeEntryId = nextId;
        entry = { ...entry, id: nextId, title: nextTitle };
      }
      originalTitle = nextTitle;
    }
    await persist({ ...entry, title: nextTitle });
  });

  function renderHeader() {
    if (vaultLocked) {
      const lockTitle = doc.createElement('span');
      lockTitle.textContent = 'Codex is locked';
      heading.replaceChildren(
        createCodexIconSpan(doc, 'lock', { size: 20, stroke: 'var(--primary-accent)', strokeWidth: 2.1 }),
        lockTitle
      );
      descEl.textContent = 'Unlock your Sanctuary vault to view or edit this entry.';
      return;
    }
    if (!entry) return;
    titleInput.value = entry.title || entry.id;
    titleInput.disabled = vaultLocked;
    heading.replaceChildren(
      createCodexIconSpan(doc, entry.kind || kind, { size: 20, stroke: 'var(--primary-accent)', strokeWidth: 2.1 }),
      titleInput
    );
    const kindLbl = KIND_LABELS[entry.kind] || 'Codex Entry';
    descEl.textContent = entry.subtitle ? `${kindLbl} · ${entry.subtitle}` : kindLbl;
  }

  function renderBody() {
    editor?.destroy?.();
    editor = null;
    inspector?.destroy?.();
    inspector = null;
    scrollBody.replaceChildren();

    if (vaultLocked) {
      const locked = doc.createElement('div');
      locked.className = 'empty-state codex-vault-locked-panel';
      const lockIcon = createCodexIconSpan(doc, 'lock', { size: 22, stroke: 'var(--primary-accent)' });
      const lockSub = doc.createElement('p');
      lockSub.className = 'codex-locked-sub';
      lockSub.textContent = 'Unlock your Sanctuary vault to read or edit this Codex entry.';
      const unlockBtn = doc.createElement('button');
      unlockBtn.type = 'button';
      unlockBtn.className = 'edit-btn edit-save-btn codex-unlock-btn';
      unlockBtn.textContent = 'Unlock Vault';
      unlockBtn.addEventListener('click', () => {
        if (typeof globalThis.CustomEvent === 'function') {
          globalThis.dispatchEvent?.(
            new globalThis.CustomEvent('sanctuary:request-unlock', {
              detail: { onUnlocked: () => void loadEntry(true) },
            })
          );
        }
      });
      locked.append(lockIcon, lockSub, unlockBtn);
      scrollBody.appendChild(locked);
      return;
    }

    if (!entry) return;

    const surfaceHost = doc.createElement('div');
    surfaceHost.className = 'codex-modal-surface-host';
    scrollBody.appendChild(surfaceHost);

    const inspectorHost = doc.createElement('div');
    inspectorHost.className = 'codex-modal-inspector';
    scrollBody.appendChild(inspectorHost);

    const syncModalInspector = () => {
      inspector?.destroy?.();
      inspector = null;
      inspectorHost.replaceChildren();
      if (entry?.kind === 'article' && activeTab === 'details') {
        inspector = mountCodexInspector(inspectorHost, {
          entry,
          backlinks,
          readOnly: vaultLocked,
          onChange: (next) => persist(next),
          onNavigate: (targetId) => {
            modal.close();
            void openCodexModal({ entryId: targetId, onSaved });
          },
        });
      }
    };

    editor = mountCodexEntrySurface(surfaceHost, {
      entry,
      activeTab,
      readOnly: vaultLocked,
      onTabChange: (t) => {
        activeTab = t;
        syncModalInspector();
      },
      onChange: (next) => {
        entry = next;
        renderHeader();
        void persist(next);
      },
      onNavigate: (targetId) => {
        modal.close();
        void openCodexModal({ entryId: targetId, onSaved });
      },
      onCloseModal: () => modal.close(),
      onRefresh: () => loadEntry(true),
    });

    syncModalInspector();
  }

  async function loadEntry(force = false) {
    if (closed) return;
    if (activeEntryId) {
      try {
        const res = await getEntry(activeEntryId, force ? { force: true } : {});
        vaultLocked = false;
        entry = res?.entry || res;
        backlinks = Array.isArray(res?.backlinks) ? res.backlinks : [];
        originalTitle = entry?.title || '';
      } catch (err) {
        if (isVaultLockedError(err)) {
          vaultLocked = true;
        } else {
          entry = {
            id: activeEntryId,
            kind,
            title: activeEntryId,
            tags: [],
            properties: {},
            visibility: ['private'],
            blocks: [],
            payload: {},
          };
          originalTitle = entry.title;
        }
      }
    } else {
      entry = {
        id: `codex:${kind}:${Date.now().toString(36)}`,
        kind,
        title: `New ${kind}`,
        tags: [],
        properties: {},
        visibility: ['private'],
        blocks: [],
        payload: {},
      };
      originalTitle = entry.title;
    }

    if (closed) return;
    renderHeader();
    renderBody();
  }

  offVaultChanged = onSanctuaryEvent('sanctuary:vault-changed', (ev) => {
    if (ev?.detail?.unlocked && vaultLocked) {
      void loadEntry(true);
    }
  });

  modal.open();
  const ready = loadEntry(false);

  return {
    ...modal,
    ready,
  };
}

/**
 * Open a unified Sanctuary Classic Modal for any CodexEntry (from Chat, Browser, Fediverse, Oasis, Programs).
 */
export async function openCodexModal(opts = {}) {
  const modal = createCodexEntryModal(opts);
  await modal.ready;
  return modal;
}
