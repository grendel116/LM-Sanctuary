/**
 * MessagesModule transport client for /api/messages/* (Self-Hosted Email, Identity Anchor, Alerts).
 * Bound to ShellHostApi.transport via onRegister(host) with fallback to nodeTransport.requestNode.
 */

import { nodeUrlFor, requestNode } from '#shell/queries/nodeTransport.js';

let boundHost = null;

export function bindMessagesModuleHost(host) {
  boundHost = host || null;
}

export function getMessagesModuleHost() {
  return boundHost;
}

async function callMessagesApi(path, { method = 'GET', json, timeoutMs = 15_000, fetchImpl } = {}) {
  if (typeof fetchImpl === 'function') {
    const res = await fetchImpl(path, {
      method,
      headers: json !== undefined ? { 'Content-Type': 'application/json' } : undefined,
      body: json !== undefined ? JSON.stringify(json) : undefined,
    });
    const text = await res.text();
    let parsed = {};
    try {
      parsed = text ? JSON.parse(text) : {};
    } catch {
      parsed = {};
    }
    if (!res.ok) {
      throw new Error(parsed?.error || `Request failed (${res.status})`);
    }
    return parsed;
  }
  const requester = boundHost?.transport?.request || requestNode;
  return requester(path, {
    method,
    ...(json !== undefined ? { json } : {}),
    timeoutMs,
  });
}

export function fetchUnifiedIdentity({ fetchImpl } = {}) {
  return callMessagesApi('/api/messages/identity', { fetchImpl });
}

export function updateUnifiedIdentity(payload, { fetchImpl } = {}) {
  return callMessagesApi('/api/messages/identity', { method: 'PUT', json: payload, fetchImpl });
}

export function provisionStalwartEmail(payload, { fetchImpl } = {}) {
  return callMessagesApi('/api/messages/email/provision', {
    method: 'POST',
    json: payload,
    timeoutMs: 20_000,
    fetchImpl,
  });
}

export function connectExistingEmail(payload, { fetchImpl } = {}) {
  return callMessagesApi('/api/messages/email/connect', {
    method: 'POST',
    json: payload,
    timeoutMs: 20_000,
    fetchImpl,
  });
}

export function fetchEmailFolders({ fetchImpl } = {}) {
  return callMessagesApi('/api/messages/email/folders', { fetchImpl });
}

export function fetchEmailThreads({ folder = 'INBOX', limit = 50, sync = false, fetchImpl } = {}) {
  const params = new URLSearchParams();
  params.set('folder', folder || 'INBOX');
  params.set('limit', String(Math.max(1, Math.min(100, Number(limit) || 50))));
  if (sync) params.set('sync', '1');
  return callMessagesApi(`/api/messages/email/threads?${params.toString()}`, {
    timeoutMs: sync ? 25_000 : 12_000,
    fetchImpl,
  });
}

export function fetchEmailThread(threadId, { folder = 'INBOX', fetchImpl } = {}) {
  const qs = new URLSearchParams({ folder: folder || 'INBOX' }).toString();
  return callMessagesApi(`/api/messages/email/threads/${encodeURIComponent(threadId)}?${qs}`, {
    fetchImpl,
  });
}

export function sendEmailMessage(payload, { fetchImpl } = {}) {
  return callMessagesApi('/api/messages/email/send', {
    method: 'POST',
    json: payload,
    timeoutMs: 25_000,
    fetchImpl,
  });
}

export function saveEmailDraftMessage(payload, { fetchImpl } = {}) {
  return callMessagesApi('/api/messages/email/drafts', {
    method: 'POST',
    json: payload,
    timeoutMs: 15_000,
    fetchImpl,
  });
}

export function updateEmailMessageFlags(uid, payload, { fetchImpl } = {}) {
  return callMessagesApi(`/api/messages/email/messages/${encodeURIComponent(uid)}`, {
    method: 'PATCH',
    json: payload,
    timeoutMs: 15_000,
    fetchImpl,
  });
}

export function fetchMessagesAlerts({ sync = false, limit = 15, fetchImpl } = {}) {
  const params = new URLSearchParams();
  params.set('limit', String(Math.max(1, Math.min(50, Number(limit) || 15))));
  if (sync) params.set('sync', '1');
  return callMessagesApi(`/api/messages/alerts?${params.toString()}`, {
    timeoutMs: sync ? 15_000 : 8_000,
    fetchImpl,
  });
}

export function getEmailAttachmentDownloadUrl(uid, partId, folder = 'INBOX') {
  const urlBuilder = boundHost?.transport?.nodeUrlFor || nodeUrlFor;
  const qs = new URLSearchParams({ folder: folder || 'INBOX' }).toString();
  return urlBuilder(
    `/api/messages/email/attachments/${encodeURIComponent(uid)}/${encodeURIComponent(partId)}?${qs}`
  );
}
