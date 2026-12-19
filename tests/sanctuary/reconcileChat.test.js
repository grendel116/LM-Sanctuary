import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import test from 'node:test';
import assert from 'node:assert/strict';

import { installMockDom } from '#mocks/mockDom.js';
import {
  LIVE_ROW_SELECTOR,
  formatHarnessModelLabel,
  formatToolLogDescriptor,
  highlightSlashCommands,
  pairToolCalls,
  parseMusicDiscoveryItems,
  reconcileChat,
  renderHarnessState,
  renderLiveToolLogs,
  renderMessage,
  summarizeTerminalCommand,
} from '#sanctuary/components/MessageRow.js';
import {
  createPortraitGrid,
  MAX_IMAGES_PER_ROW,
  streamPortraitGeneration,
  updatePortraitGridToolbar,
} from '#sanctuary/components/PortraitGrid.js';
import { createToolApprovalCard } from '#sanctuary/components/ToolApprovalCard.js';
import { connectionStore } from '#sanctuary/state/connection.js';

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');

test('reconcileChat is idempotent, deduplicates IDs, preserves busy/transient rows, and clears queued badge', () => {
  const dom = installMockDom();
  try {
    const doc = dom.document;
    const chat = doc.createElement('div');
    chat.id = 'chat-container';
    const sentinel = doc.createElement('div');
    sentinel.id = 'bottom-sentinel';
    chat.appendChild(sentinel);

    // Transient notice should survive reconciliation
    renderMessage(chat, {
      id: 'notice_1',
      role: 'program',
      text: 'Temporary status',
      isTransient: true,
    });

    const history = [
      { id: 'usr_1', role: 'user', text: 'First draft', timestamp: 100, queued: true },
      { id: 'usr_1', role: 'user', text: 'First draft', timestamp: 100, queued: true }, // duplicate ID
      { id: 'prgm_1', role: 'program', sender_id: 'sebile', text: 'Reply "quoted" here', timestamp: 101 },
    ];

    const first = reconcileChat(chat, history, { programId: 'sebile' });
    assert.equal(first.changed, true);
    assert.equal(first.visibleCount, 2);
    assert.ok(chat.querySelector('.queued-badge'));
    assert.ok(chat.querySelector('.dialogue-quote'));

    // Second pass with unchanged history must be a no-op
    const second = reconcileChat(chat, history, { programId: 'sebile' });
    assert.equal(second.changed, false);

    // Protect row currently open in inline editor from being clobbered
    const progRow = chat.querySelector('[data-msg-id="prgm_1"]');
    const progBubble = progRow.querySelector('.message.program');
    progBubble.classList.add('editing');

    reconcileChat(chat, [
      { id: 'usr_1', role: 'user', text: 'First draft', timestamp: 100, queued: false },
      { id: 'prgm_1', role: 'program', sender_id: 'sebile', text: 'Changed on disk', timestamp: 102 },
    ]);

    // Queued badge removed on usr_1 once flushed, while prgm_1 still keeps editing bubble intact
    const usrRow = chat.querySelector('[data-msg-id="usr_1"]');
    assert.equal(usrRow.querySelector('.queued-badge'), null);
    assert.ok(chat.querySelector('[data-msg-id="prgm_1"] .message.editing'));
    assert.ok(chat.querySelector('[data-msg-id="notice_1"]'));
    assert.equal(chat.querySelectorAll(LIVE_ROW_SELECTOR).length, 3);

    // Once editing class is removed, reconcileChat must rebuild a row with stale edit-textarea even if contentHash matches
    progBubble.classList.remove('editing');
    const staleTa = doc.createElement('textarea');
    staleTa.className = 'edit-textarea';
    progBubble.replaceChildren(staleTa);

    const rebuilt = reconcileChat(chat, [
      { id: 'usr_1', role: 'user', text: 'First draft', timestamp: 100, queued: false },
      { id: 'prgm_1', role: 'program', sender_id: 'sebile', text: 'Changed on disk', timestamp: 102 },
    ]);
    assert.equal(rebuilt.changed, true);
    assert.equal(chat.querySelector('[data-msg-id="prgm_1"] .edit-textarea'), null);
    assert.ok(chat.querySelector('[data-msg-id="prgm_1"] .message-text'));
  } finally {
    dom.restore();
  }
});

test('MessageRow renders music discovery cards from search_music tool_calls', () => {
  const dom = installMockDom();
  try {
    const toolResponse = [
      "[Music Discovery: Mode='deep_cuts', Query='boards of canada']",
      '',
      '• Geogaddi Deep Dive',
      '  Details: Analogue tape warmth and hidden vignettes.',
      '  Link: https://bandcamp.com/tag/boards-of-canada',
      '  Source: Crate Digger',
    ].join('\n');

    const toolCalls = [{ type: 'call', id: 'tc1', name: 'search_music', args: { query: 'boards of canada' }, response: toolResponse }];
    const parsed = parseMusicDiscoveryItems(toolCalls);
    assert.equal(parsed.length, 1);
    assert.equal(parsed[0].title, 'Geogaddi Deep Dive');

    const chat = dom.document.createElement('div');
    reconcileChat(chat, [{
      id: 'prgm_music',
      role: 'program',
      sender_id: 'sebile',
      text: 'Found this recording for you.',
      tool_calls: toolCalls,
    }]);

    const card = chat.querySelector('.music-discovery-card');
    assert.ok(card);
    assert.equal(card.querySelector('.music-discovery-title').textContent, 'Geogaddi Deep Dive');
    assert.equal(card.querySelector('.music-discovery-link').getAttribute('href'), 'https://bandcamp.com/tag/boards-of-canada');
  } finally {
    dom.restore();
  }
});

