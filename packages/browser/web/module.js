import { mountBrowserScreen } from '#browser/app/browser.js';
import { refreshKeePassStatus, subscribeBrowserHostEvents } from '#browser/adapters/browserBridge.js';
import {
  NEWTAB_URL,
  SEARCH_ENGINES,
  normalizeSearchEngineId,
  stripTrackingParams,
} from '#browser/core/urlPrivacy.js';
import {
  MAX_SANCTUARY_SPLIT_PCT,
  MIN_SANCTUARY_SPLIT_PCT,
  browserStore,
  clampSanctuarySplitPct,
  executeBrowserAgentCommand,
  hydrateBrowserStore,
  isBrowserPopupWindow,
  isStandalonePrivateWindow,
  openBrowserTab,
  setSanctuarySplitPct,
  setSearchConfig,
  syncBrowserBookmarksWithServer,
  syncSearchConfigWithServer,
} from '#browser/state/browserStore.js';

const GLOBE_SVG = `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"></circle><line x1="2" y1="12" x2="22" y2="12"></line><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"></path></svg>`;

export const moduleManifest = {
  id: 'browser',
  title: 'Browser',
  version: '2.0.0',
  iconSvg: GLOBE_SVG,
  capabilities: ['web.open', 'browser.search', 'vault.browserHost'],
  panes: [
    {
      id: 'browser.navigator',
      navId: 'browser',
      title: 'Browser',
      iconSvg: GLOBE_SVG,
      defaultPlacement: 'primary',
      order: 10,
      singleton: false,
      keepAlive: true,
      mount(container, _host, params = {}) {
        const handle = mountBrowserScreen(container, params);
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
            if (nextParams?.url) {
              openBrowserTab(nextParams.url, nextParams);
            }
            handle?.navigate?.(nextParams);
          },
        };
      },
    },
  ],
  intents: {
    'web.openUrl': (payload = {}, host) => {
      const url = typeof payload === 'string' ? payload : String(payload?.url || '');
      if (!url) return false;
      openBrowserTab(url, typeof payload === 'object' ? payload : {});
      host?.workspace?.openPane?.('browser.navigator', { url });
      return true;
    },
    'vault.refreshStatus': (payload = {}) => refreshKeePassStatus(payload?.status),
    'browser.executeAgentCommand': (payload = {}) =>
      executeBrowserAgentCommand(payload.cmd ?? payload, payload.opts || {}),
  },
  archiveRenderers: [
    {
      kinds: ['bookmark'],
      domain: 'browser',
      label: 'Bookmarks',
      icon: 'bookmark',
    },
  ],
  settingsTabs: [
    {
      id: 'browser.search',
      parentTab: 'project',
      label: 'Browser Search Engine',
      order: 40,
    },
  ],
  services: {
    'browser.bridge': {
      refreshKeePassStatus,
      subscribeBrowserHostEvents,
    },
    'browser.store': {
      MAX_SANCTUARY_SPLIT_PCT,
      MIN_SANCTUARY_SPLIT_PCT,
      browserStore,
      clampSanctuarySplitPct,
      executeBrowserAgentCommand,
      hydrateBrowserStore,
      isBrowserPopupWindow,
      isStandalonePrivateWindow,
      openBrowserTab,
      setSanctuarySplitPct,
      setSearchConfig,
      syncBrowserBookmarksWithServer,
      syncSearchConfigWithServer,
    },
    'browser.urlPrivacy': {
      NEWTAB_URL,
      SEARCH_ENGINES,
      normalizeSearchEngineId,
      stripTrackingParams,
    },
    'browser.mountScreen': mountBrowserScreen,
  },
};

export default moduleManifest;
