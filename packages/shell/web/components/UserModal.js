import { createUserIconSvg, DEFAULT_AVATAR_DATA_URI } from '#shell/constants/avatars.js';
import { formatApiErrorMessage } from '#shell/queries/fetch/fetchWrapper.js';
import {
  fetchAuthStatus,
  signOutSanctuary,
} from '#shell/queries/nodeTransport.js';
import { connectionStore, emitSanctuaryEvent, onSanctuaryEvent } from '#shell/state/connectionStore.js';
import { lockShellVaultSession, setVaultStatusSnapshot, vaultStore } from '#shell/state/vaultStore.js';
import { ensureInstalledModulesRegistered } from '#shell/kernel/bootstrapModules.js';
import { dispatchIntent, getAccountProviders, getService } from '#shell/kernel/moduleRegistry.js';
import { kvSet } from '#shell/storage/nativeStore.js';
import { createClassicModalDialog } from '#shell/components/SanctuaryDialog.js';
import { openKeyBoxModal } from '#shell/components/KeyBoxModal.js';
import { promptUnlockVault } from '#shell/components/VaultUnlockModal.js';

const FALLBACK_AUTH_STORE = {
  get: () => ({ accounts: [], retryQueue: [], vaultLocked: false }),
  subscribe: () => () => {},
};

function _fediAuth() {
  ensureInstalledModulesRegistered();
  return getService('fediverse.auth', null);
}
function _fediClient() {
  ensureInstalledModulesRegistered();
  return getService('fediverse.socialClient', {});
}
function _fediQueries() {
  ensureInstalledModulesRegistered();
  return getService('fediverse.queries', {});
}
function _messagesUi() {
  ensureInstalledModulesRegistered();
  return getService('messages.ui', null);
}

const authStore = {
  get: () => _fediAuth()?.authStore?.get?.() || FALLBACK_AUTH_STORE.get(),
  subscribe: (fn) => (_fediAuth()?.authStore || FALLBACK_AUTH_STORE).subscribe(fn),
};
const getAccountCredentials = (...a) => _fediAuth()?.getAccountCredentials?.(...a) ?? Promise.resolve(null);
const removeSocialAccount = (...a) => _fediAuth()?.removeSocialAccount?.(...a);
const syncSocialAccountsWithServer = () => dispatchIntent('fediverse.syncAccounts');
const upsertSocialAccount = (...a) => _fediAuth()?.upsertSocialAccount?.(...a);

const loginMatrixWithSecret = (...a) => _fediQueries().loginMatrixWithSecret?.(...a);
const startMatrixOidcLogin = (...a) => _fediQueries().startMatrixOidcLogin?.(...a);
const buildOAuthAuthorizeUrl = (...a) => _fediQueries().buildOAuthAuthorizeUrl?.(...a);
const registerOAuthApp = (...a) => _fediQueries().registerOAuthApp?.(...a);
const verifyCredentials = (...a) => _fediQueries().verifyCredentials?.(...a);

const dismissBridgeRetry = (...a) => _fediClient().dismissBridgeRetry?.(...a);
const fetchSocialBridgeStatus = (...a) => _fediClient().fetchSocialBridgeStatus?.(...a);
const runBridgeRetry = (...a) => _fediClient().runBridgeRetry?.(...a);

/**
 * Resolve an ActivityPub server origin from a handle (you@fosstodon.org) or domain/URL.
 */
export function extractActivityPubInstance(rawInput) {
  let clean = String(rawInput || '').trim();
  if (!clean) return '';
  if (clean.includes('@') && !clean.includes('://')) {
    const parts = clean.split('@').filter(Boolean);
    clean = parts[parts.length - 1] || '';
  }
  return clean.replace(/\/+$/, '').trim();
}

const ACCOUNTS_SVG = createUserIconSvg({ size: 18, stroke: 'var(--primary-accent)', strokeWidth: 2.2 });