test('MessageRow pairs call/response tool_calls into a single collapsible Activity Log details card', () => {
  const dom = installMockDom();
  try {
    const rawToolCalls = [
      {
        type: 'call',
        id: 'call_1',
        name: 'read_webpage',
        args: { url: 'https://github.com/jobu-shoffone/CalliopeZED' },
      },
      {
        type: 'response',
        id: 'call_1',
        name: 'read_webpage',
        response: 'main\n\n[Branches](/jobu-shoffone/CalliopeZED/branches)',
      },
    ];

    const paired = pairToolCalls(rawToolCalls);
    assert.equal(paired.length, 1);
    assert.equal(paired[0].name, 'read_webpage');
    assert.ok(paired[0].response.includes('CalliopeZED'));

    const chat = dom.document.createElement('div');
    reconcileChat(chat, [{
      id: 'prgm_tools_1',
      role: 'program',
      sender_id: 'sebile',
      text: 'Checked the repo.',
      duration: 45.4,
      tool_calls: rawToolCalls,
    }]);

    const card = chat.querySelector('details.antigravity-logs-card');
    assert.ok(card);
    assert.equal(card.open, false);
    const headerText = card.querySelector('.ag-timer-text')?.textContent;
    assert.equal(headerText, 'Worked for 45.4s · 1 tool call');

    // Legacy unstyled class must not be emitted
    assert.equal(chat.querySelector('.tool-logs-summary-btn'), null);

    // Click summary opens outer card without duplicating read_webpage
    card.querySelector('summary.antigravity-logs-header').click();
    assert.equal(card.open, true);

    const entries = card.querySelectorAll('details.antigravity-log-entry');
    assert.equal(entries.length, 1);
    assert.equal(entries[0].querySelector('.ag-log-action')?.textContent, 'Analyzed');
    assert.equal(entries[0].querySelector('.ag-log-target')?.textContent, 'github.com/jobu-shoffone/CalliopeZED');
    assert.equal(entries[0].open, false);

    // Click inner entry reveals Parameters + Response
    entries[0].querySelector('summary.antigravity-log-item').click();
    assert.equal(entries[0].open, true);
    const detailText = entries[0].querySelector('.antigravity-log-detail pre code')?.textContent || '';
    assert.match(detailText, /Parameters:/);
    assert.match(detailText, /CalliopeZED/);
    assert.match(detailText, /Response:/);
  } finally {
    dom.restore();
  }
});

test('renderLiveToolLogs preserves open state of card across polling ticks', () => {
  const dom = installMockDom();
  try {
    const bubble = dom.document.createElement('div');
    bubble.className = 'message program';

    renderLiveToolLogs(bubble, [
      { id: 'live_1', name: 'web_search', args: { query: 'skyrim shaders' }, status: 'running' },
    ]);

    const card = bubble.querySelector('details.antigravity-logs-card');
    assert.ok(card);
    assert.equal(card.open, false);
    assert.equal(card.querySelector('.ag-timer-text')?.textContent, 'Working... · 1 tool call');

    card.querySelector('summary.antigravity-logs-header').click();
    assert.equal(card.open, true);

    renderLiveToolLogs(bubble, [
      { id: 'live_1', name: 'web_search', args: { query: 'skyrim shaders' }, status: 'completed', duration: 1.4, response: 'Res 1' },
      { id: 'live_2', name: 'read_webpage', args: { url: 'https://example.com/a' }, status: 'running' },
      { id: 'live_3', name: 'antigravity:run_command', args: { CommandLine: 'pytest' }, status: 'cancelled', duration: 0.4 },
    ]);

    assert.equal(bubble.querySelector('details.antigravity-logs-card').open, true);
    assert.equal(card.querySelector('.ag-timer-text')?.textContent, 'Working... · 3 tool calls');
    const actions = Array.from(bubble.querySelectorAll('.ag-log-action')).map((el) => el.textContent);
    assert.ok(actions.includes('Stopped'));

    // Identical poll tick must skip DOM rebuild so open entries, animations, and pre scrollTop stay intact
    const snapshot = [
      { id: 'live_1', name: 'web_search', args: { query: 'skyrim shaders' }, status: 'completed', duration: 1.4, response: 'Res 1' },
      { id: 'live_2', name: 'read_webpage', args: { url: 'https://example.com/a' }, status: 'running' },
      { id: 'live_3', name: 'antigravity:run_command', args: { CommandLine: 'pytest' }, status: 'cancelled', duration: 0.4 },
    ];
    const firstEntry = bubble.querySelector('details.antigravity-log-entry');
    const firstPre = firstEntry?.querySelector('.antigravity-log-detail pre');
    if (firstPre) firstPre.scrollTop = 42;
    renderLiveToolLogs(bubble, snapshot);
    assert.equal(bubble.querySelector('details.antigravity-log-entry'), firstEntry);
    if (firstPre) assert.equal(firstPre.scrollTop, 42);
  } finally {
    dom.restore();
  }
});

test('renderHarnessState appears inside the live activity log card', () => {
  const dom = installMockDom();
  try {
    const bubble = dom.document.createElement('div');
    renderHarnessState(bubble, {
      state: 'starting',
      phase: 'preflight',
      detail: 'Preparing the checklist locally.',
      model: 'local-model.gguf',
    });

    const card = bubble.querySelector('details.antigravity-logs-card');
    assert.ok(card);
    assert.equal(card.open, true);
    assert.equal(card.querySelector('.ag-timer-text')?.textContent, 'Working...');
    assert.equal(
      card.querySelector('.harness-state-entry .ag-log-target')?.textContent,
      'local-model'
    );
    const entry = card.querySelector('.harness-state-entry');
    assert.equal(entry.querySelector('.ag-log-action')?.textContent, '');
    assert.equal(entry.tagName.toLowerCase(), 'div');
    assert.equal(entry.querySelector('.ag-item-chevron'), null);
    card.open = false;
    renderHarnessState(bubble, {
      state: 'settling',
      phase: 'coding',
      detail: 'Presenting the completed work in the full persona.',
      model: 'cloud-model',
    });
    assert.equal(card.querySelector('.harness-state-entry'), entry);
    assert.equal(entry.querySelector('.ag-log-target')?.textContent, 'cloud-model');
    assert.equal(card.open, false);

    renderHarnessState(bubble, {
      state: 'error',
      phase: 'coding',
      detail: 'litellm.InternalServerError: Connection error.',
    });
    assert.equal(
      card.querySelector('.harness-state-entry .ag-log-action')?.textContent,
      'Harness error'
    );
    assert.equal(entry.querySelector('.ag-log-target')?.textContent, 'litellm.InternalServerError: Connection error.');
    renderHarnessState(bubble, { state: 'running', phase: 'coding', detail: 'Checklist complete.', model: '' });
    assert.equal(card.querySelector('.harness-state-entry'), null);
  } finally {
    dom.restore();
  }
});

