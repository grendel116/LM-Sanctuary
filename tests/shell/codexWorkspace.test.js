import test from 'node:test';
import assert from 'node:assert/strict';

import { installMockDom } from '#mocks/mockDom.js';
import { SpatialIndex } from '#shell/core/spatialIndex.js';
import {
  clearQueuedOpsForTests,
  CodexVaultLockedError,
  getQueuedOps,
  invalidateCodexClientCache,
  isVaultLockedError,
  queueBlockOp,
  syncChannel,
} from '#shell/queries/codexClient.js';
import { extractMentions, mountCodexBlockEditor } from '#shell/components/CodexBlockEditor.js';
import { mountCodexScreen } from '#shell/app/codex.js';
import { openCodexModal } from '#shell/components/CodexModal.js';
import { emitSanctuaryEvent } from '#sanctuary/state/connection.js';

function jsonRes(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

test('SpatialIndex inserts, updates, removes, and culls rects accurately', () => {
  const idx = new SpatialIndex(100);
  const a = { id: 'a' };
  const b = { id: 'b' };
  const c = { id: 'c' };

  idx.insert(a, 10, 10, 50, 50);
  idx.insert(b, 400, 400, 500, 500);
  idx.insert(c, 80, 80, 160, 160);

  const hit1 = idx.queryRect(0, 0, 120, 120);
  assert.deepEqual(new Set(hit1), new Set([a, c]));

  idx.update(b, 20, 20, 40, 40);
  const hit2 = idx.queryRect(0, 0, 60, 60);
  assert.deepEqual(new Set(hit2), new Set([a, b]));

  idx.remove(a);
  const hit3 = idx.queryRect(0, 0, 60, 60);
  assert.deepEqual(hit3, [b]);
});

test('CodexBlockEditor extracts [[target_id|label]] & @mentions, runs [[ autocomplete, and cycles visibility pills', async () => {
  const dom = installMockDom();
  const doc = dom.document;
  const host = doc.createElement('div');
  doc.body.appendChild(host);

  const parsed = extractMentions('See [[codex:article:tower|Obsidian Tower]] and @sebile_01.');
  assert.deepEqual(
    parsed.map((m) => [m.target_id, m.syntax]),
    [
      ['codex:article:tower', 'wiki'],
      ['sebile_01', 'at'],
    ]
  );

  let latestBlocks = [];
  let navigatedTo = null;
  const searchCalls = [];

  const editor = mountCodexBlockEditor(host, {
    blocks: [
      {
        id: 'b1',
        kind: 'callout',
        italic: true,
        text: 'Linked to [[codex:article:tower|Obsidian Tower]]',
        visibility: ['public'],
      },
    ],
    searchFn: async (q) => {
      searchCalls.push(q);
      return { results: [{ id: 'codex:article:citadel', title: 'Violet Citadel', kind: 'article' }] };
    },
    onChange: (b) => {
      latestBlocks = b;
    },
    onNavigate: (id) => {
      navigatedTo = id;
    },
  });

  // Mention chip rendered & clickable
  const chip = host.querySelector('.codex-mention-chip');
  assert.ok(chip);
  assert.equal(chip.dataset.targetId, 'codex:article:tower');
  chip.click();
  assert.equal(navigatedTo, 'codex:article:tower');

  // Visibility pill toggles Public -> Private -> Public
  const visPill = host.querySelector('.codex-vis-pill');
  assert.equal(visPill.textContent, 'Public');
  visPill.click();
  assert.deepEqual(latestBlocks[0].visibility, ['private']);
  host.querySelector('.codex-vis-pill').click();
  assert.deepEqual(latestBlocks[0].visibility, ['public']);

  // Trigger [[ autocomplete
  const input = host.querySelector('.codex-block-input');
  input.value = 'Visit [[cit';
  input.selectionStart = input.value.length;
  input.dispatchEvent(new Event('input', { bubbles: true }));

  await new Promise((r) => setTimeout(r, 0));
  assert.equal(searchCalls[0], 'cit');
  const acItem = host.querySelector('.codex-autocomplete-item');
  assert.ok(acItem);
  acItem.click();
  assert.equal(latestBlocks[0].text, 'Visit [[codex:article:citadel|Violet Citadel]]');
  assert.deepEqual(latestBlocks[0].mentions, ['codex:article:citadel']);

  editor.destroy();
});

test('CodexBlockEditor formats paragraph selections with keyboard shortcuts and no toolbar', () => {
  const dom = installMockDom();
  const host = dom.document.createElement('div');
  dom.document.body.appendChild(host);
  let latestText = '';

  const editor = mountCodexBlockEditor(host, {
    blocks: [{ id: 'p1', kind: 'paragraph', text: 'hello world' }],
    onChange: ([block]) => {
      latestText = block.text;
    },
  });

  const input = host.querySelector('.codex-block-input--paragraph');
  input.selectionStart = 6;
  input.selectionEnd = 11;
  input.dispatchEvent(
    Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'b', ctrlKey: true })
  );
  assert.equal(input.value, 'hello **world**');
  assert.equal(latestText, 'hello **world**');

  input.selectionStart = 8;
  input.selectionEnd = 13;
  input.dispatchEvent(
    Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'i', ctrlKey: true })
  );
  assert.equal(input.value, 'hello ***world***');
  assert.equal(latestText, 'hello ***world***');

  input.selectionStart = 9;
  input.selectionEnd = 14;
  input.dispatchEvent(
    Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'b', metaKey: true })
  );
  assert.equal(input.value, 'hello *world*');
  assert.equal(latestText, 'hello *world*');
  assert.equal(host.querySelector('.codex-format-toolbar'), null);

  editor.destroy();
});

test('mountCodexScreen shows loading spinners instead of an initial empty Codex', async () => {
  const dom = installMockDom();
  const host = dom.document.createElement('div');
  dom.document.body.appendChild(host);
  const prevFetch = globalThis.fetch;
  let resolveList;
  let resolveDetail;
  globalThis.fetch = async (url) => {
    if (String(url).endsWith('/api/codex/entries')) {
      return new Promise((resolve) => {
        resolveList = resolve;
      });
    }
    return new Promise((resolve) => {
      resolveDetail = resolve;
    });
  };

  try {
    invalidateCodexClientCache();
    const screen = mountCodexScreen(host);

    assert.equal(host.querySelectorAll('progress.loading-spinner').length, 2);
    assert.equal(host.querySelector('.codex-tree-empty'), null);
    assert.equal(host.querySelector('.codex-empty-stage'), null);

    resolveList(
      jsonRes({
        entries: [{ id: 'codex:article:one', kind: 'article', title: 'One', blocks: [] }],
      })
    );
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.equal(typeof resolveDetail, 'function');
    assert.ok(host.querySelector('progress.loading-spinner'));
    assert.equal(host.querySelector('.codex-empty-stage'), null);
    assert.equal(host.querySelector('.codex-tab-body'), null);

    resolveDetail(
      jsonRes({
        entry: { id: 'codex:article:one', kind: 'article', title: 'One', blocks: [] },
        backlinks: [],
      })
    );
    await screen.ready;
    assert.equal(host.querySelector('progress.loading-spinner'), null);
    assert.ok(host.querySelector('.codex-tab-body'));
  } finally {
    globalThis.fetch = prevFetch;
  }
});

