import { mountAuthGate } from '#shell/components/AuthGate.js';
import { showAlert } from '#shell/components/SanctuaryDialog.js';
import { openSettingsModal } from '#shell/components/SettingsModal.js';
import { promptUnlockVault } from '#shell/components/VaultUnlockModal.js';
import { openShellMediaLightbox } from '#shell/components/MediaLightbox.js';
import { createUserIconSvg } from '#shell/constants/avatars.js';
import { parseSanctuaryUri } from '#shell/core/sanctuaryUri.js';
import { describeFetchError } from '#shell/queries/fetch/FetchError.js';
import { fetchAuthStatus } from '#shell/queries/nodeTransport.js';
import { connectionStore, initSanctuaryConnection, onSanctuaryEvent } from '#shell/state/connectionStore.js';
import { setVaultStatusSnapshot, vaultStore } from '#shell/state/vaultStore.js';
import { kvDelete, kvGet, kvSet } from '#shell/storage/nativeStore.js';
import { mountArchiveScreen } from '#shell/app/archive.js';
import { ensureInstalledModulesRegistered } from '#shell/kernel/bootstrapModules.js';
import {
  dispatchIntent,
  getPane,
  getService,
  hasModule,
  setWorkspaceController,
} from '#shell/kernel/moduleRegistry.js';
import { createPaneHost } from '#shell/kernel/paneHost.js';

const NOOP_STORE = { get: () => ({}), subscribe: () => () => {} };
const NOOP_HANDLE = { destroy() {} };

function _fediUi() {
  ensureInstalledModulesRegistered();
  return getService('fediverse.ui', {});
}
function _fediAuth() {
  ensureInstalledModulesRegistered();
  return getService('fediverse.auth', null);
}
function _fediActivity() {
  ensureInstalledModulesRegistered();
  return getService('fediverse.activity', null);
}
function _fediCompose() {
  ensureInstalledModulesRegistered();
  return getService('fediverse.compose', null);
}
function _fediFeed() {
  ensureInstalledModulesRegistered();
  return getService('fediverse.feed', null);
}
function _fediClient() {
  ensureInstalledModulesRegistered();
  return getService('fediverse.socialClient', {});
}
function _fediQueries() {
  ensureInstalledModulesRegistered();
  return getService('fediverse.queries', {});
}
function _browserBridge() {
  ensureInstalledModulesRegistered();
  return getService('browser.bridge', null);
}
function _browserStoreSvc() {
  ensureInstalledModulesRegistered();
  return getService('browser.store', null);
}
function _browserPrivacy() {
  ensureInstalledModulesRegistered();
  return getService('browser.urlPrivacy', null);
}
function _sanctuaryOutbox() {
  ensureInstalledModulesRegistered();
  return getService('sanctuary.outbox', null);
}
function _sanctuaryUi() {
  ensureInstalledModulesRegistered();
  return getService('sanctuary.ui', null);
}
function _oasisMount() {
  ensureInstalledModulesRegistered();
  return getService('oasis.mountScreen', null);
}

const NEWTAB_URL = 'sanctuary://newtab';
const MIN_SANCTUARY_SPLIT_PCT = 12;
const MAX_SANCTUARY_SPLIT_PCT = 62;
const stripTrackingParams = (url) => _browserPrivacy()?.stripTrackingParams?.(url) ?? String(url || '');
const openAuthorSheetModal = (...a) => _fediUi().openAuthorSheetModal?.(...a);
const parseSocialPostItemFromUrl = (...a) => _fediUi().parseSocialPostItemFromUrl?.(...a) ?? null;
const toUnifiedItem = (...a) => _fediUi().toUnifiedItem?.(...a) ?? null;
const renderPostThreadView = (...a) => _fediUi().renderPostThreadView?.(...a) ?? NOOP_HANDLE;
const openEditPostDialog = (...a) => _fediUi().openEditPostDialog?.(...a);
const mountActivityScreen = (...a) => _fediUi().mountActivityScreen?.(...a) ?? NOOP_HANDLE;
const mountFeedScreen = (...a) => _fediUi().mountFeedScreen?.(...a) ?? NOOP_HANDLE;
const mountMessagesScreen = (...a) => _fediUi().mountMessagesScreen?.(...a) ?? NOOP_HANDLE;
const mountDirectMessageThread = (...a) => _fediUi().mountDirectMessageThread?.(...a) ?? NOOP_HANDLE;
const getDirectConvoKey = (...a) => _fediUi().getDirectConvoKey?.(...a) ?? '';
const resolveDirectConversationTarget = (...a) => _fediUi().resolveDirectConversationTarget?.(...a) ?? null;
const mountProfileScreen = (...a) => _fediUi().mountProfileScreen?.(...a) ?? NOOP_HANDLE;
const mountSearchScreen = (...a) => _fediUi().mountSearchScreen?.(...a) ?? NOOP_HANDLE;

const mountBrowserScreen = (...a) => getService('browser.mountScreen', null)?.(...a) ?? NOOP_HANDLE;
const mountOasisScreen = (...a) => _oasisMount()?.(...a) ?? NOOP_HANDLE;
const mountProgramThread = (...a) => _sanctuaryUi()?.mountProgramThread?.(...a) ?? NOOP_HANDLE;
const mountComposeModal = (...a) => _fediCompose()?.mountComposeModal?.(...a) ?? NOOP_HANDLE;

const openMediaLightbox = (url, ctx = {}) => {
  const custom = _sanctuaryUi()?.openMediaLightbox;
  if (typeof custom === 'function') return custom(url, ctx);
  return openShellMediaLightbox(url, ctx);
};

const refreshKeePassStatus = (...a) => _browserBridge()?.refreshKeePassStatus?.(...a) ?? Promise.resolve(null);
const subscribeBrowserHostEvents = (...a) => _browserBridge()?.subscribeBrowserHostEvents?.(...a) ?? (() => {});

const exchangeOAuthCode = (...a) => _fediQueries().exchangeOAuthCode?.(...a);
const verifyCredentials = (...a) => _fediQueries().verifyCredentials?.(...a);
const completeMatrixOidcFlow = (...a) => _fediQueries().completeMatrixOidcFlow?.(...a);

const fetchKeywordFilters = (...a) => _fediClient().fetchKeywordFilters?.(...a) ?? Promise.resolve([]);
const fetchSocialBridgeStatus = (...a) => _fediClient().fetchSocialBridgeStatus?.(...a) ?? Promise.resolve(null);
const recoverUniqueCrossPostLinks = (...a) => _fediClient().recoverUniqueCrossPostLinks?.(...a) ?? Promise.resolve(null);
const syncLinkedPostsWithSanctuary = (...a) => _fediClient().syncLinkedPostsWithSanctuary?.(...a) ?? Promise.resolve(null);
const syncRecentUserPostsToSanctuary = (...a) => _fediClient().syncRecentUserPostsToSanctuary?.(...a) ?? Promise.resolve(null);

const authStore = {
  get: () => _fediAuth()?.authStore?.get?.() || { accounts: [], vaultLocked: false },
  set: (v) => _fediAuth()?.authStore?.set?.(v),
  subscribe: (fn) => (_fediAuth()?.authStore || NOOP_STORE).subscribe(fn),
};
const hydrateAuthStore = (...a) => _fediAuth()?.hydrateAuthStore?.(...a) ?? Promise.resolve();
const syncSocialAccountsWithServer = (...a) => _fediAuth()?.syncSocialAccountsWithServer?.(...a) ?? Promise.resolve();
const upsertSocialAccount = (...a) => _fediAuth()?.upsertSocialAccount?.(...a);

const activityStore = {
  get: () => _fediActivity()?.activityStore?.get?.() || { unreadCount: 0, items: [] },
  set: (v) => _fediActivity()?.activityStore?.set?.(v),
  subscribe: (fn) => (_fediActivity()?.activityStore || NOOP_STORE).subscribe(fn),
};
const hydrateActivityStore = (...a) => _fediActivity()?.hydrateActivityStore?.(...a) ?? Promise.resolve();
const markActivitySeen = (...a) => _fediActivity()?.markActivitySeen?.(...a);
const refreshActivityNotifications = (...a) => _fediActivity()?.refreshActivityNotifications?.(...a) ?? Promise.resolve();

const browserStore = {
  get: () => _browserStoreSvc()?.browserStore?.get?.() || { tabs: [], activeTabId: '', sanctuarySplitPct: 38 },
  set: (v) => _browserStoreSvc()?.browserStore?.set?.(v),
  subscribe: (fn) => (_browserStoreSvc()?.browserStore || NOOP_STORE).subscribe(fn),
};
const clampSanctuarySplitPct = (pct) =>
  _browserStoreSvc()?.clampSanctuarySplitPct?.(pct)
  ?? Math.min(MAX_SANCTUARY_SPLIT_PCT, Math.max(MIN_SANCTUARY_SPLIT_PCT, Number(pct) || 38));
const executeBrowserAgentCommand = (...a) => _browserStoreSvc()?.executeBrowserAgentCommand?.(...a) ?? Promise.resolve({ ok: false });
const hydrateBrowserStore = (...a) => _browserStoreSvc()?.hydrateBrowserStore?.(...a) ?? Promise.resolve();
const isBrowserPopupWindow = (...a) => _browserStoreSvc()?.isBrowserPopupWindow?.(...a) ?? false;
const isStandalonePrivateWindow = (...a) => _browserStoreSvc()?.isStandalonePrivateWindow?.(...a) ?? false;
const openBrowserTab = (...a) => _browserStoreSvc()?.openBrowserTab?.(...a);
const setSanctuarySplitPct = (...a) => _browserStoreSvc()?.setSanctuarySplitPct?.(...a);
const syncBrowserBookmarksWithServer = (...a) => _browserStoreSvc()?.syncBrowserBookmarksWithServer?.(...a) ?? Promise.resolve();
const syncSearchConfigWithServer = (...a) => _browserStoreSvc()?.syncSearchConfigWithServer?.(...a) ?? Promise.resolve();

