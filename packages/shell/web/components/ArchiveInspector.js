import { archiveIconSvg } from '#shell/constants/archiveIcons.js';

const ENTRY_VISIBILITIES = [
  { key: 'private', label: 'Private' },
  { key: 'public', label: 'Public' },
];

function currentVisKey(vis) {
  const first = Array.isArray(vis) && vis.length > 0 ? String(vis[0]) : 'private';
  return first === 'public' ? 'public' : 'private';
}

/**
 * Mount the LegendKeeper-style right inspector sidebar / card sections.
 * @param {HTMLElement} container
 * @param {object} [opts]
 */
export function mountArchiveInspector(container, opts = {}) {
  const doc = container.ownerDocument || globalThis.document;
  let entry = opts.entry ? structuredClone(opts.entry) : null;
  let backlinks = Array.isArray(opts.backlinks) ? [...opts.backlinks] : [];
  let mapPins = Array.isArray(opts.mapPins) ? [...opts.mapPins] : [];
  let readOnly = Boolean(opts.readOnly);

  const onChange = opts.onChange;
  const onNavigate = opts.onNavigate;
  const onOpenMap = opts.onOpenMap;
  const onUploadHero = opts.onUploadHero;

  const root = doc.createElement('aside');
  root.className = 'archive-inspector';
  container.replaceChildren(root);

  function emitPatch(patch) {
    if (!entry) return;
    entry = { ...entry, ...patch };
    onChange?.(entry);
  }

  function makeSection(titleText) {
    const sec = doc.createElement('section');
    sec.className = 'archive-inspector-section';
    const hdr = doc.createElement('h4');
    hdr.className = 'modal-section-header archive-inspector-heading';
    hdr.textContent = titleText;
    sec.appendChild(hdr);
    return sec;
  }

  function render() {
    root.replaceChildren();

    if (!entry) {
      const empty = doc.createElement('div');
      empty.className = 'empty-state archive-inspector-empty';
      empty.textContent = readOnly ? 'Vault locked.' : 'Select an entry to inspect.';
      root.appendChild(empty);
      return;
    }

    // 1. Cover Image
    const heroSec = doc.createElement('div');
    heroSec.className = 'archive-inspector-hero';
    if (entry.hero_image) {
      const img = doc.createElement('img');
      img.className = 'archive-hero-preview';
      img.src = entry.hero_image;
      img.alt = entry.title || 'Cover image';
      heroSec.appendChild(img);
    }

    const heroControls = doc.createElement('div');
    heroControls.className = 'archive-hero-controls';
    const heroInput = doc.createElement('input');
    heroInput.type = 'text';
    heroInput.className = 'onboarding-input archive-input';
    heroInput.placeholder = 'Cover image URL...';
    heroInput.value = entry.hero_image || '';
    heroInput.disabled = readOnly;
    heroInput.addEventListener('change', () => {
      emitPatch({ hero_image: heroInput.value.trim() || null });
      render();
    });
    heroControls.appendChild(heroInput);

    if (onUploadHero && !readOnly) {
      const fileInput = doc.createElement('input');
      fileInput.type = 'file';
      fileInput.accept = 'image/*';
      fileInput.hidden = true;
      const uploadBtn = doc.createElement('button');
      uploadBtn.type = 'button';
      uploadBtn.className = 'edit-btn edit-cancel-btn archive-btn-sm';
      uploadBtn.textContent = 'Upload';
      uploadBtn.addEventListener('click', () => fileInput.click());
      fileInput.addEventListener('change', async () => {
        const file = fileInput.files?.[0];
        if (!file) return;
        const url = await onUploadHero(file);
        if (url) {
          emitPatch({ hero_image: url });
          render();
        }
      });
      heroControls.append(uploadBtn, fileInput);
    }
    heroSec.appendChild(heroControls);
    root.appendChild(heroSec);

    // 2. MAP section (pins linking this entry)
    const mapSec = makeSection('MAP');
    if (mapPins.length === 0) {
      const none = doc.createElement('div');
      none.className = 'empty-state archive-inspector-muted';
      none.textContent = 'No map pins link here.';
      mapSec.appendChild(none);
    } else {
      const pinList = doc.createElement('div');
      pinList.className = 'classic-cards-stack archive-inspector-list';
      for (const pin of mapPins) {
        const btn = doc.createElement('button');
        btn.type = 'button';
        btn.className = 'list-entry-row row-layout archive-inspector-link';
        btn.textContent = `${pin.map_title || pin.map_id || 'Map'}: ${pin.label || 'Pin'}`;
        btn.addEventListener('click', () => onOpenMap?.(pin.map_id, pin));
        pinList.appendChild(btn);
      }
      mapSec.appendChild(pinList);
    }
    root.appendChild(mapSec);

    // 3. TAGS section
    const tagSec = makeSection('TAGS');
    const tags = Array.isArray(entry.tags) ? entry.tags : [];
    const tagWrap = doc.createElement('div');
    tagWrap.className = 'archive-tag-pills';
    for (const tag of tags) {
      const pill = doc.createElement('span');
      pill.className = 'ui-pill archive-tag-pill';
      const txt = doc.createElement('span');
      txt.textContent = tag;
      pill.appendChild(txt);
      if (!readOnly) {
        const rm = doc.createElement('button');
        rm.type = 'button';
        rm.className = 'archive-tag-remove';
        rm.setAttribute('aria-label', `Remove tag ${tag}`);
        rm.textContent = '×';
        rm.addEventListener('click', () => {
          emitPatch({ tags: tags.filter((t) => t !== tag) });
          render();
        });
        pill.appendChild(rm);
      }
      tagWrap.appendChild(pill);
    }
    tagSec.appendChild(tagWrap);

    if (!readOnly) {
      const tagForm = doc.createElement('div');
      tagForm.className = 'archive-inline-add';
      const tagInput = doc.createElement('input');
      tagInput.type = 'text';
      tagInput.className = 'onboarding-input archive-input';
      tagInput.placeholder = 'Add tag...';
      const addTag = () => {
        const val = tagInput.value.trim();
        if (!val || tags.includes(val)) return;
        emitPatch({ tags: [...tags, val] });
        render();
      };
      tagInput.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
          e.preventDefault();
          addTag();
        }
      });
      const addBtn = doc.createElement('button');
      addBtn.type = 'button';
      addBtn.className = 'row-icon-btn';
      addBtn.setAttribute('aria-label', 'Add tag');
      addBtn.title = 'Add tag';
      addBtn.innerHTML = archiveIconSvg('plus', { size: 14 });
      addBtn.addEventListener('click', addTag);
      tagForm.append(tagInput, addBtn);
      tagSec.appendChild(tagForm);
    }
    root.appendChild(tagSec);

    // 4. VISIBILITY selector
    const visSec = makeSection('VISIBILITY');
    const visSel = doc.createElement('select');
    visSel.className = 'onboarding-input glass-select archive-select';
    visSel.setAttribute('aria-label', 'Visibility');
    visSel.disabled = readOnly;
    const activeVis = currentVisKey(entry.visibility);
    for (const optDef of ENTRY_VISIBILITIES) {
      const opt = doc.createElement('option');
      opt.value = optDef.key;
      opt.textContent = optDef.label;
      opt.selected = optDef.key === activeVis;
      visSel.appendChild(opt);
    }
    visSel.addEventListener('change', () => {
      emitPatch({ visibility: [visSel.value] });
    });
    visSec.appendChild(visSel);
    root.appendChild(visSec);

    // 5. BACKLINKS section
    const blSec = makeSection('BACKLINKS');
    if (backlinks.length === 0) {
      const none = doc.createElement('div');
      none.className = 'empty-state archive-inspector-muted';
      none.textContent = 'No backlinks yet.';
      blSec.appendChild(none);
    } else {
      const blList = doc.createElement('div');
      blList.className = 'classic-cards-stack archive-inspector-list';
      for (const link of backlinks) {
        const id = typeof link === 'string' ? link : link.id || link.source_id;
        const label = typeof link === 'string' ? link : link.title || link.label || id;
        const btn = doc.createElement('button');
        btn.type = 'button';
        btn.className = 'list-entry-row row-layout archive-inspector-link';
        btn.dataset.targetId = id;
        btn.textContent = label;
        btn.addEventListener('click', () => onNavigate?.(id));
        blList.appendChild(btn);
      }
      blSec.appendChild(blList);
    }
    root.appendChild(blSec);
  }

  render();

  return {
    update({ entry: nextEntry, backlinks: nextBacklinks, mapPins: nextPins, readOnly: nextReadOnly } = {}) {
      if (nextEntry !== undefined) entry = nextEntry ? structuredClone(nextEntry) : null;
      if (nextBacklinks !== undefined) backlinks = [...nextBacklinks];
      if (nextPins !== undefined) mapPins = [...nextPins];
      if (nextReadOnly !== undefined) readOnly = Boolean(nextReadOnly);
      render();
    },
    destroy() {
      root.remove();
    },
  };
}