test('mountCodexScreen renders 2-column layout, visibility eye toggle, header map button, nested tree, and map/board viewports', async () => {
  const dom = installMockDom();
  const doc = dom.document;
  const host = doc.createElement('div');
  doc.body.appendChild(host);

  const entries = [
    {
      id: 'codex:article:root',
      kind: 'article',
      domain: 'codex',
      parent_id: null,
      title: 'Sanctuary World',
      tags: ['lore'],
      visibility: ['public'],
      blocks: [{ id: 'blk1', kind: 'paragraph', text: 'Root lore', visibility: ['public'] }],
      payload: {},
    },
    {
      id: 'codex:bookmark:bm1',
      kind: 'bookmark',
      domain: 'browser',
      parent_id: 'codex:article:root',
      title: 'Reference Site',
      tags: ['web'],
      visibility: ['private'],
      blocks: [],
      payload: { url: 'https://example.org' },
    },
    {
      id: 'codex:map:pool',
      kind: 'map',
      domain: 'codex',
      parent_id: null,
      title: 'Pool Atlas',
      tags: [],
      visibility: ['gm_only'],
      blocks: [],
      payload: { slug: 'pool', pins: [{ id: 'p1', label: 'Gate', pos_norm: [0.5, 0.5], visibility: ['public'] }] },
    },
    {
      id: 'codex:board:plot',
      kind: 'board',
      domain: 'codex',
      parent_id: null,
      title: 'Plot Board',
      tags: [],
      visibility: ['private'],
      blocks: [],
      payload: { nodes: [{ id: 'n1', type: 'note', title: 'Clue', x: 10, y: 10, w: 180, h: 80 }], edges: [] },
    },
    {
      id: 'codex:oasis_form:core:anim_warm_hands',
      kind: 'oasis_form',
      domain: 'oasis',
      parent_id: null,
      title: 'warm_hands',
      subtitle: 'Animation',
      tags: ['animation'],
      visibility: ['public'],
      blocks: [],
      payload: {
        editor_id: 'core:anim_warm_hands',
        form_id: 1794,
        record_type: 'Animation',
        winning_plugin: 'core',
        defining_plugin: 'core',
        override_chain: ['core'],
        data: { clip_name: 'warm_hands', duration_s: 1 },
      },
    },
  ];

  const prevFetch = globalThis.fetch;
  const savedBodies = [];
  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    if (u.endsWith('/api/codex/entries') && (!init.method || init.method === 'GET')) {
      return jsonRes({ entries });
    }
    if ((init.method === 'PUT' || init.method === 'POST') && u.includes('/api/codex/entries/') && init.body) {
      const body = JSON.parse(init.body);
      savedBodies.push(body);
      const idx = entries.findIndex((e) => e.id === body.id);
      if (idx >= 0) entries[idx] = { ...entries[idx], ...body };
      return jsonRes({ entry: idx >= 0 ? entries[idx] : body });
    }
    for (const e of entries) {
      if (u.includes(encodeURIComponent(e.id))) {
        return jsonRes({ entry: e, backlinks: [{ id: 'codex:article:root', title: 'Sanctuary World' }] });
      }
    }
    return jsonRes({ ok: true });
  };

  try {
    invalidateCodexClientCache();
    const screen = mountCodexScreen(host);
    await screen.ready;

    assert.ok(host.querySelector('.codex-tree-sidebar'));
    assert.ok(host.querySelector('.codex-left-splitter'));
    assert.ok(host.querySelector('.codex-main-col'));
    assert.equal(host.querySelector('.codex-right-splitter'), null);
    assert.equal(host.querySelector('.codex-inspector-host'), null);
    assert.equal(host.querySelector('.codex-inspector'), null);
    assert.equal(host.querySelector('.codex-toggle-inspector-btn'), null);
    assert.equal(host.querySelector('.codex-breadcrumbs'), null);
    assert.equal(host.querySelector('.codex-crumb'), null);
    assert.equal(host.querySelectorAll('.codex-tree-item').length, 4);
    assert.equal(host.querySelector('.codex-eye-slash'), null);
    assert.equal(host.querySelector('.codex-tree-item[data-entry-id="codex:article:root"]').classList.contains('is-private'), false);
    assert.equal(host.querySelector('.codex-tree-item[data-entry-id="codex:bookmark:bm1"]').classList.contains('is-private'), true);
    assert.equal(host.querySelector('.codex-tree-item[data-entry-id="codex:map:pool"]').classList.contains('is-private'), true);
    assert.equal(host.querySelector('.codex-tree-item[data-entry-id="codex:board:plot"]').classList.contains('is-private'), true);

    assert.equal(host.querySelector('.codex-domain-strip'), null);
    const searchInput = host.querySelector('.codex-sidebar-search .codex-search-input');
    assert.ok(searchInput);

    await screen.selectEntry('codex:bookmark:bm1');

    // Bookmark renders unified page under the Page header tab with locked URL block
    assert.ok(host.querySelector('.codex-underline-tabs [data-tab="page"]'));
    assert.equal(host.querySelector('.codex-underline-tabs [data-tab="details"]'), null);
    assert.equal(host.querySelector('.codex-block-add-bar'), null);
    const bmUrlInput = host.querySelector('[data-block-id="bm_url"] .codex-block-input');
    assert.ok(bmUrlInput);
    assert.equal(bmUrlInput.value, 'https://example.org');
    assert.equal(host.querySelector('[data-block-id="bm_url"] .codex-block-delete.is-locked').disabled, true);

    // Switch to Map and Board -> canvas fills center
    await screen.selectEntry('codex:map:pool');
    assert.ok(host.querySelector('.codex-map-viewport canvas'));

    await screen.selectEntry('codex:board:plot');
    assert.ok(host.querySelector('.codex-board-viewport canvas'));

    await screen.selectEntry('codex:oasis_form:core:anim_warm_hands');
    assert.ok(host.querySelector('[data-form-field="data-json"]'));
    assert.ok(host.querySelector('[data-ck-action="save-form-override"]'));
    assert.equal(host.querySelector('.oasis-form-pill'), null);
    assert.equal(host.querySelector('.codex-entry-meta-line'), null);
    assert.ok(host.querySelector('.codex-underline-tabs [data-tab="page"]'));
    assert.equal(host.querySelector('.codex-underline-tabs [data-tab="details"]'), null);
    const formMetaH = host.querySelector('[data-block-id="form_meta_h"]');
    const formMetaVal = host.querySelector('[data-block-id="form_meta_val"]');
    assert.ok(formMetaH?.classList.contains('codex-block--subscript'));
    assert.ok(formMetaVal?.classList.contains('codex-block--subscript'));
    assert.ok(formMetaVal?.textContent.includes('core:anim_warm_hands'));
    assert.equal(formMetaVal?.querySelector('.codex-lead-label'), null);
    const oasisBlockIds = [...host.querySelectorAll('.codex-block')].map((el) => el.dataset.blockId);
    assert.ok(oasisBlockIds.indexOf('form_meta_h') > oasisBlockIds.indexOf('form_data'));
    assert.ok(oasisBlockIds.indexOf('form_meta_val') > oasisBlockIds.indexOf('form_meta_h'));

    // Oasis group inherits Oasis TREE_GROUPS hierarchy (Actors -> Animation)
    const oasisGrpBtn = host.querySelector('[data-adapter-group="oasis"]');
    assert.ok(oasisGrpBtn);
    oasisGrpBtn.click();
    const actorsGrpBtn = host.querySelector('[data-oasis-group-key="oasis_grp:Actors"]');
    assert.ok(actorsGrpBtn);
    actorsGrpBtn.click();
    const animCatBtn = host.querySelector('[data-oasis-group-key="oasis_cat:Animation"]');
    assert.ok(animCatBtn);
    animCatBtn.click();
    assert.ok(host.querySelector('.codex-tree-item[data-entry-id="codex:oasis_form:core:anim_warm_hands"]'));

    // Search bar filters by title/tags and reveals matches inside collapsed groups
    searchInput.value = 'warm_hands';
    searchInput.dispatchEvent(new Event('input', { bubbles: true }));
    assert.ok(host.querySelector('.codex-tree-item[data-entry-id="codex:oasis_form:core:anim_warm_hands"]'));
    searchInput.value = '';
    searchInput.dispatchEvent(new Event('input', { bubbles: true }));

    // Visibility eye toggle flips public <-> private, and header Map button opens map
    await screen.selectEntry('codex:article:root');
    const visBtn = host.querySelector('.codex-visibility-toggle-btn');
    assert.ok(visBtn);
    assert.equal(visBtn.classList.contains('is-public'), true);
    assert.equal(visBtn.getAttribute('aria-pressed'), 'true');
    visBtn.click();
    await new Promise((r) => setTimeout(r, 0));
    assert.deepEqual(savedBodies.at(-1)?.visibility, ['private']);
    assert.equal(visBtn.classList.contains('is-private'), true);
    assert.equal(visBtn.getAttribute('aria-pressed'), 'false');
    visBtn.click();
    await new Promise((r) => setTimeout(r, 0));
    assert.deepEqual(savedBodies.at(-1)?.visibility, ['public']);
    assert.equal(visBtn.classList.contains('is-public'), true);
    assert.equal(visBtn.getAttribute('aria-pressed'), 'true');

    assert.equal(host.querySelector('.codex-header-map-btn'), null);

    // Collapsing the entry browser hides .codex-tree-sidebar and toggles is-tree-collapsed
    const collapseBtn = host.querySelector('.codex-collapse-tree-btn');
    assert.ok(collapseBtn);
    collapseBtn.click();
    assert.equal(host.querySelector('.codex-tree-sidebar').hidden, true);
    assert.equal(host.querySelector('.codex-workspace').classList.contains('is-tree-collapsed'), true);
    collapseBtn.click();
    assert.equal(host.querySelector('.codex-tree-sidebar').hidden, false);

    // Rich prose formatting, no italic toggle button, locked delete, and /commands menu
    const richHost = doc.createElement('div');
    doc.body.appendChild(richHost);
    let richBlocks = [
      {
        id: 'b_rich',
        kind: 'paragraph',
        locked: true,
        text: '**Lead Label:** *I smile.* "Hello, {{user}}." Techniques: (1) Box breathing—inhale 4, (2) 4-7-8 breathing.',
        visibility: ['public'],
      },
    ];
    const richEditor = mountCodexBlockEditor(richHost, {
      blocks: richBlocks,
      onChange: (next) => {
        richBlocks = next;
      },
    });
    assert.ok(richHost.querySelector('.codex-action-em'));
    assert.ok(richHost.querySelector('.dialogue-quote'));
    assert.ok(richHost.querySelector('.codex-emdash'));
    assert.ok(richHost.querySelector('.codex-placeholder-token'));
    assert.equal(richHost.querySelectorAll('.codex-rendered-list li').length, 2);
    assert.equal(richHost.querySelector('.codex-lead-label strong').textContent, 'Lead Label:');
    assert.equal(richHost.querySelector('.codex-lead-label').textContent.includes('*'), false);
    assert.equal(richHost.querySelector('.codex-block-add-bar'), null);
    assert.equal(richHost.querySelector('.codex-format-toolbar'), null);
    assert.equal(richHost.querySelector('.codex-block-italic-btn'), null);
    assert.equal(richHost.querySelector('.codex-block-delete.is-locked').disabled, true);

    const slashPrompt = richHost.querySelector('.codex-slash-prompt');
    assert.ok(slashPrompt);
    slashPrompt.value = '/callout';
    slashPrompt.dispatchEvent(new Event('input', { bubbles: true }));
    const slashPopover = richHost.querySelector('.codex-slash-popover');
    assert.ok(slashPopover);
    assert.ok(slashPopover.style.bottom || slashPopover.style.top);
    const slashItem = richHost.querySelector('.codex-slash-item[data-kind="callout"]');
    assert.ok(slashItem);
    slashItem.click();
    assert.equal(richBlocks.length, 2);
    assert.equal(richBlocks[1].kind, 'callout');

    const subHost = dom.document.createElement('div');
    dom.document.body.appendChild(subHost);
    const subEditor = mountCodexBlockEditor(subHost, {
      blocks: [
        { id: 'kp_h', kind: 'heading', variant: 'subscript', text: 'Trigger Keywords', locked: true, editable: false },
        { id: 'kp_val', kind: 'paragraph', variant: 'subscript', locked: true, text: 'transition, gradual' },
        { id: 'script_source', kind: 'code', locked: true, editable: false, text: 'fn on_init(ctx) {\n  ctx.warm_hands();\n}' },
      ],
    });
    const kpHeaderRow = subHost.querySelector('[data-block-id="kp_h"]');
    const kpValRow = subHost.querySelector('[data-block-id="kp_val"]');
    const scriptRow = subHost.querySelector('[data-block-id="script_source"]');
    assert.ok(kpHeaderRow?.classList.contains('codex-block--subscript'));
    assert.ok(kpValRow?.classList.contains('codex-block--subscript'));
    assert.equal(kpValRow?.classList.contains('codex-block--callout'), false);
    assert.ok(scriptRow?.querySelector('pre.codex-code-pre code'));
    assert.equal(scriptRow?.querySelector('h3.codex-rendered-heading'), null);
    subEditor.destroy();

    // Every entry kind (including non-Oasis entries) gets a Send to Program button
    await screen.selectEntry('codex:article:1');
    assert.ok(host.querySelector('[data-ck-action="send-entry-to-program"]'));

    richHost.querySelector('.codex-block-rendered').click();
    assert.ok(richHost.querySelector('.codex-block.is-editing'));
    richEditor.destroy();

    screen.destroy();
  } finally {
    globalThis.fetch = prevFetch;
  }
});