const openCompose = (...a) => _fediCompose()?.openCompose?.(...a);
const prefillFromUserBubble = (...a) => _fediCompose()?.prefillFromUserBubble?.(...a);
const syncComposeDraftsWithServer = (...a) => _fediCompose()?.syncComposeDraftsWithServer?.(...a) ?? Promise.resolve();

const hydrateCachedFilters = (...a) => _fediFeed()?.hydrateCachedFilters?.(...a) ?? Promise.resolve();
const hydrateCachedModeration = (...a) => _fediFeed()?.hydrateCachedModeration?.(...a) ?? Promise.resolve();
const hydrateFeedTuning = (...a) => _fediFeed()?.hydrateFeedTuning?.(...a) ?? Promise.resolve();
const hydrateMetricsLedger = (...a) => _fediFeed()?.hydrateMetricsLedger?.(...a) ?? Promise.resolve();

const attachOutboxAutoFlush = (...a) => _sanctuaryOutbox()?.attachOutboxAutoFlush?.(...a) ?? (() => {});
const hydrateOutbox = (...a) => _sanctuaryOutbox()?.hydrateOutbox?.(...a) ?? Promise.resolve();

const GLOBE_SVG = `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"></circle><line x1="2" y1="12" x2="22" y2="12"></line><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"></path></svg>`;

const NAV_ITEMS = [
  {
    id: 'browser',
    moduleId: 'browser',
    label: 'Browser',
    iconSvg: GLOBE_SVG,
  },
  {
    id: 'home',
    moduleId: 'fediverse',
    label: 'Home',
    desktopOnly: true,
    iconSvg: `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 9l9-7 9 7v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"></path><polyline points="9 22 9 12 15 12 15 22"></polyline></svg>`,
  },
  {
    id: 'search',
    moduleId: 'fediverse',
    label: 'Search',
    desktopOnly: true,
    iconSvg: `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="8"></circle><line x1="21" y1="21" x2="16.65" y2="16.65"></line></svg>`,
  },
  {
    id: 'messages',
    moduleId: 'fediverse',
    label: 'Messages',
    iconSvg: `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"></path></svg>`,
  },
  {
    id: 'home',
    moduleId: 'fediverse',
    label: 'Home',
    mobileOnly: true,
    iconSvg: `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 9l9-7 9 7v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"></path><polyline points="9 22 9 12 15 12 15 22"></polyline></svg>`,
  },
  {
    id: 'activity',
    moduleId: 'fediverse',
    label: 'Activity',
    iconSvg: `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20.84 4.61a5.5 5.5 0 0 0-7.78 0L12 5.67l-1.06-1.06a5.5 5.5 0 0 0-7.78 7.78l1.06 1.06L12 21.23l7.78-7.78 1.06-1.06a5.5 5.5 0 0 0 0-7.78z"></path></svg>`,
  },
  {
    id: 'oasis',
    moduleId: 'oasis',
    label: 'Oasis',
    desktopOnly: true,
    iconSvg: `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="12 2 22 8.5 22 15.5 12 22 2 15.5 2 8.5 12 2"></polygon><line x1="12" y1="22" x2="12" y2="15.5"></line><polyline points="22 8.5 12 15.5 2 8.5"></polyline></svg>`,
  },
  {
    id: 'profile',
    moduleId: 'fediverse',
    label: 'Profile',
    mobileOnly: true,
    iconSvg: createUserIconSvg({ size: 22, strokeWidth: 2 }),
  },
];

const SEARCH_UTILITY_SVG = `<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="8"></circle><line x1="21" y1="21" x2="16.65" y2="16.65"></line></svg>`;
const USER_SVG = createUserIconSvg({ size: 20, strokeWidth: 2 });
const BOOK_UTILITY_SVG = `<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"></path><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"></path></svg>`;
const SETTINGS_SVG = `<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="3"></circle><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"></path></svg>`;
const PLUS_SVG = `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="12" y1="5" x2="12" y2="19"></line><line x1="5" y1="12" x2="19" y2="12"></line></svg>`;

const TAB_TITLES = {
  browser: 'Browser',
  home: 'Home',
  search: 'Search',
  messages: 'Messages',
  activity: 'Activity',
  profile: 'Profile',
  sanctuary: 'Sanctuary',
  oasis: 'Oasis Builder',
  archive: 'Archive',
};

function dismissSplashOverlay(doc) {
  const overlay = doc.getElementById('chat-loading-overlay');
  if (overlay) {
    overlay.classList.add('fade-out');
  }
}

async function handlePendingOAuthCallback() {
  const loc = globalThis.location;
  if (!loc?.search) return false;
  const params = new URLSearchParams(loc.search);
  const code = params.get('code');
  if (!code) return false;

  const pendingMatrix = await kvGet('pending_matrix_oauth', null);
  if (pendingMatrix?.clientId && pendingMatrix?.tokenEndpoint && pendingMatrix?.codeVerifier) {
    if (!pendingMatrix.state || params.get('state') === pendingMatrix.state) {
      try {
        const { meta, secrets } = await completeMatrixOidcFlow({ pending: pendingMatrix, code });
        await upsertSocialAccount(meta, secrets);
        await kvDelete('pending_matrix_oauth');
        const cleanUrl = `${loc.origin}${loc.pathname}${loc.hash || ''}`;
        globalThis.history?.replaceState?.(null, '', cleanUrl);
        return true;
      } catch {
        await kvDelete('pending_matrix_oauth');
        return false;
      }
    }
  }

  const pending = await kvGet('pending_oauth_app', null);
  if (!pending?.instanceUrl || !pending?.clientId || !pending?.clientSecret) {
    return false;
  }

  try {
    const tokenRes = await exchangeOAuthCode({
      instanceUrl: pending.instanceUrl,
      clientId: pending.clientId,
      clientSecret: pending.clientSecret,
      redirectUri: pending.redirectUri,
      code,
    });
    const profile = await verifyCredentials({
      instanceUrl: pending.instanceUrl,
      accessToken: tokenRes.access_token,
    });
    await upsertSocialAccount(
      {
        id: `fediverse:${profile.acct}`,
        platform: 'fediverse',
        instanceUrl: `https://${new URL(pending.instanceUrl.includes('://') ? pending.instanceUrl : `https://${pending.instanceUrl}`).host}`,
        handle: profile.username,
        acct: profile.acct,
        displayName: profile.displayName,
        avatar: profile.avatar,
        userId: profile.id,
      },
      {
        accessToken: tokenRes.access_token,
        clientId: pending.clientId,
        clientSecret: pending.clientSecret,
      }
    );
    await kvDelete('pending_oauth_app');
    const cleanUrl = `${loc.origin}${loc.pathname}${loc.hash || ''}`;
    globalThis.history?.replaceState?.(null, '', cleanUrl);
    return true;
  } catch {
    return false;
  }
}

/**
 * Mount the 3-column desktop / responsive mobile LM-Sanctuary shell:
 * 1) Left icon rail (`Home`, `Search`, `Messages`, `Activity`, `User`, `Settings`, `+` Compose)
 * 2) Center hairline social column (`main#main-content`)
 * 3) Persistent right Sanctuary assistant dock (`aside.sanctuary-right-dock`)
 */
