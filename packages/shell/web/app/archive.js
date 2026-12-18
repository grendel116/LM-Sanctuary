import {
  deleteEntry,
  getEntry,
  invalidateArchiveClientCache,
  isVaultLockedError,
  listEntries,
  saveEntry,
  syncChannel,
} from '#shell/queries/archiveClient.js';
import { autoFitTextarea, mountArchiveBlockEditor } from '#shell/components/ArchiveBlockEditor.js';
import { mountArchiveMapViewport } from '#shell/components/ArchiveMapViewport.js';
import { mountArchiveBoardCanvas } from '#shell/components/ArchiveBoardCanvas.js';
import { downloadNodeFile, showAlert, showConfirm } from '#shell/components/SanctuaryDialog.js';
import { promptUnlockVault } from '#shell/components/VaultUnlockModal.js';
import { createLoadingState } from '#shell/components/ui/index.js';
import { archiveIconSvg, createArchiveIconSpan } from '#shell/constants/archiveIcons.js';
import { dispatchIntent, getService } from '#shell/kernel/moduleRegistry.js';
import { checkSanctuaryHealth, connectionStore, onSanctuaryEvent } from '#shell/state/connectionStore.js';
import { purgeCachedProgramData } from '#shell/storage/kvStorage.js';
import { vaultStore } from '#shell/state/vaultStore.js';

function getOasisArchiveBridge() {
  return getService('oasis.archiveBridge', null);
}

function getSanctuaryArchiveQueries() {
  return getService('sanctuary.queries', null);
}

const OBJECT_ITEM_CLASSES = new Set(['Furniture', 'Clutter', 'MineralDeposit']);

function getOasisEntryCategory(entry) {
  if (entry?.kind === 'oasis_script') return 'Scripts';
  const rtype = entry?.payload?.record_type || entry?.subtitle || '';
  if (rtype === 'Object') return 'Object';
  if (rtype === 'Item') {
    const cls = entry?.payload?.data?.item_class || '';
    return !cls || OBJECT_ITEM_CLASSES.has(cls) ? 'Object' : cls;
  }
  return rtype || 'Other';
}

const KOKORO_VOICES = [
  ['af_heart', 'af_heart (Default Female)'],
  ['af_bella', 'af_bella (Bella - Female)'],
  ['af_sarah', 'af_sarah (Sarah - Female)'],
  ['af_nicole', 'af_nicole (Nicole - Female)'],
  ['af_sky', 'af_sky (Sky - Female)'],
  ['am_adam', 'am_adam (Adam - Male)'],
  ['am_michael', 'am_michael (Michael - Male)'],
  ['am_fenrir', 'am_fenrir (Fenrir - Male)'],
  ['am_puck', 'am_puck (Puck - Male)'],
  ['bf_emma', 'bf_emma (Emma - Female UK)'],
  ['bf_isabella', 'bf_isabella (Isabella - Female UK)'],
  ['bm_george', 'bm_george (George - Male UK)'],
  ['bm_lewis', 'bm_lewis (Lewis - Male UK)'],
];

let savedLeftWidth = 248;

const ADAPTER_GROUP_META = [
  { id: 'sanctuary', label: 'Programs & Lore', icon: 'program_card' },
  { id: 'browser', label: 'Bookmarks', icon: 'bookmark' },
  { id: 'fediverse', label: 'Posts & Drafts', icon: 'saved_post' },
  { id: 'oasis', label: 'Oasis Engine', icon: 'oasis_form' },
];

function isPrivateOrGm(entry) {
  const vis = Array.isArray(entry?.visibility) ? entry.visibility : [];
  return vis.includes('private') || vis.includes('gm_only');
}

function sortByTitle(list) {
  return [...list].sort((a, b) =>
    String(a.title || a.id).toLowerCase().localeCompare(String(b.title || b.id).toLowerCase())
  );
}

function getLorebookLabel(entry) {
  const bookName = String(entry?.payload?.book_name || '').trim();
  if (bookName) return bookName === '__card__' ? 'Card Lorebook' : bookName;
  const sub = String(entry?.subtitle || '');
  const prefix = sub.split(' · ')[0].trim();
  if (prefix) return prefix === '__card__' ? 'Card Lorebook' : prefix;
  const src = String(entry?.payload?.source || '').replace(/\.json$/i, '').trim();
  if (src) return src === '__card__' ? 'Card Lorebook' : src;
  return 'Lorebook';
}

function isNativeRootEntry(entry) {
  return entry?.domain === 'archive' || ['article', 'folder', 'map', 'board'].includes(entry?.kind);
}

function addFieldRow(doc, parent, labelText, inputEl) {
  const row = doc.createElement('div');
  row.className = 'input-group archive-detail-field';
  const lbl = doc.createElement('label');
  lbl.className = 'archive-detail-label';
  lbl.textContent = labelText;
  row.append(lbl, inputEl);
  parent.appendChild(row);
}

/**
 * Shared domain-specific Details tab renderer for ArchiveScreen & ArchiveModal.
 * @param {HTMLElement} container
 * @param {object} entry
 * @param {{ readOnly?: boolean, onChange?: (nextEntry: object) => void }} [opts]
 */
export function renderDomainDetails(container, entry, { readOnly = false, onChange } = {}) {
  const doc = container.ownerDocument || globalThis.document;
  container.replaceChildren();
  const wrap = doc.createElement('div');
  wrap.className = 'classic-cards-stack archive-details-panel';

  let currentEntry = entry;
  let payload = entry.payload && typeof entry.payload === 'object' ? { ...entry.payload } : {};
  const commit = (patch) => {
    payload = { ...payload, ...patch };
    const next = { ...currentEntry, payload };
    if ('personality' in patch) {
      next.subtitle = String(patch.personality || '').slice(0, 160);
    }
    if ('name' in patch && String(patch.name || '').trim()) {
      next.title = String(patch.name).trim();
    }
    currentEntry = next;
    onChange?.(next);
  };

  if (entry.kind === 'bookmark') {
    const urlInput = doc.createElement('input');
    urlInput.type = 'url';
    urlInput.className = 'onboarding-input archive-input';
    urlInput.value = payload.url || '';
    urlInput.placeholder = 'https://...';
    urlInput.disabled = readOnly;
    urlInput.addEventListener('change', () => commit({ url: urlInput.value.trim() }));
    addFieldRow(doc, wrap, 'Bookmark URL', urlInput);

    const folderInput = doc.createElement('input');
    folderInput.type = 'text';
    folderInput.className = 'onboarding-input archive-input';
    folderInput.value = payload.folder || '';
    folderInput.placeholder = 'Folder...';
    folderInput.disabled = readOnly;
    folderInput.addEventListener('change', () => commit({ folder: folderInput.value.trim() }));
    addFieldRow(doc, wrap, 'Folder', folderInput);
  } else if (entry.kind === 'program_card') {
    const twoCol = doc.createElement('div');
    twoCol.className = 'classic-two-col';

    const persInput = doc.createElement('input');
    persInput.type = 'text';
    persInput.className = 'onboarding-input archive-input';
    persInput.value = payload.personality || entry.subtitle || '';
    persInput.disabled = readOnly;
    persInput.addEventListener('change', () => commit({ personality: persInput.value }));
    addFieldRow(doc, twoCol, 'Personality', persInput);

    const voiceSelect = doc.createElement('select');
    voiceSelect.className = 'onboarding-input glass-select archive-select';
    voiceSelect.disabled = readOnly;
    for (const [val, lbl] of KOKORO_VOICES) {
      const opt = doc.createElement('option');
      opt.value = val;
      opt.textContent = lbl;
      voiceSelect.appendChild(opt);
    }
    voiceSelect.value = payload.tts_voice || 'af_heart';
    voiceSelect.addEventListener('change', () => commit({ tts_voice: voiceSelect.value }));
    addFieldRow(doc, twoCol, 'TTS Audio Voice', voiceSelect);
    wrap.appendChild(twoCol);

    const switchLbl = doc.createElement('label');
    switchLbl.className = 'switch-container';
    const switchTxt = doc.createElement('div');
    switchTxt.className = 'switch-label-group';
    const swTitle = doc.createElement('span');
    swTitle.className = 'switch-title';
    swTitle.textContent = 'Story Mode';
    const swSub = doc.createElement('span');
    swSub.className = 'switch-subtitle';
    swSub.textContent = 'Describe story around character instead of first-person chat';
    switchTxt.append(swTitle, swSub);
    const swTrackWrap = doc.createElement('div');
    swTrackWrap.style.position = 'relative';
    swTrackWrap.style.width = '36px';
    swTrackWrap.style.height = '20px';
    const storyCb = doc.createElement('input');
    storyCb.type = 'checkbox';
    storyCb.className = 'switch-input';
    storyCb.checked = Boolean(payload.story_mode);
    storyCb.disabled = readOnly;
    storyCb.addEventListener('change', () => commit({ story_mode: storyCb.checked }));
    const swTrack = doc.createElement('div');
    swTrack.className = 'switch-track';
    const swThumb = doc.createElement('span');
    swThumb.className = 'switch-thumb';
    swTrack.appendChild(swThumb);
    swTrackWrap.append(storyCb, swTrack);
    switchLbl.append(switchTxt, swTrackWrap);
    wrap.appendChild(switchLbl);

    const imgPrompt = doc.createElement('textarea');
    imgPrompt.className = 'onboarding-input archive-textarea';
    imgPrompt.rows = 2;
    imgPrompt.value = payload.positive_prompt || payload.image_prompt || '';
    imgPrompt.placeholder = 'Positive image prompt tags...';
    imgPrompt.disabled = readOnly;
    imgPrompt.addEventListener('input', () => autoFitTextarea(imgPrompt));
    imgPrompt.addEventListener('change', () => commit({ positive_prompt: imgPrompt.value, image_prompt: imgPrompt.value }));
    addFieldRow(doc, wrap, 'Positive Image Prompt', imgPrompt);
    autoFitTextarea(imgPrompt);

    const negImgPrompt = doc.createElement('textarea');
    negImgPrompt.className = 'onboarding-input archive-textarea';
    negImgPrompt.rows = 2;
    negImgPrompt.value = payload.negative_prompt || '';
    negImgPrompt.placeholder = 'Negative image prompt tags...';
    negImgPrompt.disabled = readOnly;
    negImgPrompt.addEventListener('input', () => autoFitTextarea(negImgPrompt));
    negImgPrompt.addEventListener('change', () => commit({ negative_prompt: negImgPrompt.value }));
    addFieldRow(doc, wrap, 'Negative Image Prompt', negImgPrompt);
    autoFitTextarea(negImgPrompt);

    const progId = payload.program_id || entry.properties?.program_id || '';
    if (progId) {
      const actionsRow = doc.createElement('div');
      actionsRow.className = 'classic-card-actions';
      const exportBtn = doc.createElement('button');
      exportBtn.type = 'button';
      exportBtn.className = 'edit-btn edit-cancel-btn';
      exportBtn.textContent = 'Export Card';
      exportBtn.addEventListener('click', () => {
        const safeName = (entry.title || progId).replace(/[^\w\- ]/g, '').replace(/ /g, '_') || progId;
        void downloadNodeFile(`/api/programs/${encodeURIComponent(progId)}/export/card`, `${safeName}.json`);
      });
      actionsRow.appendChild(exportBtn);
      wrap.appendChild(actionsRow);
    }
  } else if (entry.kind === 'saved_post') {
    const embed = doc.createElement('div');
    embed.className = 'list-entry-row archive-saved-post-embed';
    const author = doc.createElement('div');
    author.className = 'list-entry-header archive-saved-post-author';
    author.textContent = payload.author || payload.acct || entry.subtitle || 'Saved Post';
    embed.appendChild(author);
    if (payload.url) {
      const link = doc.createElement('a');
      link.className = 'archive-saved-post-url';
      link.href = payload.url;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      link.textContent = payload.url;
      embed.appendChild(link);
    }
    wrap.appendChild(embed);
  } else if (entry.kind === 'oasis_form') {
    const jsonArea = doc.createElement('textarea');
    jsonArea.className = 'onboarding-input archive-textarea archive-code-area';
    jsonArea.rows = 6;
    jsonArea.value = JSON.stringify(payload.record ?? payload, null, 2);
    jsonArea.disabled = readOnly;
    jsonArea.addEventListener('input', () => autoFitTextarea(jsonArea));
    jsonArea.addEventListener('change', () => {
      try {
        const parsed = JSON.parse(jsonArea.value);
        commit({ record: parsed });
      } catch {
        // Keep invalid JSON un-committed until valid
      }
    });
    addFieldRow(doc, wrap, 'Oasis Form JSON', jsonArea);
    autoFitTextarea(jsonArea);
  } else if (entry.kind === 'oasis_script') {
    const pluginInput = doc.createElement('input');
    pluginInput.type = 'text';
    pluginInput.className = 'onboarding-input archive-input';
    pluginInput.value = payload.plugin_id || entry.properties?.plugin_id || '';
    pluginInput.disabled = true;
    addFieldRow(doc, wrap, 'Plugin', pluginInput);

    const pathInput = doc.createElement('input');
    pathInput.type = 'text';
    pathInput.className = 'onboarding-input archive-input';
    pathInput.value = payload.rel_path || entry.subtitle || '';
    pathInput.disabled = true;
    addFieldRow(doc, wrap, 'Script File', pathInput);
  } else if (entry.kind === 'lore_entry' || entry.kind === 'journal') {
    const kpInput = doc.createElement('input');
    kpInput.type = 'text';
    kpInput.className = 'onboarding-input archive-input';
    kpInput.value = (Array.isArray(entry.keyphrases) ? entry.keyphrases : []).join(', ');
    kpInput.placeholder = 'Keywords (comma-separated)...';
    kpInput.disabled = readOnly;
    kpInput.addEventListener('change', () => {
      const kps = kpInput.value.split(',').map((k) => k.trim()).filter(Boolean);
      onChange?.({ ...entry, keyphrases: kps });
    });
    addFieldRow(doc, wrap, 'Trigger Keywords', kpInput);
  } else if (entry.kind === 'databank_doc') {
    const srcInput = doc.createElement('input');
    srcInput.type = 'text';
    srcInput.className = 'onboarding-input archive-input';
    srcInput.value = payload.source_url || payload.filename || '';
    srcInput.placeholder = 'Source URL or file path...';
    srcInput.disabled = readOnly;
    srcInput.addEventListener('change', () => commit({ source_url: srcInput.value.trim() }));
    addFieldRow(doc, wrap, 'Document Source / Scrape URL', srcInput);
  } else {
    const subInput = doc.createElement('input');
    subInput.type = 'text';
    subInput.className = 'onboarding-input archive-input';
    subInput.value = entry.subtitle || '';
    subInput.placeholder = 'Subtitle...';
    subInput.disabled = readOnly;
    subInput.addEventListener('change', () => onChange?.({ ...entry, subtitle: subInput.value }));
    addFieldRow(doc, wrap, 'Subtitle', subInput);
  }

  container.appendChild(wrap);
}