test('openCodexModal opens Sanctuary classic modal with monochrome SVG, Page/Details tabs, and glass-select', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  globalThis.fetch = async () =>
    jsonRes({
      entry: {
        id: 'codex:program_card:sebile',
        kind: 'program_card',
        title: 'Sebile',
        tags: ['npc'],
        visibility: ['program:sebile'],
        blocks: [{ id: 'b1', kind: 'paragraph', text: 'Keeper of the pool', visibility: ['public'] }],
        payload: { character_prompt: 'Calm oracle', image_prompt: 'Violet robes' },
      },
      backlinks: [],
    });

  try {
    const modal = await openCodexModal({
      entryId: 'codex:program_card:sebile',
    });

    assert.ok(dom.document.querySelector('#codex-entry-modal'));
    assert.ok(dom.document.querySelector('#codex-entry-modal .classic-modal-title .codex-svg-icon').innerHTML.includes('<svg'));
    assert.equal(dom.document.querySelector('#codex-entry-modal .codex-open-workspace-btn'), null);
    assert.ok(dom.document.querySelector('#codex-entry-modal .codex-block-editor'));

    dom.document.querySelector('#codex-entry-modal .codex-underline-tab[data-tab="details"]').click();
    const textareas = [...dom.document.querySelectorAll('#codex-entry-modal .codex-details-panel textarea')];
    assert.ok(textareas.some((ta) => ta.value === 'Violet robes'));
    assert.ok(dom.document.querySelector('#codex-entry-modal select.glass-select'));
    assert.ok(dom.document.querySelector('#codex-entry-modal .switch-container'));
    assert.equal(dom.document.querySelector('#codex-entry-modal .codex-inspector'), null);
    assert.equal(dom.document.querySelector('#codex-entry-modal .codex-hero-preview'), null);

    modal.close();
  } finally {
    globalThis.fetch = prevFetch;
  }
});

