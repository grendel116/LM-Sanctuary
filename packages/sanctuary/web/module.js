import { mountProgramThread } from '#sanctuary/app/programThread.js';
import { openMediaLightbox } from '#sanctuary/components/PortraitGrid.js';
import {
  openImportProgramModal,
  openPaletteModal,
  openProgramCardModal,
} from '#sanctuary/components/ProgramModals.js';
import {
  browseWorkspaceFolder,
  completeQuest,
  createSession,
  deleteProgram,
  deleteQuest,
  deleteSession,
  fetchNativeModels,
  fetchProgramJournals,
  fetchProjectSettings,
  fetchSessions,
  fetchV1Models,
  ingestDatabankText,
  loadNativeLlm,
  openModelsFolder,
  renameSession,
  resolveProgramAvatarUrl,
  saveGenerationParams,
  saveProjectSettings,
  selectNativeCheckpoint,
  selectNativeWorkflow,
  selectProgram,
  startGroupSession,
} from '#sanctuary/queries/sanctuary.js';
import {
  attachOutboxAutoFlush,
  flushOutbox,
  hydrateOutbox,
  outboxStore,
} from '#sanctuary/state/outboxModel.js';
import { sessionStore } from '#sanctuary/state/sessionModel.js';

const SANCTUARY_SVG = `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 2L2 7l10 5 10-5-10-5z"></path><path d="M2 17l10 5 10-5"></path><path d="M2 12l10 5 10-5"></path></svg>`;

export const moduleManifest = {
  id: 'sanctuary',
  title: 'Sanctuary',
  version: '2.0.0',
  iconSvg: SANCTUARY_SVG,
  capabilities: ['assistant.chat', 'assistant.programs', 'assistant.models', 'media.lightbox'],
  panes: [
    {
      id: 'sanctuary.assistant',
      navId: 'sanctuary',
      title: 'Sanctuary',
      iconSvg: SANCTUARY_SVG,
      defaultPlacement: 'dock-right',
      order: 10,
      singleton: true,
      keepAlive: true,
      mount(container, _host, params = {}) {
        const handle = mountProgramThread(container, params);
        return {
          destroy() {
            if (typeof handle === 'function') handle();
            else handle?.destroy?.();
          },
          suspend() {
            handle?.suspend?.();
          },
          resume() {
            handle?.resume?.();
          },
          resize(rect) {
            handle?.resize?.(rect);
          },
          navigate(nextParams) {
            handle?.navigate?.(nextParams);
          },
        };
      },
    },
  ],
  slots: [
    {
      slot: 'messageDirectoryTab',
      id: 'sanctuary.programs',
      tabKey: 'programs',
      label: 'Programs',
      order: 20,
      capability: 'assistant.programs',
    },
  ],
  intents: {
    'media.openLightbox': (payload = {}) => openMediaLightbox(payload.url, payload.ctx || {}),
    'sanctuary.completeQuest': (payload = {}) =>
      completeQuest(payload.questId, payload.sessionId || 'default'),
    'sanctuary.deleteQuest': (payload = {}) => deleteQuest(payload.questId),
    'sanctuary.deleteProgram': (payload = {}) => deleteProgram(payload.programId),
    'sanctuary.ingestDatabankText': (payload = {}) =>
      ingestDatabankText(payload.text, payload.title || payload.filename),
  },
  archiveRenderers: [
    {
      kinds: ['program_card', 'lore_entry', 'journal', 'quest', 'databank_doc'],
      domain: 'sanctuary',
      label: 'Programs & Lore',
      icon: 'program_card',
    },
  ],
  settingsTabs: [
    {
      id: 'engine',
      label: 'Models',
      description: 'Select local chat and image models.',
      order: 10,
    },
  ],
  services: {
    'sanctuary.queries': {
      browseWorkspaceFolder,
      completeQuest,
      deleteProgram,
      deleteQuest,
      fetchNativeModels,
      fetchProgramJournals,
      fetchProjectSettings,
      fetchV1Models,
      ingestDatabankText,
      loadNativeLlm,
      openModelsFolder,
      saveGenerationParams,
      saveProjectSettings,
      selectNativeCheckpoint,
      selectNativeWorkflow,
    },
    'sanctuary.programsDirectory': {
      openImportProgramModal,
      openPaletteModal,
      openProgramCardModal,
      sessionStore,
      createSession,
      deleteSession,
      fetchSessions,
      renameSession,
      resolveProgramAvatarUrl,
      selectProgram,
      startGroupSession,
    },
    'sanctuary.outbox': {
      attachOutboxAutoFlush,
      flushOutbox,
      hydrateOutbox,
      outboxStore,
    },
    'sanctuary.ui': {
      openMediaLightbox,
      mountProgramThread,
    },
  },
};

export default moduleManifest;