const DEFAULT_PROTOCOL_DESCRIPTIONS = {
  email: 'IMAP / SMTP or self-hosted Stalwart mailbox',
  fediverse: 'Open social web (Mastodon, Pixelfed, GoToSocial, Pleroma, Akkoma…)',
  matrix: 'Encrypted rooms & direct messages',
};

function resolveProtocolAccounts(accounts, providerId) {
  const list = Array.isArray(accounts) ? accounts : [];
  if (providerId === 'email') return list.filter((a) => a.platform === 'email');
  if (providerId === 'fediverse') return list.filter((a) => a.platform === 'fediverse' || a.platform === 'mastodon');
  return list.filter((a) => a.platform === providerId);
}

/**
 * Simplified, friendly Accounts panel:
 *  1. Primary Home Hero Card (Email identity + Sign Out + Manage Vault)
 *  2. Connected Protocols list driven by moduleRegistry.getAccountProviders()
 *     with on-demand drawers (zero form clutter, zero Mastodon-only branding).
 */
export function mountAccountsPanel(
  containerEl,
  {
    onAccountsUpdated,
    onOpenProjectTab,
    showDesc = false,
  } = {}
) {
  const doc = containerEl?.ownerDocument || globalThis.document;
  let closed = false;
  let authStatus = vaultStore.get().authStatus || null;
  let authBusy = false;
  let expandedProtocolId = null;
  let emailDrawerHandle = null;
  const missingSecretIds = new Set();

  async function refreshAccountCredentialPresence() {
    const s = authStore.get();
    if (s.vaultLocked) {
      missingSecretIds.clear();
      return;
    }
    const nextMissing = new Set();
    for (const acc of s.accounts || []) {
      if (!acc?.id) continue;
      const creds = await getAccountCredentials(acc.id).catch(() => null);
      if (!creds || Object.keys(creds).length === 0) {
        nextMissing.add(acc.id);
      }
    }
    const changed = nextMissing.size !== missingSecretIds.size
      || [...nextMissing].some((id) => !missingSecretIds.has(id));
    if (changed && !closed) {
      missingSecretIds.clear();
      for (const id of nextMissing) missingSecretIds.add(id);
      renderBody();
    }
  }

  const feedbackEl = doc.createElement('p');
  feedbackEl.className = 'classic-modal-status user-modal-feedback';
  feedbackEl.setAttribute('role', 'status');
  feedbackEl.setAttribute('aria-live', 'polite');
  feedbackEl.hidden = true;

  const bodyHost = doc.createElement('div');
  bodyHost.className = 'accounts-panel-body';

  containerEl.replaceChildren(feedbackEl, bodyHost);

  function setStatus(msg) {
    const clean = formatApiErrorMessage(msg);
    feedbackEl.textContent = clean;
    feedbackEl.hidden = !clean;
  }

  function buildActivityPubDrawer(s) {
    const form = doc.createElement('form');
    form.className = 'protocol-drawer-form';

    const instGroup = doc.createElement('div');
    instGroup.className = 'input-group';
    const instLbl = doc.createElement('label');
    instLbl.setAttribute('for', 'user-ap-instance');
    instLbl.textContent = 'Handle or ActivityPub server';
    const instIn = doc.createElement('input');
    instIn.type = 'text';
    instIn.id = 'user-ap-instance';
    instIn.className = 'onboarding-input';
    instIn.placeholder = 'you@fosstodon.org or pixelfed.social';
    instIn.setAttribute('autocorrect', 'off');
    instIn.setAttribute('autocapitalize', 'none');
    instIn.setAttribute('spellcheck', 'false');
    instGroup.append(instLbl, instIn);

    const advDetails = doc.createElement('details');
    advDetails.className = 'protocol-advanced-details';
    const advSummary = doc.createElement('summary');
    advSummary.textContent = 'Advanced: sign in with access token';
    const tokGroup = doc.createElement('div');
    tokGroup.className = 'input-group protocol-advanced-grid';
    const tokLbl = doc.createElement('label');
    tokLbl.setAttribute('for', 'user-ap-token');
    tokLbl.textContent = 'Access Token';
    const tokIn = doc.createElement('input');
    tokIn.type = 'password';
    tokIn.id = 'user-ap-token';
    tokIn.className = 'onboarding-input';
    tokIn.placeholder = 'Optional — leave blank for OAuth2 sign-in';
    tokGroup.append(tokLbl, tokIn);
    advDetails.append(advSummary, tokGroup);

    const actions = doc.createElement('div');
    actions.className = 'protocol-drawer-actions';
    const submitBtn = doc.createElement('button');
    submitBtn.type = 'submit';
    submitBtn.className = 'onboarding-btn';
    submitBtn.textContent = 'Continue with ActivityPub';
    const cancelBtn = doc.createElement('button');
    cancelBtn.type = 'button';
    cancelBtn.className = 'edit-btn edit-cancel-btn';
    cancelBtn.textContent = 'Cancel';
    cancelBtn.addEventListener('click', () => {
      expandedProtocolId = null;
      renderBody();
    });
    actions.append(submitBtn, cancelBtn);

    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const inst = extractActivityPubInstance(instIn.value);
      if (!inst) {
        setStatus('Enter your ActivityPub handle (e.g. you@fosstodon.org) or server domain.');
        return;
      }
      const tok = tokIn.value.trim();
      submitBtn.disabled = true;
      try {
        if (tok) {
          const profile = await verifyCredentials({ instanceUrl: inst, accessToken: tok });
          const originHost = new URL(inst.includes('://') ? inst : `https://${inst}`).host;
          await upsertSocialAccount(
            {
              id: `fediverse:${profile.acct}`,
              platform: 'fediverse',
              instanceUrl: `https://${originHost}`,
              handle: profile.username,
              acct: profile.acct,
              displayName: profile.displayName || profile.username,
              avatar: profile.avatar || '',
              header: profile.header || '',
              url: profile.url || '',
              note: profile.note || '',
              noteText: profile.noteText || '',
              fields: profile.fields || [],
              locked: profile.locked,
              bot: profile.bot,
              discoverable: profile.discoverable,
              indexable: profile.indexable,
              hideCollections: profile.hideCollections,
              defaultVisibility: profile.defaultVisibility,
              defaultSensitive: profile.defaultSensitive,
              defaultLanguage: profile.defaultLanguage,
              attributionDomains: profile.attributionDomains || [],
              emojis: profile.emojis || [],
              followersCount: profile.followersCount,
              followingCount: profile.followingCount,
              statusesCount: profile.statusesCount,
              userId: profile.id,
            },
            { accessToken: tok }
          );
          tokIn.value = '';
          expandedProtocolId = null;
          setStatus(`Connected ActivityPub account @${profile.acct}.`);
          await onAccountsUpdated?.();
          renderBody();
        } else {
          const redirectUri = `${globalThis.location.origin}${globalThis.location.pathname}`;
          const safeWebsite = /^https:\/\//i.test(redirectUri) && !/^https:\/\/localhost\b/i.test(redirectUri)
            ? redirectUri
            : undefined;
          const app = await registerOAuthApp({
            instanceUrl: inst,
            redirectUri,
            scopes: 'read write follow push',
            website: safeWebsite,
          });
          await kvSet('pending_oauth_app', {
            instanceUrl: inst,
            clientId: app.client_id,
            clientSecret: app.client_secret,
            redirectUri,
          });
          const authUrl = buildOAuthAuthorizeUrl({
            instanceUrl: inst,
            clientId: app.client_id,
            redirectUri,
            scope: 'read write follow push',
          });
          globalThis.location.assign(authUrl);
        }
      } catch (err) {
        setStatus(err?.message || 'ActivityPub connection failed.');
      } finally {
        submitBtn.disabled = false;
      }
    });

    form.append(instGroup, advDetails, actions);
    return form;
  }

  function buildMatrixDrawer() {
    const form = doc.createElement('form');
    form.className = 'protocol-drawer-form';

    const mxIdGroup = doc.createElement('div');
    mxIdGroup.className = 'input-group';
    const mxIdLbl = doc.createElement('label');
    mxIdLbl.setAttribute('for', 'user-matrix-id');
    mxIdLbl.textContent = 'Matrix ID or Homeserver';
    const mxIdIn = doc.createElement('input');
    mxIdIn.type = 'text';
    mxIdIn.id = 'user-matrix-id';
    mxIdIn.className = 'onboarding-input';
    mxIdIn.placeholder = '@you:inference.coop or matrix.org';
    mxIdIn.setAttribute('autocorrect', 'off');
    mxIdIn.setAttribute('autocapitalize', 'none');
    mxIdIn.setAttribute('spellcheck', 'false');
    mxIdGroup.append(mxIdLbl, mxIdIn);

    const advDetails = doc.createElement('details');
    advDetails.className = 'protocol-advanced-details';
    const advSummary = doc.createElement('summary');
    advSummary.textContent = 'Advanced: sign in with password or token';
    const mxSecretGroup = doc.createElement('div');
    mxSecretGroup.className = 'input-group protocol-advanced-grid';
    const mxSecretLbl = doc.createElement('label');
    mxSecretLbl.setAttribute('for', 'user-matrix-secret');
    mxSecretLbl.textContent = 'Password or Access Token';
    const mxSecretIn = doc.createElement('input');
    mxSecretIn.type = 'password';
    mxSecretIn.id = 'user-matrix-secret';
    mxSecretIn.className = 'onboarding-input';
    mxSecretIn.placeholder = 'Optional — leave blank for SSO sign-in';
    mxSecretGroup.append(mxSecretLbl, mxSecretIn);
    advDetails.append(advSummary, mxSecretGroup);

    const actions = doc.createElement('div');
    actions.className = 'protocol-drawer-actions';
    const submitBtn = doc.createElement('button');
    submitBtn.type = 'submit';
    submitBtn.className = 'onboarding-btn';
    submitBtn.textContent = 'Continue with Matrix';
    const cancelBtn = doc.createElement('button');
    cancelBtn.type = 'button';
    cancelBtn.className = 'edit-btn edit-cancel-btn';
    cancelBtn.textContent = 'Cancel';
    cancelBtn.addEventListener('click', () => {
      expandedProtocolId = null;
      renderBody();
    });
    actions.append(submitBtn, cancelBtn);

    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const target = mxIdIn.value.trim();
      const secret = mxSecretIn.value.trim();
      if (!target) {
        setStatus('Enter your Matrix ID (e.g. @you:inference.coop) or homeserver URL.');
        return;
      }
      submitBtn.disabled = true;
      try {
        if (secret) {
          const { meta, secrets } = await loginMatrixWithSecret({
            homeserverInput: target,
            secret,
          });
          await upsertSocialAccount(meta, secrets);
          mxSecretIn.value = '';
          expandedProtocolId = null;
          setStatus(`Connected Matrix account ${meta.acct}.`);
          await onAccountsUpdated?.();
          renderBody();
        } else {
          const redirectUri = `${globalThis.location.origin}${globalThis.location.pathname}`;
          const { authorizeUrl, pendingState } = await startMatrixOidcLogin({
            homeserverInput: target,
            redirectUri,
          });
          await kvSet('pending_matrix_oauth', pendingState);
          globalThis.location.assign(authorizeUrl);
        }
      } catch (err) {
        setStatus(err?.message || 'Matrix connection failed.');
      } finally {
        submitBtn.disabled = false;
      }
    });

    form.append(mxIdGroup, advDetails, actions);
    return form;
  }

  function renderBody() {
    if (closed) return;
    emailDrawerHandle?.destroy?.();
    emailDrawerHandle = null;

    const s = authStore.get();
    const accounts = s.accounts || [];
    const retryQueue = s.retryQueue || [];

    const emailAcc = accounts.find((a) => a.platform === 'email') || null;
    const vaultId = String(
      authStatus?.identity?.vaultId
      || vaultStore.get().vaultId
      || authStatus?.vaultIdHint
      || ''
    ).trim();
    const primaryEmail = String(
      authStatus?.identity?.email
      || emailAcc?.email
      || emailAcc?.acct
      || vaultStore.get().primaryEmail
      || authStatus?.emailHint
      || ''
    ).trim();
    const displayName = String(
      authStatus?.identity?.displayName
      || vaultStore.get().displayName
      || authStatus?.displayNameHint
      || emailAcc?.displayName
      || 'Sanctuary'
    ).trim();
    const isUnlocked = authStatus ? Boolean(authStatus.unlocked) : !s.vaultLocked;

    const desc = showDesc ? doc.createElement('p') : null;
    if (desc) {
      desc.className = 'classic-modal-desc';
      desc.textContent = 'Your encrypted vault is your sovereign identity. Connect any open protocol you use below.';
    }

    const wrap = doc.createElement('div');
    wrap.className = 'classic-cards-stack';

    // 1. Sovereign Vault Identity Hero Card
    const heroCard = doc.createElement('div');
    heroCard.className = 'form-card-container account-hero-card';

    const heroMain = doc.createElement('div');
    heroMain.className = 'account-hero-main';

    const avatarEl = doc.createElement('div');
    avatarEl.className = 'account-hero-avatar';
    const fediAvatar = accounts.find((a) => a.avatar)?.avatar || '';
    if (fediAvatar) {
      const img = doc.createElement('img');
      img.src = fediAvatar;
      img.alt = '';
      img.addEventListener('error', () => {
        if (img.src !== DEFAULT_AVATAR_DATA_URI) img.src = DEFAULT_AVATAR_DATA_URI;
      });
      avatarEl.appendChild(img);
    } else {
      avatarEl.textContent = (displayName || 'S').charAt(0).toUpperCase();
    }

    const heroInfo = doc.createElement('div');
    heroInfo.className = 'account-hero-info';
    const heroTitleRow = doc.createElement('div');
    heroTitleRow.className = 'account-connected-title-row';
    const heroName = doc.createElement('strong');
    heroName.className = 'account-hero-name';
    heroName.textContent = displayName || 'Sanctuary';

    const heroBadge = doc.createElement('span');
    heroBadge.className = `status-badge ${isUnlocked ? 'status-online' : 'status-offline'}`;
    heroBadge.textContent = isUnlocked ? 'Signed in' : 'Locked';
    heroTitleRow.append(heroName, heroBadge);

    const heroSub = doc.createElement('span');
    heroSub.className = 'account-hero-email';
    const subParts = [];
    if (vaultId) subParts.push(vaultId);
    if (primaryEmail) subParts.push(primaryEmail);
    heroSub.textContent = subParts.length > 0 ? subParts.join(' · ') : 'Local encrypted vault identity';
    heroInfo.append(heroTitleRow, heroSub);
    heroMain.append(avatarEl, heroInfo);

    const heroActions = doc.createElement('div');
    heroActions.className = 'account-hero-actions';

    if (connectionStore.get().mode === 'online') {
      if (!isUnlocked) {
        const unlockBtn = doc.createElement('button');
        unlockBtn.type = 'button';
        unlockBtn.className = 'btn-sleek-pill';
        unlockBtn.textContent = 'Sign In';
        unlockBtn.addEventListener('click', () => {
          promptUnlockVault({
            title: 'Sign in to Sanctuary',
            message: 'Enter your Sanctuary password to unlock your account:',
            onUnlocked: async () => {
              await refreshModalAuthStatus();
              setStatus('');
            },
          });
        });
        heroActions.appendChild(unlockBtn);
      } else {
        const vaultBtn = doc.createElement('button');
        vaultBtn.type = 'button';
        vaultBtn.className = 'edit-btn';
        vaultBtn.textContent = 'Vault…';
        vaultBtn.title = 'Manage encrypted vault, backup, or master password';
        vaultBtn.addEventListener('click', () => {
          openKeyBoxModal({
            onChanged: async () => {
              await refreshModalAuthStatus();
            },
          });
        });

        const signOutBtn = doc.createElement('button');
        signOutBtn.type = 'button';
        signOutBtn.className = 'edit-btn edit-cancel-btn';
        signOutBtn.textContent = authBusy ? 'Signing out…' : 'Sign Out';
        signOutBtn.disabled = authBusy;
        signOutBtn.addEventListener('click', async () => {
          authBusy = true;
          renderBody();
          try {
            const nextStatus = await signOutSanctuary();
            authStatus = nextStatus;
            setVaultStatusSnapshot(nextStatus);
            await lockShellVaultSession({ signedOut: true });
            emitSanctuaryEvent('sanctuary:vault-changed', { locked: true, unlocked: false, signedOut: true });
          } catch (err) {
            setStatus(err?.message || 'Failed to sign out.');
          } finally {
            authBusy = false;
            if (!closed) renderBody();
          }
        });

        heroActions.append(vaultBtn, signOutBtn);
      }
    }

    heroCard.append(heroMain, heroActions);
    wrap.appendChild(heroCard);

    // 2. Connected Protocols (Dynamic via moduleRegistry.getAccountProviders())
    ensureInstalledModulesRegistered();
    const providers = getAccountProviders();
    const normalizedProviders = providers.length > 0
      ? providers
      : [
          { id: 'email', label: 'Email', order: 5 },
          { id: 'fediverse', label: 'ActivityPub', order: 10 },
          { id: 'matrix', label: 'Matrix', order: 20 },
        ];

    const protocolsBox = doc.createElement('div');
    protocolsBox.className = 'form-card-container';

    const protoHead = doc.createElement('div');
    protoHead.className = 'modal-section-header';
    const protoTitle = doc.createElement('span');
    protoTitle.textContent = 'Connected Protocols';
    protoHead.appendChild(protoTitle);
    protocolsBox.appendChild(protoHead);

    const protoList = doc.createElement('div');
    protoList.className = 'protocol-list';

    for (const provider of normalizedProviders) {
      const pid = provider.id;
      const label = pid === 'email'
        ? 'Email'
        : (pid === 'fediverse' ? 'ActivityPub' : (provider.label || pid));
      const matched = resolveProtocolAccounts(accounts, pid);
      const isExpanded = expandedProtocolId === pid;

      const itemWrap = doc.createElement('div');
      itemWrap.className = 'protocol-item';
      itemWrap.dataset.protocol = pid;

      const row = doc.createElement('div');
      row.className = 'protocol-row';

      const infoCol = doc.createElement('div');
      infoCol.className = 'protocol-row-info';

      const titleLine = doc.createElement('div');
      titleLine.className = 'account-connected-title-row';
      const titleStrong = doc.createElement('strong');
      titleStrong.className = 'account-connected-name';
      titleStrong.textContent = label;

      const badge = doc.createElement('span');
      const hasMissing = matched.some((a) => !s.vaultLocked && missingSecretIds.has(a.id));
      if (pid === 'email') {
        badge.className = `post-protocol-badge${primaryEmail ? '' : ' is-muted'}`;
        badge.textContent = primaryEmail ? 'Connected' : 'Not connected';
      } else if (matched.length > 0) {
        badge.className = 'post-protocol-badge';
        badge.textContent = hasMissing ? 'Reconnect needed' : 'Connected';
      } else {
        badge.className = 'post-protocol-badge is-muted';
        badge.textContent = 'Not connected';
      }
      titleLine.append(titleStrong, badge);

      const subtitle = doc.createElement('span');
      subtitle.className = 'classic-card-subtext';
      if (pid === 'email') {
        subtitle.textContent = primaryEmail || DEFAULT_PROTOCOL_DESCRIPTIONS.email;
      } else if (matched.length > 0) {
        subtitle.textContent = matched
          .map((a) => {
            const raw = String(a.acct || a.handle || a.email || '').trim();
            return pid === 'fediverse' ? `@${raw.replace(/^@/, '')}` : raw;
          })
          .join(', ');
      } else {
        subtitle.textContent = DEFAULT_PROTOCOL_DESCRIPTIONS[pid] || 'Open protocol account';
      }

      infoCol.append(titleLine, subtitle);

      const btnCol = doc.createElement('div');
      btnCol.className = 'protocol-row-actions';

      const toggleBtn = doc.createElement('button');
      toggleBtn.type = 'button';
      toggleBtn.className = matched.length > 0 || (pid === 'email' && primaryEmail) ? 'edit-btn' : 'btn-sleek-pill';
      toggleBtn.textContent = isExpanded
        ? 'Close'
        : (pid === 'email'
          ? (primaryEmail ? 'Edit' : 'Connect')
          : (matched.length > 0 ? '+ Add' : 'Connect'));
      toggleBtn.addEventListener('click', () => {
        expandedProtocolId = isExpanded ? null : pid;
        setStatus('');
        renderBody();
      });
      btnCol.appendChild(toggleBtn);

      row.append(infoCol, btnCol);
      itemWrap.appendChild(row);

      // Connected accounts chips/disconnect controls for non-email protocols
      if (pid !== 'email' && matched.length > 0) {
        const linkedWrap = doc.createElement('div');
        linkedWrap.className = 'protocol-linked-accounts';
        for (const acc of matched) {
          const chip = doc.createElement('div');
          chip.className = 'protocol-linked-chip';
          const handleSpan = doc.createElement('span');
          const raw = String(acc.acct || acc.handle || '').trim();
          handleSpan.textContent = pid === 'fediverse' ? `@${raw.replace(/^@/, '')}` : raw;

          const discBtn = doc.createElement('button');
          discBtn.type = 'button';
          discBtn.className = 'edit-btn edit-cancel-btn protocol-disconnect-btn';
          discBtn.textContent = 'Disconnect';
          discBtn.addEventListener('click', async () => {
            await removeSocialAccount(acc.id);
            setStatus(`Disconnected ${raw}.`);
            await onAccountsUpdated?.();
            renderBody();
          });
          chip.append(handleSpan, discBtn);
          linkedWrap.appendChild(chip);
        }
        itemWrap.appendChild(linkedWrap);
      }

      // Expandable inline protocol drawer (only when user clicks Connect / Edit)
      if (isExpanded) {
        const drawer = doc.createElement('div');
        drawer.className = 'protocol-drawer';
        if (pid === 'email') {
          const mountEmail = _messagesUi()?.mountIdentityAndEmailSection;
          if (typeof mountEmail === 'function') {
            emailDrawerHandle = mountEmail(drawer, {
              compact: true,
              onAccountsUpdated: async () => {
                await syncSocialAccountsWithServer();
                await refreshModalAuthStatus();
                await onAccountsUpdated?.();
              },
              onEmailConnected: () => {
                expandedProtocolId = null;
                renderBody();
              },
            });
          } else {
            const p = doc.createElement('p');
            p.className = 'classic-card-subtext';
            p.textContent = 'Messages module is not installed.';
            drawer.appendChild(p);
          }
        } else if (pid === 'fediverse') {
          drawer.appendChild(buildActivityPubDrawer(s));
        } else if (pid === 'matrix') {
          drawer.appendChild(buildMatrixDrawer());
        } else {
          const p = doc.createElement('p');
          p.className = 'classic-card-subtext';
          p.textContent = `${label} connection flow is managed by its module.`;
          drawer.appendChild(p);
        }
        itemWrap.appendChild(drawer);
      }

      protoList.appendChild(itemWrap);
    }

    protocolsBox.appendChild(protoList);
    wrap.appendChild(protocolsBox);

    // 3. Pending Bridge Retries (only shown when non-empty)
    if (retryQueue.length > 0) {
      const retryBox = doc.createElement('div');
      retryBox.className = 'form-card-container';
      const rh4 = doc.createElement('div');
      rh4.className = 'modal-section-header';
      const rh4Title = doc.createElement('span');
      rh4Title.textContent = `Pending Retries (${retryQueue.length})`;
      rh4.appendChild(rh4Title);
      retryBox.appendChild(rh4);

      for (const r of retryQueue) {
        const row = doc.createElement('div');
        row.className = 'account-connected-row';
        const metaWrap = doc.createElement('div');
        metaWrap.className = 'account-connected-meta';
        const info = doc.createElement('div');
        info.className = 'account-connected-text';
        const title = doc.createElement('strong');
        title.className = 'account-connected-name';
        title.textContent = `${r.protocol} ${r.operation}`;
        const sub = doc.createElement('span');
        sub.className = 'classic-card-subtext retry-error-subtext';
        sub.textContent = formatApiErrorMessage(r.lastError, 'Temporary rate limit');
        info.append(title, sub);
        metaWrap.appendChild(info);

        const acts = doc.createElement('div');
        acts.className = 'classic-card-actions';
        const rBtn = doc.createElement('button');
        rBtn.type = 'button';
        rBtn.className = 'btn-sleek-pill';
        rBtn.textContent = 'Retry';
        rBtn.addEventListener('click', async () => {
          try {
            await runBridgeRetry(r.id);
            setStatus(`Retried ${r.protocol} ${r.operation}.`);
          } catch (err) {
            setStatus(err?.message || 'Retry failed.');
          }
          renderBody();
        });
        const dBtn = doc.createElement('button');
        dBtn.type = 'button';
        dBtn.className = 'edit-btn edit-cancel-btn';
        dBtn.textContent = 'Dismiss';
        dBtn.addEventListener('click', async () => {
          await dismissBridgeRetry(r.id);
          renderBody();
        });
        acts.append(rBtn, dBtn);
        row.append(metaWrap, acts);
        retryBox.appendChild(row);
      }
      wrap.appendChild(retryBox);
    }

    if (desc) {
      bodyHost.replaceChildren(desc, wrap);
    } else {
      bodyHost.replaceChildren(wrap);
    }
  }

  async function refreshModalAuthStatus() {
    if (connectionStore.get().mode !== 'online') return;
    try {
      const st = await fetchAuthStatus();
      if (!closed && st) {
        authStatus = st;
        setVaultStatusSnapshot(st);
        renderBody();
      }
    } catch {
      if (!closed) renderBody();
    }
  }

  const unsubAuth = authStore.subscribe(() => {
    if (!closed) {
      renderBody();
      void refreshAccountCredentialPresence();
    }
  });
  const offVault = onSanctuaryEvent('sanctuary:vault-changed', () => {
    void refreshModalAuthStatus();
    void refreshAccountCredentialPresence();
  });
  const offIdentity = onSanctuaryEvent('sanctuary:identity-updated', () => {
    void refreshModalAuthStatus();
  });

  renderBody();
  void refreshModalAuthStatus();
  void refreshAccountCredentialPresence();
  void fetchSocialBridgeStatus().catch(() => {});

  return {
    destroy() {
      closed = true;
      emailDrawerHandle?.destroy?.();
      emailDrawerHandle = null;
      unsubAuth();
      offVault();
      offIdentity();
    },
    refresh() {
      renderBody();
      void refreshModalAuthStatus();
      void refreshAccountCredentialPresence();
    },
  };
}

/**
 * Standalone Accounts modal wrapper around mountAccountsPanel().
 */
export function openUserModal({
  onAccountsUpdated,
} = {}) {
  const doc = globalThis.document;
  let panelHandle = null;

  const modal = createClassicModalDialog({
    id: 'user-accounts-dialog',
    maxWidth: '580px',
    onClose: () => {
      panelHandle?.destroy?.();
      modal.dialog.remove();
    },
  });

  const heading = doc.createElement('h3');
  heading.id = modal.titleId;
  heading.className = 'classic-modal-title';
  heading.innerHTML = `${ACCOUNTS_SVG}<span>Accounts</span>`;

  const scrollBody = doc.createElement('div');
  scrollBody.className = 'classic-modal-scroll-body';
  modal.card.append(heading, scrollBody);

  panelHandle = mountAccountsPanel(scrollBody, {
    onAccountsUpdated,
    showDesc: true,
    onOpenProjectTab: () => {
      modal.close();
      void dispatchIntent('shell.openSettings', { initialTab: 'project' });
    },
  });

  modal.open();
  return modal;
}