export function createAppShell(
  rootEl,
  {
    initialTab = 'home',
    skipBackgroundInit = false,
    privateWindow = isStandalonePrivateWindow(),
    browserPopup = isBrowserPopupWindow(),
  } = {}
) {
  const doc = globalThis.document;
  rootEl.replaceChildren();

  const isPrivateWindow = Boolean(privateWindow);
  const isBrowserOnlyWindow = isPrivateWindow || Boolean(browserPopup);
  let activeTab = isBrowserOnlyWindow ? 'browser' : (TAB_TITLES[initialTab] ? initialTab : 'home');
  let feedScreenHandle = null;
  let browserScreenHandle = null;
  let oasisScreenHandle = null;
  let activeScreenHandle = null;
  let threadScreenHandle = null;
  let savedHomeScrollTop = 0;
  let savedScreenScrollTop = 0;
  let msgNavPayload = {};
  let archiveNavPayload = {};
  let resolveStartupReady = null;
  let startupCapTimer = null;
  const startupReadyPromise = skipBackgroundInit
    ? null
    : new Promise((resolve) => {
        resolveStartupReady = () => {
          if (startupCapTimer) {
            clearTimeout(startupCapTimer);
            startupCapTimer = null;
          }
          resolve();
        };
        startupCapTimer = setTimeout(resolveStartupReady, 2500);
      });

  const shell = doc.createElement('div');
  shell.className = 'app-shell-frame';

  // Column 1: Left Icon Rail (Desktop) / Bottom Tab Bar (Mobile)
  const nav = doc.createElement('nav');
  nav.className = 'primary-tab-nav';
  nav.setAttribute('aria-label', 'Primary');

  const railSpacer = doc.createElement('div');
  railSpacer.className = 'rail-spacer';
  railSpacer.setAttribute('aria-hidden', 'true');

  const railCenterStack = doc.createElement('div');
  railCenterStack.className = 'rail-center-stack';

  const navButtons = new Map();
  ensureInstalledModulesRegistered();
  const paneHost = createPaneHost();

  const navList = doc.createElement('ul');
  navList.className = 'primary-tab-list';
  navList.setAttribute('role', 'list');

  for (const item of NAV_ITEMS) {
    if (item.moduleId && !hasModule(item.moduleId)) continue;
    const li = doc.createElement('li');
    if (item.mobileOnly) li.className = 'mobile-only-nav-item';
    else if (item.desktopOnly) li.className = 'desktop-only-nav-item';
    const btn = doc.createElement('button');
    btn.type = 'button';
    btn.className = [
      'primary-tab-btn',
      item.mobileOnly ? 'mobile-only-tab' : '',
      item.desktopOnly ? 'desktop-only-tab' : '',
    ].filter(Boolean).join(' ');
    btn.dataset.tab = item.id;
    btn.setAttribute('aria-label', item.label);
    btn.title = item.label;
    btn.innerHTML = item.iconSvg;
    if (item.id === 'activity') {
      const dot = doc.createElement('span');
      dot.className = 'nav-unread-dot';
      dot.setAttribute('aria-hidden', 'true');
      dot.hidden = true;
      btn.appendChild(dot);
    }
    btn.addEventListener('click', () => navigateToTab(item.id));
    li.appendChild(btn);
    navList.appendChild(li);
    const list = navButtons.get(item.id) || [];
    list.push(btn);
    navButtons.set(item.id, list);
  }

  const railDivider = doc.createElement('div');
  railDivider.className = 'rail-divider';
  railDivider.setAttribute('aria-hidden', 'true');

  const railUtilityGroup = doc.createElement('div');
  railUtilityGroup.className = 'rail-utility-group';

  const railUserBtn = doc.createElement('button');
  railUserBtn.type = 'button';
  railUserBtn.className = 'rail-utility-btn';
  railUserBtn.dataset.modal = 'user';
  railUserBtn.setAttribute('aria-label', 'User & Accounts');
  railUserBtn.title = 'User & Accounts';
  railUserBtn.innerHTML = USER_SVG;

  const railArchiveBtn = doc.createElement('button');
  railArchiveBtn.type = 'button';
  railArchiveBtn.className = 'rail-utility-btn';
  railArchiveBtn.dataset.tab = 'archive';
  railArchiveBtn.setAttribute('aria-label', 'Archive');
  railArchiveBtn.title = 'Archive';
  railArchiveBtn.innerHTML = BOOK_UTILITY_SVG;
  railArchiveBtn.addEventListener('click', () => navigateToTab('archive'));

  const railSettingsBtn = doc.createElement('button');
  railSettingsBtn.type = 'button';
  railSettingsBtn.className = 'rail-utility-btn';
  railSettingsBtn.dataset.modal = 'settings';
  railSettingsBtn.setAttribute('aria-label', 'Settings');
  railSettingsBtn.title = 'Settings';
  railSettingsBtn.innerHTML = SETTINGS_SVG;

  railUtilityGroup.append(railUserBtn, railArchiveBtn, railSettingsBtn);
  railCenterStack.append(navList, railDivider, railUtilityGroup);

  const railComposeFab = doc.createElement('button');
  railComposeFab.type = 'button';
  railComposeFab.className = 'rail-compose-fab';
  railComposeFab.setAttribute('aria-label', 'New Post');
  railComposeFab.title = 'New Post';
  railComposeFab.innerHTML = PLUS_SVG;
  railComposeFab.addEventListener('click', () => openCompose({}));

  nav.append(railSpacer, railCenterStack, railComposeFab);

  // Column 2: Center Fediverse Column (plus compact mobile utility bar)
  const centerWrap = doc.createElement('div');
  centerWrap.className = 'center-column-wrap';

  const mobileBar = doc.createElement('div');
  mobileBar.className = 'mobile-utility-bar';
  const mobileTitle = doc.createElement('span');
  mobileTitle.className = 'mobile-utility-title';
  mobileTitle.textContent = 'Fediverse';
  const mobileActions = doc.createElement('div');
  mobileActions.className = 'mobile-utility-actions';

  const mobileSearchBtn = doc.createElement('button');
  mobileSearchBtn.type = 'button';
  mobileSearchBtn.className = 'rail-utility-btn mobile-search-btn';
  mobileSearchBtn.dataset.tab = 'search';
  mobileSearchBtn.setAttribute('aria-label', 'Search');
  mobileSearchBtn.title = 'Search';
  mobileSearchBtn.innerHTML = SEARCH_UTILITY_SVG;

  const mobileArchiveBtn = doc.createElement('button');
  mobileArchiveBtn.type = 'button';
  mobileArchiveBtn.className = 'rail-utility-btn mobile-archive-btn';
  mobileArchiveBtn.dataset.tab = 'archive';
  mobileArchiveBtn.setAttribute('aria-label', 'Archive');
  mobileArchiveBtn.title = 'Archive';
  mobileArchiveBtn.innerHTML = BOOK_UTILITY_SVG;

  const mobileSettingsBtn = doc.createElement('button');
  mobileSettingsBtn.type = 'button';
  mobileSettingsBtn.className = 'rail-utility-btn';
  mobileSettingsBtn.setAttribute('aria-label', 'Settings');
  mobileSettingsBtn.innerHTML = SETTINGS_SVG;

  const mobileComposeBtn = doc.createElement('button');
  mobileComposeBtn.type = 'button';
  mobileComposeBtn.className = 'rail-compose-fab mobile-compose-fab';
  mobileComposeBtn.setAttribute('aria-label', 'New Post');
  mobileComposeBtn.title = 'New Post';
  mobileComposeBtn.innerHTML = PLUS_SVG;
  mobileComposeBtn.addEventListener('click', () => openCompose({}));

  mobileActions.append(mobileSearchBtn, mobileArchiveBtn, mobileSettingsBtn);
  mobileBar.append(mobileTitle, mobileActions);

  const mainEl = doc.createElement('main');
  mainEl.id = 'main-content';
  mainEl.className = 'app-main-stage';

  const screenHostEl = doc.createElement('div');
  screenHostEl.className = 'stage-screen-host';

  const feedHostEl = doc.createElement('div');
  feedHostEl.className = 'stage-feed-host';

  const browserHostEl = doc.createElement('div');
  browserHostEl.className = 'stage-browser-host';
  browserHostEl.hidden = true;

  const oasisHostEl = doc.createElement('div');
  oasisHostEl.className = 'stage-oasis-host';
  oasisHostEl.hidden = true;

  const subScreenHostEl = doc.createElement('div');
  subScreenHostEl.className = 'stage-subscreen-host';
  subScreenHostEl.hidden = true;

  screenHostEl.append(feedHostEl, browserHostEl, oasisHostEl, subScreenHostEl);

  const threadHostEl = doc.createElement('div');
  threadHostEl.className = 'stage-thread-host';
  threadHostEl.hidden = true;

  mainEl.append(screenHostEl, threadHostEl);

  centerWrap.append(mobileBar, mainEl);

  const splitResizerEl = doc.createElement('div');
  splitResizerEl.className = 'workspace-split-resizer';
  splitResizerEl.setAttribute('role', 'separator');
  splitResizerEl.setAttribute('aria-orientation', 'vertical');
  splitResizerEl.setAttribute('aria-label', 'Resize Sanctuary sidebar');
  const COLLAPSE_SPLIT_THRESHOLD_PCT = 8;
  // Must exceed the collapse threshold (hysteresis), else the dock flickers between states mid-drag.
  const EXPAND_SPLIT_THRESHOLD_PCT = MIN_SANCTUARY_SPLIT_PCT;
  splitResizerEl.setAttribute('aria-valuemin', '0');
  splitResizerEl.setAttribute('aria-valuemax', String(MAX_SANCTUARY_SPLIT_PCT));
  splitResizerEl.setAttribute('aria-valuenow', String(browserStore.get().sanctuarySplitPct));
  splitResizerEl.tabIndex = 0;

  // Column 3: Collapsible Sanctuary Companion Right Dock
  const rightDockEl = doc.createElement('aside');
  rightDockEl.id = 'sanctuary-right-dock';
  rightDockEl.className = 'sanctuary-right-dock';
  rightDockEl.setAttribute('aria-label', 'Sanctuary Companion');

  let isSanctuaryCollapsed = false;
  let lastExpandedSplitPct = browserStore.get().sanctuarySplitPct || 46;

  function applySanctuarySplitWidth(pct) {
    const clamped = clampSanctuarySplitPct(pct);
    lastExpandedSplitPct = clamped;
    shell.style.setProperty('--sanctuary-dock-w', `${clamped}%`);
    if (!isSanctuaryCollapsed) {
      splitResizerEl.setAttribute('aria-valuenow', String(clamped));
    }
    return clamped;
  }

  function syncSanctuaryCollapseUi() {
    shell.classList.toggle('is-sanctuary-collapsed', isSanctuaryCollapsed);
    splitResizerEl.hidden = Boolean(isBrowserOnlyWindow);
    splitResizerEl.setAttribute(
      'aria-valuenow',
      isSanctuaryCollapsed ? '0' : String(lastExpandedSplitPct)
    );
    splitResizerEl.setAttribute(
      'aria-label',
      isSanctuaryCollapsed ? 'Drag left to expand Sanctuary sidebar' : 'Resize Sanctuary sidebar'
    );
    splitResizerEl.title = isSanctuaryCollapsed
      ? 'Drag or double-click to expand Sanctuary'
      : 'Drag to resize or pull to edge to collapse';
  }

  function setSanctuaryCollapsed(next) {
    isSanctuaryCollapsed = Boolean(next);
    if (!isSanctuaryCollapsed) {
      applySanctuarySplitWidth(lastExpandedSplitPct);
    }
    syncSanctuaryCollapseUi();
    void kvSet('sanctuary_dock_collapsed', isSanctuaryCollapsed);
    browserScreenHandle?.syncViewport?.();
  }

  let draggingSplit = false;
  let splitDragMoved = false;
  splitResizerEl.addEventListener('pointerdown', (e) => {
    if (e.button && e.button !== 0) return;
    draggingSplit = true;
    splitDragMoved = false;
    splitResizerEl.setPointerCapture?.(e.pointerId);
    splitResizerEl.classList.add('is-dragging');
  });
  splitResizerEl.addEventListener('pointermove', (e) => {
    if (!draggingSplit) return;
    const rect = shell.getBoundingClientRect?.();
    if (!rect || rect.width <= 0) return;
    splitDragMoved = true;
    const rawPct = ((rect.right - e.clientX) / rect.width) * 100;
    if (isSanctuaryCollapsed) {
      if (rawPct >= EXPAND_SPLIT_THRESHOLD_PCT) {
        isSanctuaryCollapsed = false;
        applySanctuarySplitWidth(rawPct);
        syncSanctuaryCollapseUi();
        browserScreenHandle?.syncViewport?.();
      }
      return;
    }
    if (rawPct < COLLAPSE_SPLIT_THRESHOLD_PCT) {
      isSanctuaryCollapsed = true;
      syncSanctuaryCollapseUi();
      browserScreenHandle?.syncViewport?.();
      return;
    }
    applySanctuarySplitWidth(rawPct);
    browserScreenHandle?.syncViewport?.();
  });
  const finishSplitDrag = (e) => {
    if (!draggingSplit) return;
    draggingSplit = false;
    splitResizerEl.releasePointerCapture?.(e?.pointerId);
    splitResizerEl.classList.remove('is-dragging');
    if (splitDragMoved) {
      void kvSet('sanctuary_dock_collapsed', isSanctuaryCollapsed);
      if (!isSanctuaryCollapsed) {
        setSanctuarySplitPct(lastExpandedSplitPct);
      }
    }
  };
  splitResizerEl.addEventListener('pointerup', finishSplitDrag);
  splitResizerEl.addEventListener('pointercancel', finishSplitDrag);
  splitResizerEl.addEventListener('dblclick', () => {
    if (isSanctuaryCollapsed) {
      setSanctuaryCollapsed(false);
    }
  });
  splitResizerEl.addEventListener('keydown', (e) => {
    const current = isSanctuaryCollapsed
      ? 0
      : Number(splitResizerEl.getAttribute('aria-valuenow') || lastExpandedSplitPct);
    if (e.key === 'ArrowLeft') {
      e.preventDefault();
      if (isSanctuaryCollapsed) {
        applySanctuarySplitWidth(lastExpandedSplitPct || MIN_SANCTUARY_SPLIT_PCT);
        setSanctuaryCollapsed(false);
        setSanctuarySplitPct(lastExpandedSplitPct);
      } else {
        const applied = applySanctuarySplitWidth(current + 2);
        setSanctuarySplitPct(applied);
      }
    } else if (e.key === 'ArrowRight') {
      e.preventDefault();
      if (isSanctuaryCollapsed) return;
      if (current <= MIN_SANCTUARY_SPLIT_PCT) {
        setSanctuaryCollapsed(true);
      } else {
        const applied = applySanctuarySplitWidth(current - 2);
        setSanctuarySplitPct(applied);
      }
    } else if (e.key === 'Home') {
      e.preventDefault();
      setSanctuaryCollapsed(true);
    } else if (e.key === 'End') {
      e.preventDefault();
      if (isSanctuaryCollapsed) setSanctuaryCollapsed(false);
      const applied = applySanctuarySplitWidth(MAX_SANCTUARY_SPLIT_PCT);
      setSanctuarySplitPct(applied);
    }
  });

  applySanctuarySplitWidth(browserStore.get().sanctuarySplitPct);
  syncSanctuaryCollapseUi();

  const modalHost = doc.createElement('div');
  modalHost.className = 'compose-modal-host';

  shell.append(nav, centerWrap, splitResizerEl, rightDockEl, mobileComposeBtn, modalHost);
  if (isBrowserOnlyWindow) {
    if (isPrivateWindow && !browserStore.get().isPrivateWindow) {
      browserStore.set((prev) => ({
        isPrivateWindow: true,
        tabs: prev.tabs.map((t) => ({ ...t, isPrivate: true })),
      }));
    }
    shell.classList.add('is-private-browser-window', 'is-sanctuary-collapsed');
    isSanctuaryCollapsed = true;
    nav.hidden = true;
    rightDockEl.hidden = true;
    splitResizerEl.hidden = true;
    mobileComposeBtn.hidden = true;
  }
  rootEl.appendChild(shell);

  function ensureBrowserScreenMounted() {
    if (!browserScreenHandle) {
      browserScreenHandle = mountBrowserScreen(browserHostEl, {
        onAskSanctuaryPage: (pageCard) => askSanctuaryAboutPost(pageCard),
        onShareToFediverse: ({ title, url } = {}) => {
          prefillFromUserBubble({
            text: [title, url].filter(Boolean).join('\n'),
          });
        },
      });
    }
    return browserScreenHandle;
  }

  function ensureOasisScreenMounted() {
    if (!oasisScreenHandle) {
      oasisScreenHandle = mountOasisScreen(oasisHostEl, {
        onSendToProgram: (formCard) => askSanctuaryAboutPost(formCard),
      });
    }
    return oasisScreenHandle;
  }

  function openExternalInBrowser(rawUrl, { activate = true, inSplit = false, title = '' } = {}) {
    const parsedSanctuary = parseSanctuaryUri(rawUrl);
    if (parsedSanctuary && parsedSanctuary.kind !== 'newtab') {
      void openSanctuaryUri(parsedSanctuary.uri);
      return;
    }
    const useStrip = browserStore.get().privacy.stripTrackingParams !== false;
    const cleanUrl = useStrip ? stripTrackingParams(rawUrl) : String(rawUrl || '').trim();
    if (!cleanUrl) return;
    ensureBrowserScreenMounted();
    openBrowserTab(cleanUrl, { activate, inSplit, title });
    if (activate) {
      navigateToTab('browser');
    }
  }

  async function openSanctuaryUri(rawUri) {
    const parsed = parseSanctuaryUri(rawUri);
    if (!parsed) return false;
    if (parsed.kind === 'newtab') {
      ensureBrowserScreenMounted();
      openBrowserTab(NEWTAB_URL, { activate: true });
      navigateToTab('browser');
      return true;
    }
    if (parsed.kind === 'form') {
      navigateToTab('oasis');
      const handle = ensureOasisScreenMounted();
      await handle?.selectFormById?.(parsed.id);
      return true;
    }
    if (parsed.kind === 'thread') {
      if (isSanctuaryCollapsed) setSanctuaryCollapsed(false);
      sanctuaryCtrl.switchProgram(parsed.programId, parsed.sessionId);
      if (Number(globalThis.innerWidth || 1280) < 1024) {
        navigateToTab('sanctuary');
      }
      return true;
    }
    if (parsed.kind === 'media') {
      openMediaLightbox(`/images/media/${parsed.hash}${parsed.ext || ''}`, {
        source: 'sanctuary',
      });
      return true;
    }
    if (parsed.kind === 'post') {
      navigateToTab('home');
      return true;
    }
    return false;
  }

  const sanctuaryDockPane = doc.createElement('div');
  sanctuaryDockPane.className = 'sanctuary-dock-pane sanctuary-program-dock-pane';

  const dmDockPane = doc.createElement('div');
  dmDockPane.className = 'sanctuary-dock-pane sanctuary-dm-dock-pane';
  dmDockPane.hidden = true;
  dmDockPane.setAttribute('inert', '');

  rightDockEl.append(sanctuaryDockPane, dmDockPane);

  const sanctuaryCtrl = mountProgramThread(sanctuaryDockPane, {
    onOpenCompose: () => openCompose({}),
    onOpenPrograms: () => openProgramsPage(),
    onOpenSanctuaryUri: (uri) => openSanctuaryUri(uri),
    onProgramChanged: (progId, sessId) => {
      if (activeTab === 'messages') {
        if (typeof activeScreenHandle?.syncActiveProgram === 'function') {
          activeScreenHandle.syncActiveProgram(progId, sessId);
        } else {
          renderActiveScreen();
        }
      }
    },
    onClientAction: (action) => {
      if (action?.type === 'open_browser_tab' && action.url) {
        openExternalInBrowser(action.url, { activate: true, inSplit: Boolean(action.split) });
      } else if (action?.type === 'refresh_oasis_ck') {
        void oasisScreenHandle?.refreshCatalog?.();
      }
    },
    onBrowserCommand: (cmd) =>
      executeBrowserAgentCommand(cmd, {
        onActivateBrowser: () => {
          ensureBrowserScreenMounted();
          navigateToTab('browser');
        },
      }),
  });

  let activeDmDockHandle = null;
  let activeDirectConvoKey = '';

  function closeDirectConvoInDock() {
    if (!activeDmDockHandle && dmDockPane.hidden) return;
    activeDmDockHandle?.destroy?.();
    activeDmDockHandle = null;
    activeDirectConvoKey = '';
    dmDockPane.replaceChildren();
    dmDockPane.hidden = true;
    dmDockPane.setAttribute('inert', '');
    sanctuaryDockPane.hidden = false;
    sanctuaryDockPane.removeAttribute('inert');
    rightDockEl.setAttribute('aria-label', 'Sanctuary Companion');
    activeScreenHandle?.setSelectedDirectConvo?.(null);
  }

  function openDirectConvoInDock(convo) {
    if (!convo) return;
    if (isSanctuaryCollapsed) setSanctuaryCollapsed(false);
    activeDmDockHandle?.destroy?.();
    activeDirectConvoKey = getDirectConvoKey(convo);
    sanctuaryDockPane.hidden = true;
    sanctuaryDockPane.setAttribute('inert', '');
    dmDockPane.hidden = false;
    dmDockPane.removeAttribute('inert');
    rightDockEl.setAttribute('aria-label', 'Direct Messages');
    activeDmDockHandle = mountDirectMessageThread(dmDockPane, {
      convo,
      onBack: () => closeDirectConvoInDock(),
    });
    activeScreenHandle?.setSelectedDirectConvo?.(convo);
    if (Number(globalThis.innerWidth || 1280) < 1024) {
      navigateToTab('sanctuary');
    }
    activeDmDockHandle.focusInput?.();
  }

  const composeCtrl = mountComposeModal(modalHost, {
    onPublished() {
      if (threadScreenHandle?.refresh) {
        void threadScreenHandle.refresh();
      } else if (activeTab !== 'home' && activeScreenHandle?.refresh) {
        void activeScreenHandle.refresh();
      }
    },
    onArticleCreated(entryId) {
      if (!entryId) return;
      if (activeTab === 'archive' && typeof activeScreenHandle?.selectEntry === 'function') {
        void Promise.resolve(activeScreenHandle.refreshList?.({ force: true })).then(() =>
          activeScreenHandle.selectEntry(entryId)
        );
        return;
      }
      archiveNavPayload = { initialEntryId: entryId };
      navigateToTab('archive');
    },
  });

  function openUserAccountsModal() {
    openGlobalSettingsModal('accounts');
  }

  function handleSelectAuthor(author, item) {
    const accounts = authStore.get().accounts || [];
    const cleanTargetAcct = String(author?.handle || author?.acct || '').trim().replace(/^@/, '').toLowerCase();
    const authorId = String(author?.id || '');
    const targetProto = 'mastodon';

    const sameUser = accounts.some((acc) => {
      const accProto = acc.platform === 'fediverse' ? 'mastodon' : acc.platform;
      if (accProto !== targetProto) return false;
      const accId = String(acc.userId || String(acc.id || '').replace(/^(?:fediverse|mastodon):/, ''));
      if (authorId && accId && authorId === accId) return true;
      const accAcct = String(acc.acct || acc.handle || '').trim().replace(/^@/, '').toLowerCase();
      if (cleanTargetAcct && accAcct && cleanTargetAcct === accAcct) return true;
      if (cleanTargetAcct && accAcct && cleanTargetAcct === accAcct.split('@')[0]) {
        const myInstance = String(acc.instanceUrl || '').replace(/\/+$/, '');
        const itemInstance = String(item?._meta?.mastodon?.instanceUrl || '').replace(/\/+$/, '');
        if (!itemInstance || itemInstance === myInstance) return true;
      }
      return false;
    });
    if (sameUser) {
      navigateToTab('profile');
      return;
    }
    const primary = accounts.find((a) => a.platform === 'fediverse');
    openAuthorSheetModal({
      author,
      instanceUrl: item?._meta?.mastodon?.instanceUrl || primary?.instanceUrl || 'https://mastodon.social',
      item,
      onMessageAuthor: openDirectMessageToAuthor,
      onOpenPostThread: openPostThread,
      onAskSanctuary: askSanctuaryAboutPost,
      onEditPost: (p, onDone) => openEditPostDialog(p, { onSaved: onDone }),
    });
  }

  async function openDirectMessageToAuthor(target) {
    if (!target) return;
    if (activeTab === 'messages' && typeof activeScreenHandle?.openDirectRecipient === 'function') {
      await activeScreenHandle.openDirectRecipient(target);
      return;
    }
    try {
      const convo = await resolveDirectConversationTarget(target);
      if (convo) openDirectConvoInDock(convo);
    } catch (err) {
      showAlert('Direct Message Failed', describeFetchError(err, 'Unable to open direct conversation.'));
    }
  }

  function openGlobalSettingsModal(initialTab = 'engine') {
    openSettingsModal({
      initialTab,
      temperature: sanctuaryCtrl.getTemperature(),
      onSettingsChanged: ({ temperature } = {}) => {
        if (temperature !== undefined) sanctuaryCtrl.setTemperature(temperature);
        void sanctuaryCtrl.refreshModels();
        void sanctuaryCtrl.refresh();
      },
      onAccountsUpdated: () => {
        if (activeTab === 'profile') {
          renderActiveScreen();
        }
      },
    });
  }

  function openProgramsPage() {
    if (activeTab === 'messages' && typeof activeScreenHandle?.setTab === 'function') {
      closePostThread({ restoreScroll: false });
      activeScreenHandle.setTab('programs');
      return;
    }
    msgNavPayload = { initialTab: 'programs' };
    navigateToTab('messages');
  }

  railUserBtn.addEventListener('click', () => navigateToTab('profile'));
  mobileSearchBtn.addEventListener('click', () => navigateToTab('search'));
  mobileArchiveBtn.addEventListener('click', () => navigateToTab('archive'));
  railSettingsBtn.addEventListener('click', () => openGlobalSettingsModal('engine'));
  mobileSettingsBtn.addEventListener('click', () => openGlobalSettingsModal('engine'));

  function syncNavIndicators() {
    for (const [id, btns] of navButtons.entries()) {
      const isCurrent = id === activeTab;
      for (const btn of btns) {
        btn.classList.toggle('is-active', isCurrent);
        if (isCurrent) btn.setAttribute('aria-current', 'page');
        else btn.removeAttribute('aria-current');
      }
    }
    const isProfile = activeTab === 'profile';
    railUserBtn.classList.toggle('is-active', isProfile);
    if (isProfile) railUserBtn.setAttribute('aria-current', 'page');
    else railUserBtn.removeAttribute('aria-current');

    const isArchive = activeTab === 'archive';
    railArchiveBtn.classList.toggle('is-active', isArchive);
    if (isArchive) railArchiveBtn.setAttribute('aria-current', 'page');
    else railArchiveBtn.removeAttribute('aria-current');
    mobileArchiveBtn.classList.toggle('is-active', isArchive);
    if (isArchive) mobileArchiveBtn.setAttribute('aria-current', 'page');
    else mobileArchiveBtn.removeAttribute('aria-current');

    const isSearch = activeTab === 'search';
    mobileSearchBtn.classList.toggle('is-active', isSearch);
    if (isSearch) mobileSearchBtn.setAttribute('aria-current', 'page');
    else mobileSearchBtn.removeAttribute('aria-current');

    const isBrowser = activeTab === 'browser';
    const isOasis = activeTab === 'oasis';
    shell.classList.toggle('is-mobile-sanctuary-active', activeTab === 'sanctuary');
    shell.classList.toggle('is-browser-stage-active', isBrowser);
    shell.classList.toggle('is-oasis-stage-active', isOasis);
    shell.classList.toggle('is-archive-stage-active', isArchive);
    mobileBar.hidden = isBrowser || isOasis || isArchive;
    doc.title = isPrivateWindow ? 'Private Browsing — Sanctuary Browser' : (TAB_TITLES[activeTab] || 'Sanctuary Browser');
    syncActivityUnreadBadge();
  }

  function syncActivityUnreadBadge() {
    const actBtns = navButtons.get('activity') || [];
    const showDot = Boolean(activityStore.get().hasUnread && activeTab !== 'activity');
    for (const actBtn of actBtns) {
      actBtn.classList.toggle('has-unread-activity', showDot);
      actBtn.setAttribute('aria-label', showDot ? 'Activity (unread notifications)' : 'Activity');
      const dot = actBtn.querySelector('.nav-unread-dot');
      if (dot) dot.hidden = !showDot;
    }
  }
  const unsubActivityBadge = activityStore.subscribe(() => syncActivityUnreadBadge());
  const onRequestUnlock = (e) => promptUnlockVault({ onUnlocked: async () => { await e?.detail?.onUnlocked?.(); } });
  const onShareToProgram = (e) => {
    if (e?.detail) askSanctuaryAboutPost(e.detail);
  };
  const onNavigateTab = (e) => {
    if (e?.detail?.tab) navigateToTab(e.detail.tab);
  };
  globalThis.addEventListener?.('sanctuary:request-unlock', onRequestUnlock);
  globalThis.addEventListener?.('sanctuary:share-to-program', onShareToProgram);
  globalThis.addEventListener?.('sanctuary:navigate-tab', onNavigateTab);

  function askSanctuaryAboutPost(post) {
    closeDirectConvoInDock();
    if (isSanctuaryCollapsed) setSanctuaryCollapsed(false);
    const directCard = post?.network === 'web' || post?.network === 'oasis' || post?.network === 'archive';
    sanctuaryCtrl.attachSharedPost(directCard ? post : toUnifiedItem(post));
    if (Number(globalThis.innerWidth || 1280) < 1024) {
      navigateToTab('sanctuary');
    }
  }

  function closePostThread({ restoreScroll = true } = {}) {
    if (!threadScreenHandle && threadHostEl.hidden) return;
    threadScreenHandle?.destroy?.();
    threadScreenHandle = null;
    threadHostEl.replaceChildren();
    threadHostEl.hidden = true;
    screenHostEl.classList.remove('is-backgrounded');
    screenHostEl.removeAttribute('inert');
    if (restoreScroll) {
      centerWrap.scrollTop = savedScreenScrollTop;
      if (typeof globalThis.requestAnimationFrame === 'function') {
        globalThis.requestAnimationFrame(() => {
          centerWrap.scrollTop = savedScreenScrollTop;
        });
      }
    }
  }

  function openPostThread(post) {
    if (!threadScreenHandle) {
      savedScreenScrollTop = centerWrap.scrollTop || 0;
    } else {
      threadScreenHandle.destroy?.();
    }
    screenHostEl.classList.add('is-backgrounded');
    screenHostEl.setAttribute('inert', '');
    threadHostEl.hidden = false;
    centerWrap.scrollTop = 0;
    threadScreenHandle = renderPostThreadView(threadHostEl, {
      post,
      onBack: () => closePostThread({ restoreScroll: true }),
      onAskSanctuary: askSanctuaryAboutPost,
      onSelectAuthor: handleSelectAuthor,
      showSanctuaryAction: connectionStore.get().mode === 'online' || connectionStore.get().programs.length > 0,
    });
  }

  function renderActiveScreen() {
    closePostThread({ restoreScroll: false });
    syncNavIndicators();

    if (activeTab === 'home') {
      activeScreenHandle?.destroy?.();
      activeScreenHandle = null;
      subScreenHostEl.replaceChildren();
      subScreenHostEl.hidden = true;
      browserHostEl.hidden = true;
      browserHostEl.setAttribute('inert', '');
      oasisHostEl.hidden = true;
      oasisHostEl.setAttribute('inert', '');
      browserScreenHandle?.syncViewport?.();
      feedHostEl.hidden = false;
      feedHostEl.removeAttribute('inert');
      if (!feedScreenHandle) {
        feedScreenHandle = mountFeedScreen(feedHostEl, {
          onOpenPostThread: openPostThread,
          onAskSanctuary: askSanctuaryAboutPost,
          onOpenAccounts: () => openUserAccountsModal(),
          onSelectAuthor: handleSelectAuthor,
          startupReadyPromise,
        });
      }
      centerWrap.scrollTop = savedHomeScrollTop;
      if (typeof globalThis.requestAnimationFrame === 'function') {
        globalThis.requestAnimationFrame(() => {
          centerWrap.scrollTop = savedHomeScrollTop;
        });
      }
      return;
    }

    if (activeTab === 'browser') {
      activeScreenHandle?.destroy?.();
      activeScreenHandle = null;
      subScreenHostEl.replaceChildren();
      subScreenHostEl.hidden = true;
      feedHostEl.hidden = true;
      feedHostEl.setAttribute('inert', '');
      oasisHostEl.hidden = true;
      oasisHostEl.setAttribute('inert', '');
      browserHostEl.hidden = false;
      browserHostEl.removeAttribute('inert');
      centerWrap.scrollTop = 0;
      ensureBrowserScreenMounted();
      browserScreenHandle?.syncViewport?.();
      return;
    }

    if (activeTab === 'oasis') {
      activeScreenHandle?.destroy?.();
      activeScreenHandle = null;
      subScreenHostEl.replaceChildren();
      subScreenHostEl.hidden = true;
      feedHostEl.hidden = true;
      feedHostEl.setAttribute('inert', '');
      browserHostEl.hidden = true;
      browserHostEl.setAttribute('inert', '');
      browserScreenHandle?.syncViewport?.();
      oasisHostEl.hidden = false;
      oasisHostEl.removeAttribute('inert');
      centerWrap.scrollTop = 0;
      ensureOasisScreenMounted();
      return;
    }

    feedHostEl.hidden = true;
    feedHostEl.setAttribute('inert', '');
    browserHostEl.hidden = true;
    browserHostEl.setAttribute('inert', '');
    oasisHostEl.hidden = true;
    oasisHostEl.setAttribute('inert', '');
    browserScreenHandle?.syncViewport?.();
    centerWrap.scrollTop = 0;
    activeScreenHandle?.destroy?.();
    activeScreenHandle = null;
    subScreenHostEl.hidden = false;

    if (activeTab === 'search') {
      activeScreenHandle = mountSearchScreen(subScreenHostEl, {
        onOpenPostThread: openPostThread,
        onAskSanctuary: askSanctuaryAboutPost,
        onSelectAuthor: handleSelectAuthor,
      });
    } else if (activeTab === 'messages') {
      const payload = { ...msgNavPayload };
      msgNavPayload = {};
      activeScreenHandle = mountMessagesScreen(subScreenHostEl, {
        ...payload,
        activeUser: sanctuaryCtrl.getActiveUser(),
        currentProgramId: sanctuaryCtrl.getCurrentProgramId(),
        currentSessionId: sanctuaryCtrl.getCurrentSessionId(),
        activeDirectConvoKey,
        onSwitchProgram: (progId, sessId) => {
          closeDirectConvoInDock();
          if (isSanctuaryCollapsed) setSanctuaryCollapsed(false);
          sanctuaryCtrl.switchProgram(progId, sessId);
          if (Number(globalThis.innerWidth || 1280) < 1024) {
            navigateToTab('sanctuary');
          }
        },
        onOpenDirectConvo: (convo) => openDirectConvoInDock(convo),
        onOpenCompose: (patch) => openCompose(patch || {}),
        onOpenAccounts: () => openUserAccountsModal(),
        onProgramChanged: () => void sanctuaryCtrl.refresh(),
      });
    } else if (activeTab === 'activity') {
      activeScreenHandle = mountActivityScreen(subScreenHostEl, {
        onOpenPostThread: openPostThread,
        onAskSanctuary: askSanctuaryAboutPost,
        onOpenAccounts: () => openUserAccountsModal(),
        onSelectAuthor: handleSelectAuthor,
      });
    } else if (activeTab === 'profile') {
      activeScreenHandle = mountProfileScreen(subScreenHostEl, {
        onOpenPostThread: openPostThread,
        onAskSanctuary: askSanctuaryAboutPost,
        onOpenAccounts: () => openUserAccountsModal(),
        onSelectAuthor: handleSelectAuthor,
      });
    } else if (activeTab === 'archive') {
      const payload = { ...archiveNavPayload };
      archiveNavPayload = {};
      activeScreenHandle = mountArchiveScreen(subScreenHostEl, {
        initialEntryId: payload.entryId || undefined,
      });
    }
  }

  function scrollHomeToTop({ smooth = true } = {}) {
    savedHomeScrollTop = 0;
    const prefersReduced = Boolean(
      globalThis.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches
    );
    if (smooth && !prefersReduced && typeof centerWrap.scrollTo === 'function') {
      centerWrap.scrollTo({ top: 0, behavior: 'smooth' });
    } else {
      centerWrap.scrollTop = 0;
    }
    if (doc.documentElement) {
      doc.documentElement.scrollTop = 0;
    }
  }

  function navigateToTab(tabId) {
    if (tabId === 'compose') {
      openCompose({});
      return;
    }
    if (tabId === 'settings') {
      openGlobalSettingsModal();
      return;
    }
    if (isBrowserOnlyWindow && tabId !== 'browser') {
      return;
    }
    const targetTab = (tabId === 'user' || tabId === 'profile')
      ? 'profile'
      : (TAB_TITLES[tabId] ? tabId : 'home');
    if (activeTab === 'home' && !threadScreenHandle && targetTab !== 'home') {
      savedHomeScrollTop = centerWrap.scrollTop || 0;
    }
    if (targetTab === activeTab) {
      if (targetTab === 'home') {
        if (threadScreenHandle) {
          closePostThread({ restoreScroll: false });
          scrollHomeToTop({ smooth: false });
        } else {
          scrollHomeToTop({ smooth: true });
        }
        return;
      }
      if (threadScreenHandle) {
        closePostThread({ restoreScroll: true });
      }
      return;
    }
    closePostThread({ restoreScroll: false });
    activeTab = targetTab;
    renderActiveScreen();
  }

  // Paint shell immediately before any network calls
  renderActiveScreen();
  dismissSplashOverlay(doc);

  let detachOutbox = () => {};
  let activityPollTimer = null;
  let unsubAuthActivity = () => {};
  let onVisibilityActivityCheck = null;
  let initialBootVaultSyncDone = false;
  let authGateHandle = null;

  const syncRailUserTooltip = () => {
    const vs = vaultStore.get();
    const who = String(vs.displayName || '').trim();
    const label = who ? `${who} · Account` : 'Account';
    railUserBtn.setAttribute('aria-label', label);
    railUserBtn.title = label;
  };
  syncRailUserTooltip();
  const unsubRailUser = vaultStore.subscribe(() => syncRailUserTooltip());

  const ensureAuthGateForStatus = (authStatus) => {
    if (isBrowserOnlyWindow || !authStatus) return;
    setVaultStatusSnapshot(authStatus);
    if (authStatus.signedIn) {
      authGateHandle?.destroy?.();
      authGateHandle = null;
      return;
    }
    if (authGateHandle) {
      authGateHandle.updateStatus(authStatus);
      return;
    }
    const gateHost = doc.body || rootEl;
    authGateHandle = mountAuthGate(gateHost, {
      initialStatus: authStatus,
      doc,
      onAuthenticated: async () => {
        authGateHandle = null;
        await syncSocialAccountsWithServer().catch(() => {});
        void syncComposeDraftsWithServer().catch(() => {});
        void syncBrowserBookmarksWithServer().catch(() => {});
        void syncLinkedPostsWithSanctuary().catch(() => {});
        if ((authStore.get().accounts || []).length > 0) {
          void refreshActivityNotifications({
            limit: 40,
            markSeen: activeTab === 'activity',
            background: true,
          }).catch(() => {});
        }
      },
    });
  };
  const syncComposeVaultLock = (s = authStore.get()) => {
    const locked = Boolean(s?.vaultLocked);
    railComposeFab.disabled = locked;
    railComposeFab.style.opacity = locked ? '0.4' : '';
    railComposeFab.title = locked ? 'New Post — Unlock vault first' : 'New Post';
    mobileComposeBtn.disabled = locked;
    mobileComposeBtn.style.opacity = locked ? '0.4' : '';
    mobileComposeBtn.title = locked ? 'New Post — Unlock vault first' : 'New Post';
  };
  syncComposeVaultLock();
  const unsubComposeVaultLock = authStore.subscribe((next) => syncComposeVaultLock(next));

  const offRecentPostsSync = onSanctuaryEvent('sanctuary:online', () => {
    void syncRecentUserPostsToSanctuary().catch(() => {});
  });
  const offSocialVaultSync = onSanctuaryEvent('sanctuary:online', () => {
    if (!initialBootVaultSyncDone) return;
    void refreshKeePassStatus()
      .then(() => syncSocialAccountsWithServer())
      .then(() => {
        if (authStore.get().accounts.length > 0) {
          return refreshActivityNotifications().catch(() => {});
        }
        return undefined;
      })
      .catch((err) => {
        console.error('[social vault] Could not sync accounts with Sanctuary:', err);
      });
  });
  const offVaultChangedSync = onSanctuaryEvent('sanctuary:vault-changed', (e) => {
    const detail = e?.detail || {};
    if (detail.locked === true || detail.unlocked === false) {
      if (!isBrowserOnlyWindow && connectionStore.get().mode === 'online') {
        void fetchAuthStatus()
          .then((st) => ensureAuthGateForStatus(st))
          .catch(() => {});
      }
      return;
    }
    if (!detail.unlocked) return;
    if (detail.authStatus?.signedIn === true) {
      authGateHandle?.destroy?.();
      authGateHandle = null;
    } else if (!isBrowserOnlyWindow && connectionStore.get().mode === 'online') {
      void fetchAuthStatus()
        .then((st) => ensureAuthGateForStatus(st))
        .catch(() => {});
    }
    void syncSocialAccountsWithServer()
      .then(() => {
        if (authStore.get().accounts.length > 0) {
          return refreshActivityNotifications().catch(() => {});
        }
        return undefined;
      })
      .catch(() => {});
    void syncComposeDraftsWithServer().catch(() => {});
    void syncBrowserBookmarksWithServer().catch(() => {});
    void syncLinkedPostsWithSanctuary().catch(() => {});
  });
  const offDraftsSync = onSanctuaryEvent('sanctuary:online', () => {
    void syncComposeDraftsWithServer().catch(() => {});
  });
  const offLinkedPostSync = onSanctuaryEvent('sanctuary:online', () => {
    void (async () => {
      try {
        await syncLinkedPostsWithSanctuary();
        await recoverUniqueCrossPostLinks();
      } catch (err) {
        console.error('[social links] Could not sync cross-post mappings with Sanctuary:', err);
      }
    })();
  });
  const offBookmarkSync = onSanctuaryEvent('sanctuary:online', () => {
    void syncBrowserBookmarksWithServer().catch(() => {});
    void syncSearchConfigWithServer().catch(() => {});
  });
  const initPromise = skipBackgroundInit
    ? Promise.resolve()
    : (async () => {
        if (isBrowserOnlyWindow) {
          await hydrateBrowserStore();
          await initSanctuaryConnection();
          resolveStartupReady?.();
          await Promise.allSettled([
            syncSearchConfigWithServer(),
            syncBrowserBookmarksWithServer(),
          ]);
          return;
        }
        const [savedCollapsed, hydratedBrowser] = await Promise.all([
          kvGet('sanctuary_dock_collapsed', false),
          hydrateBrowserStore(),
          hydrateAuthStore(),
          hydrateActivityStore(),
          hydrateOutbox(),
          hydrateFeedTuning(),
          hydrateCachedModeration().catch(() => {}),
          hydrateCachedFilters().catch(() => {}),
          hydrateMetricsLedger().catch(() => {}),
        ]);
        if (hydratedBrowser?.sanctuarySplitPct) {
          applySanctuarySplitWidth(hydratedBrowser.sanctuarySplitPct);
        }
        if (savedCollapsed === true) {
          isSanctuaryCollapsed = true;
          syncSanctuaryCollapseUi();
        }
        void fetchSocialBridgeStatus().catch(() => {});
        detachOutbox = attachOutboxAutoFlush();
        await initSanctuaryConnection();
        const bootAuthStatus = connectionStore.get().mode === 'online'
          ? await fetchAuthStatus().catch(() => null)
          : null;
        if (bootAuthStatus) {
          ensureAuthGateForStatus(bootAuthStatus);
        }
        await refreshKeePassStatus().catch(() => {});
        const handledOAuth = await handlePendingOAuthCallback();
        try {
          await syncSocialAccountsWithServer();
        } catch (err) {
          console.error('[social vault] Could not sync accounts with Sanctuary:', err);
        } finally {
          initialBootVaultSyncDone = true;
          resolveStartupReady?.();
        }
        void fetchKeywordFilters().catch(() => {});
        void syncBrowserBookmarksWithServer().catch(() => {});
        void syncSearchConfigWithServer().catch(() => {});
        void (async () => {
          try {
            await syncLinkedPostsWithSanctuary();
          } catch (err) {
            console.error('[social links] Could not sync cross-post mappings with Sanctuary:', err);
          }
          try {
            const result = await recoverUniqueCrossPostLinks();
            if (result.recovered > 0) {
              console.info(`[social links] Recovered ${result.recovered} historical cross-post mapping(s).`);
            }
          } catch (err) {
            console.error('[social links] Could not recover historical cross-post mappings:', err);
          }
        })();
        void syncRecentUserPostsToSanctuary().catch(() => {});

        if ((authStore.get().accounts || []).length > 0) {
          void refreshActivityNotifications({
            limit: 40,
            markSeen: activeTab === 'activity',
            background: true,
          }).catch(() => {});
        }
        let prevAccSig = (authStore.get().accounts || []).map((a) => a.id).join(',');
        unsubAuthActivity = authStore.subscribe((st) => {
          const sig = (st?.accounts || []).map((a) => a.id).join(',');
          if (sig !== prevAccSig) {
            prevAccSig = sig;
            if ((st?.accounts || []).length > 0) {
              void refreshActivityNotifications({
                limit: 40,
                markSeen: activeTab === 'activity',
                background: true,
              }).catch(() => {});
            }
          }
        });
        activityPollTimer = setInterval(() => {
          if ((authStore.get().accounts || []).length > 0 && doc.visibilityState !== 'hidden') {
            void refreshActivityNotifications({
              limit: 40,
              markSeen: activeTab === 'activity',
              background: true,
            }).catch(() => {});
          }
        }, 90_000);
        onVisibilityActivityCheck = () => {
          if (doc.visibilityState === 'visible' && (authStore.get().accounts || []).length > 0) {
            void refreshActivityNotifications({
              limit: 40,
              markSeen: activeTab === 'activity',
              background: true,
            }).catch(() => {});
          }
        };
        doc.addEventListener?.('visibilitychange', onVisibilityActivityCheck);

        const isNativeCapacitor = Boolean(globalThis.Capacitor?.isNativePlatform?.());
        const loc = globalThis.location;
        const canRegisterSw =
          !isNativeCapacitor &&
          typeof navigator !== 'undefined' &&
          'serviceWorker' in navigator &&
          Boolean(loc) &&
          (loc.protocol === 'https:' || loc.hostname === 'localhost' || loc.hostname === '127.0.0.1');

        if (canRegisterSw) {
          navigator.serviceWorker
            .register('./sw.js', { type: 'module', updateViaCache: 'none' })
            .then((reg) => reg?.update?.()?.catch?.(() => {}))
            .catch((err) => {
              console.warn('Service worker registration failed:', err);
            });
        }

        if (globalThis.location?.search) {
          const sp = new URLSearchParams(globalThis.location.search);
          const sharedText = [sp.get('title'), sp.get('text'), sp.get('url')].filter(Boolean).join('\n');
          if (sharedText && !sp.get('code')) {
            prefillFromUserBubble({ text: sharedText });
          }
        }
        if (handledOAuth) {
          openUserAccountsModal();
        }
      })();

  function extractHashtagFromAnchor(anchor, parsed) {
    const cls = String(anchor.className || '');
    const rel = String(anchor.getAttribute('rel') || '');
    const text = String(anchor.textContent || '').trim();
    const isTaggedEl =
      /\bhashtag\b/i.test(cls)
      || rel.split(/\s+/).some((t) => t.toLowerCase() === 'tag');
    const pathMatch = parsed.pathname.match(/^\/(?:tags?|hashtag)\/([^/?#]+)/i);
    if (!isTaggedEl && !pathMatch) return '';
    let raw = '';
    if (pathMatch?.[1]) {
      try {
        raw = decodeURIComponent(pathMatch[1]);
      } catch {
        raw = pathMatch[1];
      }
    } else if (text.startsWith('#')) {
      raw = text;
    }
    const clean = raw.replace(/^#+/, '').trim();
    if (!clean || /\s/.test(clean)) return '';
    return clean;
  }

  function extractMentionActorFromAnchor(anchor, parsed) {
    const clsTokens = String(anchor.className || '').split(' ').filter(Boolean);
    const isMentionEl = clsTokens.includes('mention') || clsTokens.includes('u-url');
    const host = parsed.hostname.toLowerCase();
    const segs = parsed.pathname.split('/').filter(Boolean);

    if (isMentionEl && segs.length === 1 && segs[0].startsWith('@')) {
      let user = segs[0].slice(1);
      try {
        user = decodeURIComponent(user);
      } catch {
        // Keep raw user
      }
      const handle = user.includes('@') ? user : `${user}@${host}`;
      return {
        handle,
        protocol: 'mastodon',
        url: parsed.href,
      };
    }

    return null;
  }

  function handleExternalLinkClick(event) {
    const targetEl = event.target?.nodeType === 1 ? event.target : event.target?.parentElement;
    const anchor = targetEl?.closest?.('a[href]');
    if (!anchor || anchor.hasAttribute('download')) return;
    const rawHref = anchor.getAttribute('href') || '';
    if (!rawHref || rawHref.startsWith('#')) return;
    let parsed;
    try {
      parsed = new URL(rawHref, globalThis.location?.href || 'http://127.0.0.1');
    } catch {
      return;
    }
    const scheme = parsed.protocol.toLowerCase();
    if (scheme !== 'https:' && scheme !== 'http:') return;
    const curOrigin = globalThis.location?.origin || '';
    if (curOrigin && parsed.origin === curOrigin) return;

    const hashtag = extractHashtagFromAnchor(anchor, parsed);
    if (hashtag) {
      event.preventDefault();
      navigateToTab('home');
      doc.dispatchEvent(new CustomEvent('sanctuary:open-hashtag', { detail: { tag: hashtag } }));
      return;
    }

    const activate = !(event.ctrlKey || event.metaKey || event.button === 1);
    const mentionActor = extractMentionActorFromAnchor(anchor, parsed);
    if (mentionActor && activate) {
      event.preventDefault();
      handleSelectAuthor(mentionActor, null);
      return;
    }

    if (activate && !anchor.dataset?.openExternal && !String(anchor.className || '').includes('ext-link')) {
      const socialPost = parseSocialPostItemFromUrl(parsed.href);
      if (socialPost) {
        event.preventDefault();
        openPostThread(socialPost);
        return;
      }
    }

    event.preventDefault();
    openExternalInBrowser(parsed.href, { activate });
  }
  doc.addEventListener('click', handleExternalLinkClick, true);
  const handleOpenDmEvent = (e) => {
    if (e?.detail) openDirectMessageToAuthor(e.detail);
  };
  const handleOpenPostEvent = (e) => {
    if (e?.detail) openPostThread(e.detail);
  };
  const handleOpenArchiveEvent = (e) => {
    const entryId = e?.detail?.entryId || (typeof e?.detail === 'string' ? e.detail : null);
    if (activeTab === 'archive' && typeof activeScreenHandle?.selectEntry === 'function') {
      if (entryId) void activeScreenHandle.selectEntry(entryId);
      return;
    }
    archiveNavPayload = entryId ? { entryId } : {};
    navigateToTab('archive');
  };
  doc.addEventListener('sanctuary:open-dm', handleOpenDmEvent);
  doc.addEventListener('sanctuary:open-post', handleOpenPostEvent);
  doc.addEventListener('sanctuary:open-archive', handleOpenArchiveEvent);
  const hostOpenInBrowser = (url, opts) => openExternalInBrowser(url, { activate: true, ...opts });
  const hostOpenExternalPopup = (url) => {
    const clean = String(url || '').trim();
    if (!clean) return;
    if (/^sanctuary:\/\//i.test(clean)) {
      void openSanctuaryUri(clean);
      return;
    }
    try {
      const popupUrl = new URL('/', globalThis.location?.origin || 'http://127.0.0.1:5000');
      popupUrl.searchParams.set('browserPopup', '1');
      popupUrl.searchParams.set('popupUrl', clean);
      const win = globalThis.open?.(
        popupUrl.href,
        `sanctuary_ext_${Date.now()}`,
        'popup=yes,width=1120,height=780,resizable=yes,scrollbars=yes'
      );
      if (win) {
        win.focus?.();
        return;
      }
    } catch {}
    hostOpenInBrowser(clean);
  };
  globalThis.__sanctuaryOpenInBrowser = hostOpenInBrowser;
  globalThis.__sanctuaryOpenExternalPopup = hostOpenExternalPopup;
  try {
    const _params = new URLSearchParams(globalThis.location?.search || '');
    const _initialExternalUrl = (_params.get('open_url') || '').trim();
    if (_initialExternalUrl) {
      _params.delete('open_url');
      const _cleanSearch = _params.toString();
      const _nextHref = `${globalThis.location.pathname}${_cleanSearch ? `?${_cleanSearch}` : ''}${globalThis.location.hash || ''}`;
      globalThis.history?.replaceState?.(null, '', _nextHref);
      setTimeout(() => hostOpenInBrowser(_initialExternalUrl), 50);
    }
  } catch {}
  const unsubBrowserHostNav = subscribeBrowserHostEvents((evt) => {
    if (!evt) return;
    if (evt.type === 'context-action') {
      if (evt.action === 'view-image' && evt.mediaUrl) {
        const imgTitle = String(evt.title || '').trim() || 'Image';
        openMediaLightbox(evt.mediaUrl, {
          isSocial: true,
          alt: imgTitle,
          prompt: imgTitle,
          galleryItems: [{ url: evt.mediaUrl, prompt: imgTitle }],
        });
        return;
      }
      if (evt.action === 'open-image-tab' && evt.mediaUrl) {
        const mediaUrl = String(evt.mediaUrl || '').trim();
        const imgTitle = String(evt.title || '').trim() || 'Image';
        if (/^blob:/i.test(mediaUrl)) {
          void (async () => {
            try {
              const res = await globalThis.fetch(mediaUrl);
              const blob = await res.blob();
              const dataUrl = await new Promise((resolve, reject) => {
                const reader = new globalThis.FileReader();
                reader.onload = () => resolve(String(reader.result || ''));
                reader.onerror = () => reject(reader.error || new Error('Blob read failed'));
                reader.readAsDataURL(blob);
              });
              if (dataUrl && /^data:image\//i.test(dataUrl)) {
                hostOpenInBrowser(dataUrl, { title: imgTitle });
                return;
              }
            } catch {}
            openMediaLightbox(mediaUrl, { alt: imgTitle });
          })();
        } else if (/^(?:https?:|data:image\/)/i.test(mediaUrl)) {
          hostOpenInBrowser(mediaUrl, { title: imgTitle });
        } else {
          openMediaLightbox(mediaUrl, { alt: imgTitle });
        }
        return;
      }
      if (evt.action === 'search-selection' && evt.text) {
        ensureBrowserScreenMounted();
        browserScreenHandle?.submitSearchOrUrl?.(evt.text);
        if (activeTab !== 'browser') {
          navigateToTab('browser');
        }
        browserScreenHandle?.syncViewport?.();
        return;
      }
      if (isBrowserOnlyWindow) return;
      if (evt.action === 'toggle-bookmark') {
        ensureBrowserScreenMounted();
        void browserScreenHandle?.toggleBookmarkForTab?.(evt.tabId, {
          url: evt.url,
          title: evt.title,
        });
        return;
      }
      if (evt.action === 'ask-sanctuary') {
        if (evt.isShell && evt.text) {
          askSanctuaryAboutPost({
            authorName: 'Selected Text',
            authorHandle: 'sanctuary',
            text: String(evt.text).slice(0, 1200),
            mediaUrl: '',
            mediaAlt: '',
            url: '',
            network: 'web',
          });
          return;
        }
        ensureBrowserScreenMounted();
        void browserScreenHandle?.askSanctuaryForTab?.(evt.tabId, {
          selectionText: evt.text || '',
        });
        return;
      }
      if (evt.action === 'clip-databank') {
        ensureBrowserScreenMounted();
        void browserScreenHandle?.clipTabToDataBankById?.(evt.tabId, {
          selectionText: evt.text || '',
        });
        return;
      }
      return;
    }
    if (evt.type !== 'open-tab' || (!evt.url && !evt.nativeReady)) return;
    const wasMounted = Boolean(browserScreenHandle);
    ensureBrowserScreenMounted();
    if (!wasMounted) {
      const rawUrl = String(evt.url || '').trim();
      const clean = rawUrl ? stripTrackingParams(rawUrl) : NEWTAB_URL;
      openBrowserTab(clean, {
        id: evt.tabId ? String(evt.tabId) : '',
        activate: evt.activate !== false,
        inSplit: Boolean(evt.split),
        nativePending: Boolean(evt.nativeReady && clean === NEWTAB_URL),
      });
    }
    if (evt.activate !== false && activeTab !== 'browser') {
      navigateToTab('browser');
    }
    browserScreenHandle?.syncViewport?.();
  });

  setWorkspaceController({
    openPane(paneId, params = {}) {
      const def = getPane(paneId);
      const navTab = def?.navId === 'feed' ? 'home' : (def?.navId || paneId);
      navigateToTab(navTab);
      return { paneId, params };
    },
    closePane() {
      return false;
    },
    getActivePaneId() {
      return activeTab;
    },
    resizePane(instanceId, rect) {
      return paneHost.resizePane(instanceId, rect);
    },
  });

  const offOpenMessagesThread = onSanctuaryEvent('sanctuary:open-messages-thread', (ev) => {
    const payload = ev?.detail || {};
    const proto = String(payload?.protocol || '').toLowerCase();
    if (proto === 'matrix' || proto === 'fediverse' || proto === 'mastodon') {
      if (payload?.recipient || payload?.handle || payload?.roomId) {
        void openMessageAuthor(payload.recipient || payload);
        return;
      }
    }
    navigateToTab('messages');
  });

  return {
    navigateToTab,
    openInBrowser: (url, opts) => openExternalInBrowser(url, opts),
    toggleSanctuaryCollapsed: () => setSanctuaryCollapsed(!isSanctuaryCollapsed),
    composeCtrl,
    sanctuaryCtrl,
    paneHost,
    initPromise,
    destroy() {
      setWorkspaceController(null);
      paneHost.destroyAll();
      if (globalThis.__sanctuaryOpenInBrowser === hostOpenInBrowser) {
        delete globalThis.__sanctuaryOpenInBrowser;
      }
      if (globalThis.__sanctuaryOpenExternalPopup === hostOpenExternalPopup) {
        delete globalThis.__sanctuaryOpenExternalPopup;
      }
      unsubBrowserHostNav();
      doc.removeEventListener('click', handleExternalLinkClick, true);
      doc.removeEventListener('sanctuary:open-dm', handleOpenDmEvent);
      doc.removeEventListener('sanctuary:open-post', handleOpenPostEvent);
      doc.removeEventListener('sanctuary:open-archive', handleOpenArchiveEvent);
      if (onVisibilityActivityCheck) doc.removeEventListener?.('visibilitychange', onVisibilityActivityCheck);
      if (activityPollTimer) clearInterval(activityPollTimer);
      unsubAuthActivity();
      unsubActivityBadge();
      globalThis.removeEventListener?.('sanctuary:request-unlock', onRequestUnlock);
      globalThis.removeEventListener?.('sanctuary:share-to-program', onShareToProgram);
      globalThis.removeEventListener?.('sanctuary:navigate-tab', onNavigateTab);
      unsubComposeVaultLock();
      unsubRailUser();
      authGateHandle?.destroy?.();
      authGateHandle = null;
      closePostThread({ restoreScroll: false });
      feedScreenHandle?.destroy?.();
      browserScreenHandle?.destroy?.();
      oasisScreenHandle?.destroy?.();
      activeScreenHandle?.destroy?.();
      activeDmDockHandle?.destroy?.();
      sanctuaryCtrl.destroy();
      composeCtrl.destroy();
      detachOutbox();
      offRecentPostsSync();
      offSocialVaultSync();
      offVaultChangedSync();
      offDraftsSync();
      offLinkedPostSync();
      offBookmarkSync();
      offOpenMessagesThread();
    },
  };
}

// Auto-mount in browser / pywebview / APK unless disabled by tests
const autoMountEl = globalThis.document?.getElementById?.('app-shell');
if (autoMountEl && !globalThis.__SANCTUARY_NO_AUTOBOOT) {
  createAppShell(autoMountEl);
}