test('Vault-locked 503 fails closed with empty/disabled UI, never touches IndexedDB, and syncChannel queues offline ops in memory', async () => {
  const dom = installMockDom();
  const doc = dom.document;
  const host = doc.createElement('div');
  doc.body.appendChild(host);

  let indexedDbAccessed = false;
  const prevIdb = globalThis.indexedDB;
  Object.defineProperty(globalThis, 'indexedDB', {
    configurable: true,
    get() {
      indexedDbAccessed = true;
      return undefined;
    },
  });

  const prevFetch = globalThis.fetch;
  globalThis.fetch = async () => jsonRes({ error: 'Vault is locked', locked: true }, 503);

  try {
    invalidateCodexClientCache();
    const screen = mountCodexScreen(host);
    await screen.ready;

    assert.ok(host.querySelector('.codex-workspace.is-vault-locked'));
    assert.ok(host.querySelector('.codex-vault-locked-panel'));
    assert.ok(host.querySelector('.codex-unlock-btn'));
    assert.equal(host.querySelector('.codex-locked-notice'), null);
    assert.equal(host.querySelector('.codex-new-btn').disabled, true);
    assert.equal(host.querySelector('.codex-search-input').disabled, true);
    assert.equal(host.querySelector('.codex-search-input').placeholder, '');
    assert.equal(host.querySelectorAll('.codex-tree-item').length, 0);

    const modal = await openCodexModal({ entryId: 'codex:article:secret' });
    assert.ok(doc.querySelector('#codex-entry-modal .codex-vault-locked-panel'));
    modal.close();

    // CRDT offline queueing in memory + flush on reconnect
    clearQueuedOpsForTests();
    queueBlockOp('codex:article:1', 'private', { id: 'b1', text: 'Draft' });
    assert.equal(getQueuedOps('codex:article:1', 'private').length, 1);

    await assert.rejects(
      () => syncChannel('codex:article:1', 'private'),
      (err) => err instanceof CodexVaultLockedError && isVaultLockedError(err)
    );

    globalThis.fetch = async () => jsonRes({ ok: true, merged: 1 });
    const synced = await syncChannel('codex:article:1', 'private');
    assert.equal(synced.ok, true);
    assert.equal(getQueuedOps('codex:article:1', 'private').length, 0);
    assert.equal(indexedDbAccessed, false);

    // Emitting sanctuary:vault-changed { unlocked: true } immediately dismisses locked state and loads entries
    globalThis.fetch = async (url) => {
      if (String(url).endsWith('/api/codex/entries')) {
        return jsonRes({
          entries: [{ id: 'codex:article:unlocked', kind: 'article', domain: 'codex', title: 'Unlocked Entry', blocks: [] }],
        });
      }
      return jsonRes({
        entry: { id: 'codex:article:unlocked', kind: 'article', domain: 'codex', title: 'Unlocked Entry', blocks: [] },
        backlinks: [],
      });
    };
    emitSanctuaryEvent('sanctuary:vault-changed', { unlocked: true });
    await new Promise((r) => setTimeout(r, 20));
    assert.equal(host.querySelector('.codex-workspace.is-vault-locked'), null);
    assert.equal(host.querySelectorAll('.codex-tree-item').length, 1);

    screen.destroy();
  } finally {
    globalThis.fetch = prevFetch;
    if (prevIdb === undefined) {
      delete globalThis.indexedDB;
    } else {
      Object.defineProperty(globalThis, 'indexedDB', { configurable: true, value: prevIdb });
    }
  }
});

