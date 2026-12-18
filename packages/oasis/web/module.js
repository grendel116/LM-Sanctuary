import { mountOasisScreen } from '#oasis/app/oasis.js';
import {
  buildOasisFormShareCard,
  buildOasisScriptShareCard,
  formatFormIdHex,
  isolateObjectForForge,
  loadAnimationForPreview,
  oasisStore,
  renameBaseObject,
  saveBaseFormOverride,
  saveScriptSource,
} from '#oasis/state/oasisStore.js';
import { isPlaceableRecord } from '#oasis/state/recordTraits.js';
import { TREE_GROUPS } from '#oasis/state/formSchemaRegistry.js';

const OASIS_SVG = `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="12 2 2 7 12 12 22 7 12 2"></polygon><polyline points="2 17 12 22 22 17"></polyline><polyline points="2 12 12 17 22 12"></polyline></svg>`;

export const moduleManifest = {
  id: 'oasis',
  title: 'Oasis',
  version: '2.0.0',
  iconSvg: OASIS_SVG,
  capabilities: ['oasis.viewport', 'oasis.archive'],
  panes: [
    {
      id: 'oasis.viewport',
      navId: 'oasis',
      title: 'Oasis',
      iconSvg: OASIS_SVG,
      defaultPlacement: 'primary',
      order: 60,
      singleton: true,
      keepAlive: true,
      mount(container, _host, params = {}) {
        const handle = mountOasisScreen(container, params);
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
  intents: {
    'oasis.isolateForm': (payload = {}) => isolateObjectForForge(payload),
    'oasis.previewAnimation': (payload = {}) => loadAnimationForPreview(payload),
  },
  archiveRenderers: [
    {
      kinds: ['oasis_form', 'oasis_script'],
      domain: 'oasis',
      label: 'Oasis Engine',
      icon: 'oasis_form',
    },
  ],
  services: {
    'oasis.archiveBridge': {
      oasisStore,
      TREE_GROUPS,
      isPlaceableRecord,
      buildOasisFormShareCard,
      buildOasisScriptShareCard,
      formatFormIdHex,
      isolateObjectForForge,
      loadAnimationForPreview,
      renameBaseObject,
      saveBaseFormOverride,
      saveScriptSource,
    },
    'oasis.mountScreen': mountOasisScreen,
  },
};

export default moduleManifest;
