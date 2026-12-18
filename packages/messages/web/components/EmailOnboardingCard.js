/**
 * Primary Email onboarding & server editor (Create Email via Stalwart or Connect Existing IMAP/SMTP).
 * Embeddable inside the Accounts Email drawer (compact=true) and the Messages hub empty state.
 */

import {
  connectExistingEmail,
  fetchUnifiedIdentity,
  provisionStalwartEmail,
} from '#messages/queries/mailClient.js';
import { connectionStore, emitSanctuaryEvent } from '#shell/state/connectionStore.js';

export function mountIdentityAndEmailSection(
  containerEl,
  { onAccountsUpdated, onEmailConnected, compact = false, initialMode = 'imap' } = {}
) {
  const doc = containerEl?.ownerDocument || globalThis.document;
  if (!doc || !containerEl) return { destroy() {}, refresh() {} };

  let closed = false;
  let identity = null;
  let mode = initialMode === 'stalwart' ? 'stalwart' : 'imap';
  let statusText = '';
  let busy = false;

  const root = doc.createElement('div');
  root.className = 'classic-cards-stack messages-identity-onboarding';
  containerEl.replaceChildren(root);

  function render() {
    if (closed) return;
    root.replaceChildren();

    const mailCard = doc.createElement('form');
    mailCard.className = compact ? 'protocol-drawer-form' : 'form-card-container account-login-card';

    const mailHead = doc.createElement('div');
    mailHead.className = 'option-header';
    if (!compact) {
      const mailH = doc.createElement('h4');
      mailH.style.margin = '0';
      mailH.textContent = 'Email';
      mailHead.appendChild(mailH);
    }

    const modeTabs = doc.createElement('div');
    modeTabs.className = 'feed-tuning-presets';
    const imapBtn = doc.createElement('button');
    imapBtn.type = 'button';
    imapBtn.className = `btn-sleek-pill ${mode === 'imap' ? 'is-active' : ''}`;
    imapBtn.textContent = 'Existing Email';
    imapBtn.addEventListener('click', () => {
      mode = 'imap';
      statusText = '';
      render();
    });
    const stalwartBtn = doc.createElement('button');
    stalwartBtn.type = 'button';
    stalwartBtn.className = `btn-sleek-pill ${mode === 'stalwart' ? 'is-active' : ''}`;
    stalwartBtn.textContent = 'Create Self-Hosted Email';
    stalwartBtn.addEventListener('click', () => {
      mode = 'stalwart';
      statusText = '';
      render();
    });
    modeTabs.append(imapBtn, stalwartBtn);
    mailHead.appendChild(modeTabs);

    const hint = doc.createElement('p');
    hint.className = 'account-card-hint';
    hint.textContent = mode === 'stalwart'
      ? 'Create a mailbox (you@domain.com) on your self-hosted Stalwart server.'
      : 'Connect an IMAP/SMTP mailbox to read and send email in Messages. Hosts default to mail.<domain>.';

    const makeField = (id, label, placeholder, type = 'text', value = '') => {
      const grp = doc.createElement('div');
      grp.className = 'input-group';
      const lbl = doc.createElement('label');
      lbl.setAttribute('for', id);
      lbl.textContent = label;
      const inp = doc.createElement('input');
      inp.type = type;
      inp.id = id;
      inp.className = 'onboarding-input';
      inp.placeholder = placeholder;
      inp.value = value;
      inp.setAttribute('autocomplete', 'off');
      inp.setAttribute('autocapitalize', 'none');
      grp.append(lbl, inp);
      return { grp, inp };
    };

    const primaryGrid = doc.createElement('div');
    primaryGrid.className = 'classic-two-col';

    const advDetails = doc.createElement('details');
    advDetails.className = 'protocol-advanced-details';
    const advSummary = doc.createElement('summary');
    advSummary.textContent = 'Server settings';
    const advGrid = doc.createElement('div');
    advGrid.className = 'classic-two-col protocol-advanced-grid';
    advDetails.append(advSummary, advGrid);

    const fields = {};
    if (mode === 'stalwart') {
      fields.username = makeField('mail-stalwart-user', 'Username', 'you');
      fields.domain = makeField('mail-stalwart-domain', 'Domain', 'yourdomain.com');
      fields.adminUrl = makeField('mail-stalwart-admin-url', 'Stalwart Admin URL', 'http://127.0.0.1:8080', 'url', 'http://127.0.0.1:8080');
      fields.adminSecret = makeField('mail-stalwart-admin-secret', 'Admin Secret (one-time)', 'Stalwart admin password', 'password');
      fields.displayName = makeField('mail-stalwart-name', 'Display Name', 'Your name');
      fields.imapHost = makeField('mail-stalwart-host', 'IMAP / SMTP Host', 'mail.<domain>');

      primaryGrid.append(
        fields.username.grp,
        fields.domain.grp,
        fields.adminUrl.grp,
        fields.adminSecret.grp
      );
      advGrid.append(fields.displayName.grp, fields.imapHost.grp);
    } else {
      fields.email = makeField('mail-imap-email', 'Email Address', 'you@domain.com', 'email', identity?.email || '');
      fields.password = makeField('mail-imap-pass', 'Password / App Password', 'Mailbox password', 'password');
      fields.imapHost = makeField('mail-imap-host', 'IMAP Host', 'mail.<domain>');
      fields.imapPort = makeField('mail-imap-port', 'IMAP Port', '993', 'number', '993');
      fields.smtpHost = makeField('mail-smtp-host', 'SMTP Host', 'mail.<domain>');
      fields.smtpPort = makeField('mail-smtp-port', 'SMTP Port', '465', 'number', '465');

      primaryGrid.append(fields.email.grp, fields.password.grp);
      advGrid.append(fields.imapHost.grp, fields.imapPort.grp, fields.smtpHost.grp, fields.smtpPort.grp);
    }

    const submitBtn = doc.createElement('button');
    submitBtn.type = 'submit';
    submitBtn.className = 'onboarding-btn';
    submitBtn.disabled = busy;
    submitBtn.textContent = mode === 'stalwart'
      ? (busy ? 'Creating Email…' : 'Create Email')
      : (busy ? 'Connecting…' : 'Save Email');

    const statusEl = doc.createElement('p');
    statusEl.className = 'classic-card-subtext';
    statusEl.setAttribute('role', 'status');
    statusEl.hidden = !statusText;
    statusEl.textContent = statusText;

    mailCard.addEventListener('submit', async (e) => {
      e.preventDefault();
      if (busy) return;
      busy = true;
      statusText = '';
      render();
      try {
        if (mode === 'stalwart') {
          const domain = fields.domain.inp.value.trim().toLowerCase();
          const res = await provisionStalwartEmail({
            username: fields.username.inp.value.trim(),
            domain,
            adminUrl: fields.adminUrl.inp.value.trim(),
            adminUser: 'admin',
            adminSecret: fields.adminSecret.inp.value.trim(),
            imapHost: fields.imapHost.inp.value.trim() || (domain ? `mail.${domain}` : ''),
            smtpHost: fields.imapHost.inp.value.trim() || (domain ? `mail.${domain}` : ''),
            displayName: fields.displayName.inp.value.trim(),
          });
          identity = res.identity || null;
          statusText = `Created ${res.account?.email || ''}.`;
        } else {
          const emailVal = fields.email.inp.value.trim();
          const domain = emailVal.includes('@') ? emailVal.split('@')[1] : '';
          const imapHost = fields.imapHost.inp.value.trim() || (domain ? `mail.${domain}` : '');
          const res = await connectExistingEmail({
            email: emailVal,
            password: fields.password.inp.value,
            imapHost,
            imapPort: Number(fields.imapPort.inp.value || 993),
            smtpHost: fields.smtpHost.inp.value.trim() || imapHost,
            smtpPort: Number(fields.smtpPort.inp.value || 465),
          });
          identity = res.identity || null;
          statusText = `Connected ${res.account?.email || ''}.`;
        }
        emitSanctuaryEvent('sanctuary:identity-updated', identity);
        await onAccountsUpdated?.();
        await onEmailConnected?.(identity);
      } catch (err) {
        statusText = err?.message || 'Email setup failed.';
      } finally {
        busy = false;
        render();
      }
    });

    mailCard.append(mailHead, hint, primaryGrid, advDetails, submitBtn, statusEl);
    root.appendChild(mailCard);
  }

  async function refresh() {
    if (connectionStore.get().mode === 'dormant') {
      render();
      return;
    }
    try {
      const data = await fetchUnifiedIdentity();
      if (!closed) {
        identity = data;
        render();
      }
    } catch {
      if (!closed) render();
    }
  }

  render();
  void refresh();

  return {
    destroy() {
      closed = true;
    },
    refresh,
  };
}