test('mountCodexScreen groups program children by Lorebooks (sub-grouped by book_name) and Databanks sorted alphabetically', async () => {
  const dom = installMockDom();
  const doc = dom.document;
  const host = doc.createElement('div');
  doc.body.appendChild(host);

  const entries = [
    {
      id: 'codex:program_card:sebile',
      kind: 'program_card',
      domain: 'sanctuary',
      parent_id: null,
      title: 'Sebile',
      visibility: ['program:sebile', 'gm_only'],
      blocks: [],
      payload: { program_id: 'sebile' },
    },
    {
      id: 'codex:databank_doc:sebile:moon_heart',
      kind: 'databank_doc',
      domain: 'sanctuary',
      parent_id: 'codex:program_card:sebile',
      title: 'Moon Heart',
      visibility: ['program:sebile', 'gm_only'],
      blocks: [],
      payload: { program_id: 'sebile', doc_id: 'moon_heart' },
    },
    {
      id: 'codex:databank_doc:sebile:alpha_notes',
      kind: 'databank_doc',
      domain: 'sanctuary',
      parent_id: 'codex:program_card:sebile',
      title: 'Alpha Notes',
      visibility: ['program:sebile', 'gm_only'],
      blocks: [],
      payload: { program_id: 'sebile', doc_id: 'alpha_notes' },
    },
    {
      id: 'codex:lore_entry:sebile:therapy_0',
      kind: 'lore_entry',
      domain: 'sanctuary',
      parent_id: 'codex:program_card:sebile',
      title: 'Body Scan',
      subtitle: 'Therapy Master · body',
      visibility: ['program:sebile', 'gm_only'],
      blocks: [],
      payload: { program_id: 'sebile', source: 'therapy_master.json', book_name: 'Therapy Master' },
    },
    {
      id: 'codex:lore_entry:sebile:therapy_1',
      kind: 'lore_entry',
      domain: 'sanctuary',
      parent_id: 'codex:program_card:sebile',
      title: 'Attachment Styles',
      subtitle: 'Therapy Master · attachment',
      visibility: ['program:sebile', 'gm_only'],
      blocks: [],
      payload: { program_id: 'sebile', source: 'therapy_master.json', book_name: 'Therapy Master' },
    },
    {
      id: 'codex:lore_entry:sebile:marx_0',
      kind: 'lore_entry',
      domain: 'sanctuary',
      parent_id: 'codex:program_card:sebile',
      title: 'Anarchy and Communism',
      subtitle: 'Revolutionary Theory · anarchy',
      visibility: ['program:sebile', 'gm_only'],
      blocks: [],
      payload: { program_id: 'sebile', source: 'marxist_theory.json', book_name: 'Revolutionary Theory' },
    },
  ];

  const prevFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u.endsWith('/api/codex/entries')) {
      return jsonRes({ entries });
    }
    const found = entries.find((e) => u.includes(encodeURIComponent(e.id)));
    return jsonRes({ entry: found || entries[0], backlinks: [] });
  };

  try {
    invalidateCodexClientCache();
    const screen = mountCodexScreen(host);
    await screen.ready;

    assert.equal(host.querySelector('.codex-eye-slash'), null);
    assert.equal(
      host.querySelector('.codex-tree-item[data-entry-id="codex:program_card:sebile"]').classList.contains('is-private'),
      true
    );

    const groupKeys = [...host.querySelectorAll('[data-program-group-key]')].map(
      (el) => el.dataset.programGroupKey
    );
    assert.deepEqual(groupKeys, [
      'prog_grp:codex:program_card:sebile:lorebooks',
      'prog_lore:codex:program_card:sebile:Revolutionary Theory',
      'prog_lore:codex:program_card:sebile:Therapy Master',
      'prog_grp:codex:program_card:sebile:databanks',
    ]);

    const orderedTitles = [...host.querySelectorAll('.codex-tree-item .codex-tree-label-text')].map(
      (el) => el.textContent
    );
    assert.deepEqual(orderedTitles, [
      'Sebile',
      'Anarchy and Communism',
      'Attachment Styles',
      'Body Scan',
      'Alpha Notes',
      'Moon Heart',
    ]);

    // Collapsing Therapy Master hides its entries while keeping Revolutionary Theory and Databanks visible
    const therapyBtn = host.querySelector(
      '[data-program-group-key="prog_lore:codex:program_card:sebile:Therapy Master"]'
    );
    assert.ok(therapyBtn);
    assert.equal(therapyBtn.getAttribute('aria-expanded'), 'true');
    therapyBtn.click();
    assert.equal(
      host
        .querySelector('[data-program-group-key="prog_lore:codex:program_card:sebile:Therapy Master"]')
        .getAttribute('aria-expanded'),
      'false'
    );
    assert.equal(host.querySelector('.codex-tree-item[data-entry-id="codex:lore_entry:sebile:therapy_0"]'), null);
    assert.ok(host.querySelector('.codex-tree-item[data-entry-id="codex:lore_entry:sebile:marx_0"]'));
    assert.ok(host.querySelector('.codex-tree-item[data-entry-id="codex:databank_doc:sebile:alpha_notes"]'));

    // Re-expanding restores them
    host
      .querySelector('[data-program-group-key="prog_lore:codex:program_card:sebile:Therapy Master"]')
      .click();
    assert.ok(host.querySelector('.codex-tree-item[data-entry-id="codex:lore_entry:sebile:therapy_0"]'));

    screen.destroy();
  } finally {
    globalThis.fetch = prevFetch;
  }
});

