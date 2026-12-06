import { formatFormIdHex } from '#oasis/state/oasisStore.js';
import { TREE_GROUPS } from '#oasis/state/formSchemaRegistry.js';
import { isPlaceableRecord } from '#oasis/state/recordTraits.js';

const OBJECT_ITEM_CLASSES = new Set(['Furniture', 'Clutter', 'MineralDeposit', 'Architecture']);

function recordCategory(rec) {
  if (rec.record_type === 'BuildingPiece') return 'Architecture';
  if (rec.record_type === 'Object') return 'Object';
  if (rec.record_type === 'Item') {
    const cls = rec.data?.item_class || '';
    if (!cls || OBJECT_ITEM_CLASSES.has(cls)) return 'Object';
    return cls;
  }
  return rec.record_type;
}

function isRecordActivePlugin(rec) {
  const chain = rec.override_chain || [];
  return chain.some((p) => p && p !== 'core') || !String(rec.editor_id || '').startsWith('core:');
}

export function renderObjectWindow(
  hostEl,
  {
    records = [],
    scripts = [],
    selectedCategory = 'All',
    expandedTreeGroups = ['Actors', 'Items', 'Audio', 'WorldObjects', 'WorldData', 'SpecialEffect', 'Scripts'],
    searchQuery = '',
    activeOnly = false,
    selectedObjectId = null,
    selectedScriptId = null,
    onSelectCategory,
    onToggleTreeGroup,
    onSearch,
    onToggleActiveOnly,
    onSelectObject,
    onInspectObject,
    onSelectScript,
    onInspectScript,
    onSendScriptToProgram,
    onEditAnimation,
    onPlaceInCell,
    onSendToProgram,
    onNewObject,
    onContextMenu,
  }
) {
  const doc = globalThis.document;
  const prevGridScroll = hostEl.querySelector?.('.oasis-obj-grid-wrap')?.scrollTop ?? 0;
  const prevSelectedObjectId = hostEl.dataset?.selectedObjectId || '';
  if (hostEl.dataset) {
    hostEl.dataset.selectedObjectId = selectedObjectId || '';
  }
  hostEl.replaceChildren();

  const expandedSet = new Set(expandedTreeGroups);

  const wrap = doc.createElement('aside');
  wrap.className = 'oasis-object-window';
  wrap.setAttribute('aria-label', 'Object Window');

  const titlebar = doc.createElement('div');
  titlebar.className = 'oasis-window-titlebar';
  const titleSpan = doc.createElement('span');
  const isScriptsMode = selectedCategory === 'Scripts' || String(selectedCategory).startsWith('Script:');
  titleSpan.textContent = isScriptsMode ? 'Scripts Browser' : 'Object Window';
  const countSpan = doc.createElement('span');
  countSpan.className = 'oasis-muted';
  countSpan.textContent = isScriptsMode ? `${scripts.length} scripts` : `${records.length} forms`;
  titlebar.append(titleSpan, countSpan);
  wrap.appendChild(titlebar);

  const filterBar = doc.createElement('div');
  filterBar.className = 'oasis-obj-filter-bar';
  const filterRow = doc.createElement('label');
  filterRow.className = 'oasis-inline-field';
  const filterLbl = doc.createElement('span');
  filterLbl.textContent = 'Filter';
  const search = doc.createElement('input');
  search.type = 'search';
  search.className = 'oasis-shader-search oasis-obj-search';
  search.placeholder = 'Filter EditorID or FormID...';
  search.value = searchQuery;
  search.addEventListener('input', (e) => onSearch?.(e.target.value));
  filterRow.append(filterLbl, search);

  const activeChkLbl = doc.createElement('label');
  activeChkLbl.className = 'oasis-check-field';
  const activeChk = doc.createElement('input');
  activeChk.type = 'checkbox';
  activeChk.checked = Boolean(activeOnly);
  activeChk.addEventListener('change', () => onToggleActiveOnly?.(activeChk.checked));
  const activeTxt = doc.createElement('span');
  activeTxt.textContent = 'Show only active (*) forms';
  activeChkLbl.append(activeChk, activeTxt);

  const newBtn = doc.createElement('button');
  newBtn.type = 'button';
  newBtn.className = 'oasis-btn-xs oasis-btn-accent';
  newBtn.dataset.ckAction = 'new-object';
  newBtn.textContent = '+ New';
  newBtn.addEventListener('click', () => onNewObject?.(selectedCategory));

  filterBar.append(filterRow, activeChkLbl, newBtn);
  wrap.appendChild(filterBar);

  const split = doc.createElement('div');
  split.className = 'oasis-obj-split';

  // Left: Oasis Builder Category Tree (separate twisty button + category label button)
  const tree = doc.createElement('div');
  tree.className = 'oasis-obj-tree';
  tree.setAttribute('role', 'tree');

  for (const grp of TREE_GROUPS) {
    const isOpen = expandedSet.has(grp.id);
    const grpEl = doc.createElement('div');
    grpEl.className = 'oasis-tree-group';

    const grpRow = doc.createElement('div');
    grpRow.className = selectedCategory === grp.id ? 'oasis-tree-group-row is-active' : 'oasis-tree-group-row';

    const twistyBtn = doc.createElement('button');
    twistyBtn.type = 'button';
    twistyBtn.className = 'oasis-tree-twisty';
    twistyBtn.dataset.treeToggle = grp.id;
    twistyBtn.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
    twistyBtn.setAttribute('aria-label', `${isOpen ? 'Collapse' : 'Expand'} ${grp.label}`);
    twistyBtn.textContent = isOpen ? '[-]' : '[+]';
    twistyBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      onToggleTreeGroup?.(grp.id);
    });

    const grpBtn = doc.createElement('button');
    grpBtn.type = 'button';
    grpBtn.className = selectedCategory === grp.id ? 'oasis-tree-node is-group is-active' : 'oasis-tree-node is-group';
    grpBtn.dataset.oasisCategory = grp.id;
    grpBtn.textContent = grp.label;
    grpBtn.addEventListener('click', () => onSelectCategory?.(grp.id));
    grpBtn.addEventListener('dblclick', () => onToggleTreeGroup?.(grp.id));
    grpBtn.addEventListener('contextmenu', (e) => {
      e.preventDefault();
      e.stopPropagation();
      onSelectCategory?.(grp.id);
      onContextMenu?.({
        x: e.clientX || 100,
        y: e.clientY || 100,
        editorId: null,
        recordType: null,
        category: grp.id,
      });
    });

    grpRow.append(twistyBtn, grpBtn);
    grpEl.appendChild(grpRow);

    if (isOpen) {
      const childList = doc.createElement('div');
      childList.className = 'oasis-tree-children';
      for (const child of grp.children) {
        const cBtn = doc.createElement('button');
        cBtn.type = 'button';
        cBtn.className = selectedCategory === child ? 'oasis-tree-node is-leaf is-active' : 'oasis-tree-node is-leaf';
        cBtn.dataset.oasisCategory = child;
        cBtn.textContent = child;
        cBtn.addEventListener('click', () => onSelectCategory?.(child));
        cBtn.addEventListener('contextmenu', (e) => {
          e.preventDefault();
          e.stopPropagation();
          onSelectCategory?.(child);
          onContextMenu?.({
            x: e.clientX || 100,
            y: e.clientY || 100,
            editorId: null,
            recordType: null,
            category: child,
          });
        });
        childList.appendChild(cBtn);
      }
      grpEl.appendChild(childList);
    }
    tree.appendChild(grpEl);
  }

  const allBtn = doc.createElement('button');
  allBtn.type = 'button';
  allBtn.className = selectedCategory === 'All' ? 'oasis-tree-node is-group is-active' : 'oasis-tree-node is-group';
  allBtn.dataset.oasisCategory = 'All';
  allBtn.textContent = '*All';
  allBtn.addEventListener('click', () => onSelectCategory?.('All'));
  tree.appendChild(allBtn);

  // Right: Editor ID Striped Grid
  const gridWrap = doc.createElement('div');
  gridWrap.className = 'oasis-obj-grid-wrap';
  const table = doc.createElement('table');
  table.className = 'oasis-grid-table';
  const thead = doc.createElement('thead');
  const hrow = doc.createElement('tr');
  const cols = isScriptsMode ? ['Script ID', 'Attaches To', 'Events', 'Source', 'Actions'] : ['Editor ID', 'Form ID', 'Type', 'Actions'];
  for (const col of cols) {
    const th = doc.createElement('th');
    th.textContent = col;
    hrow.appendChild(th);
  }
  thead.appendChild(hrow);
  table.appendChild(thead);

  const tbody = doc.createElement('tbody');
  const q = String(searchQuery || '').trim().toLowerCase();
  const groupMatch = TREE_GROUPS.find((g) => g.id === selectedCategory);

  let selectedObjRowEl = null;
  if (isScriptsMode) {
    const targetFilter = String(selectedCategory).startsWith('Script:')
      ? String(selectedCategory).slice('Script:'.length)
      : null;
    for (const sc of scripts) {
      const hdr = sc.header || {};
      const attaches = hdr.attaches_to || [];
      if (targetFilter && !attaches.includes(targetFilter)) continue;
      if (activeOnly && sc.plugin_id === 'core') continue;
      const hay = `${hdr.id || ''} ${hdr.display_name || ''} ${attaches.join(' ')} ${sc.rel_path || ''}`.toLowerCase();
      if (q && !hay.includes(q)) continue;

      const scId = hdr.id || '';
      const tr = doc.createElement('tr');
      tr.className = selectedScriptId === scId ? 'oasis-object-item oasis-script-item is-selected' : 'oasis-object-item oasis-script-item';
      tr.dataset.scriptId = scId;
      tr.addEventListener('click', () => onSelectScript?.(sc));
      tr.addEventListener('dblclick', () => onInspectScript?.(sc));
      const idTd = doc.createElement('td');
      idTd.className = 'oasis-mono';
      idTd.textContent = scId;
      if (hdr.display_name) idTd.title = hdr.display_name;
      const attTd = doc.createElement('td');
      attTd.textContent = attaches.join(', ');
      const evTd = doc.createElement('td');
      evTd.className = 'oasis-mono';
      evTd.textContent = (hdr.events || []).join(', ');
      const srcTd = doc.createElement('td');
      srcTd.className = 'oasis-mono';
      srcTd.textContent = `${sc.plugin_id || ''}/${sc.rel_path || ''}`;
      const actTd = doc.createElement('td');
      const actWrap = doc.createElement('div');
      actWrap.className = 'oasis-row-actions';
      const openBtn = doc.createElement('button');
      openBtn.type = 'button';
      openBtn.className = 'oasis-btn-xs';
      openBtn.dataset.ckAction = 'open-script';
      openBtn.textContent = 'Open';
      openBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        onInspectScript?.(sc);
      });
      const progBtn = doc.createElement('button');
      progBtn.type = 'button';
      progBtn.className = 'oasis-btn-xs';
      progBtn.dataset.ckAction = 'send-script-to-program';
      progBtn.textContent = '→ Program';
      progBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        onSendScriptToProgram?.(sc);
      });
      actWrap.append(openBtn, progBtn);
      actTd.appendChild(actWrap);
      tr.append(idTd, attTd, evTd, srcTd, actTd);
      tbody.appendChild(tr);
    }
  } else {
  for (const rec of records) {
    const cat = recordCategory(rec);
    if (selectedCategory !== 'All') {
      if (groupMatch) {
        if (!groupMatch.children.includes(cat)) continue;
      } else if (cat !== selectedCategory) {
        continue;
      }
    }
    if (activeOnly && !isRecordActivePlugin(rec)) continue;
    const hay = `${rec.editor_id} ${rec.form_id} ${cat}`.toLowerCase();
    if (q && !hay.includes(q)) continue;

    const tr = doc.createElement('tr');
    const isSelObj = selectedObjectId === rec.editor_id;
    tr.className = isSelObj ? 'oasis-object-item is-selected' : 'oasis-object-item';
    if (isSelObj) selectedObjRowEl = tr;
    tr.dataset.editorId = rec.editor_id;
    const placeable = isPlaceableRecord(rec);
    if (placeable) {
      tr.draggable = true;
      tr.title = 'Drag into 3D Preview to place, right-click for New / Copy / Delete, or double-click to inspect';
      tr.addEventListener('dragstart', (e) => {
        e.dataTransfer?.setData('text/oasis-editor-id', rec.editor_id);
        if (e.dataTransfer) e.dataTransfer.effectAllowed = 'copy';
      });
    } else {
      tr.title = 'Right-click for New / Copy / Delete, or double-click to open Base Form Inspector';
    }
    tr.addEventListener('click', () => onSelectObject?.(rec));
    tr.addEventListener('dblclick', () => onInspectObject?.(rec));
    tr.addEventListener('contextmenu', (e) => {
      e.preventDefault();
      e.stopPropagation();
      onSelectObject?.(rec);
      onContextMenu?.({
        x: e.clientX || 120,
        y: e.clientY || 120,
        editorId: rec.editor_id,
        recordType: rec.record_type,
        category: cat,
      });
    });

    const tdId = doc.createElement('td');
    const nameBtn = doc.createElement('button');
    nameBtn.type = 'button';
    nameBtn.className = 'oasis-object-link';
    nameBtn.textContent = rec.editor_id;
    tdId.appendChild(nameBtn);

    const tdForm = doc.createElement('td');
    tdForm.className = 'oasis-mono';
    tdForm.textContent = formatFormIdHex(rec.form_id);

    const tdType = doc.createElement('td');
    tdType.textContent = cat;

    const tdAct = doc.createElement('td');
    const actWrap = doc.createElement('div');
    actWrap.className = 'oasis-object-actions';
    const inspBtn = doc.createElement('button');
    inspBtn.type = 'button';
    inspBtn.className = 'oasis-btn-xs';
    inspBtn.textContent = 'Inspect';
    inspBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      onInspectObject?.(rec);
    });
    actWrap.appendChild(inspBtn);

    if (rec.record_type === 'Animation') {
      const editAnimBtn = doc.createElement('button');
      editAnimBtn.type = 'button';
      editAnimBtn.className = 'oasis-btn-xs oasis-btn-accent';
      editAnimBtn.dataset.ckAction = 'edit-animation-3d';
      editAnimBtn.textContent = '3D Studio';
      editAnimBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        onEditAnimation?.(rec);
      });
      actWrap.appendChild(editAnimBtn);
    }

    if (placeable) {
      const placeBtn = doc.createElement('button');
      placeBtn.type = 'button';
      placeBtn.className = 'oasis-btn-xs';
      placeBtn.textContent = '+ Place';
      placeBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        onPlaceInCell?.(rec);
      });
      actWrap.appendChild(placeBtn);
    }

    const progBtn = doc.createElement('button');
    progBtn.type = 'button';
    progBtn.className = 'oasis-btn-xs';
    progBtn.dataset.ckAction = 'send-row-to-program';
    progBtn.title = 'Send Form to Sanctuary Program';
    progBtn.textContent = '→ Program';
    progBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      onSendToProgram?.(rec);
    });
    actWrap.appendChild(progBtn);
    tdAct.appendChild(actWrap);

    tr.append(tdId, tdForm, tdType, tdAct);
    tbody.appendChild(tr);
  }
  }

  table.appendChild(tbody);
  gridWrap.appendChild(table);
  gridWrap.addEventListener('contextmenu', (e) => {
    e.preventDefault();
    onContextMenu?.({
      x: e.clientX || 140,
      y: e.clientY || 140,
      editorId: null,
      recordType: null,
      category: selectedCategory,
    });
  });
  split.append(tree, gridWrap);
  wrap.appendChild(split);
  hostEl.appendChild(wrap);
  gridWrap.scrollTop = prevGridScroll;
  if (selectedObjRowEl && selectedObjectId && selectedObjectId !== prevSelectedObjectId) {
    selectedObjRowEl.scrollIntoView?.({ block: 'nearest' });
  }
}
