import { openAuthorSheetModal } from '#fediverse/components/AuthorSheetModal.js';
import { openFeedTuningModal } from '#fediverse/components/FeedTuningModal.js';
import { createFediverseShareButton } from '#fediverse/components/FediverseShareButton.js';
import { parseSocialPostItemFromUrl } from '#fediverse/components/PostCard.js';
import { toUnifiedItem } from '#fediverse/core/schema/unifiedItem.js';
import {
  FeedModule,
  bindFeedModuleHost,
  fetchCommonsFeed,
  fetchCommonsInstances,
  fetchCommonsOverrides,
  saveCommonsOverrides,
} from '#fediverse/feedModule.js';
import {
  buildOAuthAuthorizeUrl,
  exchangeOAuthCode,
  registerOAuthApp,
  verifyCredentials,
} from '#fediverse/queries/fediverse.js';
import {
  completeMatrixOidcFlow,
  loginMatrixWithSecret,
  startMatrixOidcLogin,
} from '#fediverse/queries/matrix.js';
import * as socialClient from '#fediverse/queries/socialClient.js';
import {
  activityStore,
  hydrateActivityStore,
  markActivitySeen,
  refreshActivityNotifications,
} from '#fediverse/state/activityStore.js';
import {
  authStore,
  getAccountCredentials,
  hydrateAuthStore,
  lockSocialVaultSession,
  removeSocialAccount,
  setKeePassVaultMode,
  syncSocialAccountsWithServer,
  upsertSocialAccount,
} from '#fediverse/state/authStore.js';
import {
  openCompose,
  prefillFromUserBubble,
  syncComposeDraftsWithServer,
} from '#fediverse/state/composeStore.js';
import {
  feedStore,
  hydrateCachedFilters,
  hydrateCachedModeration,
  hydrateFeedTuning,
  syncFeedTuningFromSanctuary,
} from '#fediverse/state/feedStore.js';
import { hydrateMetricsLedger } from '#fediverse/state/metricsLedger.js';
import { mountActivityScreen } from '#fediverse/app/activity.js';
import { mountComposeModal } from '#fediverse/app/composeModal.js';
import { mountFeedScreen } from '#fediverse/app/feed.js';
import {
  getDirectConvoKey,
  mountDirectMessageThread,
  mountMessagesScreen,
  resolveDirectConversationTarget,
} from '#fediverse/app/messages.js';
import { renderPostThreadView } from '#fediverse/app/postThread.js';
import { mountProfileScreen, openEditPostDialog } from '#fediverse/app/profile.js';
import { mountSearchScreen } from '#fediverse/app/search.js';
import { emitSanctuaryEvent } from '#shell/state/connectionStore.js';

const HOME_SVG = `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 9l9-7 9 7v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"></path><polyline points="9 22 9 12 15 12 15 22"></polyline></svg>`;
const SEARCH_SVG = `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="8"></circle><line x1="21" y1="21" x2="16.65" y2="16.65"></line></svg>`;
const MESSAGES_SVG = `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"></path></svg>`;
const ACTIVITY_SVG = `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"></path><path d="M13.73 21a2 2 0 0 1-3.46 0"></path></svg>`;
const PROFILE_SVG = `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"></path><circle cx="12" cy="7" r="4"></circle></svg>`;

function wrapScreen(mountFn) {
  return (container, _host, params = {}) => {
    const handle = mountFn(container, params);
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
  };
}