const SYNTHETIC_BLOCK_IDS = new Set([
  'bm_url',
  'kp_h',
  'kp_val',
  'doc_source',
  'obj_h',
  'form_data',
  'form_meta_h',
  'form_meta_val',
  'script_source',
  'script_meta_h',
  'script_meta_val',
]);

function filterUserBlocks(blocks) {
  return (Array.isArray(blocks) ? blocks : []).filter((b) => b && !SYNTHETIC_BLOCK_IDS.has(b.id));
}

function formatDueDate(rawDue) {
  if (!rawDue) return 'Anytime';
  const parsed = new Date(rawDue);
  if (Number.isNaN(parsed.getTime())) return String(rawDue);
  return new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' }).format(parsed);
}

function buildQuestCalendarUrl(quest) {
  const start = quest?.due && !Number.isNaN(new Date(quest.due).getTime()) ? new Date(quest.due) : new Date();
  const end = new Date(start.getTime() + 3600000);
  const fmt = (d) => `${d.toISOString().replace(/[-:]/g, '').split('.')[0]}Z`;
  return `https://calendar.google.com/calendar/r/eventedit?action=TEMPLATE&text=${encodeURIComponent(quest?.title || 'Quest')}&dates=${fmt(start)}/${fmt(end)}&details=${encodeURIComponent((quest?.objectives || []).join('\n'))}&location=${encodeURIComponent(quest?.location || '')}`;
}

function fallbackOasisSource(rec) {
  if (rec?.winning_file) return rec.winning_file;
  if (rec?.defining_file) return rec.defining_file;
  if (rec?.winning_plugin === 'staging' && rec?.staging_file) return rec.staging_file;
  if (rec?.winning_plugin) {
    const folder =
      rec.winning_plugin === 'core'
        ? 'core.oesm'
        : rec.winning_plugin === 'sanctuary'
          ? 'sanctuary.oesp'
          : `${rec.winning_plugin}.oesl`;
    return `packages/oasis/plugins/${folder}`;
  }
  return '';
}

function buildArchiveEntryShareCard(entry) {
  if (!entry || typeof entry !== 'object') return null;
  const payload = entry.payload && typeof entry.payload === 'object' ? entry.payload : {};
  const blockTexts = (Array.isArray(entry.blocks) ? entry.blocks : [])
    .map((b) => String(b?.text || '').trim())
    .filter(Boolean);
  let previewText = blockTexts.join('\n\n');
  if (!previewText) {
    if (payload.content) previewText = String(payload.content);
    else if (payload.text) previewText = String(payload.text);
    else if (payload.character_prompt) previewText = String(payload.character_prompt);
    else if (Array.isArray(payload.objectives) && payload.objectives.length > 0) {
      previewText = payload.objectives.map((o) => `- ${o}`).join('\n');
    } else if (Array.isArray(entry.keyphrases) && entry.keyphrases.length > 0) {
      previewText = `Keywords: ${entry.keyphrases.join(', ')}`;
    } else if (entry.subtitle) {
      previewText = String(entry.subtitle);
    }
  }
  return {
    authorName: String(entry.title || entry.id || 'Archive Entry'),
    authorHandle: String(entry.kind || 'archive').replaceAll('_', ' '),
    authorAvatar: '',
    text: previewText.slice(0, 4000),
    mediaUrl: '',
    mediaAlt: '',
    url: String(payload.url || payload.source_url || ''),
    network: 'archive',
  };
}

function createSendEntryToProgramButton(doc, entry) {
  const btn = doc.createElement('button');
  btn.type = 'button';
  btn.className = 'edit-btn edit-cancel-btn';
  btn.dataset.ckAction = 'send-entry-to-program';
  btn.textContent = 'Send to Program';
  btn.addEventListener('click', () => {
    const card = buildArchiveEntryShareCard(entry);
    if (card && typeof globalThis.CustomEvent === 'function') {
      globalThis.dispatchEvent?.(new globalThis.CustomEvent('sanctuary:share-to-program', { detail: card }));
    }
  });
  return btn;
}

function isHttpUrl(raw) {
  const s = String(raw || '').trim();
  return /^https?:\/\/\S+$/i.test(s);
}

function mountBookmarkWebPreview(doc, initialUrl) {
  const root = doc.createElement('div');
  root.className = 'archive-web-preview';

  const bar = doc.createElement('div');
  bar.className = 'archive-web-preview-bar';

  const siteLabel = doc.createElement('span');
  siteLabel.className = 'archive-web-preview-site';

  const modeBtn = doc.createElement('button');
  modeBtn.type = 'button';
  modeBtn.className = 'edit-btn edit-cancel-btn archive-btn-sm';
  modeBtn.hidden = true;

  const openBtn = doc.createElement('button');
  openBtn.type = 'button';
  openBtn.className = 'edit-btn edit-cancel-btn archive-btn-sm';
  openBtn.dataset.archiveAction = 'open-in-browser';
  openBtn.textContent = 'Open in Browser';

  bar.append(siteLabel, modeBtn, openBtn);

  const body = doc.createElement('div');
  body.className = 'archive-web-preview-body';

  root.append(bar, body);

  let currentUrl = '';
  let reqSeq = 0;
  let destroyed = false;
  let lastPage = null;
  let preferReader = false;

  const openCurrentUrl = () => {
    if (!isHttpUrl(currentUrl)) return;
    if (typeof globalThis.__sanctuaryOpenInBrowser === 'function') {
      globalThis.__sanctuaryOpenInBrowser(currentUrl, { activate: true });
    } else {
      globalThis.open?.(currentUrl, '_blank', 'noopener,noreferrer');
    }
  };

  openBtn.addEventListener('click', openCurrentUrl);
  modeBtn.addEventListener('click', () => {
    preferReader = !preferReader;
    renderPage(lastPage);
  });

  function renderReaderFallback(page, fallbackMsg) {
    const card = doc.createElement('div');
    card.className = 'archive-web-preview-reader';
    const titleEl = doc.createElement('div');
    titleEl.className = 'archive-web-preview-reader-title';
    titleEl.textContent = page?.title || currentUrl;
    const excerptEl = doc.createElement('p');
    excerptEl.className = 'archive-web-preview-reader-excerpt';
    excerptEl.textContent =
      page?.excerpt ||
      (page?.frameBlockedReason
        ? `Live preview blocked by site policy (${page.frameBlockedReason}).`
        : fallbackMsg || 'Live preview unavailable for this page.');
    card.append(titleEl, excerptEl);
    body.replaceChildren(card);
  }

  function renderPage(page) {
    if (destroyed) return;
    lastPage = page;
    const hasReaderText = Boolean(page?.excerpt || page?.markdown);
    const canFrame = Boolean(page?.frameAllowed);
    modeBtn.hidden = !(canFrame && hasReaderText);
    modeBtn.textContent = preferReader ? 'Live View' : 'Reader View';

    try {
      siteLabel.textContent = page?.siteName || new URL(currentUrl).hostname.replace(/^www\./, '');
    } catch {
      siteLabel.textContent = currentUrl;
    }

    if (canFrame && !preferReader) {
      const frame = doc.createElement('iframe');
      frame.className = 'archive-web-preview-frame';
      frame.src = page?.url || currentUrl;
      frame.title = page?.title || currentUrl;
      frame.setAttribute('sandbox', 'allow-scripts allow-same-origin allow-forms allow-popups');
      frame.setAttribute('referrerpolicy', 'no-referrer');
      frame.setAttribute('loading', 'lazy');
      body.replaceChildren(frame);
    } else {
      renderReaderFallback(page);
    }
  }

  async function loadPreview(url) {
    const seq = ++reqSeq;
    preferReader = false;
    lastPage = null;
    modeBtn.hidden = true;
    try {
      siteLabel.textContent = new URL(url).hostname.replace(/^www\./, '');
    } catch {
      siteLabel.textContent = url;
    }
    const loadingEl = doc.createElement('div');
    loadingEl.className = 'archive-web-preview-loading';
    loadingEl.textContent = 'Loading preview...';
    body.replaceChildren(loadingEl);

    try {
      const res = await globalThis.fetch?.('/api/browser/reader', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url, mode: 'reader' }),
      });
      if (destroyed || seq !== reqSeq) return;
      const data = res && typeof res.json === 'function' ? await res.json().catch(() => null) : null;
      if (destroyed || seq !== reqSeq) return;
      if (res?.ok && data?.page) {
        renderPage(data.page);
      } else {
        renderReaderFallback(null, data?.error || 'Preview unavailable.');
      }
    } catch {
      if (destroyed || seq !== reqSeq) return;
      renderReaderFallback(null, 'Preview unavailable.');
    }
  }

  function updateUrl(nextUrl) {
    const trimmed = String(nextUrl || '').trim();
    if (!isHttpUrl(trimmed)) {
      currentUrl = '';
      root.hidden = true;
      body.replaceChildren();
      return;
    }
    if (trimmed === currentUrl && !root.hidden) return;
    currentUrl = trimmed;
    root.hidden = false;
    void loadPreview(trimmed);
  }

  updateUrl(initialUrl);

  return {
    el: root,
    updateUrl,
    destroy() {
      destroyed = true;
      reqSeq += 1;
      body.replaceChildren();
    },
  };
}