test('renderLiveToolLogs formats Sebile file_editor, terminal, and task sub-steps', () => {
  const dom = installMockDom();
  try {
    const bubble = dom.document.createElement('div');
    bubble.className = 'message program';

    renderLiveToolLogs(bubble, [
      { id: 'oh_1', name: 'sebile:file_editor', args: { command: 'view', path: 'sanctuary/tools/worker_job.py', view_range: [1, 40] }, status: 'done', duration: 0.3 },
      { id: 'oh_2', name: 'sebile:file_editor', args: { command: 'str_replace', path: 'sanctuary/tools/worker_job.py', old_str: 'a\nb', new_str: 'x\ny\nz' }, status: 'done', duration: 0.4 },
      { id: 'oh_3', name: 'sebile:terminal', args: { command: 'pytest -q' }, status: 'done', duration: 1.2 },
      { id: 'oh_4', name: 'sebile:task', args: { subagent_type: 'verifier', description: 'Run smoke tests' }, status: 'running' },
    ]);

    const card = bubble.querySelector('details.antigravity-logs-card');
    assert.ok(card);
    assert.equal(card.querySelector('.ag-timer-text')?.textContent, 'Working... · 4 tool calls');
    const actions = Array.from(bubble.querySelectorAll('.ag-log-action')).map((el) => el.textContent);
    const targets = Array.from(bubble.querySelectorAll('.ag-log-target')).map((el) => el.textContent);
    const suffixes = Array.from(bubble.querySelectorAll('.ag-log-suffix')).map((el) => el.textContent);
    assert.deepEqual(actions, ['Analyzed', 'Subagent', 'Edited', 'Ran']);
    assert.ok(targets[0].includes('worker_job.py'));
    assert.equal(targets[1], 'verifier: Run smoke tests');
    assert.ok(targets[3].includes('pytest -q'));
    assert.ok(suffixes.some((d) => d.includes('#L1-40')));
    const addedLines = bubble.querySelector('.ag-log-added');
    const removedLines = bubble.querySelector('.ag-log-removed');
    assert.equal(addedLines?.textContent, '+3');
    assert.equal(addedLines?.getAttribute('aria-label'), '3 lines added');
    assert.equal(removedLines?.textContent, '-2');
    assert.equal(removedLines?.getAttribute('aria-label'), '2 lines deleted');

    // Failed edit_file response renders Failed without misleading +0 -7 diff suffix
    const failBubble = dom.document.createElement('div');
    renderLiveToolLogs(failBubble, [
      {
        id: 'tc_fail_edit',
        name: 'edit_file',
        args: { path: 'web/assets/css/shell.css', target: 'a\nb\nc\nd\ne\nf\ng' },
        status: 'completed',
        response: 'Error: Target block not found in web/assets/css/shell.css.',
      },
    ]);
    assert.equal(failBubble.querySelector('.ag-log-action')?.textContent, 'Failed');
    assert.equal(failBubble.querySelector('.ag-log-suffix'), null);
  } finally {
    dom.restore();
  }
});

