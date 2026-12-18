/**
 * MessagesModule — Unified Communication Hub (Email via Stalwart/IMAP/SMTP + Matrix + ActivityPub DMs)
 * registered independently in the Shell Module Registry.
 */

import { mountMessagesHubScreen } from '#messages/app/messagesHub.js';
import { openEmailComposerModal } from '#messages/components/EmailComposerModal.js';
import { mountIdentityAndEmailSection } from '#messages/components/EmailOnboardingCard.js';
import {
  bindMessagesModuleHost,
  connectExistingEmail,
  fetchEmailFolders,
  fetchEmailThread,
  fetchEmailThreads,
  fetchMessagesAlerts,
  fetchUnifiedIdentity,
  provisionStalwartEmail,
  saveEmailDraftMessage,
  sendEmailMessage,
  updateEmailMessageFlags,
  updateUnifiedIdentity,
} from '#messages/queries/mailClient.js';
import { getService } from '#shell/kernel/moduleRegistry.js';
import { emitSanctuaryEvent } from '#shell/state/connectionStore.js';

const MESSAGES_SVG = `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"></path></svg>`;

function wrapScreen(mountFn) {
  return (container, _host, params = {}) => {
    const handle = mountFn(container, params);
    return {
      destroy() {
        if (typeof handle === 'function') handle();
        else handle?.destroy?.();
      },
      setTab(tab) {
        handle?.setTab?.(tab);
      },
      setProtocolFilter(proto) {
        handle?.setProtocolFilter?.(proto);
      },
      openEmailThread(opts) {
        return handle?.openEmailThread?.(opts);
      },
      openDirectRecipient(target) {
        return handle?.openDirectRecipient?.(target);
      },
    };
  };
}

export const MessagesModule = Object.freeze({
  id: 'messages',
  mountMessagesHubScreen,
  openEmailComposerModal,
  mountIdentityAndEmailSection,
  fetchUnifiedIdentity,
  updateUnifiedIdentity,
  provisionStalwartEmail,
  connectExistingEmail,
  fetchEmailFolders,
  fetchEmailThreads,
  fetchEmailThread,
  sendEmailMessage,
  saveEmailDraftMessage,
  updateEmailMessageFlags,
  fetchMessagesAlerts,
});

export const moduleManifest = {
  id: 'messages',
  title: 'Messages & Self-Hosted Email',
  version: '2.0.0',
  iconSvg: MESSAGES_SVG,
  capabilities: [
    'messages.hub',
    'messages.email',
    'messages.matrix',
    'messages.activitypub',
    'identity.anchor',
  ],
  onRegister(host) {
    bindMessagesModuleHost(host);
  },
  panes: [
    {
      id: 'messages.hub',
      navId: 'messages',
      title: 'Messages',
      iconSvg: MESSAGES_SVG,
      defaultPlacement: 'primary',
      order: 40,
      singleton: true,
      keepAlive: false,
      mount: wrapScreen(mountMessagesHubScreen),
    },
  ],
  intents: {
    'messages.openThread': (payload = {}) => {
      emitSanctuaryEvent('sanctuary:open-messages-thread', payload);
      return { opened: true, ...payload };
    },
    'messages.composeEmail': (payload = {}) => openEmailComposerModal(payload),
    'messages.refreshAlerts': (payload = {}) => fetchMessagesAlerts(payload),
  },
  accountProviders: [
    { id: 'email', label: 'Self-Hosted Email (Stalwart / IMAP)', order: 5 },
  ],
  services: {
    'messages.mail': {
      fetchUnifiedIdentity,
      updateUnifiedIdentity,
      provisionStalwartEmail,
      connectExistingEmail,
      fetchEmailFolders,
      fetchEmailThreads,
      fetchEmailThread,
      sendEmailMessage,
      saveEmailDraftMessage,
      updateEmailMessageFlags,
      fetchMessagesAlerts,
    },
    'messages.ui': {
      mountMessagesScreen: mountMessagesHubScreen,
      mountIdentityAndEmailSection,
      openEmailComposerModal,
      mountDirectMessageThread: (...a) => getService('fediverse.ui', {})?.mountDirectMessageThread?.(...a),
      getDirectConvoKey: (...a) => getService('fediverse.ui', {})?.getDirectConvoKey?.(...a) ?? '',
      resolveDirectConversationTarget: (...a) => getService('fediverse.ui', {})?.resolveDirectConversationTarget?.(...a) ?? null,
    },
  },
};

export default moduleManifest;