function mountUnifiedSinglePage(
  doc,
  container,
  { entry, readOnly, showDivider = true, onChange, onNavigate, onCloseModal, onRefresh }
) {
  const payload = entry.payload && typeof entry.payload === 'object' ? { ...entry.payload } : {};
  const divider = showDivider ? doc.createElement('hr') : null;
  if (divider) divider.className = 'archive-page-divider';

  const editorHost = doc.createElement('div');
  editorHost.className = 'archive-unified-editor-host';

  let editorBlocks = [];
  let onEditorChange = (nextBlocks) => onChange?.({ ...entry, blocks: filterUserBlocks(nextBlocks) });
  let metaLine = null;
  let footerActions = null;
  let bookmarkPreview = null;

  if (entry.kind === 'bookmark') {
    const initialBmUrl = String(payload.url || entry.subtitle || '');
    bookmarkPreview = mountBookmarkWebPreview(doc, initialBmUrl);
    editorBlocks = [
      {
        id: 'bm_url',
        kind: 'callout',
        locked: true,
        text: initialBmUrl,
        placeholder: 'https://...',
      },
      ...filterUserBlocks(entry.blocks),
    ];
    onEditorChange = (nextBlocks) => {
      const urlBlk = nextBlocks.find((b) => b.id === 'bm_url');
      const nextUrl = String(urlBlk?.text || '').trim();
      bookmarkPreview?.updateUrl(nextUrl);
      onChange?.({
        ...entry,
        subtitle: nextUrl,
        payload: { ...payload, url: nextUrl },
        blocks: filterUserBlocks(nextBlocks),
      });
    };
  } else if (entry.kind === 'lore_entry' || entry.kind === 'journal') {
    const existing = filterUserBlocks(entry.blocks);
    const contentBlk = existing.find((b) => b.id === 'content') || {
      id: 'content',
      kind: 'paragraph',
      text: String(payload.content || ''),
      locked: true,
    };
    const extraBlocks = existing.filter((b) => b.id !== 'content');
    editorBlocks = [
      { ...contentBlk, locked: true },
      { id: 'kp_h', kind: 'heading', variant: 'subscript', text: 'Trigger Keywords', locked: true, editable: false },
      {
        id: 'kp_val',
        kind: 'paragraph',
        variant: 'subscript',
        locked: true,
        text: (Array.isArray(entry.keyphrases) ? entry.keyphrases : []).join(', '),
        placeholder: 'Keywords (comma-separated)...',
      },
      ...extraBlocks,
    ];
    onEditorChange = (nextBlocks) => {
      const kpBlk = nextBlocks.find((b) => b.id === 'kp_val');
      const kps = String(kpBlk?.text || '')
        .split(',')
        .map((k) => k.trim())
        .filter(Boolean);
      onChange?.({
        ...entry,
        keyphrases: kps,
        blocks: filterUserBlocks(nextBlocks),
      });
    };
  } else if (entry.kind === 'databank_doc') {
    const chunkCount = Number(payload.chunk_count || 0);
    const metaParts = [
      payload.source_type,
      chunkCount > 0 ? `${chunkCount} chunk${chunkCount === 1 ? '' : 's'}` : '',
      payload.source_url || payload.filename,
    ].filter(Boolean);
    if (metaParts.length > 0) {
      metaLine = doc.createElement('div');
      metaLine.className = 'archive-entry-meta-line';
      metaLine.textContent = metaParts.join(' · ');
    }
    const existing = filterUserBlocks(entry.blocks);
    const contentBlk = existing.find((b) => b.id === 'content') || {
      id: 'content',
      kind: 'paragraph',
      locked: true,
      editable: false,
      text: String(payload.content || ''),
      placeholder: 'No extracted text stored for this document.',
    };
    editorBlocks = [
      { ...contentBlk, locked: true, editable: false },
      ...existing.filter((b) => b.id !== 'content'),
    ];
  } else if (entry.kind === 'saved_post' || entry.kind === 'social_draft') {
    if (entry.kind === 'saved_post' && (payload.author || payload.acct || payload.url)) {
      metaLine = doc.createElement('div');
      metaLine.className = 'archive-entry-meta-line';
      const authorSpan = doc.createElement('span');
      authorSpan.textContent = payload.author || payload.acct || '';
      metaLine.appendChild(authorSpan);
      if (payload.url) {
        const a = doc.createElement('a');
        a.className = 'archive-saved-post-url';
        a.href = payload.url;
        a.target = '_blank';
        a.rel = 'noopener noreferrer';
        a.textContent = payload.url;
        metaLine.appendChild(a);
      }
    }
    const existing = filterUserBlocks(entry.blocks);
    const primary = existing[0] || {
      id: 'blk_0',
      kind: entry.kind === 'saved_post' ? 'callout' : 'paragraph',
      text: String(payload.text || ''),
    };
    editorBlocks = [{ ...primary, locked: true }, ...existing.slice(1)];
  } else if (entry.kind === 'quest') {
    metaLine = doc.createElement('div');
    metaLine.className = 'archive-entry-meta-line';
    const metaParts = [];
    if (payload.location) metaParts.push(payload.location);
    metaParts.push(formatDueDate(payload.due));
    metaLine.textContent = metaParts.join(' · ');

    const existing = filterUserBlocks(entry.blocks);
    const objBlk = existing.find((b) => b.id === 'obj') || {
      id: 'obj',
      kind: 'paragraph',
      text: (Array.isArray(payload.objectives) ? payload.objectives : []).map((o) => `- ${o}`).join('\n'),
      placeholder: 'Quest objectives...',
    };
    editorBlocks = [
      { id: 'obj_h', kind: 'heading', text: 'Objectives', locked: true, editable: false },
      { ...objBlk, locked: true },
      ...existing.filter((b) => b.id !== 'obj'),
    ];
    onEditorChange = (nextBlocks) => {
      const nextObjBlk = nextBlocks.find((b) => b.id === 'obj');
      const objs = String(nextObjBlk?.text || '')
        .split('\n')
        .map((l) => (l.startsWith('- ') ? l.slice(2).trim() : l.trim()))
        .filter(Boolean);
      onChange?.({
        ...entry,
        payload: { ...payload, objectives: objs },
        blocks: filterUserBlocks(nextBlocks),
      });
    };

    const qid = payload.id || String(entry.id || '').split(':').pop();
    footerActions = doc.createElement('div');
    footerActions.className = 'archive-inline-actions';
    const doneBtn = doc.createElement('button');
    doneBtn.type = 'button';
    doneBtn.className = 'edit-btn edit-save-btn';
    doneBtn.textContent = 'Complete Quest';
    doneBtn.addEventListener('click', async () => {
      try {
        const res = await dispatchIntent('sanctuary.completeQuest', { questId: qid, sessionId: 'default' });
        if (!res.handled) {
          const sq = getSanctuaryArchiveQueries();
          if (!sq?.completeQuest) throw new Error('Sanctuary module is not installed.');
          await sq.completeQuest(qid, 'default');
        }
        invalidateArchiveClientCache();
        await onRefresh?.();
        onCloseModal?.();
      } catch (err) {
        showAlert('Error', `Error completing quest: ${err?.message || 'unknown error'}`);
      }
    });
    const calLink = doc.createElement('a');
    calLink.href = buildQuestCalendarUrl({ ...payload, title: entry.title });
    calLink.target = '_blank';
    calLink.rel = 'noopener noreferrer';
    calLink.className = 'edit-btn edit-cancel-btn';
    calLink.textContent = 'Google Calendar';
    const delBtn = doc.createElement('button');
    delBtn.type = 'button';
    delBtn.className = 'edit-btn edit-cancel-btn';
    delBtn.textContent = 'Delete Quest';
    delBtn.addEventListener('click', () => {
      showConfirm('Delete Quest', 'Permanently delete this quest?', async () => {
        const res = await dispatchIntent('sanctuary.deleteQuest', { questId: qid });
        if (!res.handled) {
          const sq = getSanctuaryArchiveQueries();
          if (sq?.deleteQuest) await sq.deleteQuest(qid);
        }
        invalidateArchiveClientCache();
        await onRefresh?.();
        onCloseModal?.();
      });
    });
    footerActions.append(doneBtn, calLink, delBtn);
  } else if (entry.kind === 'oasis_form') {
    const oasisBridge = getOasisArchiveBridge();
    const st = oasisBridge?.oasisStore?.get?.() || {};
    const records = st.catalog?.records || [];
    const edId = payload.editor_id || entry.source_ref?.native_id || '';
    const rec = records.find((r) => r.editor_id === edId) || payload;
    const cleanData = { ...(rec.data || {}) };
    delete cleanData.kind;

    const metaText = [
      rec.editor_id || edId,
      rec.record_type,
      oasisBridge?.formatFormIdHex ? oasisBridge.formatFormIdHex(rec.form_id) : '',
      (rec.override_chain || []).join(' -> '),
      fallbackOasisSource(rec),
    ].filter(Boolean).join(' · ');

    let latestJsonText = JSON.stringify(cleanData, null, 2);
    editorBlocks = [
      {
        id: 'form_data',
        kind: 'code',
        locked: true,
        fieldAttr: 'data-json',
        text: latestJsonText,
      },
      ...filterUserBlocks(entry.blocks),
      { id: 'form_meta_h', kind: 'heading', variant: 'subscript', text: 'Form Metadata', locked: true, editable: false },
      { id: 'form_meta_val', kind: 'paragraph', variant: 'subscript', locked: true, editable: false, text: metaText },
    ];
    onEditorChange = (nextBlocks) => {
      const fBlk = nextBlocks.find((b) => b.id === 'form_data');
      if (fBlk) latestJsonText = String(fBlk.text || '');
      const userBlocks = filterUserBlocks(nextBlocks);
      if (userBlocks.length > 0 || (entry.blocks || []).length > 0) {
        onChange?.({ ...entry, blocks: userBlocks });
      }
    };

    footerActions = doc.createElement('div');
    footerActions.className = 'archive-inline-actions';
    const errLine = doc.createElement('div');
    errLine.className = 'oasis-form-error';
    errLine.hidden = !st.formEditor?.error;
    errLine.textContent = st.formEditor?.error || '';

    if (oasisBridge && (oasisBridge.isPlaceableRecord?.(rec) || rec.record_type === 'Animation')) {
      const isoBtn = doc.createElement('button');
      isoBtn.type = 'button';
      isoBtn.className = 'edit-btn edit-save-btn';
      isoBtn.dataset.ckAction = 'isolate-form-3d';
      isoBtn.textContent = rec.record_type === 'Animation' ? 'Edit in 3D Studio' : 'Open in 3D Preview';
      isoBtn.addEventListener('click', () => {
        if (typeof globalThis.CustomEvent === 'function') {
          globalThis.dispatchEvent?.(new globalThis.CustomEvent('sanctuary:navigate-tab', { detail: { tab: 'oasis' } }));
        }
        if (rec.record_type === 'Animation') void oasisBridge.loadAnimationForPreview?.(rec.editor_id);
        else oasisBridge.isolateObjectForForge?.(rec.editor_id);
        onCloseModal?.();
      });
      footerActions.appendChild(isoBtn);
    }

    if (oasisBridge?.saveBaseFormOverride) {
      const saveFormBtn = doc.createElement('button');
      saveFormBtn.type = 'button';
      saveFormBtn.className = 'edit-btn edit-save-btn';
      saveFormBtn.dataset.ckAction = 'save-form-override';
      saveFormBtn.textContent = 'Save Form';
      saveFormBtn.addEventListener('click', async () => {
        try {
          const parsedData = JSON.parse(latestJsonText);
          errLine.hidden = true;
          await oasisBridge.saveBaseFormOverride({ editor_id: rec.editor_id, record_type: rec.record_type, data: parsedData });
          invalidateArchiveClientCache();
          await onRefresh?.();
        } catch (err) {
          errLine.textContent = `JSON error: ${err?.message || 'invalid JSON'}`;
          errLine.hidden = false;
        }
      });
      footerActions.appendChild(saveFormBtn);
    }

    if (oasisBridge?.buildOasisFormShareCard) {
      const shareBtn = doc.createElement('button');
      shareBtn.type = 'button';
      shareBtn.className = 'edit-btn edit-cancel-btn';
      shareBtn.dataset.ckAction = 'send-form-to-program';
      shareBtn.textContent = 'Send to Program';
      shareBtn.addEventListener('click', () => {
        const card = oasisBridge.buildOasisFormShareCard(rec);
        if (card && typeof globalThis.CustomEvent === 'function') {
          globalThis.dispatchEvent?.(new globalThis.CustomEvent('sanctuary:share-to-program', { detail: card }));
        }
      });
      footerActions.appendChild(shareBtn);
    }
    container.append(divider, editorHost, errLine, footerActions);
    const editorHandle = mountArchiveBlockEditor(editorHost, {
      blocks: editorBlocks,
      readOnly,
      onChange: onEditorChange,
      onNavigate,
    });
    return {
      destroy() {
        editorHandle?.destroy?.();
      },
    };
  } else if (entry.kind === 'oasis_script') {
    const oasisBridge = getOasisArchiveBridge();
    const st = oasisBridge?.oasisStore?.get?.() || {};
    const scripts = st.catalog?.scripts || [];
    const sid = payload.header?.id || payload.id || entry.source_ref?.native_id || '';
    const sc = scripts.find((s) => (s.header?.id || s.id) === sid) || payload;
    const isStaging = sc.plugin_id === 'staging';

    const scriptMetaText = [sid, sc.rel_path, (sc.header?.events || []).join(', ')].filter(Boolean).join(' · ');

    let latestSource = String(sc.source || '');
    editorBlocks = [
      {
        id: 'script_source',
        kind: 'code',
        locked: true,
        editable: isStaging,
        text: latestSource,
      },
      ...filterUserBlocks(entry.blocks),
      ...(scriptMetaText
        ? [
            { id: 'script_meta_h', kind: 'heading', variant: 'subscript', text: 'Script Metadata', locked: true, editable: false },
            { id: 'script_meta_val', kind: 'paragraph', variant: 'subscript', locked: true, editable: false, text: scriptMetaText },
          ]
        : []),
    ];
    onEditorChange = (nextBlocks) => {
      const sBlk = nextBlocks.find((b) => b.id === 'script_source');
      if (sBlk) latestSource = String(sBlk.text || '');
      const userBlocks = filterUserBlocks(nextBlocks);
      if (userBlocks.length > 0 || (entry.blocks || []).length > 0) {
        onChange?.({ ...entry, blocks: userBlocks });
      }
    };

    footerActions = doc.createElement('div');
    footerActions.className = 'archive-inline-actions';
    if (isStaging && oasisBridge?.saveScriptSource) {
      const saveScrBtn = doc.createElement('button');
      saveScrBtn.type = 'button';
      saveScrBtn.className = 'edit-btn edit-save-btn';
      saveScrBtn.textContent = 'Save Script';
      saveScrBtn.addEventListener('click', async () => {
        await oasisBridge.saveScriptSource({ id: sid, rel_path: sc.rel_path, source: latestSource });
        invalidateArchiveClientCache();
        await onRefresh?.();
      });
      footerActions.appendChild(saveScrBtn);
    }
    if (oasisBridge?.buildOasisScriptShareCard) {
      const shareBtn = doc.createElement('button');
      shareBtn.type = 'button';
      shareBtn.className = 'edit-btn edit-cancel-btn';
      shareBtn.textContent = 'Send to Program';
      shareBtn.addEventListener('click', () => {
        const card = oasisBridge.buildOasisScriptShareCard(sc);
        if (card && typeof globalThis.CustomEvent === 'function') {
          globalThis.dispatchEvent?.(new globalThis.CustomEvent('sanctuary:share-to-program', { detail: card }));
        }
      });
      footerActions.appendChild(shareBtn);
    }
  } else {
    editorBlocks = filterUserBlocks(entry.blocks);
  }

  if (metaLine) container.appendChild(metaLine);
  if (divider) container.appendChild(divider);
  container.appendChild(editorHost);
  if (bookmarkPreview) container.appendChild(bookmarkPreview.el);
  if (!footerActions) {
    footerActions = doc.createElement('div');
    footerActions.className = 'archive-inline-actions';
  }
  if (!footerActions.querySelector('[data-ck-action="send-form-to-program"], [data-ck-action="send-entry-to-program"]')) {
    footerActions.appendChild(createSendEntryToProgramButton(doc, entry));
  }
  container.appendChild(footerActions);

  const editorHandle = mountArchiveBlockEditor(editorHost, {
    blocks: editorBlocks,
    readOnly,
    onChange: onEditorChange,
    onNavigate,
  });
  return {
    destroy() {
      bookmarkPreview?.destroy?.();
      editorHandle?.destroy?.();
    },
  };
}