test('PortraitGrid renders trash delete icon, concise Regenerate toolbar label, and <progress> card spinner', async () => {
  const dom = installMockDom();
  const origFetch = globalThis.fetch;
  const prevNodeUrl = connectionStore.get().nodeUrl;
  connectionStore.set({ nodeUrl: 'http://127.0.0.1:5000' });
  try {
    const doc = dom.document;
    const bubble = doc.createElement('div');
    bubble.className = 'message program image-message';

    const grid = createPortraitGrid(
      [
        { url: '/images/portraits/p1.png', prompt: 'moonlit studio' },
        { url: '/images/portraits/v1.mp4', type: 'video', prompt: 'animated clip' },
      ],
      'msg_p1',
      'program',
      'sebile',
      'moonlit studio',
      { sessionId: 'default' }
    );
    // Simulate a single remaining portrait with 2 deleted slots for toolbar test
    grid.dataset.deletedCount = '2';
    bubble.appendChild(grid);
    updatePortraitGridToolbar(grid, { sessionId: 'default' });

    const delBtns = grid.querySelectorAll('.portrait-delete-btn');
    assert.equal(delBtns.length, 2);
    assert.equal(delBtns[0].getAttribute('aria-label'), 'Delete image');
    assert.equal(delBtns[1].getAttribute('aria-label'), 'Delete video');
    for (const delBtn of delBtns) {
      assert.match(delBtn.innerHTML, /<polyline points="3 6 5 6 21 6">/);
      assert.doesNotMatch(delBtn.innerHTML, /x1="18" y1="6"/);
    }

    const batchBtn = bubble.querySelector('.portrait-reroll-missing-btn');
    assert.ok(batchBtn);
    assert.equal(batchBtn.textContent, 'Regenerate');

    const confirmPromptDialog = (doc, expected) => {
      const dlg = [...doc.querySelectorAll('dialog')].pop();
      assert.ok(dlg, 'Regenerate opens the edit-prompt dialog');
      assert.equal(dlg.querySelector('textarea').value, expected);
      dlg.querySelector('.edit-save-btn').click();
    };

    let resolveFetch;
    let promptUrl = '';
    let regenBody = null;
    globalThis.fetch = async (url, init) => {
      if (String(url).includes('/api/get_image_prompt')) {
        promptUrl = String(url);
        return new Response(JSON.stringify({ status: 'success', prompt: 'sidecar prompt' }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        });
      }
      regenBody = JSON.parse(init?.body || '{}');
      return new Promise((resolve) => {
        resolveFetch = resolve;
      });
    };
    const dialogsBeforeBatch = doc.querySelectorAll('dialog').length;
    batchBtn.click();
    await new Promise((r) => setTimeout(r, 0));
    assert.match(promptUrl, /\/api\/get_image_prompt\?image_url=%2Fimages%2Fportraits%2Fp1\.png/);
    assert.equal(doc.querySelectorAll('dialog').length, dialogsBeforeBatch, 'toolbar Regenerate skips prompt editing');
    assert.equal(regenBody?.prompt, 'sidecar prompt');
    assert.equal(batchBtn.disabled, true);
    assert.equal(batchBtn.classList.contains('is-loading'), true);
    assert.equal(batchBtn.getAttribute('aria-busy'), 'true');
    assert.equal(batchBtn.textContent, 'Regenerate');

    resolveFetch(new Response(JSON.stringify({ ok: true }), {
      status: 200,
      headers: { 'content-type': 'application/json' },
    }));
    await new Promise((r) => setTimeout(r, 0));

    assert.equal(batchBtn.disabled, false);
    assert.equal(batchBtn.classList.contains('is-loading'), false);
    assert.equal(batchBtn.getAttribute('aria-busy'), null);
    assert.equal(batchBtn.textContent, 'Regenerate');

    const card = grid.querySelector('.message-image-container');
    const regenBtn = card.querySelector('.portrait-regen-btn');
    assert.ok(regenBtn);

    let resolveCardFetch;
    let cardBody = null;
    globalThis.fetch = async (url, init) => {
      if (String(url).includes('/api/get_image_prompt')) {
        return new Response(JSON.stringify({ status: 'success', prompt: 'card sidecar' }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        });
      }
      cardBody = JSON.parse(init?.body || '{}');
      return new Promise((resolve) => {
        resolveCardFetch = resolve;
      });
    };

    regenBtn.click();
    await new Promise((r) => setTimeout(r, 0));
    assert.equal(card.querySelector('.image-loading-overlay'), null, 'no overlay until prompt confirmed');
    confirmPromptDialog(doc, 'card sidecar');
    await new Promise((r) => setTimeout(r, 0));
    assert.equal(cardBody?.prompt, 'card sidecar');
    const overlay = card.querySelector('.image-loading-overlay');
    assert.ok(overlay);
    const spinner = overlay.querySelector('progress.loading-spinner');
    assert.ok(spinner);
    assert.equal(spinner.getAttribute('aria-label'), 'Regenerate image');
    assert.equal(spinner.getAttribute('value'), null);
    assert.equal(overlay.querySelector('.image-loading-text'), null);
    assert.doesNotMatch(overlay.textContent, /Regenerating/);

    resolveCardFetch(new Response(JSON.stringify({ ok: true }), {
      status: 200,
      headers: { 'content-type': 'application/json' },
    }));
    await new Promise((r) => setTimeout(r, 0));
    assert.equal(card.querySelector('.image-loading-overlay'), null);
  } finally {
    connectionStore.set({ nodeUrl: prevNodeUrl });
    globalThis.fetch = origFetch;
    dom.restore();
  }
});