export const moduleManifest = {
  id: 'fediverse',
  title: 'Fediverse & Matrix',
  version: '2.0.0',
  iconSvg: HOME_SVG,
  capabilities: [
    'feed.commons',
    'social.feed',
    'social.search',
    'social.compose',
    'social.messages',
    'social.moderation',
    'social.accounts',
  ],
  onRegister(host) {
    bindFeedModuleHost(host);
  },
  panes: [
    {
      id: 'fediverse.home',
      navId: 'feed',
      title: 'Home',
      iconSvg: HOME_SVG,
      defaultPlacement: 'primary',
      order: 20,
      singleton: true,
      keepAlive: false,
      mount: wrapScreen(mountFeedScreen),
    },
    {
      id: 'fediverse.search',
      navId: 'search',
      title: 'Search',
      iconSvg: SEARCH_SVG,
      defaultPlacement: 'primary',
      order: 30,
      singleton: true,
      keepAlive: false,
      mount: wrapScreen(mountSearchScreen),
    },
    {
      id: 'fediverse.messages',
      navId: 'messages',
      title: 'Messages',
      iconSvg: MESSAGES_SVG,
      defaultPlacement: 'primary',
      order: 40,
      singleton: true,
      keepAlive: false,
      mount: wrapScreen(mountMessagesScreen),
    },
    {
      id: 'fediverse.activity',
      navId: 'activity',
      title: 'Activity',
      iconSvg: ACTIVITY_SVG,
      defaultPlacement: 'primary',
      order: 70,
      singleton: true,
      keepAlive: false,
      mount: wrapScreen(mountActivityScreen),
    },
    {
      id: 'fediverse.profile',
      navId: 'profile',
      title: 'Profile',
      iconSvg: PROFILE_SVG,
      defaultPlacement: 'primary',
      order: 80,
      singleton: true,
      keepAlive: false,
      mount: wrapScreen(mountProfileScreen),
    },
  ],
  intents: {
    'social.composePost': (payload = {}) => {
      if (payload?.fromUserBubble) {
        return prefillFromUserBubble(payload.fromUserBubble);
      }
      return openCompose(payload);
    },
    'fediverse.syncAccounts': () => syncSocialAccountsWithServer(),
    'fediverse.syncFeedTuning': () => syncFeedTuningFromSanctuary(),
    'fediverse.openAuthorSheet': (payload = {}) => openAuthorSheetModal(payload),
    'fediverse.openFeedTuning': (payload = {}) => openFeedTuningModal(payload),
    'fediverse.refreshCommons': () => fetchCommonsInstances({ refresh: true }),
    'messages.openThread': (payload = {}) => {
      emitSanctuaryEvent('sanctuary:open-messages-thread', payload);
      return { opened: true, ...payload };
    },
  },
  archiveRenderers: [
    {
      kinds: ['saved_post', 'social_draft'],
      domain: 'fediverse',
      label: 'Posts & Drafts',
      icon: 'saved_post',
    },
  ],
  settingsTabs: [
    {
      id: 'accounts',
      label: 'Accounts',
      description: 'Primary email account, connected open protocols, and boundaries.',
      order: 30,
    },
  ],
  accountProviders: [
    { id: 'fediverse', label: 'ActivityPub', order: 10 },
    { id: 'matrix', label: 'Matrix', order: 20 },
  ],
  services: {
    'fediverse.commons': {
      FeedModule,
      fetchCommonsInstances,
      fetchCommonsOverrides,
      saveCommonsOverrides,
      fetchCommonsFeed,
    },
    'fediverse.auth': {
      authStore,
      getAccountCredentials,
      hydrateAuthStore,
      lockSocialVaultSession,
      removeSocialAccount,
      setKeePassVaultMode,
      syncSocialAccountsWithServer,
      upsertSocialAccount,
    },
    'fediverse.activity': {
      activityStore,
      hydrateActivityStore,
      markActivitySeen,
      refreshActivityNotifications,
    },
    'fediverse.compose': {
      openCompose,
      prefillFromUserBubble,
      syncComposeDraftsWithServer,
      mountComposeModal,
    },
    'fediverse.feed': {
      feedStore,
      hydrateCachedFilters,
      hydrateCachedModeration,
      hydrateFeedTuning,
      hydrateMetricsLedger,
      syncFeedTuningFromSanctuary,
    },
    'fediverse.socialClient': socialClient,
    'fediverse.queries': {
      loginMatrixWithSecret,
      startMatrixOidcLogin,
      completeMatrixOidcFlow,
      buildOAuthAuthorizeUrl,
      registerOAuthApp,
      exchangeOAuthCode,
      verifyCredentials,
    },
    'fediverse.ui': {
      createFediverseShareButton,
      openAuthorSheetModal,
      openFeedTuningModal,
      parseSocialPostItemFromUrl,
      toUnifiedItem,
      renderPostThreadView,
      openEditPostDialog,
      mountActivityScreen,
      mountFeedScreen,
      mountMessagesScreen,
      mountDirectMessageThread,
      getDirectConvoKey,
      resolveDirectConversationTarget,
      mountProfileScreen,
      mountSearchScreen,
    },
  },
};

export { FeedModule };
export default moduleManifest;