function createCustomTab(kind, existingTabs = []) {
  const baseTitle = kind === 'map' ? 'Map' : kind === 'board' ? 'Board' : 'Tab';
  const existingTitles = new Set((existingTabs || []).map((t) => String(t?.title || '').trim()));
  let title = baseTitle;
  let n = 2;
  while (existingTitles.has(title)) {
    title = `${baseTitle} ${n}`;
    n += 1;
  }
  const id = `tab_${kind}_${Date.now().toString(36)}_${(existingTabs?.length || 0) + 1}`;
  if (kind === 'map') {
    return { id, kind: 'map', title, slug: id, pins: [], image_url: '' };
  }
  if (kind === 'board') {
    return { id, kind: 'board', title, nodes: [], edges: [] };
  }
  return { id, kind: 'page', title, blocks: [] };
}

export function confirmDeleteProgramEntry(entry, { onDeleted } = {}) {
  const rawId = String(entry?.id || '');
  const progId = String(
    entry?.source_ref?.native_id ||
      (rawId.startsWith('archive:program_card:') ? rawId.slice('archive:program_card:'.length) : '')
  ).trim();
  if (!progId) return;
  const label = entry?.title || progId;
  showConfirm('Delete Program', `Delete "${label}" and its history?`, async () => {
    try {
      const res = await dispatchIntent('sanctuary.deleteProgram', { programId: progId });
      if (!res.handled) {
        const sq = getSanctuaryArchiveQueries();
        if (!sq?.deleteProgram) throw new Error('Sanctuary module is not installed.');
        await sq.deleteProgram(progId);
      }
      invalidateArchiveClientCache();
      if (typeof globalThis.CustomEvent === 'function') {
        globalThis.dispatchEvent?.(
          new globalThis.CustomEvent('sanctuary:archive-updated', {
            detail: { programId: progId, deleted: true },
          })
        );
      }
      await purgeCachedProgramData(progId);
      await checkSanctuaryHealth();
      await onDeleted?.(progId);
    } catch (err) {
      showAlert('Delete Failed', err?.message || 'Unable to delete Program.');
    }
  });
}

/**
 * Shared entry surface renderer for both the Archive workspace and ArchiveModal.
 * Spatial kinds mount canvas viewports; all other entries render a Page header
 * (plus Details for program_card) and any custom Tab / Map / Board sub-tabs.
 */
export function mountArchiveEntrySurface(
  container,
  {
    entry,
    activeTab = 'page',
    readOnly = false,
    onTabChange,
    onChange,
    onNavigate,
    onCloseModal,
    onRefresh,
    onTabBarContextMenu,
    onDeletedProgram,
  } = {}
) {
  const doc = container.ownerDocument || globalThis.document;
  let childHandle = null;
  container.replaceChildren();

  if (!entry) {
    return { destroy() {} };
  }

  if (entry.kind === 'map') {
    const mapHost = doc.createElement('div');
    const actions = doc.createElement('div');
    actions.className = 'archive-inline-actions';
    actions.appendChild(createSendEntryToProgramButton(doc, entry));
    container.append(mapHost, actions);
    childHandle = mountArchiveMapViewport(mapHost, {
      entry,
      readOnly,
      onChange,
      onOpenEntry: onNavigate,
    });
    return {
      destroy() {
        childHandle?.destroy?.();
      },
    };
  }

  if (entry.kind === 'board') {
    const boardHost = doc.createElement('div');
    const actions = doc.createElement('div');
    actions.className = 'archive-inline-actions';
    actions.appendChild(createSendEntryToProgramButton(doc, entry));
    container.append(boardHost, actions);
    childHandle = mountArchiveBoardCanvas(boardHost, {
      entry,
      readOnly,
      onChange,
      onOpenEntry: onNavigate,
    });
    return {
      destroy() {
        childHandle?.destroy?.();
      },
    };
  }

  const isProgram = entry.kind === 'program_card';
  let latestEntry = entry;
  const getCustomTabs = () => (Array.isArray(latestEntry.payload?.tabs) ? latestEntry.payload.tabs : []);
  const isValidTab = (tabId) =>
    tabId === 'page' ||
    (isProgram && tabId === 'details') ||
    getCustomTabs().some((t) => t?.id === tabId);
  let currentTab = isValidTab(activeTab) ? activeTab : 'page';

  const tabsBar = doc.createElement('div');
  tabsBar.className = 'archive-underline-tabs';
  if (!readOnly && onTabBarContextMenu) {
    tabsBar.addEventListener('contextmenu', (ev) => {
      const tabEl = ev.target?.closest?.('[data-tab]');
      const tabId = tabEl?.dataset?.tab || null;
      onTabBarContextMenu(ev, { entry: latestEntry, tabId });
    });
  }

  const bodyHost = doc.createElement('div');
  bodyHost.className = 'archive-tab-body';

  if (isProgram) {
    const progTheme = entry.payload?.theme;
    if (progTheme && typeof progTheme === 'object') {
      if (progTheme.program_bubble) bodyHost.style.setProperty('--program-bubble', progTheme.program_bubble);
      if (progTheme.primary_accent) bodyHost.style.setProperty('--primary-accent', progTheme.primary_accent);
      if (progTheme.action_color) bodyHost.style.setProperty('--action-color', progTheme.action_color);
      if (progTheme.quote_color) bodyHost.style.setProperty('--quote-color', progTheme.quote_color);
    }
  }

  container.append(tabsBar, bodyHost);

  let cardActions = null;
  if (isProgram) {
    cardActions = doc.createElement('div');
    cardActions.className = 'archive-inline-actions';
    cardActions.appendChild(createSendEntryToProgramButton(doc, entry));
    if (!readOnly) {
      const delProgBtn = doc.createElement('button');
      delProgBtn.type = 'button';
      delProgBtn.className = 'edit-btn archive-danger-btn';
      delProgBtn.dataset.ckAction = 'delete-program';
      delProgBtn.textContent = 'Delete Program';
      delProgBtn.setAttribute('aria-label', `Delete ${entry.title || entry.source_ref?.native_id || 'Program'}`);
      delProgBtn.addEventListener('click', () => {
        confirmDeleteProgramEntry(latestEntry, {
          onDeleted: async (pid) => {
            await onDeletedProgram?.(pid);
            onCloseModal?.();
            await onRefresh?.();
          },
        });
      });
      cardActions.appendChild(delProgBtn);
    }
    container.appendChild(cardActions);
  }

  const handleEntryChange = (next) => {
    latestEntry = next;
    return onChange?.(next);
  };

  const updateCustomTab = (tabId, patch) => {
    const prevTabs = getCustomTabs();
    const nextTabs = prevTabs.map((t) => (t?.id === tabId ? { ...t, ...patch } : t));
    return handleEntryChange({
      ...latestEntry,
      payload: { ...(latestEntry.payload || {}), tabs: nextTabs },
    });
  };

  const renderTabContent = () => {
    childHandle?.destroy?.();
    childHandle = null;
    bodyHost.replaceChildren();

    if (currentTab === 'page') {
      if (isProgram) {
        const pageBlocks = (latestEntry.blocks || []).map((b) =>
          b?.id === 'first_mes' ? { ...b, variant: 'speech-bubble' } : b
        );
        childHandle = mountArchiveBlockEditor(bodyHost, {
          blocks: pageBlocks,
          readOnly,
          onChange: (nextBlocks) => handleEntryChange({ ...latestEntry, blocks: nextBlocks }),
          onNavigate,
        });
      } else {
        childHandle = mountUnifiedSinglePage(doc, bodyHost, {
          entry: latestEntry,
          readOnly,
          showDivider: false,
          onChange: handleEntryChange,
          onNavigate,
          onCloseModal,
          onRefresh,
        });
      }
      return;
    }

    if (isProgram && currentTab === 'details') {
      renderDomainDetails(bodyHost, latestEntry, {
        readOnly,
        onChange: handleEntryChange,
      });
      return;
    }

    const customTab = getCustomTabs().find((t) => t?.id === currentTab);
    if (!customTab) {
      currentTab = 'page';
      renderTabs();
      renderTabContent();
      return;
    }

    if (customTab.kind === 'map') {
      childHandle = mountArchiveMapViewport(bodyHost, {
        entry: {
          ...latestEntry,
          id: `${latestEntry.id}#${customTab.id}`,
          title: customTab.title || 'Map',
          payload: {
            slug: customTab.slug || customTab.id,
            pins: Array.isArray(customTab.pins) ? customTab.pins : [],
            image_url: customTab.image_url || '',
          },
        },
        readOnly,
        onChange: (nextMap) =>
          updateCustomTab(customTab.id, {
            slug: nextMap.payload?.slug || customTab.id,
            pins: nextMap.payload?.pins || [],
            image_url: nextMap.payload?.image_url || '',
          }),
        onOpenEntry: onNavigate,
      });
    } else if (customTab.kind === 'board') {
      childHandle = mountArchiveBoardCanvas(bodyHost, {
        entry: {
          ...latestEntry,
          id: `${latestEntry.id}#${customTab.id}`,
          title: customTab.title || 'Board',
          payload: {
            nodes: Array.isArray(customTab.nodes) ? customTab.nodes : [],
            edges: Array.isArray(customTab.edges) ? customTab.edges : [],
          },
        },
        readOnly,
        onChange: (nextBoard) =>
          updateCustomTab(customTab.id, {
            nodes: nextBoard.payload?.nodes || [],
            edges: nextBoard.payload?.edges || [],
          }),
        onOpenEntry: onNavigate,
      });
    } else {
      childHandle = mountArchiveBlockEditor(bodyHost, {
        blocks: Array.isArray(customTab.blocks) ? customTab.blocks : [],
        readOnly,
        onChange: (nextBlocks) => updateCustomTab(customTab.id, { blocks: nextBlocks }),
        onNavigate,
      });
    }
  };

  const renderTabs = () => {
    tabsBar.replaceChildren();
    const tabDefs = [{ id: 'page', label: 'Page', kind: 'page' }];
    if (isProgram) tabDefs.push({ id: 'details', label: 'Details', kind: 'details' });
    for (const ct of getCustomTabs()) {
      if (ct?.id) tabDefs.push({ id: ct.id, label: ct.title || 'Tab', kind: ct.kind || 'page' });
    }
    for (const tabDef of tabDefs) {
      const tabBtn = doc.createElement('button');
      tabBtn.type = 'button';
      tabBtn.className = `archive-underline-tab${currentTab === tabDef.id ? ' is-active' : ''}`;
      tabBtn.dataset.tab = tabDef.id;
      if (tabDef.kind) tabBtn.dataset.tabKind = tabDef.kind;
      tabBtn.textContent = tabDef.label;
      tabBtn.addEventListener('click', () => {
        currentTab = tabDef.id;
        onTabChange?.(tabDef.id);
        renderTabs();
        renderTabContent();
      });
      tabsBar.appendChild(tabBtn);
    }
  };

  renderTabs();
  renderTabContent();

  return {
    destroy() {
      childHandle?.destroy?.();
    },
  };
}