test('mountCodexScreen renders bookmark webpage preview, omits Place/Revert on Oasis forms, adds Save Program + speech-bubble, and supports sidebar context menu', async () => {
  const dom = installMockDom();
  const doc = dom.document;
  const host = doc.createElement('div');
  doc.body.appendChild(host);

  const entries = [
    {
      id: 'codex:article:art1',
      kind: 'article',
      domain: 'codex',
      parent_id: null,
      title: 'World Lore',
      visibility: ['public'],
      blocks: [],
      payload: {},
    },
    {
      id: 'codex:bookmark:bm_frame',
      kind: 'bookmark',
      domain: 'browser',
      parent_id: null,
      title: 'Framed Guide',
      visibility: ['private'],
      blocks: [],
      payload: { url: 'https://example.org/guide' },
    },
    {
      id: 'codex:bookmark:bm_reader',
      kind: 'bookmark',
      domain: 'browser',
      parent_id: null,
      title: 'Reader Only Site',
      visibility: ['private'],
      blocks: [],
      payload: { url: 'https://blocked.example.org/post' },
    },
    {
      id: 'codex:oasis_form:staging:obj1',
      kind: 'oasis_form',
      domain: 'oasis',
      parent_id: null,
      title: 'obj1',
      subtitle: 'Object',
      visibility: ['public'],
      blocks: [],
      payload: {
        editor_id: 'staging:obj1',
        form_id: 2048,
        record_type: 'Object',
        winning_plugin: 'staging',
        defining_plugin: 'core',
        override_chain: ['core', 'staging'],
        data: { name: 'Urn' },
      },
    },
    {
      id: 'codex:program_card:sebile',
      kind: 'program_card',
      domain: 'sanctuary',
      parent_id: null,
      title: 'Sebile',
      visibility: ['program:sebile', 'gm_only'],
      blocks: [
        { id: 'desc', kind: 'paragraph', text: 'Desc', locked: true },
        { id: 'first_mes', kind: 'callout', variant: 'speech-bubble', text: 'Hello, {{user}}.', locked: true },
      ],
      payload: {
        program_id: 'sebile',
        theme: { program_bubble: 'rgba(30, 27, 37, 0.85)', primary_accent: '#A855F7' },
      },
    },
  ];

  const savedBodies = [];
  const deletedIds = [];
  const openedUrls = [];
  const prevFetch = globalThis.fetch;
  const prevOpen = globalThis.__sanctuaryOpenInBrowser;
  globalThis.__sanctuaryOpenInBrowser = (url) => openedUrls.push(url);

  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    if (u.endsWith('/api/browser/reader') && init.method === 'POST') {
      const req = JSON.parse(init.body || '{}');
      if (req.url === 'https://example.org/guide') {
        return jsonRes({
          page: {
            url: req.url,
            title: 'Example Guide',
            siteName: 'example.org',
            excerpt: 'Guide excerpt',
            frameAllowed: true,
            frameBlockedReason: '',
          },
        });
      }
      return jsonRes({
        page: {
          url: req.url,
          title: 'Blocked Article',
          siteName: 'blocked.example.org',
          excerpt: 'Extracted reader summary.',
          frameAllowed: false,
          frameBlockedReason: 'X-Frame-Options: DENY',
        },
      });
    }
    if (u.endsWith('/api/codex/entries') && (!init.method || init.method === 'GET')) {
      return jsonRes({ entries });
    }
    if ((init.method === 'PUT' || init.method === 'POST') && u.includes('/api/codex/entries/') && init.body) {
      const body = JSON.parse(init.body);
      savedBodies.push(body);
      const idx = entries.findIndex((e) => e.id === body.id);
      if (idx >= 0) entries[idx] = { ...entries[idx], ...body };
      else entries.push(body);
      return jsonRes({ entry: idx >= 0 ? entries[idx] : body });
    }
    if (init.method === 'DELETE' && u.includes('/api/codex/entries/')) {
      const rawId = decodeURIComponent(u.split('/api/codex/entries/')[1].split('?')[0]);
      deletedIds.push(rawId);
      const idx = entries.findIndex((e) => e.id === rawId);
      if (idx >= 0) entries.splice(idx, 1);
      return jsonRes({ ok: true });
    }
    for (const e of entries) {
      if (u.includes(encodeURIComponent(e.id))) {
        return jsonRes({ entry: e, backlinks: [] });
      }
    }
    return jsonRes({ ok: true });
  };

  try {
    invalidateCodexClientCache();
    const screen = mountCodexScreen(host);
    await screen.ready;

    // 1. Bookmark webpage preview (iframe when frameAllowed, reader card when blocked)
    await screen.selectEntry('codex:bookmark:bm_frame');
    await new Promise((r) => setTimeout(r, 10));
    const frame = host.querySelector('.codex-web-preview-frame');
    assert.ok(frame);
    assert.equal(frame.src, 'https://example.org/guide');
    host.querySelector('[data-codex-action="open-in-browser"]').click();
    assert.deepEqual(openedUrls, ['https://example.org/guide']);

    await screen.selectEntry('codex:bookmark:bm_reader');
    await new Promise((r) => setTimeout(r, 10));
    assert.equal(host.querySelector('.codex-web-preview-frame'), null);
    assert.ok(host.querySelector('.codex-web-preview-reader')?.textContent.includes('Extracted reader summary.'));

    // 2. Oasis form omits + Place in Cell and Revert Override
    await screen.selectEntry('codex:oasis_form:staging:obj1');
    assert.equal(host.querySelector('[data-ck-action="place-form-cell"]'), null);
    const btnTexts = [...host.querySelectorAll('.codex-inline-actions button')].map((b) => b.textContent);
    assert.equal(btnTexts.includes('Revert Override'), false);
    assert.equal(btnTexts.includes('Save Form'), true);

    // 3. Program card has Save Program button and speech-bubble first_mes
    await screen.selectEntry('codex:program_card:sebile');
    const firstMesBlock = host.querySelector('[data-block-id="first_mes"]');
    assert.ok(firstMesBlock?.classList.contains('codex-block--speech-bubble'));
    const saveProgBtn = host.querySelector('[data-ck-action="save-program"]');
    assert.ok(saveProgBtn);
    const savesBefore = savedBodies.length;
    saveProgBtn.click();
    await new Promise((r) => setTimeout(r, 10));
    assert.equal(savedBodies.length, savesBefore + 1);
    assert.equal(savedBodies.at(-1).id, 'codex:program_card:sebile');

    // 4. Sidebar right-click context menu: Hide (Private), New Folder, Delete
    const artRow = host.querySelector('.codex-tree-item[data-entry-id="codex:article:art1"]');
    assert.ok(artRow);
    artRow.dispatchEvent(new Event('contextmenu', { bubbles: true, cancelable: true }));
    const ctxMenu = host.querySelector('.codex-context-menu');
    assert.equal(ctxMenu.hidden, false);
    const visCtxBtn = ctxMenu.querySelector('[data-context-action="toggle-visibility"]');
    assert.equal(visCtxBtn.textContent, 'Hide (Private)');
    visCtxBtn.click();
    await new Promise((r) => setTimeout(r, 10));
    assert.deepEqual(savedBodies.at(-1).visibility, ['private']);
    assert.equal(
      host.querySelector('.codex-tree-item[data-entry-id="codex:article:art1"]').classList.contains('is-private'),
      true
    );

    // Right-click sidebar background to create New Folder
    host.querySelector('.codex-sidebar-body').dispatchEvent(
      new Event('contextmenu', { bubbles: true, cancelable: true })
    );
    const newFolderBtn = host.querySelector('.codex-context-menu [data-context-action="new-folder"]');
    assert.ok(newFolderBtn);
    newFolderBtn.click();
    await new Promise((r) => setTimeout(r, 10));
    const createdFolder = savedBodies.find((b) => b.kind === 'folder');
    assert.ok(createdFolder);
    assert.ok(host.querySelector(`.codex-tree-item[data-entry-id="${createdFolder.id}"]`));

    // Right-click article to Delete
    host.querySelector('.codex-tree-item[data-entry-id="codex:article:art1"]').dispatchEvent(
      new Event('contextmenu', { bubbles: true, cancelable: true })
    );
    host.querySelector('.codex-context-menu [data-context-action="delete"]').click();
    await new Promise((r) => setTimeout(r, 10));
    assert.equal(deletedIds.includes('codex:article:art1'), true);
    assert.equal(host.querySelector('.codex-tree-item[data-entry-id="codex:article:art1"]'), null);

    screen.destroy();
  } finally {
    globalThis.fetch = prevFetch;
    if (prevOpen === undefined) delete globalThis.__sanctuaryOpenInBrowser;
    else globalThis.__sanctuaryOpenInBrowser = prevOpen;
  }
});

test('CodexBlockEditor makes code blocks collapsible and mountCodexScreen supports right-click Add Tab/Map/Board on sidebar and Page header', async () => {
  const dom = installMockDom();
  const doc = dom.document;
  const host = doc.createElement('div');
  doc.body.appendChild(host);

  const longCode = Array.from({ length: 15 }, (_, i) => `line_${i + 1}();`).join('\n');
  const entries = [
    {
      id: 'codex:article:notes',
      kind: 'article',
      domain: 'codex',
      parent_id: null,
      title: 'Notes',
      visibility: ['public'],
      blocks: [
        { id: 'c_short', kind: 'code', text: 'const x = 1;\nconst y = 2;', visibility: ['public'] },
        { id: 'c_long', kind: 'code', text: longCode, visibility: ['public'] },
      ],
      payload: {},
    },
  ];

  const savedBodies = [];
  const prevFetch = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    if (u.endsWith('/api/codex/entries') && (!init.method || init.method === 'GET')) {
      return jsonRes({ entries });
    }
    if ((init.method === 'PUT' || init.method === 'POST') && u.includes('/api/codex/entries/') && init.body) {
      const body = JSON.parse(init.body);
      savedBodies.push(body);
      const idx = entries.findIndex((e) => e.id === body.id);
      if (idx >= 0) entries[idx] = { ...entries[idx], ...body };
      return jsonRes({ entry: idx >= 0 ? entries[idx] : body });
    }
    if (u.includes(encodeURIComponent('codex:article:notes'))) {
      return jsonRes({ entry: entries[0], backlinks: [] });
    }
    return jsonRes({ ok: true });
  };

  try {
    invalidateCodexClientCache();
    const screen = mountCodexScreen(host);
    await screen.ready;

    // 1. Article has Page header tab
    assert.ok(host.querySelector('.codex-underline-tabs [data-tab="page"]'));

    // 2. Short code block starts expanded, long (>12 lines) starts collapsed, both toggle on click
    const shortRow = host.querySelector('[data-block-id="c_short"]');
    const longRow = host.querySelector('[data-block-id="c_long"]');
    assert.equal(shortRow.classList.contains('is-collapsed'), false);
    assert.equal(longRow.classList.contains('is-collapsed'), true);
    shortRow.querySelector('.codex-code-toggle').click();
    assert.equal(shortRow.classList.contains('is-collapsed'), true);
    longRow.querySelector('.codex-code-toggle').click();
    assert.equal(longRow.classList.contains('is-collapsed'), false);

    // 3. Right-click sidebar entry -> Add Tab
    host.querySelector('.codex-tree-item[data-entry-id="codex:article:notes"]').dispatchEvent(
      new Event('contextmenu', { bubbles: true, cancelable: true })
    );
    const addTabBtn = host.querySelector('.codex-context-menu [data-context-action="add-tab"]');
    assert.ok(addTabBtn);
    addTabBtn.click();
    await new Promise((r) => setTimeout(r, 10));
    assert.equal(entries[0].payload?.tabs?.length, 1);
    assert.equal(entries[0].payload.tabs[0].kind, 'page');
    assert.ok(host.querySelector(`.codex-underline-tab.is-active[data-tab="${entries[0].payload.tabs[0].id}"]`));

    // 4. Right-click Page tab bar -> Add Map & Add Board
    host.querySelector('.codex-underline-tabs').dispatchEvent(
      new Event('contextmenu', { bubbles: true, cancelable: true })
    );
    host.querySelector('.codex-context-menu [data-context-action="add-map-tab"]').click();
    await new Promise((r) => setTimeout(r, 10));
    assert.equal(entries[0].payload?.tabs?.length, 2);
    assert.equal(entries[0].payload.tabs[1].kind, 'map');
    assert.ok(host.querySelector('.codex-map-viewport canvas'));

    host.querySelector('.codex-underline-tabs').dispatchEvent(
      new Event('contextmenu', { bubbles: true, cancelable: true })
    );
    host.querySelector('.codex-context-menu [data-context-action="add-board-tab"]').click();
    await new Promise((r) => setTimeout(r, 10));
    assert.equal(entries[0].payload?.tabs?.length, 3);
    assert.equal(entries[0].payload.tabs[2].kind, 'board');
    assert.ok(host.querySelector('.codex-board-viewport canvas'));

    screen.destroy();
  } finally {
    globalThis.fetch = prevFetch;
  }
});

