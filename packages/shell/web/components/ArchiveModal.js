import { createClassicModalDialog } from '#shell/components/SanctuaryDialog.js';
import { getEntry, isVaultLockedError, saveEntry } from '#shell/queries/archiveClient.js';
import { fetchWrapper } from '#shell/queries/fetch/fetchWrapper.js';
import { mountArchiveInspector } from '#shell/components/ArchiveInspector.js';
import { createArchiveIconSpan } from '#shell/constants/archiveIcons.js';
import { mountArchiveEntrySurface } from '#shell/app/archive.js';
import { onSanctuaryEvent } from '#shell/state/connectionStore.js';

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
 * Create a unified Sanctuary Classic Modal for any ArchiveEntry (from Chat, Browser, Fediverse, Oasis, Programs).
 * @param {object} [opts]
 * @param {string} [opts.entryId]
 * @param {string} [opts.kind]
 * @param {'page' | 'details'} [opts.initialTab]
 * @param {string} [opts.titleInputId]
 * @param {(entry: object) => void} [opts.onSaved]
 * @param {(newTitle: string, currentEntry: object) => Promise<string | null>} [opts.onRenameTitle]
 */
export function createArchiveEntryModal({
  entryId,
  kind = 'article',
  initialTab = 'page',
  titleInputId = '',
  onSaved,
  onDeleted,
  onRenameTitle,
} = {}) {
  const doc = globalThis.document;
  let activeTab = initialTab === 'details' ? 'details' : 'page';
  let vaultLocked = false;
  let loadFailed = false;
  let loadErrorMsg = '';
  let closed = false;
  let activeEntryId = entryId;
  let originalTitle = '';
  let entry = null;
  let backlinks = [];
  let editor = null;
  let inspector = null;
  let offVaultChanged = null;

  const modal = createClassicModalDialog({
    id: 'archive-entry-modal',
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
  heading.className = 'classic-modal-title archive-modal-title-row';

  const titleInput = doc.createElement('input');
  titleInput.type = 'text';
  if (titleInputId) titleInput.id = titleInputId;
  titleInput.className = 'archive-inline-title';
  titleInput.value = 'Archive Entry';
  titleInput.setAttribute('aria-label', 'Entry title');

  heading.append(
    createArchiveIconSpan(doc, kind, { size: 20, stroke: 'var(--primary-accent)', strokeWidth: 2.1 }),
    titleInput
  );

  const descEl = doc.createElement('p');
  descEl.className = 'classic-modal-desc';
  descEl.textContent = KIND_LABELS[kind] || 'Archive Entry';

  const scrollBody = doc.createElement('div');
  scrollBody.className = 'classic-modal-scroll-body archive-modal-body';

  modal.card.append(heading, descEl, scrollBody);

  async function persist(next) {
    if (vaultLocked || !next?.id) return;
    if (
      loadFailed &&
      (!Array.isArray(next.blocks) || next.blocks.length === 0) &&
      (!next.payload || Object.keys(next.payload).length === 0)
    ) {
      return;
    }
    entry = next;
    try {
      const saved = await saveEntry(next.id, next);
      loadFailed = false;
      loadErrorMsg = '';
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
      lockTitle.textContent = 'Archive is locked';
      heading.replaceChildren(
        createArchiveIconSpan(doc, 'lock', { size: 20, stroke: 'var(--primary-accent)', strokeWidth: 2.1 }),
        lockTitle
      );
      descEl.textContent = 'Unlock your Sanctuary vault to view or edit this entry.';
      return;
    }
    if (!entry) return;
    titleInput.value = entry.title || entry.id;
    titleInput.disabled = vaultLocked;
    heading.replaceChildren(
      createArchiveIconSpan(doc, entry.kind || kind, { size: 20, stroke: 'var(--primary-accent)', strokeWidth: 2.1 }),
      titleInput
    );
    const kindLbl = KIND_LABELS[entry.kind] || 'Archive Entry';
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
      locked.className = 'empty-state archive-vault-locked-panel';
      const lockIcon = createArchiveIconSpan(doc, 'lock', { size: 22, stroke: 'var(--primary-accent)' });
      const lockSub = doc.createElement('p');
      lockSub.className = 'archive-locked-sub';
      lockSub.textContent = 'Unlock your Sanctuary vault to read or edit this Archive entry.';
      const unlockBtn = doc.createElement('button');
      unlockBtn.type = 'button';
      unlockBtn.className = 'edit-btn edit-save-btn archive-unlock-btn';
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

    if (loadFailed) {
      const errPanel = doc.createElement('div');
      errPanel.className = 'empty-state archive-load-error-panel';
      const errSub = doc.createElement('p');
      errSub.textContent = loadErrorMsg || 'Could not load this Archive entry from the server.';
      const retryBtn = doc.createElement('button');
      retryBtn.type = 'button';
      retryBtn.className = 'edit-btn edit-save-btn';
      retryBtn.textContent = 'Retry';
      retryBtn.addEventListener('click', () => {
        void loadEntry(true);
      });
      errPanel.append(errSub, retryBtn);
      scrollBody.appendChild(errPanel);
      return;
    }

    const surfaceHost = doc.createElement('div');
    surfaceHost.className = 'archive-modal-surface-host';
    scrollBody.appendChild(surfaceHost);

    const inspectorHost = doc.createElement('div');
    inspectorHost.className = 'archive-modal-inspector';
    scrollBody.appendChild(inspectorHost);

    const syncModalInspector = () => {
      inspector?.destroy?.();
      inspector = null;
      inspectorHost.replaceChildren();
      if (entry?.kind === 'article' && activeTab === 'details') {
        inspector = mountArchiveInspector(inspectorHost, {
          entry,
          backlinks,
          readOnly: vaultLocked,
          onChange: (next) => persist(next),
          onNavigate: (targetId) => {
            modal.close();
            void openArchiveModal({ entryId: targetId, onSaved });
          },
        });
      }
    };

    editor = mountArchiveEntrySurface(surfaceHost, {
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
        void openArchiveModal({ entryId: targetId, onSaved });
      },
      onCloseModal: () => modal.close(),
      onDeletedProgram: (progId) => onDeleted?.(progId),
      onRefresh: () => loadEntry(true),
    });

    syncModalInspector();
  }

  async function loadEntry(force = false) {
    if (closed) return;
    loadFailed = false;
    loadErrorMsg = '';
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
          let recovered = null;
          if (kind === 'program_card' && activeEntryId.startsWith('archive:program_card:')) {
            const progId = activeEntryId.slice('archive:program_card:'.length).trim();
            if (progId) {
              try {
                const profile = await fetchWrapper(
                  `/api/programs/profile?program_id=${encodeURIComponent(progId)}`,
                  { responseType: 'json' }
                );
                if (
                  profile &&
                  typeof profile === 'object' &&
                  !profile.error &&
                  ('name' in profile ||
                    'description' in profile ||
                    'personality' in profile ||
                    'first_mes' in profile ||
                    'system_prompt' in profile)
                ) {
                  const imgDetails = profile?.extensions?.sanctuary?.image_details || {};
                  const blocks = [
                    { id: 'desc', kind: 'paragraph', text: String(profile.description || ''), locked: true, placeholder: 'Character description...', mentions: [], visibility: [] },
                    { id: 'scenario_h', kind: 'heading', text: 'Scenario', locked: true, editable: false, mentions: [], visibility: [] },
                    { id: 'scenario', kind: 'paragraph', text: String(profile.scenario || ''), locked: true, placeholder: 'Scenario & world context...', mentions: [], visibility: [] },
                    { id: 'greeting_h', kind: 'heading', text: 'First Message', locked: true, editable: false, mentions: [], visibility: [] },
                    { id: 'first_mes', kind: 'callout', variant: 'speech-bubble', text: String(profile.first_mes || ''), locked: true, placeholder: 'Opening greeting...', mentions: [], visibility: [] },
                    { id: 'directives_h', kind: 'heading', text: 'Response Instructions', locked: true, editable: false, mentions: [], visibility: [] },
                    { id: 'system_prompt', kind: 'paragraph', text: String(profile.system_prompt || ''), locked: true, placeholder: 'Response style & directives...', mentions: [], visibility: [] },
                  ];
                  if (profile.post_history_instructions) {
                    blocks.push({ id: 'post_history_h', kind: 'heading', text: 'Post-History Instructions', locked: true, editable: false, mentions: [], visibility: [] });
                    blocks.push({ id: 'post_history_instructions', kind: 'paragraph', text: String(profile.post_history_instructions), locked: true, mentions: [], visibility: [] });
                  }
                  recovered = {
                    id: activeEntryId,
                    kind: 'program_card',
                    domain: 'sanctuary',
                    title: String(profile.name || progId),
                    subtitle: String(profile.personality || '').slice(0, 160),
                    tags: [progId, ...(Array.isArray(profile.tags) ? profile.tags : [])],
                    properties: {},
                    visibility: [`program:${progId}`, 'gm_only'],
                    blocks,
                    payload: {
                      program_id: progId,
                      name: String(profile.name || ''),
                      description: String(profile.description || ''),
                      personality: String(profile.personality || ''),
                      scenario: String(profile.scenario || ''),
                      first_mes: String(profile.first_mes || ''),
                      system_prompt: String(profile.system_prompt || ''),
                      post_history_instructions: String(profile.post_history_instructions || ''),
                      tts_voice: String(profile.tts_voice || 'af_heart'),
                      story_mode: Boolean(profile.story_mode),
                      positive_prompt: String(imgDetails.positive || ''),
                      negative_prompt: String(imgDetails.negative || ''),
                    },
                  };
                }
              } catch {
                // Profile fallback unavailable; surface load error cleanly below.
              }
            }
          }
          if (recovered) {
            entry = recovered;
            loadFailed = false;
            originalTitle = recovered.title;
          } else {
            loadFailed = true;
            loadErrorMsg = err?.message || 'Could not load this Archive entry from the server.';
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
      }
    } else {
      entry = {
        id: `archive:${kind}:${Date.now().toString(36)}`,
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
 * Open a unified Sanctuary Classic Modal for any ArchiveEntry (from Chat, Browser, Fediverse, Oasis, Programs).
 */
export async function openArchiveModal(opts = {}) {
  const modal = createArchiveEntryModal(opts);
  await modal.ready;
  return modal;
}