const ARCHIVE_TREE_STATE_KEY = 'sanctuary.archive.treeState.v1';

function loadArchiveTreeState() {
  try {
    const raw = globalThis.localStorage?.getItem?.(ARCHIVE_TREE_STATE_KEY);
    if (!raw) return { collapsedNodes: [], collapsedGroups: null, expandedOasisGroups: [] };
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object') {
      return { collapsedNodes: [], collapsedGroups: null, expandedOasisGroups: [] };
    }
    return {
      collapsedNodes: Array.isArray(parsed.collapsedNodes) ? parsed.collapsedNodes.filter((v) => typeof v === 'string') : [],
      collapsedGroups: Array.isArray(parsed.collapsedGroups) ? parsed.collapsedGroups.filter((v) => typeof v === 'string') : null,
      expandedOasisGroups: Array.isArray(parsed.expandedOasisGroups) ? parsed.expandedOasisGroups.filter((v) => typeof v === 'string') : [],
    };
  } catch {
    return { collapsedNodes: [], collapsedGroups: null, expandedOasisGroups: [] };
  }
}

function saveArchiveTreeState({ collapsedNodes, collapsedGroups, expandedOasisGroups }) {
  try {
    globalThis.localStorage?.setItem?.(
      ARCHIVE_TREE_STATE_KEY,
      JSON.stringify({
        collapsedNodes: [...collapsedNodes],
        collapsedGroups: [...collapsedGroups],
        expandedOasisGroups: [...expandedOasisGroups],
      })
    );
  } catch {
    // Ignore storage quota or disabled localStorage errors.
  }
}

/**
 * Mount the LegendKeeper-inspired Universal Archive workspace.
 * @param {HTMLElement} container
 * @param {object} [opts]
 */