test('mountCodexScreen supports drag-and-drop reparenting into folders, rejects cycles, and supports un-nesting to root', async () => {
  const dom = installMockDom();
  const doc = dom.document;
  const host = doc.createElement('div');
  doc.body.appendChild(host);

  const entries = [
    {
      id: 'codex:folder:f1',
      kind: 'folder',
      domain: 'codex',
      parent_id: null,
      title: 'My Folder',
      visibility: ['private'],
      blocks: [],
      payload: {},
    },
    {
      id: 'codex:article:a1',
      kind: 'article',
      domain: 'codex',
      parent_id: null,
      title: 'Loose Article',
      visibility: ['private'],
      blocks: [],
      payload: {},
    },
  ];

  const savedBodies = [];
  const prevFetch = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    if (u.endsWith('/api/codex/entries') && (!init.method || init.method === 'GET')) {
      return jsonRes({ entries });
    }
    if ((init.method === 'PUT' || init.method === 'POST') && u.includes('/api/codex/entries/') && init.body) {
      const body = JSON.parse(init.body);
      savedBodies.push(body);
      const idx = entries.findIndex((e) => e.id === body.id);
      if (idx >= 0) entries[idx] = { ...entries[idx], ...body };
      return jsonRes({ entry: idx >= 0 ? entries[idx] : body });
    }
    const found = entries.find((e) => u.includes(encodeURIComponent(e.id)));
    return jsonRes({ entry: found || entries[0], backlinks: [] });
  };

  function makeDragEvent(type, dataMap) {
    const ev = new Event(type, { bubbles: true, cancelable: true });
    ev.dataTransfer = {
      effectAllowed: 'none',
      dropEffect: 'none',
      setData(k, v) { dataMap.set(k, v); },
      getData(k) { return dataMap.get(k) || ''; },
    };
    return ev;
  }

  try {
    invalidateCodexClientCache();
    const screen = mountCodexScreen(host);
    await screen.ready;

    const dataMap = new Map();
    const artRow = host.querySelector('.codex-tree-item[data-entry-id="codex:article:a1"]');
    const folderRow = host.querySelector('.codex-tree-item[data-entry-id="codex:folder:f1"]');
    assert.equal(artRow.draggable, true);
    assert.equal(folderRow.draggable, true);

    // 1. Drag article onto folder -> reparents article under folder
    artRow.dispatchEvent(makeDragEvent('dragstart', dataMap));
    folderRow.dispatchEvent(makeDragEvent('dragover', dataMap));
    assert.equal(folderRow.classList.contains('is-drop-target'), true);
    folderRow.dispatchEvent(makeDragEvent('drop', dataMap));
    await new Promise((r) => setTimeout(r, 10));

    assert.equal(entries.find((e) => e.id === 'codex:article:a1').parent_id, 'codex:folder:f1');
    const nestedArt = host.querySelector('.codex-tree-item[data-entry-id="codex:article:a1"]');
    assert.ok(nestedArt);
    assert.equal(nestedArt.style.paddingInlineStart, '22px');

    // 2. Dropping folder onto its own child article is rejected (no cycle)
    const savesBeforeCycle = savedBodies.length;
    const folderRow2 = host.querySelector('.codex-tree-item[data-entry-id="codex:folder:f1"]');
    const cycleMap = new Map();
    folderRow2.dispatchEvent(makeDragEvent('dragstart', cycleMap));
    nestedArt.dispatchEvent(makeDragEvent('drop', cycleMap));
    await new Promise((r) => setTimeout(r, 10));
    assert.equal(savedBodies.length, savesBeforeCycle);
    assert.equal(entries.find((e) => e.id === 'codex:folder:f1').parent_id, null);

    // 3. Drag nested article onto CODEX header -> un-nests back to root
    const unnestMap = new Map();
    const header = host.querySelector('.codex-tree-header');
    host.querySelector('.codex-tree-item[data-entry-id="codex:article:a1"]').dispatchEvent(
      makeDragEvent('dragstart', unnestMap)
    );
    header.dispatchEvent(makeDragEvent('dragover', unnestMap));
    header.dispatchEvent(makeDragEvent('drop', unnestMap));
    await new Promise((r) => setTimeout(r, 10));
    assert.equal(entries.find((e) => e.id === 'codex:article:a1').parent_id, null);
    assert.equal(
      host.querySelector('.codex-tree-item[data-entry-id="codex:article:a1"]').style.paddingInlineStart,
      '8px'
    );

    screen.destroy();
  } finally {
    globalThis.fetch = prevFetch;
  }
});

