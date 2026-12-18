/**
 * Email Composer modal (Compose, Reply, Reply-All, Forward, Attachments, Save Draft, SMTP Send).
 */

import { saveEmailDraftMessage, sendEmailMessage } from '#messages/queries/mailClient.js';
import { createClassicModalDialog } from '#shell/components/SanctuaryDialog.js';

function parseRecipientList(raw) {
  return String(raw || '')
    .split(/[,;\n]+/)
    .map((s) => s.trim())
    .filter(Boolean);
}

function fileToBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const raw = String(reader.result || '');
      const idx = raw.indexOf(',');
      resolve(idx >= 0 ? raw.slice(idx + 1) : raw);
    };
    reader.onerror = () => reject(new Error(`Unable to read ${file.name}`));
    reader.readAsDataURL(file);
  });
}

export function openEmailComposerModal({
  to = [],
  cc = [],
  subject = '',
  bodyText = '',
  inReplyTo = '',
  references = [],
  title = 'Compose Email',
  onSent,
  onDraftSaved,
} = {}) {
  const doc = globalThis.document;
  if (!doc) return null;

  let closed = false;
  let busy = false;
  const pendingAttachments = [];

  const modal = createClassicModalDialog({
    id: 'email-composer-dialog',
    maxWidth: '620px',
    onClose: () => {
      closed = true;
      modal.dialog.remove();
    },
  });

  const heading = doc.createElement('h3');
  heading.id = modal.titleId;
  heading.className = 'classic-modal-title';
  heading.textContent = title;

  const form = doc.createElement('form');
  form.className = 'classic-cards-stack';

  const makeRow = (id, label, placeholder, val = '') => {
    const grp = doc.createElement('div');
    grp.className = 'input-group';
    const lbl = doc.createElement('label');
    lbl.setAttribute('for', id);
    lbl.textContent = label;
    const inp = doc.createElement('input');
    inp.type = 'text';
    inp.id = id;
    inp.className = 'onboarding-input';
    inp.placeholder = placeholder;
    inp.value = val;
    grp.append(lbl, inp);
    return { grp, inp };
  };

  const toField = makeRow('email-compose-to', 'To', 'recipient@example.com', Array.isArray(to) ? to.join(', ') : String(to || ''));
  const ccField = makeRow('email-compose-cc', 'Cc', 'Optional cc@example.com', Array.isArray(cc) ? cc.join(', ') : String(cc || ''));
  const subjField = makeRow('email-compose-subject', 'Subject', 'Subject', subject);

  const bodyGrp = doc.createElement('div');
  bodyGrp.className = 'input-group';
  const bodyLbl = doc.createElement('label');
  bodyLbl.setAttribute('for', 'email-compose-body');
  bodyLbl.textContent = 'Message';
  const bodyIn = doc.createElement('textarea');
  bodyIn.id = 'email-compose-body';
  bodyIn.className = 'onboarding-input';
  bodyIn.rows = 8;
  bodyIn.placeholder = 'Write your email…';
  bodyIn.value = bodyText;
  bodyGrp.append(bodyLbl, bodyIn);

  const attRow = doc.createElement('div');
  attRow.className = 'option-header';
  const attInput = doc.createElement('input');
  attInput.type = 'file';
  attInput.multiple = true;
  attInput.hidden = true;
  const attBtn = doc.createElement('button');
  attBtn.type = 'button';
  attBtn.className = 'btn-sleek-pill';
  attBtn.textContent = '+ Attach File';
  attBtn.addEventListener('click', () => attInput.click());

  const attChips = doc.createElement('div');
  attChips.className = 'moderation-filter-chips';

  function renderAttachments() {
    attChips.replaceChildren();
    for (let i = 0; i < pendingAttachments.length; i += 1) {
      const item = pendingAttachments[i];
      const chip = doc.createElement('span');
      chip.className = 'moderation-filter-chip';
      const lbl = doc.createElement('span');
      lbl.textContent = item.filename;
      const rm = doc.createElement('button');
      rm.type = 'button';
      rm.className = 'moderation-filter-chip-remove';
      rm.textContent = '×';
      rm.addEventListener('click', () => {
        pendingAttachments.splice(i, 1);
        renderAttachments();
      });
      chip.append(lbl, rm);
      attChips.appendChild(chip);
    }
  }

  attInput.addEventListener('change', async () => {
    const files = Array.from(attInput.files || []);
    for (const file of files) {
      try {
        const b64 = await fileToBase64(file);
        pendingAttachments.push({
          filename: file.name,
          contentType: file.type || 'application/octet-stream',
          dataBase64: b64,
        });
      } catch {
        // Skip unreadable file
      }
    }
    attInput.value = '';
    renderAttachments();
  });
  attRow.append(attBtn, attInput, attChips);

  const statusEl = doc.createElement('p');
  statusEl.className = 'classic-card-subtext';
  statusEl.setAttribute('role', 'status');
  statusEl.hidden = true;

  const actions = doc.createElement('div');
  actions.className = 'option-header';

  const draftBtn = doc.createElement('button');
  draftBtn.type = 'button';
  draftBtn.className = 'btn-sleek-pill';
  draftBtn.textContent = 'Save Draft';
  draftBtn.addEventListener('click', async () => {
    if (busy) return;
    busy = true;
    draftBtn.disabled = true;
    sendBtn.disabled = true;
    try {
      await saveEmailDraftMessage({
        to: parseRecipientList(toField.inp.value),
        cc: parseRecipientList(ccField.inp.value),
        subject: subjField.inp.value.trim(),
        bodyText: bodyIn.value,
        inReplyTo,
        references,
      });
      if (!closed) {
        statusEl.textContent = 'Saved to Drafts.';
        statusEl.hidden = false;
        await onDraftSaved?.();
      }
    } catch (err) {
      if (!closed) {
        statusEl.textContent = err?.message || 'Unable to save draft.';
        statusEl.hidden = false;
      }
    } finally {
      busy = false;
      if (!closed) {
        draftBtn.disabled = false;
        sendBtn.disabled = false;
      }
    }
  });

  const sendBtn = doc.createElement('button');
  sendBtn.type = 'submit';
  sendBtn.className = 'onboarding-btn';
  sendBtn.textContent = 'Send Email';

  actions.append(draftBtn, sendBtn);

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (busy) return;
    const recipients = parseRecipientList(toField.inp.value);
    if (recipients.length === 0) {
      statusEl.textContent = 'Enter at least one recipient email address.';
      statusEl.hidden = false;
      return;
    }
    busy = true;
    draftBtn.disabled = true;
    sendBtn.disabled = true;
    sendBtn.textContent = 'Sending…';
    try {
      const res = await sendEmailMessage({
        to: recipients,
        cc: parseRecipientList(ccField.inp.value),
        subject: subjField.inp.value.trim(),
        bodyText: bodyIn.value,
        inReplyTo,
        references,
        attachments: pendingAttachments,
      });
      await onSent?.(res);
      if (!closed) modal.close();
    } catch (err) {
      if (!closed) {
        statusEl.textContent = err?.message || 'Failed to send email.';
        statusEl.hidden = false;
      }
    } finally {
      busy = false;
      if (!closed) {
        draftBtn.disabled = false;
        sendBtn.disabled = false;
        sendBtn.textContent = 'Send Email';
      }
    }
  });

  form.append(toField.grp, ccField.grp, subjField.grp, bodyGrp, attRow, statusEl, actions);
  modal.card.append(heading, form);
  modal.open();
  return modal;
}
