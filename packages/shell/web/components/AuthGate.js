/**
 * Sovereign Vault-as-Identity Sign-In & Creation Gate.
 *
 * The encrypted .kdbx 4.0 vault IS your sovereign identity:
 * - First launch: Display Name + Password creates your local vault + Ed25519 identity.
 * - Returning launch: Password unlocks your vault and enters Sanctuary immediately.
 * Zero domains, zero external servers, zero guest bypasses.
 */

import { formatApiErrorMessage } from '#shell/queries/fetch/fetchWrapper.js';
import {
  signInWithEmail,
  signUpWithEmail,
} from '#shell/queries/nodeTransport.js';
import {
  notifyShellVaultUnlocked,
  setShellKeePassVaultMode,
  setVaultStatusSnapshot,
} from '#shell/state/vaultStore.js';
import { dispatchIntent } from '#shell/kernel/moduleRegistry.js';
import {
  isPreviousVaultPasswordNeeded,
  promptPreviousVaultPassword,
  promptRecoverStaleFiles,
} from '#shell/components/VaultUnlockModal.js';

const SANCTUARY_HEART_SVG = `<svg width="34" height="34" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12 21.35l-1.45-1.32C5.4 15.36 2 12.28 2 8.5 2 5.42 4.42 3 7.5 3c1.74 0 3.41.81 4.5 2.09C13.09 3.81 14.76 3 16.5 3 19.58 3 22 5.42 22 8.5c0 3.78-3.4 6.86-8.55 11.54L12 21.35z"/></svg>`;

function createField(doc, { id, label, type = 'text', placeholder = '', value = '', autocomplete = 'off', required = false }) {
  const grp = doc.createElement('div');
  grp.className = 'input-group';
  const lbl = doc.createElement('label');
  lbl.setAttribute('for', id);
  lbl.textContent = label;
  const inp = doc.createElement('input');
  inp.id = id;
  inp.type = type;
  inp.className = 'onboarding-input';
  inp.placeholder = placeholder;
  inp.value = value;
  inp.required = required;
  inp.setAttribute('autocomplete', autocomplete);
  inp.setAttribute('autocapitalize', type === 'text' ? 'words' : 'none');
  inp.setAttribute('autocorrect', 'off');
  inp.setAttribute('spellcheck', 'false');
  grp.append(lbl, inp);
  return { grp, inp };
}