test('mountCodexScreen preserves renamed article title when editing body blocks and persists on input/change', async () => {
  const dom = installMockDom();
  const doc = dom.document;
  const host = doc.createElement('div');
  doc.body.appendChild(host);

  const entries = [
    {
      id: 'codex:article:new_art',
      kind: 'article',
      domain: 'codex',
      parent_id: null,
      title: 'New Article',
      visibility: ['private'],
      blocks: [{ id: 'b1', kind: 'paragraph', text: '', visibility: ['private'] }],
      payload: {},
    },
  ];

  const savedBodies = [];
  const prevFetch = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    if (u.endsWith('/api/codex/entries') && (!init.method || init.method === 'GET')) {
      return jsonRes({ entries });
    }
    if ((init.method === 'PUT' || init.method === 'POST') && u.includes('/api/codex/entries/') && init.body) {
      const body = JSON.parse(init.body);
      savedBodies.push(body);
      const idx = entries.findIndex((e) => e.id === body.id);
      if (idx >= 0) entries[idx] = { ...entries[idx], ...body };
      return jsonRes({ entry: idx >= 0 ? entries[idx] : body });
    }
    return jsonRes({ entry: entries[0], backlinks: [] });
  };

  try {
    invalidateCodexClientCache();
    const screen = mountCodexScreen(host);
    await screen.ready;

    const titleInput = host.querySelector('.codex-inline-title');
    assert.equal(titleInput.value, 'New Article');

    // Rename via input, then immediately edit a body block before any blur/change on titleInput
    titleInput.value = 'Starters';
    titleInput.dispatchEvent(new Event('input', { bubbles: true }));
    assert.equal(
      host.querySelector('.codex-tree-item[data-entry-id="codex:article:new_art"] .codex-tree-label-text').textContent,
      'Starters'
    );

    const blockInput = host.querySelector('[data-block-id="b1"] .codex-block-input');
    blockInput.value = 'Starters & Climax';
    blockInput.dispatchEvent(new Event('input', { bubbles: true }));
    await new Promise((r) => setTimeout(r, 20));

    assert.equal(savedBodies.at(-1).title, 'Starters');
    assert.equal(entries[0].title, 'Starters');
    assert.equal(
      host.querySelector('.codex-tree-item[data-entry-id="codex:article:new_art"] .codex-tree-label-text').textContent,
      'Starters'
    );

    // Explicit change event on titleInput also persists without reverting
    titleInput.value = 'Starters Final';
    titleInput.dispatchEvent(new Event('change', { bubbles: true }));
    await new Promise((r) => setTimeout(r, 20));
    assert.equal(savedBodies.at(-1).title, 'Starters Final');

    screen.destroy();
  } finally {
    globalThis.fetch = prevFetch;
  }
});

test('mountCodexScreen persists folder and group collapse state across remounts', async () => {
  const dom = installMockDom();
  const doc = dom.document;
  const host = doc.createElement('div');
  doc.body.appendChild(host);

  const entries = [
    {
      id: 'codex:folder:eden',
      kind: 'folder',
      domain: 'codex',
      parent_id: null,
      title: 'Pokemon: Eden',
      visibility: ['private'],
      blocks: [],
      payload: {},
    },
    {
      id: 'codex:article:starters',
      kind: 'article',
      domain: 'codex',
      parent_id: 'codex:folder:eden',
      title: 'Starters',
      visibility: ['private'],
      blocks: [],
      payload: {},
    },
    {
      id: 'codex:program_card:sebile',
      kind: 'program_card',
      domain: 'sanctuary',
      parent_id: null,
      title: 'Sebile',
      visibility: ['program:sebile', 'gm_only'],
      blocks: [],
      payload: { program_id: 'sebile' },
    },
  ];

  const prevFetch = globalThis.fetch;
  const prevStorage = globalThis.localStorage;
  const memStore = new Map();
  globalThis.localStorage = {
    getItem(k) { return memStore.has(k) ? memStore.get(k) : null; },
    setItem(k, v) { memStore.set(k, String(v)); },
    removeItem(k) { memStore.delete(k); },
  };
  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u.endsWith('/api/codex/entries')) {
      return jsonRes({ entries });
    }
    const found = entries.find((e) => u.includes(encodeURIComponent(e.id)));
    return jsonRes({ entry: found || entries[0], backlinks: [] });
  };

  try {
    invalidateCodexClientCache();

    const screen1 = mountCodexScreen(host);
    await screen1.ready;

    assert.ok(host.querySelector('.codex-tree-item[data-entry-id="codex:article:starters"]'));
    assert.ok(host.querySelector('.codex-tree-item[data-entry-id="codex:program_card:sebile"]'));

    // Collapse folder and Programs & Lore adapter group
    host.querySelector('.codex-tree-item[data-entry-id="codex:folder:eden"] .codex-tree-caret').click();
    host.querySelector('[data-adapter-group="sanctuary"]').click();
    assert.equal(Boolean(host.querySelector('.codex-tree-item[data-entry-id="codex:article:starters"]')), false);
    assert.equal(Boolean(host.querySelector('.codex-tree-item[data-entry-id="codex:program_card:sebile"]')), false);
    screen1.destroy();

    // Remount -> collapsed state is restored from localStorage
    invalidateCodexClientCache();
    const screen2 = mountCodexScreen(host);
    await screen2.ready;
    assert.equal(Boolean(host.querySelector('.codex-tree-item[data-entry-id="codex:article:starters"]')), false);
    assert.equal(Boolean(host.querySelector('.codex-tree-item[data-entry-id="codex:program_card:sebile"]')), false);
    assert.equal(
      host.querySelector('[data-adapter-group="sanctuary"]').getAttribute('aria-expanded'),
      'false'
    );
    screen2.destroy();
  } finally {
    if (prevStorage === undefined) delete globalThis.localStorage;
    else globalThis.localStorage = prevStorage;
    globalThis.fetch = prevFetch;
  }
});

test('openCodexModal recovers program_card from /api/programs/profile on Codex GET failure and refuses empty stub overwrite when recovery fails', async () => {
  const dom = installMockDom();
  const prevFetch = globalThis.fetch;
  const requests = [];
  let allowProfileFallback = true;

  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    requests.push({ url: u, method: init?.method || 'GET', body: String(init?.body || '') });
    if (u.includes('/api/codex/entries/codex%3Aprogram_card%3A')) {
      return jsonRes({ error: 'Adapter boom' }, 500);
    }
    if (u.includes('/api/programs/profile?program_id=rue') && allowProfileFallback) {
      return jsonRes({
        name: 'Rue',
        description: 'Starlight keeper.',
        personality: 'Warm',
        scenario: 'Observatory',
        first_mes: 'Hello there.',
        system_prompt: 'Be helpful.',
        tts_voice: 'af_heart',
      });
    }
    return jsonRes({ error: 'Profile unavailable' }, 500);
  };

  try {
    invalidateCodexClientCache();
    // 1. Recover populated program_card via /api/programs/profile fallback
    const modal = await openCodexModal({
      entryId: 'codex:program_card:rue',
      kind: 'program_card',
    });
    const titleInput = dom.document.querySelector('#codex-entry-modal .codex-inline-title');
    assert.equal(titleInput?.value, 'Rue');
    assert.ok(dom.document.querySelector('#codex-entry-modal [data-block-id="desc"]'));
    modal.close();

    // 2. When both getEntry and profile fallback fail, show Retry panel and never PUT blank {} / [] over server
    allowProfileFallback = false;
    requests.length = 0;
    const modalErr = await openCodexModal({
      entryId: 'codex:program_card:rue',
      kind: 'program_card',
    });
    assert.ok(dom.document.querySelector('#codex-entry-modal .codex-load-error-panel'));
    const saveBtn = dom.document.querySelector('#codex-entry-modal [data-ck-action="save-program"]');
    assert.equal(saveBtn, null);
    assert.equal(requests.some((r) => r.method === 'PUT'), false);
    modalErr.close();
  } finally {
    globalThis.fetch = prevFetch;
    dom.restore();
  }
});
