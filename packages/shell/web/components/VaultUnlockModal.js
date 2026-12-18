import { formatApiErrorMessage } from '#shell/queries/fetch/fetchWrapper.js';
import {
  recoverStaleEncryptedFiles,
  unlockKeePassXC,
} from '#shell/queries/nodeTransport.js';
import { emitSanctuaryEvent } from '#shell/state/connectionStore.js';
import {
  notifyShellVaultUnlocked,
  setShellKeePassVaultMode,
} from '#shell/state/vaultStore.js';
import { dispatchIntent } from '#shell/kernel/moduleRegistry.js';
import { showAlert, showPrompt } from '#shell/components/SanctuaryDialog.js';

export function isPreviousVaultPasswordNeeded(err) {
  return Boolean(err?.data?.needs_previous_password || err?.body?.needs_previous_password)
    || String(err?.message || '').includes('previous Sanctuary vault');
}

export function promptPreviousVaultPassword(onPreviousPassword) {
  return showPrompt(
    'Migrate Previous Vault Key',
    'Your previous Sanctuary vault used a different master password. Enter it once to migrate your encrypted chat history and accounts:',
    '',
    async (prevPw) => {
      if (!prevPw) return;
      await onPreviousPassword(prevPw);
    },
    null,
    { inputType: 'password', placeholder: 'Previous vault password', confirmLabel: 'Migrate & Unlock' }
  );
}

export function promptRecoverStaleFiles(files, onDone = null) {
  const list = (files || []).slice(0, 6).join(', ');
  return showPrompt(
    'Recover Encrypted Files',
    `${files.length} file(s) were encrypted under your previous vault key and cannot be read (${list}). Enter the master password of your previous Sanctuary vault (social/data/sanctuary.kdbx) to re-encrypt them with your current vault:`,
    '',
    async (prevPw) => {
      if (!prevPw) return;
      try {
        const res = await recoverStaleEncryptedFiles(prevPw);
        const left = Array.isArray(res?.stale_encrypted_files) ? res.stale_encrypted_files.length : 0;
        if (res?.recovered > 0 && left === 0) {
          showAlert('Files Recovered', `Recovered ${res.recovered} file(s).`);
        } else {
          showAlert(
            'Recovery Incomplete',
            `Recovered ${res?.recovered || 0} file(s); ${left} still use an unknown key. That password may not belong to the vault that encrypted them.`
          );
        }
        await onDone?.(res);
      } catch (err) {
        showAlert('Recovery Failed', formatApiErrorMessage(err?.message, 'Could not recover files.'));
      }
    },
    null,
    { inputType: 'password', placeholder: 'Previous vault password', confirmLabel: 'Recover' }
  );
}

/**
 * Lightweight 1-field master-password prompt for unlocking the .kdbx vault on demand.
 */
export function promptUnlockVault({
  title = 'Unlock Vault',
  message = 'Enter your master password to unlock Sanctuary Vault (.kdbx):',
  onUnlocked = null,
} = {}) {
  const attemptUnlock = async (pw, previousPassword = '') => {
    try {
      const st = await unlockKeePassXC(pw, previousPassword ? { previousPassword } : {});
      await setShellKeePassVaultMode(st?.vault_mode === 'keepassxc');
      await dispatchIntent('fediverse.syncAccounts').catch(() => {});
      await dispatchIntent('vault.refreshStatus', { status: st }).catch(() => {});
      await notifyShellVaultUnlocked({ status: st, unlocked: true });
      emitSanctuaryEvent('sanctuary:vault-changed', { unlocked: true });
      await onUnlocked?.(st);
      if (!previousPassword && st?.stale_encrypted_files?.length) {
        promptRecoverStaleFiles(st.stale_encrypted_files);
      }
    } catch (err) {
      if (!previousPassword && isPreviousVaultPasswordNeeded(err)) {
        promptPreviousVaultPassword((prevPw) => attemptUnlock(pw, prevPw));
        return;
      }
      showAlert('Unlock Failed', formatApiErrorMessage(err?.message, 'Invalid master password.'));
    }
  };
  return showPrompt(
    title,
    message,
    '',
    async (pw) => {
      if (!pw) return;
      await attemptUnlock(pw);
    },
    null,
    { inputType: 'password', placeholder: 'Master password', confirmLabel: 'Unlock' }
  );
}