export function mountArchiveScreen(container, opts = {}) {
  const doc = container.ownerDocument || globalThis.document;
  let entries = [];
  let draggedEntryId = null;
  const DRAGGABLE_KINDS = new Set(['article', 'folder', 'map', 'board', 'bookmark']);
  const DROP_CONTAINER_KINDS = new Set(['folder', 'article']);
  let currentEntry = null;
  let searchQuery = '';
  let activeTab = 'page'; // 'page' | 'details'
  let treeCollapsed = Boolean(globalThis.innerWidth && globalThis.innerWidth < 768);
  let vaultLocked = false;
  let isLoadingList = true;
  let loadingEntryId = '';
  let loadError = '';
  let syncStatus = 'Synced';
  const savedTreeState = loadArchiveTreeState();
  const collapsedNodes = new Set(savedTreeState.collapsedNodes);
  const collapsedGroups = new Set(savedTreeState.collapsedGroups ?? ['oasis']);
  const expandedOasisGroups = new Set(savedTreeState.expandedOasisGroups);
  function persistTreeState() {
    if (!vaultLocked) saveArchiveTreeState({ collapsedNodes, collapsedGroups, expandedOasisGroups });
  }
  const history = [];
  let historyIdx = -1;

  let centerChild = null;
  let titleSaveTimer = null;

  const root = doc.createElement('div');
  root.className = 'archive-workspace';
  container.replaceChildren(root);

  // Left Sidebar
  const leftSidebar = doc.createElement('aside');
  leftSidebar.className = 'archive-tree-sidebar';

  const sidebarSearch = doc.createElement('div');
  sidebarSearch.className = 'archive-sidebar-search';

  const searchInput = doc.createElement('input');
  searchInput.type = 'search';
  searchInput.className = 'onboarding-input archive-search-input';
  searchInput.placeholder = 'Search archive...';
  searchInput.setAttribute('aria-label', 'Search archive');
  sidebarSearch.appendChild(searchInput);

  const treeHeader = doc.createElement('div');
  treeHeader.className = 'modal-section-header archive-tree-header';
  const treeHeading = doc.createElement('span');
  treeHeading.textContent = 'ARCHIVE';
  const newMenuWrap = doc.createElement('div');
  newMenuWrap.className = 'archive-new-wrap';
  const newBtn = doc.createElement('button');
  newBtn.type = 'button';
  newBtn.className = 'edit-btn edit-cancel-btn archive-btn-sm archive-new-btn';
  newBtn.textContent = '+ New';
  const newDropdown = doc.createElement('div');
  newDropdown.className = 'archive-dropdown-menu';
  newDropdown.hidden = true;
  for (const [k, lbl] of [
    ['article', 'Article'],
    ['folder', 'Folder'],
    ['map', 'Map'],
    ['board', 'Board'],
    ['bookmark', 'Bookmark'],
  ]) {
    const item = doc.createElement('button');
    item.type = 'button';
    item.className = 'archive-dropdown-item';
    item.dataset.createKind = k;
    item.append(createArchiveIconSpan(doc, k, { size: 13 }), doc.createTextNode(lbl));
    item.addEventListener('click', () => {
      newDropdown.hidden = true;
      createNewEntry(k);
    });
    newDropdown.appendChild(item);
  }
  newBtn.addEventListener('click', () => {
    if (!vaultLocked) newDropdown.hidden = !newDropdown.hidden;
  });
  newMenuWrap.append(newBtn, newDropdown);
  treeHeader.append(treeHeading, newMenuWrap);

  const treeList = doc.createElement('div');
  treeList.className = 'archive-tree-list';
  const sidebarBody = doc.createElement('div');
  sidebarBody.className = 'archive-sidebar-body';
  sidebarBody.append(treeHeader, treeList);
  leftSidebar.append(sidebarSearch, sidebarBody);

  function isDescendantOf(candidateId, ancestorId) {
    if (!candidateId || !ancestorId) return false;
    if (candidateId === ancestorId) return true;
    const byId = new Map(entries.map((e) => [e.id, e]));
    const visited = new Set();
    let cur = byId.get(candidateId);
    while (cur && cur.parent_id && !visited.has(cur.id)) {
      visited.add(cur.id);
      if (cur.parent_id === ancestorId) return true;
      cur = byId.get(cur.parent_id);
    }
    return false;
  }

  async function moveEntryToParent(entryId, nextParentId) {
    if (!entryId || vaultLocked) return;
    const entry = entries.find((e) => e.id === entryId);
    if (!entry || !DRAGGABLE_KINDS.has(entry.kind)) return;
    const targetParent = nextParentId || null;
    if ((entry.parent_id || null) === targetParent) return;
    if (targetParent && isDescendantOf(targetParent, entry.id)) return;
    if (targetParent) {
      collapsedNodes.delete(targetParent);
      persistTreeState();
    }
    await persistEntry(
      { ...entry, parent_id: targetParent },
      { setAsCurrent: currentEntry?.id === entry.id }
    );
  }

  function wireRootDropZone(el, { onlySelf = false, highlight = false } = {}) {
    el.addEventListener('dragover', (ev) => {
      if (vaultLocked) return;
      if (onlySelf && ev.target !== el) return;
      const srcId = draggedEntryId || ev.dataTransfer?.getData?.('text/plain');
      if (!srcId) return;
      ev.preventDefault?.();
      if (ev.dataTransfer) ev.dataTransfer.dropEffect = 'move';
      if (highlight) el.classList.add('is-drop-target');
    });
    el.addEventListener('dragleave', () => {
      if (highlight) el.classList.remove('is-drop-target');
    });
    el.addEventListener('drop', (ev) => {
      if (vaultLocked) return;
      if (onlySelf && ev.target !== el) return;
      if (highlight) el.classList.remove('is-drop-target');
      const srcId = draggedEntryId || ev.dataTransfer?.getData?.('text/plain');
      draggedEntryId = null;
      if (!srcId) return;
      ev.preventDefault?.();
      void moveEntryToParent(srcId, null);
    });
  }

  wireRootDropZone(treeHeader, { highlight: true });
  wireRootDropZone(treeList, { onlySelf: true });

  const leftSplitter = doc.createElement('div');
  leftSplitter.className = 'oasis-col-splitter archive-col-splitter archive-left-splitter';
  leftSplitter.setAttribute('role', 'separator');
  leftSplitter.setAttribute('aria-orientation', 'vertical');
  leftSplitter.setAttribute('aria-label', 'Resize Archive navigation');

  // Main Column (Top Bar + Center Viewport)
  const mainCol = doc.createElement('div');
  mainCol.className = 'archive-main-col';

  const topBar = doc.createElement('header');
  topBar.className = 'archive-top-bar';

  function makeTopIconBtn(iconName, title, extraClass = '') {
    const btn = doc.createElement('button');
    btn.type = 'button';
    btn.className = ['action-icon-btn', extraClass].filter(Boolean).join(' ');
    btn.title = title;
    btn.setAttribute('aria-label', title);
    btn.innerHTML = archiveIconSvg(iconName, { size: 14 });
    return btn;
  }

  const collapseBtn = makeTopIconBtn('sidebar', 'Toggle sidebar', 'archive-collapse-tree-btn');
  const backBtn = makeTopIconBtn('arrowLeft', 'Back');
  const fwdBtn = makeTopIconBtn('arrowRight', 'Forward');
  const visToggleBtn = makeTopIconBtn('eye', 'Visibility', 'archive-visibility-toggle-btn');

  const syncBadge = doc.createElement('span');
  syncBadge.className = 'badge-default archive-sync-badge';
  syncBadge.textContent = syncStatus;

  const moreWrap = doc.createElement('div');
  moreWrap.className = 'archive-more-wrap';
  const moreBtn = makeTopIconBtn('more', 'Entry actions', 'archive-more-btn');
  const moreMenu = doc.createElement('div');
  moreMenu.className = 'archive-dropdown-menu';
  moreMenu.hidden = true;

  const copyLinkBtn = doc.createElement('button');
  copyLinkBtn.type = 'button';
  copyLinkBtn.className = 'archive-dropdown-item';
  copyLinkBtn.textContent = 'Copy [[link]]';
  copyLinkBtn.addEventListener('click', () => {
    moreMenu.hidden = true;
    if (currentEntry) {
      globalThis.navigator?.clipboard?.writeText?.(`[[${currentEntry.id}|${currentEntry.title}]]`);
    }
  });

  const exportBtn = doc.createElement('button');
  exportBtn.type = 'button';
  exportBtn.className = 'archive-dropdown-item';
  exportBtn.textContent = 'Export JSON';
  exportBtn.addEventListener('click', () => {
    moreMenu.hidden = true;
    if (currentEntry) {
      opts.onExport?.(currentEntry);
    }
  });

  const deleteBtn = doc.createElement('button');
  deleteBtn.type = 'button';
  deleteBtn.className = 'archive-dropdown-item archive-danger';
  deleteBtn.textContent = 'Delete';
  deleteBtn.addEventListener('click', async () => {
    moreMenu.hidden = true;
    if (!currentEntry || vaultLocked) return;
    await deleteEntryById(currentEntry.id);
  });

  moreMenu.append(copyLinkBtn, exportBtn, deleteBtn);
  moreBtn.addEventListener('click', () => {
    moreMenu.hidden = !moreMenu.hidden;
  });
  moreWrap.append(moreBtn, moreMenu);

  topBar.append(collapseBtn, backBtn, fwdBtn, visToggleBtn, syncBadge, moreWrap);

  const centerViewport = doc.createElement('main');
  centerViewport.className = 'archive-center-viewport';

  mainCol.append(topBar, centerViewport);

  const contextMenu = doc.createElement('div');
  contextMenu.className = 'archive-dropdown-menu archive-context-menu';
  contextMenu.setAttribute('role', 'menu');
  contextMenu.hidden = true;

  root.append(leftSidebar, leftSplitter, mainCol, contextMenu);

  function closeContextMenu() {
    if (contextMenu.hidden) return;
    contextMenu.hidden = true;
    contextMenu.replaceChildren();
  }

  function openContextMenu(ev, entry = null, { tabId = null } = {}) {
    if (vaultLocked) return;
    ev.preventDefault?.();
    ev.stopPropagation?.();
    contextMenu.replaceChildren();

    const addCtxItem = (action, label, iconName, onClick, { danger = false } = {}) => {
      const item = doc.createElement('button');
      item.type = 'button';
      item.className = `archive-dropdown-item${danger ? ' archive-danger' : ''}`;
      item.dataset.contextAction = action;
      item.setAttribute('role', 'menuitem');
      item.append(createArchiveIconSpan(doc, iconName, { size: 13 }), doc.createTextNode(label));
      item.addEventListener('click', (clickEv) => {
        clickEv.stopPropagation?.();
        closeContextMenu();
        void onClick();
      });
      contextMenu.appendChild(item);
    };

    if (entry && tabId !== undefined && tabId !== null && ev.currentTarget !== sidebarBody && !ev.currentTarget?.classList?.contains?.('archive-tree-item')) {
      addCtxItem('add-tab', 'Add Tab', 'article', () => addTabToEntry(entry, 'page'));
      addCtxItem('add-map-tab', 'Add Map', 'map', () => addTabToEntry(entry, 'map'));
      addCtxItem('add-board-tab', 'Add Board', 'board', () => addTabToEntry(entry, 'board'));
      const isCustomTab = Array.isArray(entry.payload?.tabs) && entry.payload.tabs.some((t) => t?.id === tabId);
      if (isCustomTab) {
        addCtxItem('delete-tab', 'Delete Tab', 'trash', () => removeTabFromEntry(entry, tabId), { danger: true });
      }
    } else if (entry) {
      const isPublic = Array.isArray(entry.visibility) && entry.visibility.includes('public');
      addCtxItem(
        'toggle-visibility',
        isPublic ? 'Hide (Private)' : 'Show (Public)',
        isPublic ? 'eyeOff' : 'eye',
        () => toggleEntryVisibility(entry)
      );
      if (entry.kind !== 'map' && entry.kind !== 'board') {
        addCtxItem('add-tab', 'Add Tab', 'article', () => addTabToEntry(entry, 'page'));
        addCtxItem('add-map-tab', 'Add Map', 'map', () => addTabToEntry(entry, 'map'));
        addCtxItem('add-board-tab', 'Add Board', 'board', () => addTabToEntry(entry, 'board'));
      }
      addCtxItem('new-folder', 'New Folder', 'folder', () =>
        createNewEntry('folder', {
          parentId: entry.kind === 'folder' || entry.kind === 'article' ? entry.id : null,
        })
      );
      addCtxItem('delete', 'Delete', 'trash', () => deleteEntryById(entry.id), { danger: true });
    } else {
      addCtxItem('new-folder', 'New Folder', 'folder', () => createNewEntry('folder', { parentId: null }));
    }

    const vw = globalThis.innerWidth || 1280;
    const vh = globalThis.innerHeight || 800;
    contextMenu.style.left = `${Math.max(4, Math.min(ev.clientX || 0, vw - 180))}px`;
    contextMenu.style.top = `${Math.max(4, Math.min(ev.clientY || 0, vh - 140))}px`;
    contextMenu.hidden = false;
  }

  sidebarBody.addEventListener('contextmenu', (ev) => openContextMenu(ev, null));
  const onDocClickCloseCtx = () => closeContextMenu();
  const onDocKeyCloseCtx = (ev) => {
    if (ev.key === 'Escape') closeContextMenu();
  };
  doc.addEventListener('click', onDocClickCloseCtx);
  doc.addEventListener('keydown', onDocKeyCloseCtx);

  function syncTopBarControls() {
    const isPublic = Array.isArray(currentEntry?.visibility) && currentEntry.visibility.includes('public');
    visToggleBtn.disabled = vaultLocked || !currentEntry;
    visToggleBtn.innerHTML = archiveIconSvg(isPublic ? 'eye' : 'eyeOff', { size: 15 });
    const visLabel = currentEntry
      ? (isPublic ? 'Visibility: Public (click to make Private)' : 'Visibility: Private (click to make Public)')
      : 'Visibility';
    visToggleBtn.title = visLabel;
    visToggleBtn.setAttribute('aria-label', visLabel);
    visToggleBtn.setAttribute('aria-pressed', isPublic ? 'true' : 'false');
    visToggleBtn.classList.toggle('is-public', Boolean(currentEntry && isPublic));
    visToggleBtn.classList.toggle('is-private', Boolean(currentEntry && !isPublic));
  }

  function syncLayout() {
    const showTree = !treeCollapsed;
    leftSidebar.hidden = !showTree;
    leftSplitter.hidden = !showTree;
    leftSidebar.style.flexBasis = `${savedLeftWidth}px`;
    root.classList.toggle('is-tree-collapsed', !showTree);
    collapseBtn.classList.toggle('is-active', showTree);
  }

  let resizingLeft = false;
  leftSplitter.addEventListener('pointerdown', (e) => {
    e.preventDefault?.();
    resizingLeft = true;
    leftSplitter.classList.add('is-dragging');
  });
  const onSplitMove = (e) => {
    if (!resizingLeft) return;
    const rect = root.getBoundingClientRect?.();
    if (!rect || rect.width <= 0) return;
    const maxW = Math.min(480, Math.round(rect.width * 0.45));
    savedLeftWidth = Math.round(Math.max(180, Math.min(maxW, e.clientX - rect.left)));
    syncLayout();
  };
  const onSplitUp = () => {
    if (!resizingLeft) return;
    resizingLeft = false;
    leftSplitter.classList.remove('is-dragging');
  };
  globalThis.addEventListener?.('pointermove', onSplitMove);
  globalThis.addEventListener?.('pointerup', onSplitUp);

  function filteredEntries() {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return entries;
    return entries.filter((e) => {
      if (String(e.title || '').toLowerCase().includes(q)) return true;
      if (String(e.id || '').toLowerCase().includes(q)) return true;
      if (String(e.subtitle || '').toLowerCase().includes(q)) return true;
      const tags = Array.isArray(e.tags) ? e.tags : [];
      return tags.some((t) => String(t).toLowerCase().includes(q));
    });
  }

  function renderTree() {
    treeList.replaceChildren();
    if (vaultLocked) {
      return;
    }

    if (isLoadingList && entries.length === 0) {
      treeList.appendChild(createLoadingState('Loading entries…', { doc, compact: true }));
      return;
    }

    const visible = filteredEntries();
    if (visible.length === 0) {
      const empty = doc.createElement('div');
      empty.className = 'empty-state archive-tree-empty';
      empty.textContent = 'No entries match filter.';
      treeList.appendChild(empty);
      return;
    }

    const byId = new Map(visible.map((e) => [e.id, e]));
    const childrenMap = new Map();
    const roots = [];

    for (const e of visible) {
      if (e.parent_id && byId.has(e.parent_id)) {
        const list = childrenMap.get(e.parent_id) || [];
        list.push(e);
        childrenMap.set(e.parent_id, list);
      } else {
        roots.push(e);
      }
    }

    const forceOpen = Boolean(searchQuery.trim());

    function appendNode(entry, depth) {
      const kids = childrenMap.get(entry.id) || [];
      const isPrivate = isPrivateOrGm(entry);
      const row = doc.createElement('div');
      row.className = `archive-tree-item${currentEntry?.id === entry.id ? ' is-selected' : ''}${isPrivate ? ' is-private' : ''}`;
      row.dataset.entryId = entry.id;
      row.style.paddingInlineStart = `${8 + depth * 14}px`;
      if (isPrivate) row.title = 'Private';

      if (kids.length > 0) {
        const toggle = doc.createElement('button');
        toggle.type = 'button';
        toggle.className = 'archive-tree-caret';
        toggle.setAttribute('aria-label', collapsedNodes.has(entry.id) ? 'Expand' : 'Collapse');
        toggle.innerHTML = archiveIconSvg(collapsedNodes.has(entry.id) ? 'chevronRight' : 'chevronDown', { size: 12 });
        toggle.addEventListener('click', (ev) => {
          ev.stopPropagation?.();
          if (collapsedNodes.has(entry.id)) collapsedNodes.delete(entry.id);
          else collapsedNodes.add(entry.id);
          persistTreeState();
          renderTree();
        });
        row.appendChild(toggle);
      }

      const btn = doc.createElement('button');
      btn.type = 'button';
      btn.className = 'archive-tree-label';
      const labelSpan = doc.createElement('span');
      labelSpan.className = 'archive-tree-label-text';
      labelSpan.textContent = entry.title || entry.id;
      btn.append(createArchiveIconSpan(doc, entry.kind, { size: 13 }), labelSpan);
      btn.addEventListener('click', () => selectEntry(entry.id));
      row.appendChild(btn);
      row.addEventListener('contextmenu', (ev) => openContextMenu(ev, entry));

      if (!vaultLocked && DRAGGABLE_KINDS.has(entry.kind)) {
        row.draggable = true;
        row.addEventListener('dragstart', (ev) => {
          draggedEntryId = entry.id;
          row.classList.add('is-dragging');
          ev.dataTransfer?.setData?.('text/plain', entry.id);
          if (ev.dataTransfer) ev.dataTransfer.effectAllowed = 'move';
        });
        row.addEventListener('dragend', () => {
          draggedEntryId = null;
          row.classList.remove('is-dragging');
          for (const el of sidebarBody.querySelectorAll('.is-drop-target')) {
            el.classList.remove('is-drop-target');
          }
        });
      }

      if (!vaultLocked && DROP_CONTAINER_KINDS.has(entry.kind)) {
        row.addEventListener('dragover', (ev) => {
          const srcId = draggedEntryId || ev.dataTransfer?.getData?.('text/plain');
          if (!srcId || isDescendantOf(entry.id, srcId)) return;
          ev.preventDefault?.();
          if (ev.dataTransfer) ev.dataTransfer.dropEffect = 'move';
          row.classList.add('is-drop-target');
        });
        row.addEventListener('dragleave', () => {
          row.classList.remove('is-drop-target');
        });
        row.addEventListener('drop', (ev) => {
          ev.preventDefault?.();
          ev.stopPropagation?.();
          row.classList.remove('is-drop-target');
          const srcId = draggedEntryId || ev.dataTransfer?.getData?.('text/plain');
          draggedEntryId = null;
          if (srcId) void moveEntryToParent(srcId, entry.id);
        });
      }

      treeList.appendChild(row);
      if (kids.length > 0 && !collapsedNodes.has(entry.id)) {
        if (entry.kind === 'program_card') {
          appendProgramChildren(entry, kids, depth + 1);
        } else {
          for (const k of kids) appendNode(k, depth + 1);
        }
      }
    }

    function appendProgramChildren(programEntry, kids, baseDepth) {
      const loreEntries = [];
      const databankDocs = [];
      const journals = [];
      const quests = [];
      const otherKids = [];
      for (const k of kids) {
        if (k.kind === 'lore_entry') loreEntries.push(k);
        else if (k.kind === 'databank_doc') databankDocs.push(k);
        else if (k.kind === 'journal') journals.push(k);
        else if (k.kind === 'quest') quests.push(k);
        else otherKids.push(k);
      }

      const makeProgramGroupRow = (key, label, iconName, count, depth) => {
        const isOpen = forceOpen || !collapsedNodes.has(key);
        const rowBtn = doc.createElement('button');
        rowBtn.type = 'button';
        rowBtn.className = 'archive-tree-group-row';
        rowBtn.dataset.programGroupKey = key;
        rowBtn.style.paddingInlineStart = `${8 + depth * 14}px`;
        rowBtn.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
        const caret = createArchiveIconSpan(doc, isOpen ? 'chevronDown' : 'chevronRight', { size: 12 });
        const ico = createArchiveIconSpan(doc, iconName, { size: 13 });
        const nameEl = doc.createElement('span');
        nameEl.className = 'archive-tree-group-label';
        nameEl.textContent = label;
        const countEl = doc.createElement('span');
        countEl.className = 'archive-tree-group-count';
        countEl.textContent = String(count);
        rowBtn.append(caret, ico, nameEl, countEl);
        rowBtn.addEventListener('click', () => {
          if (collapsedNodes.has(key)) collapsedNodes.delete(key);
          else collapsedNodes.add(key);
          persistTreeState();
          renderTree();
        });
        treeList.appendChild(rowBtn);
        return isOpen;
      };

      if (loreEntries.length > 0) {
        const byBook = new Map();
        for (const item of loreEntries) {
          const bookLabel = getLorebookLabel(item);
          const bucket = byBook.get(bookLabel) || [];
          bucket.push(item);
          byBook.set(bookLabel, bucket);
        }
        const loreOpen = makeProgramGroupRow(
          `prog_grp:${programEntry.id}:lorebooks`,
          'Lorebooks',
          'lore_entry',
          loreEntries.length,
          baseDepth
        );
        if (loreOpen) {
          const sortedBooks = [...byBook.entries()].sort((a, b) =>
            a[0].toLowerCase().localeCompare(b[0].toLowerCase())
          );
          for (const [bookLabel, bucket] of sortedBooks) {
            const bookOpen = makeProgramGroupRow(
              `prog_lore:${programEntry.id}:${bookLabel}`,
              bookLabel,
              'folder',
              bucket.length,
              baseDepth + 1
            );
            if (bookOpen) {
              for (const item of sortByTitle(bucket)) appendNode(item, baseDepth + 2);
            }
          }
        }
      }

      if (databankDocs.length > 0) {
        const dbOpen = makeProgramGroupRow(
          `prog_grp:${programEntry.id}:databanks`,
          'Databanks',
          'databank_doc',
          databankDocs.length,
          baseDepth
        );
        if (dbOpen) {
          for (const item of sortByTitle(databankDocs)) appendNode(item, baseDepth + 1);
        }
      }

      if (journals.length > 0) {
        const jOpen = makeProgramGroupRow(
          `prog_grp:${programEntry.id}:journals`,
          'Journals',
          'journal',
          journals.length,
          baseDepth
        );
        if (jOpen) {
          for (const item of sortByTitle(journals)) appendNode(item, baseDepth + 1);
        }
      }

      if (quests.length > 0) {
        const qOpen = makeProgramGroupRow(
          `prog_grp:${programEntry.id}:quests`,
          'Quests',
          'quest',
          quests.length,
          baseDepth
        );
        if (qOpen) {
          for (const item of sortByTitle(quests)) appendNode(item, baseDepth + 1);
        }
      }

      if (otherKids.length > 0) {
        for (const item of sortByTitle(otherKids)) appendNode(item, baseDepth);
      }
    }

    function appendOasisHierarchy(oasisItems, baseDepth) {
      const byCat = new Map();
      for (const item of oasisItems) {
        const cat = getOasisEntryCategory(item);
        const bucket = byCat.get(cat) || [];
        bucket.push(item);
        byCat.set(cat, bucket);
      }
      for (const [cat, bucket] of byCat.entries()) {
        byCat.set(cat, sortByTitle(bucket));
      }

      const matchedCats = new Set();

      const makeSubGroupRow = (key, label, iconName, count, depth) => {
        const isOpen = forceOpen || expandedOasisGroups.has(key);
        const rowBtn = doc.createElement('button');
        rowBtn.type = 'button';
        rowBtn.className = 'archive-tree-group-row';
        rowBtn.dataset.oasisGroupKey = key;
        rowBtn.style.paddingInlineStart = `${8 + depth * 14}px`;
        rowBtn.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
        const caret = createArchiveIconSpan(doc, isOpen ? 'chevronDown' : 'chevronRight', { size: 12 });
        const ico = createArchiveIconSpan(doc, iconName, { size: 13 });
        const nameEl = doc.createElement('span');
        nameEl.className = 'archive-tree-group-label';
        nameEl.textContent = label;
        const countEl = doc.createElement('span');
        countEl.className = 'archive-tree-group-count';
        countEl.textContent = String(count);
        rowBtn.append(caret, ico, nameEl, countEl);
        rowBtn.addEventListener('click', () => {
          if (expandedOasisGroups.has(key)) expandedOasisGroups.delete(key);
          else expandedOasisGroups.add(key);
          persistTreeState();
          renderTree();
        });
        treeList.appendChild(rowBtn);
        return isOpen;
      };

      const treeGroups = getOasisArchiveBridge()?.TREE_GROUPS || [];
      for (const grp of treeGroups) {
        if (grp.id === 'Archive') continue;
        const grpTotal = grp.children.reduce((sum, cat) => sum + (byCat.get(cat)?.length || 0), 0);
        if (grpTotal === 0) continue;
        const grpKey = `oasis_grp:${grp.id}`;
        const grpOpen = makeSubGroupRow(grpKey, grp.label, 'folder', grpTotal, baseDepth);
        for (const cat of grp.children) matchedCats.add(cat);
        if (!grpOpen) continue;
        for (const cat of grp.children) {
          const catItems = byCat.get(cat) || [];
          if (catItems.length === 0) continue;
          const catKey = `oasis_cat:${cat}`;
          const catOpen = makeSubGroupRow(catKey, cat, 'oasis_form', catItems.length, baseDepth + 1);
          if (catOpen) {
            for (const item of catItems) appendNode(item, baseDepth + 2);
          }
        }
      }

      const scriptItems = byCat.get('Scripts') || [];
      if (scriptItems.length > 0) {
        matchedCats.add('Scripts');
        const scrOpen = makeSubGroupRow('oasis_grp:Scripts', 'Scripts', 'oasis_script', scriptItems.length, baseDepth);
        if (scrOpen) {
          for (const item of scriptItems) appendNode(item, baseDepth + 1);
        }
      }

      const otherItems = [];
      for (const [cat, bucket] of byCat.entries()) {
        if (!matchedCats.has(cat)) otherItems.push(...bucket);
      }
      if (otherItems.length > 0) {
        const othOpen = makeSubGroupRow('oasis_grp:Other', 'Other', 'oasis_form', otherItems.length, baseDepth);
        if (othOpen) {
          for (const item of otherItems) appendNode(item, baseDepth + 1);
        }
      }
    }

    const nativeRoots = [];
    const grouped = new Map();
    for (const r of roots) {
      if (isNativeRootEntry(r)) {
        nativeRoots.push(r);
      } else {
        const domKey = r.domain || 'other';
        const bucket = grouped.get(domKey) || [];
        bucket.push(r);
        grouped.set(domKey, bucket);
      }
    }

    for (const r of nativeRoots) appendNode(r, 0);

    for (const grp of ADAPTER_GROUP_META) {
      const items = grouped.get(grp.id);
      if (!items || items.length === 0) continue;
      const isClosed = !forceOpen && collapsedGroups.has(grp.id);

      const grpBtn = doc.createElement('button');
      grpBtn.type = 'button';
      grpBtn.className = 'archive-tree-group-row';
      grpBtn.dataset.adapterGroup = grp.id;
      grpBtn.setAttribute('aria-expanded', isClosed ? 'false' : 'true');
      const caret = createArchiveIconSpan(doc, isClosed ? 'chevronRight' : 'chevronDown', { size: 12 });
      const ico = createArchiveIconSpan(doc, grp.icon, { size: 13 });
      const nameEl = doc.createElement('span');
      nameEl.className = 'archive-tree-group-label';
      nameEl.textContent = grp.label;
      const countEl = doc.createElement('span');
      countEl.className = 'archive-tree-group-count';
      countEl.textContent = String(items.length);
      grpBtn.append(caret, ico, nameEl, countEl);
      grpBtn.addEventListener('click', () => {
        if (collapsedGroups.has(grp.id)) collapsedGroups.delete(grp.id);
        else collapsedGroups.add(grp.id);
        persistTreeState();
        renderTree();
      });
      treeList.appendChild(grpBtn);

      if (!isClosed) {
        if (grp.id === 'oasis') appendOasisHierarchy(items, 1);
        else for (const item of items) appendNode(item, 1);
      }
    }

    if (currentEntry?.id) {
      treeList.querySelector('.archive-tree-item.is-selected')?.scrollIntoView?.({ block: 'nearest' });
    }
  }

  async function persistEntry(next, { setAsCurrent = true } = {}) {
    if (vaultLocked || !next?.id) return;
    const isCurrent = setAsCurrent || currentEntry?.id === next.id;
    if (isCurrent) currentEntry = next;
    syncTopBarControls();
    syncStatus = 'Saving...';
    syncBadge.textContent = syncStatus;
    try {
      const saved = await saveEntry(next.id, next);
      const savedEntry = saved?.entry || next;
      if (isCurrent) currentEntry = savedEntry;
      const idx = entries.findIndex((e) => e.id === next.id);
      if (idx >= 0) entries[idx] = savedEntry;
      else entries.push(savedEntry);
      const syncRes = await syncChannel(next.id, next.visibility?.[0] || 'private', []);
      syncStatus = syncRes?.offline ? 'Offline' : 'Synced';
      syncBadge.textContent = syncStatus;
      syncTopBarControls();
      renderTree();
    } catch (err) {
      if (isVaultLockedError(err)) {
        setLockedState(true);
      } else {
        syncStatus = 'Sync error';
        syncBadge.textContent = syncStatus;
      }
    }
  }

  async function deleteEntryById(entryId) {
    if (vaultLocked || !entryId) return;
    const target =
      (currentEntry?.id === entryId ? currentEntry : null) ||
      entries.find((e) => e.id === entryId) ||
      null;
    if (target?.kind === 'program_card' || String(entryId).startsWith('archive:program_card:')) {
      confirmDeleteProgramEntry(target || { id: entryId }, {
        onDeleted: async () => {
          if (currentEntry?.id === entryId) currentEntry = null;
          await refreshList({ force: true });
        },
      });
      return;
    }
    await deleteEntry(entryId);
    if (currentEntry?.id === entryId) currentEntry = null;
    await refreshList();
  }

  async function toggleEntryVisibility(entry) {
    if (vaultLocked || !entry?.id) return;
    const isPublic = Array.isArray(entry.visibility) && entry.visibility.includes('public');
    await persistEntry(
      { ...entry, visibility: isPublic ? ['private'] : ['public'] },
      { setAsCurrent: currentEntry?.id === entry.id }
    );
  }

  async function addTabToEntry(entry, tabKind) {
    if (vaultLocked || !entry?.id || entry.kind === 'map' || entry.kind === 'board') return;
    const prevTabs = Array.isArray(entry.payload?.tabs) ? entry.payload.tabs : [];
    const newTab = createCustomTab(tabKind, prevTabs);
    const next = {
      ...entry,
      payload: { ...(entry.payload || {}), tabs: [...prevTabs, newTab] },
    };
    const wasCurrent = currentEntry?.id === entry.id;
    await persistEntry(next, { setAsCurrent: true });
    activeTab = newTab.id;
    if (wasCurrent) {
      renderCenter();
    } else {
      await selectEntry(entry.id, true, { tab: newTab.id });
    }
  }

  async function removeTabFromEntry(entry, tabId) {
    if (vaultLocked || !entry?.id || !tabId) return;
    const prevTabs = Array.isArray(entry.payload?.tabs) ? entry.payload.tabs : [];
    const nextTabs = prevTabs.filter((t) => t?.id !== tabId);
    const next = {
      ...entry,
      payload: { ...(entry.payload || {}), tabs: nextTabs },
    };
    if (activeTab === tabId) activeTab = 'page';
    await persistEntry(next, { setAsCurrent: currentEntry?.id === entry.id });
    if (currentEntry?.id === entry.id) renderCenter();
  }

  function renderCenter() {
    clearTimeout(titleSaveTimer);
    titleSaveTimer = null;
    centerChild?.destroy?.();
    centerChild = null;
    centerViewport.replaceChildren();

    if (vaultLocked) {
      const lockedBox = doc.createElement('div');
      lockedBox.className = 'empty-state archive-vault-locked-panel';
      const lockIcon = createArchiveIconSpan(doc, 'lock', { size: 22, stroke: 'var(--primary-accent)' });
      lockIcon.classList.add('archive-locked-icon');
      const lockTitle = doc.createElement('strong');
      lockTitle.className = 'archive-locked-title';
      lockTitle.textContent = 'Archive is locked';
      const lockSub = doc.createElement('p');
      lockSub.className = 'archive-locked-sub';
      lockSub.textContent = 'Unlock your Sanctuary vault to read or edit entries.';
      const unlockBtn = doc.createElement('button');
      unlockBtn.type = 'button';
      unlockBtn.className = 'edit-btn edit-save-btn archive-unlock-btn';
      unlockBtn.textContent = 'Unlock Vault';
      unlockBtn.addEventListener('click', () => {
        promptUnlockVault({ onUnlocked: () => void refreshList({ force: true }) });
      });
      lockedBox.append(lockIcon, lockTitle, lockSub, unlockBtn);
      centerViewport.appendChild(lockedBox);
      return;
    }

    if (isLoadingList || loadingEntryId) {
      const loadingBox = createLoadingState(loadingEntryId ? 'Loading entry…' : 'Loading Archive…', {
        doc,
        compact: true,
      });
      loadingBox.classList.add('archive-loading-stage');
      centerViewport.appendChild(loadingBox);
      return;
    }

    if (loadError) {
      const error = doc.createElement('div');
      error.className = 'empty-state archive-empty-stage archive-load-error';
      error.textContent = `Unable to load Archive: ${loadError}`;
      centerViewport.appendChild(error);
      return;
    }

    if (!currentEntry) {
      const empty = doc.createElement('div');
      empty.className = 'empty-state archive-empty-stage';
      empty.textContent = 'Select an entry from the tree or create a new Article, Map, Board, or Bookmark.';
      centerViewport.appendChild(empty);
      return;
    }

    if (['map', 'board'].includes(currentEntry.kind)) {
      centerChild = mountArchiveEntrySurface(centerViewport, {
        entry: currentEntry,
        activeTab,
        readOnly: vaultLocked,
        onTabChange: (t) => { activeTab = t; },
        onChange: (next) => persistEntry(next),
        onNavigate: (targetId) => selectEntry(targetId),
        onRefresh: () => refreshList({ force: true }),
      });
      return;
    }

    // Header: Monochrome Accent Icon + Inline Title
    const titleRow = doc.createElement('div');
    titleRow.className = 'archive-entry-title-row';
    const iconSpan = createArchiveIconSpan(doc, currentEntry.kind, {
      size: 22,
      stroke: 'var(--primary-accent)',
      strokeWidth: 2.1,
    });
    iconSpan.classList.add('archive-entry-icon');
    const titleInput = doc.createElement('input');
    titleInput.type = 'text';
    titleInput.className = 'archive-inline-title';
    titleInput.value = currentEntry.title || '';
    titleInput.disabled = vaultLocked;

    let lastCommittedTitle = currentEntry.title || '';
    const commitTitle = async () => {
      clearTimeout(titleSaveTimer);
      titleSaveTimer = null;
      if (!currentEntry || vaultLocked) return;
      const nextTitle = titleInput.value.trim() || currentEntry.id;
      if (nextTitle === lastCommittedTitle) return;
      lastCommittedTitle = nextTitle;
      if (currentEntry.kind === 'oasis_form') {
        const rec = currentEntry.payload || {};
        if (rec.editor_id && rec.record_type && rec.data) {
          await saveBaseFormOverride({
            editor_id: rec.editor_id,
            record_type: rec.record_type,
            data: { ...rec.data, display_name: nextTitle },
          });
          invalidateArchiveClientCache();
          await refreshList({ force: true });
          return;
        }
      }
      await persistEntry({ ...currentEntry, title: nextTitle });
    };

    titleInput.addEventListener('input', () => {
      if (!currentEntry || vaultLocked) return;
      const nextTitle = titleInput.value.trim() || currentEntry.id;
      currentEntry = { ...currentEntry, title: nextTitle };
      const idx = entries.findIndex((e) => e.id === currentEntry.id);
      if (idx >= 0) entries[idx] = { ...entries[idx], title: nextTitle };
      const treeLbl = treeList.querySelector(
        `.archive-tree-item[data-entry-id="${currentEntry.id}"] .archive-tree-label-text`
      );
      if (treeLbl) treeLbl.textContent = nextTitle;
      clearTimeout(titleSaveTimer);
      titleSaveTimer = setTimeout(() => {
        void commitTitle();
      }, 400);
    });
    titleInput.addEventListener('change', () => {
      void commitTitle();
    });
    titleRow.append(iconSpan, titleInput);

    const surfaceHost = doc.createElement('div');
    surfaceHost.className = 'archive-surface-host';
    centerViewport.append(titleRow, surfaceHost);

    centerChild = mountArchiveEntrySurface(surfaceHost, {
      entry: currentEntry,
      activeTab,
      readOnly: vaultLocked,
      onTabChange: (t) => { activeTab = t; },
      onChange: (next) => {
        if (currentEntry && next?.id === currentEntry.id) {
          const liveTitle = titleInput.value.trim() || currentEntry.title || currentEntry.id;
          return persistEntry({
            ...next,
            title: liveTitle,
            visibility: currentEntry.visibility,
            parent_id: currentEntry.parent_id,
          });
        }
        return persistEntry(next);
      },
      onNavigate: (targetId) => selectEntry(targetId),
      onRefresh: () => refreshList({ force: true }),
      onDeletedProgram: () => {
        if (currentEntry?.kind === 'program_card') currentEntry = null;
      },
      onTabBarContextMenu: (ev, ctx) => openContextMenu(ev, ctx?.entry || currentEntry, { tabId: ctx?.tabId || 'page' }),
    });
  }

  function setLockedState(locked) {
    vaultLocked = locked;
    root.classList.toggle('is-vault-locked', locked);
    newBtn.disabled = locked;
    searchInput.disabled = locked;
    searchInput.placeholder = locked ? '' : 'Search archive...';
    backBtn.disabled = locked;
    fwdBtn.disabled = locked;
    moreBtn.disabled = locked;
    syncBadge.hidden = locked;
    if (locked) {
      entries = [];
      currentEntry = null;
      syncBadge.textContent = 'Locked';
    } else {
      syncBadge.textContent = syncStatus;
    }
    syncTopBarControls();
    syncLayout();
    renderTree();
    renderCenter();
  }

  async function selectEntry(entryId, pushHistory = true, { tab = 'page' } = {}) {
    if (!entryId || vaultLocked) return;
    activeTab = tab;
    loadError = '';
    loadingEntryId = entryId;
    const optimistic = entries.find((e) => e.id === entryId);
    if (optimistic && (!currentEntry || currentEntry.id !== entryId)) {
      currentEntry = optimistic;
      const stageWidth = root.clientWidth || globalThis.innerWidth || 1280;
      if (stageWidth <= 640) treeCollapsed = true;
      syncTopBarControls();
      syncLayout();
      renderTree();
      renderCenter();
    } else {
      renderCenter();
    }
    try {
      const res = await getEntry(entryId);
      if (loadingEntryId !== entryId) return;
      loadingEntryId = '';
      currentEntry = res?.entry || res;
      if (pushHistory && history[historyIdx] !== entryId) {
        history.splice(historyIdx + 1);
        history.push(entryId);
        historyIdx = history.length - 1;
      }
      const stageWidth = root.clientWidth || globalThis.innerWidth || 1280;
      if (stageWidth <= 640) treeCollapsed = true;
      syncTopBarControls();
      syncLayout();
      renderTree();
      renderCenter();
    } catch (err) {
      if (loadingEntryId !== entryId) return;
      loadingEntryId = '';
      if (isVaultLockedError(err)) {
        setLockedState(true);
      } else {
        loadError = err?.message || String(err || 'Unable to load entry');
        renderCenter();
      }
    }
  }

  async function createNewEntry(kind, { parentId } = {}) {
    if (vaultLocked) return;
    const slug = `${kind}_${Date.now().toString(36)}`;
    const id = `archive:${kind}:${slug}`;
    const resolvedParentId =
      parentId !== undefined
        ? parentId
        : currentEntry?.kind === 'article' || currentEntry?.kind === 'folder'
          ? currentEntry.id
          : null;
    const draft = {
      id,
      kind,
      domain: kind === 'bookmark' ? 'browser' : 'archive',
      parent_id: resolvedParentId,
      title: `New ${kind.charAt(0).toUpperCase() + kind.slice(1)}`,
      tags: [],
      properties: {},
      visibility: ['private'],
      blocks: [],
      payload: kind === 'map' ? { slug, pins: [] } : kind === 'board' ? { nodes: [], edges: [] } : {},
    };
    if (resolvedParentId) {
      collapsedNodes.delete(resolvedParentId);
      persistTreeState();
    }
    await persistEntry(draft);
    await selectEntry(id);
  }

  async function refreshList({ force = false } = {}) {
    loadError = '';
    if (vaultLocked && force) {
      vaultLocked = false;
      isLoadingList = true;
      root.classList.remove('is-vault-locked');
      renderTree();
      renderCenter();
    } else {
      isLoadingList = true;
      if (entries.length === 0) {
        renderTree();
        renderCenter();
      }
    }
    try {
      const res = await listEntries(force ? { force: true } : {});
      isLoadingList = false;
      vaultLocked = false;
      root.classList.remove('is-vault-locked');
      newBtn.disabled = false;
      searchInput.disabled = false;
      searchInput.placeholder = 'Search archive...';
      backBtn.disabled = false;
      fwdBtn.disabled = false;
      moreBtn.disabled = false;
      syncBadge.hidden = false;
      syncBadge.textContent = syncStatus;
      entries = Array.isArray(res?.entries) ? res.entries : Array.isArray(res) ? res : [];
      renderTree();
      if (opts.initialEntryId) {
        await selectEntry(opts.initialEntryId);
      } else if (!currentEntry && entries.length > 0) {
        const firstPick = entries.find((e) => isNativeRootEntry(e)) || entries[0];
        await selectEntry(firstPick.id);
      } else {
        syncTopBarControls();
        syncLayout();
        renderCenter();
      }
    } catch (err) {
      isLoadingList = false;
      if (isVaultLockedError(err)) {
        setLockedState(true);
      } else {
        loadError = err?.message || String(err || 'Unknown error');
        renderTree();
        renderCenter();
      }
    }
  }

  collapseBtn.addEventListener('click', () => {
    treeCollapsed = !treeCollapsed;
    syncLayout();
  });
  backBtn.addEventListener('click', () => {
    if (historyIdx > 0) {
      historyIdx -= 1;
      selectEntry(history[historyIdx], false);
    }
  });
  fwdBtn.addEventListener('click', () => {
    if (historyIdx < history.length - 1) {
      historyIdx += 1;
      selectEntry(history[historyIdx], false);
    }
  });
  visToggleBtn.addEventListener('click', () => {
    if (!currentEntry || vaultLocked) return;
    void toggleEntryVisibility(currentEntry);
  });
  searchInput.addEventListener('input', () => {
    searchQuery = searchInput.value;
    renderTree();
  });

  const offVaultChanged = onSanctuaryEvent('sanctuary:vault-changed', (ev) => {
    if (ev?.detail?.unlocked) {
      void refreshList({ force: true });
    } else if (ev?.detail?.unlocked === false) {
      setLockedState(true);
    }
  });
  const offOnline = onSanctuaryEvent('sanctuary:online', () => {
    if (vaultLocked) void refreshList({ force: true });
  });
  const onArchiveUpdated = () => {
    if (!vaultLocked) void refreshList({ force: true });
  };
  globalThis.addEventListener?.('sanctuary:archive-updated', onArchiveUpdated);
  const unsubAuth = vaultStore.subscribe((st) => {
    if (vaultLocked && st && st.vaultLocked === false) {
      void refreshList({ force: true });
    }
  });

  syncTopBarControls();
  syncLayout();
  renderTree();
  renderCenter();
  const ready = refreshList();

  return {
    ready,
    selectEntry,
    refreshList,
    setTab(tab) {
      activeTab = tab === 'details' ? 'details' : 'page';
      renderCenter();
    },
    destroy() {
      clearTimeout(titleSaveTimer);
      offVaultChanged?.();
      offOnline?.();
      globalThis.removeEventListener?.('sanctuary:archive-updated', onArchiveUpdated);
      unsubAuth?.();
      doc.removeEventListener('click', onDocClickCloseCtx);
      doc.removeEventListener('keydown', onDocKeyCloseCtx);
      globalThis.removeEventListener?.('pointermove', onSplitMove);
      globalThis.removeEventListener?.('pointerup', onSplitUp);
      centerChild?.destroy?.();
      root.remove();
    },
  };
}