export function mountAuthGate(
  hostEl,
  {
    initialStatus = null,
    onAuthenticated = null,
    doc: customDoc = null,
  } = {}
) {
  const doc = customDoc || hostEl?.ownerDocument || globalThis.document;
  if (!doc || !hostEl) return { destroy() {}, updateStatus() {} };

  let closed = false;
  let busy = false;
  let errorText = '';
  let pendingName = '';
  let pendingPassword = '';
  let status = initialStatus || {
    initialized: false,
    unlocked: false,
    signedIn: false,
    displayNameHint: '',
    vaultIdHint: '',
  };

  const backdrop = doc.createElement('div');
  backdrop.className = 'auth-gate-backdrop';
  backdrop.setAttribute('role', 'dialog');
  backdrop.setAttribute('aria-modal', 'true');
  backdrop.setAttribute('aria-labelledby', 'auth-gate-title');

  const card = doc.createElement('div');
  card.className = 'auth-gate-card';
  backdrop.appendChild(card);
  hostEl.appendChild(backdrop);

  async function finalizeAuth(nextStatus) {
    if (!nextStatus) return;
    setVaultStatusSnapshot(nextStatus);
    const vaultPayload = nextStatus.vault || nextStatus;
    await setShellKeePassVaultMode((vaultPayload?.vault_mode || nextStatus.vaultMode) === 'keepassxc');

    if (!nextStatus.signedIn) {
      status = nextStatus;
      busy = false;
      errorText = '';
      render();
      return;
    }

    await dispatchIntent('fediverse.syncAccounts').catch(() => {});
    await dispatchIntent('vault.refreshStatus', { status: vaultPayload }).catch(() => {});
    await notifyShellVaultUnlocked({ status: vaultPayload, authStatus: nextStatus, unlocked: true });
    if (Array.isArray(nextStatus.staleEncryptedFiles) && nextStatus.staleEncryptedFiles.length > 0) {
      promptRecoverStaleFiles(nextStatus.staleEncryptedFiles);
    }
    destroy();
    await onAuthenticated?.(nextStatus);
  }

  function renderHeader(title, subtitle, vaultIdHint = '') {
    const head = doc.createElement('div');
    head.className = 'auth-gate-header';
    const mark = doc.createElement('div');
    mark.className = 'auth-gate-mark';
    mark.innerHTML = SANCTUARY_HEART_SVG;
    const h1 = doc.createElement('h1');
    h1.id = 'auth-gate-title';
    h1.className = 'auth-gate-title';
    h1.textContent = title;
    head.append(mark, h1);
    if (subtitle) {
      const sub = doc.createElement('p');
      sub.className = 'auth-gate-subtitle';
      sub.textContent = subtitle;
      head.appendChild(sub);
    }
    if (vaultIdHint) {
      const idPill = doc.createElement('span');
      idPill.className = 'post-protocol-badge auth-gate-vault-id';
      idPill.textContent = vaultIdHint;
      head.appendChild(idPill);
    }
    return head;
  }

  function renderErrorBanner() {
    const el = doc.createElement('p');
    el.className = 'auth-gate-error';
    el.setAttribute('role', 'alert');
    el.hidden = !errorText;
    el.textContent = errorText;
    return el;
  }

  function renderSignInView() {
    const nameHint = String(status.displayNameHint || '').trim();
    const title = nameHint || 'Sanctuary';
    const head = renderHeader(
      title,
      '',
      status.vaultIdHint || ''
    );

    const form = doc.createElement('form');
    form.className = 'auth-gate-form';

    const passField = createField(doc, {
      id: 'auth-gate-password',
      label: 'Password',
      type: 'password',
      placeholder: 'Enter your vault password',
      value: busy ? pendingPassword : '',
      autocomplete: 'current-password',
      required: true,
    });
    passField.inp.disabled = busy;

    const submitBtn = doc.createElement('button');
    submitBtn.type = 'submit';
    submitBtn.className = 'onboarding-btn auth-gate-submit';
    submitBtn.disabled = busy;
    submitBtn.textContent = busy ? 'Unlocking…' : 'Sign in';

    const attemptSignIn = async (passwordVal, previousPassword = '') => {
      busy = true;
      pendingPassword = passwordVal;
      errorText = '';
      render();
      try {
        const res = await signInWithEmail({
          password: passwordVal,
          ...(previousPassword ? { previousPassword } : {}),
        });
        pendingPassword = '';
        await finalizeAuth(res);
      } catch (err) {
        if (!previousPassword && isPreviousVaultPasswordNeeded(err)) {
          busy = false;
          pendingPassword = '';
          render();
          promptPreviousVaultPassword((prevPw) => attemptSignIn(passwordVal, prevPw));
          return;
        }
        errorText = formatApiErrorMessage(err?.message, 'Invalid password.');
        busy = false;
        pendingPassword = '';
        render();
      }
    };

    form.addEventListener('submit', (e) => {
      e.preventDefault();
      if (busy) return;
      const passVal = passField.inp.value;
      if (!passVal) {
        errorText = 'Please enter your password.';
        render();
        return;
      }
      void attemptSignIn(passVal);
    });

    form.append(passField.grp, renderErrorBanner(), submitBtn);
    card.replaceChildren(head, form);

    if (!busy) setTimeout(() => passField.inp?.focus?.(), 0);
  }

  function renderCreateVaultView() {
    const head = renderHeader(
      'Create your Sanctuary',
      'Your local encrypted vault is your sovereign identity — no accounts, domains, or servers required.'
    );

    const form = doc.createElement('form');
    form.className = 'auth-gate-form';

    const nameField = createField(doc, {
      id: 'auth-signup-name',
      label: 'Your Name',
      placeholder: 'How Sanctuary knows you',
      value: busy ? pendingName : '',
      autocomplete: 'name',
      required: true,
    });
    nameField.inp.disabled = busy;

    const passField = createField(doc, {
      id: 'auth-signup-password',
      label: 'Password',
      type: 'password',
      placeholder: 'At least 8 characters (unlocks your vault)',
      value: busy ? pendingPassword : '',
      autocomplete: 'new-password',
      required: true,
    });
    passField.inp.disabled = busy;

    const submitBtn = doc.createElement('button');
    submitBtn.type = 'submit';
    submitBtn.className = 'onboarding-btn auth-gate-submit';
    submitBtn.disabled = busy;
    submitBtn.textContent = busy ? 'Creating Vault…' : 'Create Sanctuary';

    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      if (busy) return;
      const displayName = nameField.inp.value.trim();
      const password = passField.inp.value;
      if (!displayName) {
        errorText = 'Please enter your name.';
        render();
        return;
      }
      if (password.length < 8) {
        errorText = 'Password must be at least 8 characters.';
        render();
        return;
      }
      busy = true;
      pendingName = displayName;
      pendingPassword = password;
      errorText = '';
      render();
      try {
        const res = await signUpWithEmail({ displayName, password });
        pendingName = '';
        pendingPassword = '';
        await finalizeAuth(res);
      } catch (err) {
        errorText = formatApiErrorMessage(err?.message, 'Could not create your Sanctuary vault.');
        busy = false;
        pendingName = '';
        pendingPassword = '';
        render();
      }
    });

    form.append(nameField.grp, passField.grp, renderErrorBanner(), submitBtn);
    card.replaceChildren(head, form);

    if (!busy) setTimeout(() => nameField.inp?.focus?.(), 0);
  }

  function render() {
    if (closed) return;
    if (!status.initialized) {
      renderCreateVaultView();
    } else {
      renderSignInView();
    }
  }

  function destroy() {
    if (closed) return;
    closed = true;
    backdrop.remove();
  }

  render();

  return {
    el: backdrop,
    updateStatus(next) {
      if (closed || !next) return;
      status = next;
      render();
    },
    destroy,
  };
}