test('portrait image stack caps at 2 per row and spans full row width', async () => {
  const dom = installMockDom();
  const origFetch = globalThis.fetch;
  const prevNodeUrl = connectionStore.get().nodeUrl;
  connectionStore.set({ nodeUrl: 'http://127.0.0.1:5000' });
  try {
    assert.equal(MAX_IMAGES_PER_ROW, 2);

    const doc = dom.document;
    const gridTwo = createPortraitGrid(
      [
        { url: '/images/portraits/p1.png', prompt: 'first' },
        { url: '/images/portraits/p2.png', prompt: 'second' },
        { url: '/images/portraits/p3.png', prompt: 'third' },
      ],
      'msg_p2',
      'program',
      'sebile',
      'two up',
      { sessionId: 'default' }
    );
    assert.equal(gridTwo.querySelectorAll('.message-image-container').length, 2);
    assert.equal(gridTwo.dataset.deletedCount, undefined);

    const gridOne = createPortraitGrid(
      [{ url: '/images/portraits/p1.png', prompt: 'only one' }],
      'msg_p1_rem',
      'program',
      'sebile',
      'one left',
      { sessionId: 'default' }
    );
    assert.equal(gridOne.querySelectorAll('.message-image-container').length, 1);
    assert.equal(gridOne.dataset.deletedCount, '1');

    const chat = doc.createElement('div');
    chat.id = 'chat-container';
    const sentinel = doc.createElement('div');
    sentinel.id = 'bottom-sentinel';
    chat.appendChild(sentinel);

    let pendingSlotsCount = 0;
    let hasFallbackContainer = false;
    let hasFallbackBubble = false;
    globalThis.fetch = async (_url, opts) => {
      const body = JSON.parse(opts.body);
      assert.equal(body.count, 2);
      const placeholder = chat.querySelector('.portrait-stream-placeholder');
      pendingSlotsCount = placeholder?.querySelectorAll('.is-pending-slot').length || 0;
      hasFallbackContainer = Boolean(placeholder?.querySelector('.message-bubbles-container.has-portrait-grid'));
      hasFallbackBubble = Boolean(placeholder?.querySelector('.message.image-message.has-portrait-grid'));
      return new Response(JSON.stringify({ status: 'success' }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    };

    await streamPortraitGeneration(chat, {
      sessionId: 'default',
      prompt: 'moonlit lake',
      speakerId: 'sebile',
      msgId: 'prgm_stream_2up',
    });
    assert.equal(pendingSlotsCount, 2);
    assert.equal(hasFallbackContainer, true);
    assert.equal(hasFallbackBubble, true);

    const css = fs.readFileSync(path.join(REPO_ROOT, 'packages', 'sanctuary', 'web', 'assets', 'css', 'sanctuary.css'), 'utf8');
    assert.match(css, /\.portrait-grid\s*\{[^}]*grid-template-columns:\s*repeat\(2,\s*minmax\(0,\s*1fr\)\);/s);
    assert.match(css, /\.message-bubbles-container:has\(\.portrait-grid\)[^{]*\{[^}]*flex:\s*1\s+1\s+0%;[^}]*max-inline-size:\s*70%;/s);
    assert.match(css, /@supports\s+not\s+selector\(:has\(\*\)\)\s*\{[\s\S]*?\.message-bubbles-container\.has-portrait-grid/);
    assert.match(css, /\.user\s*\{[^}]*background:\s*var\(--user-bubble,\s*#1f1f22\);[^}]*border:\s*none;/s);

    // Theme changes update existing .message.program bubbles in place while keeping .message.user neutral
    const themeChat = doc.createElement('div');
    const themeSentinel = doc.createElement('div');
    themeSentinel.id = 'bottom-sentinel';
    themeChat.appendChild(themeSentinel);
    const sampleHistory = [
      { id: 'u1', role: 'user', text: 'Hello, Robin.' },
      { id: 'p1', role: 'program', sender_id: 'robin', text: 'Hello! *waves*' },
    ];
    reconcileChat(themeChat, sampleHistory, {
      programId: 'robin',
      theme: { primary_accent: '#f43f5e' },
    });
    const userBubble = themeChat.querySelector('.message.user');
    const progBubble = themeChat.querySelector('.message.program');
    assert.equal(userBubble.style.getPropertyValue('--program-bubble'), '');
    assert.equal(progBubble.style.getPropertyValue('--program-bubble-border'), 'rgba(244, 63, 94, 0.12)');

    reconcileChat(themeChat, sampleHistory, {
      programId: 'robin',
      theme: { primary_accent: '#eab308' },
    });
    assert.equal(themeChat.querySelector('.message.program'), progBubble);
    assert.equal(progBubble.style.getPropertyValue('--program-bubble-border'), 'rgba(234, 179, 8, 0.12)');
    assert.ok(progBubble.style.getPropertyValue('--program-bubble').includes('34, 31, 26'));
  } finally {
    connectionStore.set({ nodeUrl: prevNodeUrl });
    globalThis.fetch = origFetch;
    dom.restore();
  }
});

test('MessageRow renders sanctuary-plan Proceed/Revise card and sandboxed sanctuary-widget iframe', () => {
  const dom = installMockDom();
  try {
    const chat = dom.document.createElement('div');
    let proceededText = '';
    let revisedCalled = false;

    const msg = {
      id: 'p_plan_1',
      role: 'program',
      sender_id: 'sebile',
      text: [
        'Here is our cooperative plan and simulator:',
        '```sanctuary-plan',
        '## Goal',
        '- Consolidate GreenPT websearch and reranking.',
        '```',
        '```sanctuary-widget',
        '<div><button type="button">Simulate</button></div>',
        '```',
      ].join('\n'),
      tool_calls: [
        { id: 'cc_1', type: 'call', name: 'consult_cloud', args: { prompt: 'Check trade-offs', tier: 'deep' } },
        { id: 'cc_1', type: 'response', name: 'consult_cloud', response: '[CLOUD SYNTHESIS]' },
      ],
    };

    const row = renderMessage(chat, msg, {
      programId: 'sebile',
      onProceedPlan: (planMd) => {
        proceededText = planMd;
      },
      onRevisePlan: () => {
        revisedCalled = true;
      },
    });

    const planCard = row.querySelector('.sanctuary-plan-card');
    assert.ok(planCard);
    const planDetails = planCard.querySelector('details.sanctuary-plan-details');
    assert.ok(planDetails && planDetails.open);
    const planSummary = planDetails.querySelector('summary.sanctuary-plan-summary');
    assert.equal(planSummary.querySelectorAll('button, h1, h2, h3, h4').length, 0);

    const proceedBtn = planCard.querySelector('.plan-proceed-btn');
    const reviseBtn = planCard.querySelector('.plan-revise-btn');
    assert.ok(proceedBtn && reviseBtn);
    proceedBtn.click();
    reviseBtn.click();
    assert.match(proceededText, /Consolidate GreenPT websearch/);
    assert.equal(revisedCalled, true);

    const iframe = row.querySelector('iframe.sanctuary-widget-frame');
    assert.ok(iframe);
    assert.equal(iframe.getAttribute('sandbox'), 'allow-scripts');
    assert.equal(iframe.getAttribute('title'), 'Interactive Sanctuary widget');
    assert.equal(iframe.getAttribute('aria-hidden'), null);
    assert.match(iframe.srcdoc, /--primary-accent/);

    assert.equal(row.querySelector('.sanctuary-task-checklist'), null);

    const targets = Array.from(row.querySelectorAll('.ag-log-target')).map((el) => el.textContent);
    assert.ok(targets.includes('Cloud Model (deep)'));
  } finally {
    dom.restore();
  }
});

test('ToolApprovalCard renders interactive choice buttons when ask_user escalates to user', async () => {
  const dom = installMockDom();
  const origFetch = globalThis.fetch;
  const prevNodeUrl = connectionStore.get().nodeUrl;
  connectionStore.set({ nodeUrl: 'http://127.0.0.1:5000' });
  try {
    let postedBody = null;
    globalThis.fetch = async (_url, init) => {
      postedBody = JSON.parse(init.body);
      return new Response(JSON.stringify({ status: 'success' }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    };

    let resolvedStatus = '';
    const card = createToolApprovalCard({
      callId: 'choice_99',
      kind: 'choice',
      toolName: 'sebile:ask_user',
      details: 'Which cooperative forge should we push to?',
      options: ['Codeberg', 'Self-hosted Forgejo'],
      onResolved: (st) => {
        resolvedStatus = st;
      },
    });
    dom.document.body.appendChild(card);

    assert.equal(card.querySelector('.tool-approval-badge')?.textContent, 'Decision Requested');
    assert.equal(card.querySelector('.tool-approval-name')?.textContent, 'Question');
    const optBtns = card.querySelectorAll('.tool-choice-option-btn');
    assert.equal(optBtns.length, 2);
    optBtns[1].click();
    await new Promise((r) => setTimeout(r, 15));

    assert.deepEqual(postedBody, {
      call_id: 'choice_99',
      status: 'approved',
      option_index: 1,
      answer_text: 'Self-hosted Forgejo',
    });
    assert.equal(resolvedStatus, 'approved');

    const termCard = createToolApprovalCard({
      callId: 'term_42',
      kind: 'approval',
      toolName: 'sebile:terminal',
      details: JSON.stringify({ command: 'pytest -q', kind: 'TerminalAction' }),
    });
    assert.equal(termCard.querySelector('.tool-approval-name')?.textContent, 'Terminal');
    assert.equal(termCard.querySelector('.tool-approval-details')?.textContent, 'pytest -q');
  } finally {
    connectionStore.set({ nodeUrl: prevNodeUrl });
    globalThis.fetch = origFetch;
    dom.restore();
  }
});

test('renderLiveToolLogs formats grep, glob, invoke_skill, sed, and strips sebile: prefix', () => {
  const dom = installMockDom();
  try {
    const bubble = dom.document.createElement('div');
    bubble.className = 'message program';

    renderLiveToolLogs(bubble, [
      {
        id: 'g1',
        name: 'grep',
        args: { pattern: 'uploadMedia', path: 'C:/LLM/LM-Sanctuary/web', include: '*.js' },
        status: 'done',
        duration: 0.25,
        response: 'Found 3 file(s) containing pattern ...',
      },
      {
        id: 'gl1',
        name: 'glob',
        args: { pattern: '**/*.js', path: 'C:/LLM/LM-Sanctuary/web/queries' },
        status: 'done',
        duration: 0.12,
        response: 'Found 5 file(s) matching pattern ...',
      },
      {
        id: 'sk1',
        name: 'sebile:invoke_skill',
        args: { name: 'sanctuary-architecture' },
        status: 'done',
        duration: 0.04,
      },
      {
        id: 't1',
        name: 'terminal',
        args: { command: 'grep -n "upload_media\\|def upload" "C:/LLM/LM-Sanctuary/sanctuary/routes/media.py" | head -40' },
        status: 'done',
        duration: 0.1,
      },
      {
        id: 't2',
        name: 'terminal',
        args: { command: "sed -n '440,470p' \"C:/LLM/LM-Sanctuary/web/app/postThread.js\"" },
        status: 'done',
        duration: 0.08,
      },
    ]);

    assert.doesNotMatch(bubble.textContent, /sebile:/i);
    const actions = Array.from(bubble.querySelectorAll('.ag-log-action')).map((el) => el.textContent);
    const targets = Array.from(bubble.querySelectorAll('.ag-log-target')).map((el) => el.textContent);
    const suffixes = Array.from(bubble.querySelectorAll('.ag-log-suffix')).map((el) => el.textContent);

    assert.ok(actions.includes('Searched'));
    assert.ok(actions.includes('Matched'));
    assert.ok(actions.includes('Loaded skill'));
    assert.ok(targets.some((t) => t === '"uploadMedia" in web (*.js)'));
    assert.ok(targets.some((t) => t === '**/*.js in queries'));
    assert.ok(targets.some((t) => t === 'sanctuary-architecture'));
    assert.ok(targets.some((t) => t === 'search "upload_media|def upload" in media.py'));
    assert.ok(targets.some((t) => t === 'read postThread.js #L440-470'));
    assert.ok(suffixes.some((s) => s.includes('3 files')));
    assert.ok(suffixes.some((s) => s.includes('5 files')));
  } finally {
    dom.restore();
  }
});

test('renderLiveToolLogs renders file-type badges and single-line terminal summaries', () => {
  const dom = installMockDom();
  try {
    const bubble = dom.document.createElement('div');
    bubble.className = 'message program';

    renderLiveToolLogs(bubble, [
      { id: 'f1', name: 'sebile:file_editor', phase: 'Implementing', args: { command: 'view', path: 'web/queries/threads.js', view_range: [1, 140] }, status: 'done', duration: 0.2 },
      { id: 'f2', name: 'sebile:file_editor', phase: 'Implementing', args: { command: 'view', path: 'sanctuary/routes/social_bridge.py', view_range: [1, 110] }, status: 'done', duration: 0.2 },
      {
        id: 'c1',
        name: 'sebile:terminal',
        phase: 'Implementing',
        args: { command: 'Select-String -Path C:\\LLM\\LM-Sanctuary\\sanctuary\\state.py -Pattern "SANCTUARY_DIR|base_dir" | ForEach-Object { $_.Line }' },
        status: 'done',
        duration: 0.1,
      },
    ]);

    assert.equal(bubble.querySelector('.ag-timer-text')?.textContent, 'Working... · 3 tool calls');

    const badges = Array.from(bubble.querySelectorAll('.ag-filetype-badge')).map((el) => el.textContent);
    assert.deepEqual(badges, ['JS', 'PY']);

    const targets = Array.from(bubble.querySelectorAll('.ag-log-target')).map((el) => el.textContent);
    assert.ok(targets.some((t) => t === 'search "SANCTUARY_DIR|base_dir" in state.py'));
    const cmdDetail = Array.from(bubble.querySelectorAll('.antigravity-log-detail pre code'))
      .map((el) => el.textContent)
      .find((txt) => txt.includes('ForEach-Object'));
    assert.ok(cmdDetail, 'Full raw command must remain in expandable detail');
    assert.equal(bubble.querySelector('.sanctuary-task-checklist-card'), null);
    assert.equal(bubble.querySelector('details.antigravity-logs-card').open, false);
  } finally {
    dom.restore();
  }
});

test('non-portrait images render as compact attachment-media-strip while ComfyUI portraits keep portrait-grid', () => {
  const dom = installMockDom();
  const prevNodeUrl = connectionStore.get().nodeUrl;
  connectionStore.set({ nodeUrl: 'http://127.0.0.1:5000' });
  try {
    const chat = dom.document.createElement('div');
    const sentinel = dom.document.createElement('div');
    sentinel.id = 'bottom-sentinel';
    chat.appendChild(sentinel);

    reconcileChat(
      chat,
      [
        {
          id: 'usr_att_1',
          role: 'user',
          text: 'Check this screenshot',
          media: [{ url: '/images/uploads/screen_1.png', type: 'image' }],
        },
        {
          id: 'prgm_att_1',
          role: 'program',
          sender_id: 'sebile',
          text: 'Generated diagram:',
          media: [{ url: '/images/uploads/diagram_1.png', type: 'image', prompt: 'architecture diagram' }],
        },
        {
          id: 'prgm_port_1',
          role: 'program',
          sender_id: 'sebile',
          text: '',
          media: [
            { url: '/images/portraits/port_a.png', type: 'image', prompt: 'silver hair' },
            { url: '/images/portraits/port_b.png', type: 'image', prompt: 'silver hair' },
          ],
        },
      ],
      { programId: 'sebile', sessionId: 'default' }
    );

    const rows = chat.querySelectorAll('.message-row');
    assert.equal(rows.length, 3);

    const userMediaContainer = rows[0].querySelector('.message-bubbles-container');
    assert.equal(userMediaContainer.classList.contains('has-portrait-grid'), false);
    assert.ok(rows[0].querySelector('.attachment-media-strip'));
    assert.equal(rows[0].querySelector('.portrait-grid'), null);

    const progUploadContainer = rows[1].querySelector('.message-bubbles-container');
    assert.equal(progUploadContainer.classList.contains('has-portrait-grid'), false);
    const progStrip = rows[1].querySelector('.attachment-media-strip');
    assert.ok(progStrip);
    assert.equal(rows[1].querySelector('.portrait-grid'), null);
    assert.equal(progStrip.querySelector('.portrait-regen-btn'), null);
    assert.equal(progStrip.querySelector('.portrait-animate-btn'), null);
    assert.ok(progStrip.querySelector('.portrait-share-btn'));
    assert.ok(progStrip.querySelector('.portrait-delete-btn'));

    const progPortraitContainer = rows[2].querySelector('.message-bubbles-container');
    assert.equal(progPortraitContainer.classList.contains('has-portrait-grid'), true);
    const portGrid = rows[2].querySelector('.portrait-grid');
    assert.ok(portGrid);
    assert.ok(portGrid.querySelector('.portrait-regen-btn'));
    assert.ok(portGrid.querySelector('.portrait-animate-btn'));
  } finally {
    connectionStore.set({ nodeUrl: prevNodeUrl });
    dom.restore();
  }
});

test('highlightSlashCommands wraps /commands in pill spans while ignoring URLs, paths, ratios, and pre blocks', () => {
  const dom = installMockDom();
  try {
    const doc = dom.document;
    const chat = doc.createElement('div');
    const sentinel = doc.createElement('div');
    sentinel.id = 'bottom-sentinel';
    chat.appendChild(sentinel);

    reconcileChat(
      chat,
      [
        {
          id: 'usr_cmd_1',
          role: 'user',
          text: '/plan refactor auth and run /honey-debt. Try /help. (/grill_me) "Use /plan"',
        },
        {
          id: 'prgm_cmd_1',
          role: 'program',
          sender_id: 'sebile',
          text: 'Ignore https://example.com/plan, /api/chat, /images/uploads/pic.png, /index.html, yes/no, 2026/12/05, and /a.',
        },
      ],
      { programId: 'sebile', sessionId: 'default' }
    );

    const userRow = chat.querySelector('[data-msg-id="usr_cmd_1"]');
    const userPills = [...userRow.querySelectorAll('.slash-command-pill')];
    assert.deepEqual(
      userPills.map((el) => el.dataset.command),
      ['plan', 'honey-debt', 'help', 'grill_me', 'plan']
    );
    assert.deepEqual(
      userPills.map((el) => el.textContent),
      ['/plan', '/honey-debt', '/help', '/grill_me', '/plan']
    );
    assert.equal(userPills[0].querySelector('.slash-command-sigil')?.textContent, '/');
    assert.ok(userRow.querySelector('.dialogue-quote'));

    const progRow = chat.querySelector('[data-msg-id="prgm_cmd_1"]');
    assert.equal(progRow.querySelectorAll('.slash-command-pill').length, 0);

    // Inline <code>/plan</code> becomes a pill, while <pre><code>/plan</code></pre> stays untouched
    const root = doc.createElement('div');
    const p = doc.createElement('p');
    const inlineCode = doc.createElement('code');
    inlineCode.textContent = '/plan';
    p.append('Run ', inlineCode, ' now.');

    const pre = doc.createElement('pre');
    const preCode = doc.createElement('code');
    preCode.textContent = '/plan';
    pre.appendChild(preCode);

    root.append(p, pre);
    highlightSlashCommands(root);

    assert.equal(inlineCode.classList.contains('slash-command-pill'), true);
    assert.equal(inlineCode.dataset.command, 'plan');
    assert.equal(inlineCode.querySelector('.slash-command-sigil')?.textContent, '/');
    assert.equal(inlineCode.textContent, '/plan');
    assert.equal(preCode.classList.contains('slash-command-pill'), false);
    assert.equal(preCode.querySelector('.slash-command-sigil'), null);

    const css = fs.readFileSync(
      path.join(REPO_ROOT, 'packages', 'sanctuary', 'web', 'assets', 'css', 'sanctuary.css'),
      'utf8'
    );
    assert.ok(css.includes('.slash-command-pill'));
    assert.ok(css.includes('.slash-command-sigil'));
    assert.ok(css.includes('.input-wrapper.has-slash-command'));
    assert.ok(css.includes('.sanctuary-uri-link'));
  } finally {
    dom.restore();
  }
});

test('highlightSanctuaryUris turns sanctuary:// links into clickable gate anchors', () => {
  const dom = installMockDom();
  try {
    const doc = dom.document;
    const chat = doc.createElement('div');
    const opened = [];
    reconcileChat(
      chat,
      [
        {
          id: 'prgm_uri_1',
          role: 'program',
          sender_id: 'sebile',
          text: 'Open sanctuary://form/core:anim_paddle_right or sanctuary://thread/sebile/default.',
        },
      ],
      {
        programId: 'sebile',
        sessionId: 'default',
        onOpenSanctuaryUri: (uri) => opened.push(uri),
      }
    );
    const links = [...chat.querySelectorAll('.sanctuary-uri-link')];
    assert.equal(links.length, 2);
    assert.equal(links[0].getAttribute('href'), 'sanctuary://form/core:anim_paddle_right');
    assert.equal(links[1].getAttribute('href'), 'sanctuary://thread/sebile/default');
    links[0].click();
    assert.deepEqual(opened, ['sanctuary://form/core:anim_paddle_right']);
  } finally {
    dom.restore();
  }
});

test('renderLiveToolLogs renders red and green diff lines for file_editor edits', () => {
  const dom = installMockDom();
  try {
    const bubble = dom.document.createElement('div');
    renderLiveToolLogs(bubble, [
      {
        id: 'edit_diff_1',
        name: 'sebile:file_editor',
        phase: 'Implementing',
        args: {
          command: 'str_replace',
          path: 'packages/oasis/engine/crates/oasis-game/src/selection.rs',
          old_lines: 1,
          new_lines: 1,
          diff: '@@ -10,2 +10,2 @@\n-let old_val = 1;\n+let new_val = 2;',
        },
        status: 'done',
        response: 'Edited selection.rs',
        duration: 0.2,
      },
    ]);

    const diffBlock = bubble.querySelector('.antigravity-log-detail pre.ag-diff-block');
    assert.ok(diffBlock, 'Expected .ag-diff-block inside log detail');
    const delLines = [...diffBlock.querySelectorAll('.ag-diff-line.ag-diff-del')].map((el) => el.textContent);
    const addLines = [...diffBlock.querySelectorAll('.ag-diff-line.ag-diff-add')].map((el) => el.textContent);
    const hunkLines = [...diffBlock.querySelectorAll('.ag-diff-line.ag-diff-hunk')].map((el) => el.textContent);
    assert.deepEqual(delLines, ['-let old_val = 1;']);
    assert.deepEqual(addLines, ['+let new_val = 2;']);
    assert.deepEqual(hunkLines, ['@@ -10,2 +10,2 @@']);

    const rawPre = bubble.querySelector('.antigravity-log-detail pre:not(.ag-diff-block) code');
    assert.ok(rawPre);
    assert.equal(rawPre.textContent.includes('"diff"'), false);
  } finally {
    dom.restore();
  }
});

test('MessageRow summarizes oasis.cli commands, ls flag paths, bounded file_editor views, and oasis_engine argv traces cleanly', () => {
  assert.equal(
    summarizeTerminalCommand('.venv/Scripts/python.exe -m oasis.cli inspect --form core:item_pillar'),
    'oasis inspect core:item_pillar'
  );
  assert.equal(
    summarizeTerminalCommand('python -m oasis.cli build-prop --form core:item_pillar --glb data/oasis/dcc_staging/objects/pillar.glb --bake --override'),
    'oasis build prop core:item_pillar'
  );
  assert.equal(
    summarizeTerminalCommand('ls -la packages/oasis/plugins'),
    'inspect oasis/plugins'
  );

  const boundedRead = formatToolLogDescriptor({
    name: 'sebile:file_editor',
    status: 'done',
    args: { command: 'view', path: 'packages/sebile/runner.py' },
    response: '[Whole-file view bounded to 80 lines of 5450; pass view_range [81, 160] to continue.]\n1\t"""...',
  });
  assert.equal(boundedRead.action, 'Analyzed');
  assert.equal(boundedRead.target, 'runner.py');
  assert.equal(boundedRead.suffix, ' #L1-80');

  const smokeDesc = formatToolLogDescriptor({
    name: 'sebile:oasis_engine',
    status: 'running',
    args: { argv: ['headless-smoke', '--frames', '60'] },
    response: '',
  }, { live: true });
  assert.equal(smokeDesc.action, 'Oasis');
  assert.equal(smokeDesc.target, 'oasis smoke test');

  const doneSmokeDesc = formatToolLogDescriptor({
    name: 'sebile:oasis_engine',
    status: 'completed',
    args: { argv: ['inspect', '--form', 'core:item_pillar'] },
    response: '{"ok":true}',
  });
  assert.equal(doneSmokeDesc.action, 'Analyzed');
  assert.equal(doneSmokeDesc.target, 'inspect core:item_pillar');
});

test('formatHarnessModelLabel strips filesystem paths and weight extensions while keeping Cloud provider prefixes', () => {
  assert.equal(
    formatHarnessModelLabel(
      'C:\\LLM\\LM-Sanctuary\\data\\sanctuary\\models\\llm\\Huihui-Qwen3.8-27B-abliterated-Q5_K.gguf'
    ),
    'Huihui-Qwen3.8-27B-abliterated-Q5_K'
  );
  assert.equal(formatHarnessModelLabel('openai/greenpt/glm-5.3'), 'greenpt/glm-5.3');
  assert.equal(formatHarnessModelLabel('greenpt/glm-5.3'), 'greenpt/glm-5.3');
  assert.equal(formatHarnessModelLabel('/models/Qwen3.safetensors'), 'Qwen3');
});
