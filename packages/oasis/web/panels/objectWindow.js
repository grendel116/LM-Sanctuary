import { formatFormIdHex, stripPluginPrefix } from '#oasis/state/oasisStore.js';
import { TREE_GROUPS } from '#oasis/state/formSchemaRegistry.js';
import { isPlaceableRecord } from '#oasis/state/recordTraits.js';

const SVG_NS = 'http://www.w3.org/2000/svg';
const OBJECT_ITEM_CLASSES = new Set(['Furniture', 'Clutter', 'MineralDeposit']);

function makeSvgIcon(doc, pathD) {
  const create = (tag) => (doc.createElementNS ? doc.createElementNS(SVG_NS, tag) : doc.createElement(tag));
  const svg = create('svg');
  svg.setAttribute('viewBox', '0 0 14 14');
  svg.setAttribute('width', '12');
  svg.setAttribute('height', '12');
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '1.6');
  svg.setAttribute('aria-hidden', 'true');
  const p = create('path');
  p.setAttribute('d', pathD);
  p.setAttribute('stroke-linecap', 'round');
  p.setAttribute('stroke-linejoin', 'round');
  svg.appendChild(p);
  return svg;
}

function makeRowIconBtn(doc, { title, pathD, action, accent = false, onClick }) {
  const b = doc.createElement('button');
  b.type = 'button';
  b.className = accent ? 'oasis-btn-icon-xs oasis-btn-accent' : 'oasis-btn-icon-xs';
  if (action) b.dataset.ckAction = action;
  b.title = title;
  b.setAttribute('aria-label', title);
  b.appendChild(makeSvgIcon(doc, pathD));
  b.addEventListener('click', onClick);
  return b;
}

function recordCategory(rec) {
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
    selectedCategory = 'All',
    expandedTreeGroups = ['Actors', 'Items', 'Audio', 'Objects', 'World', 'Effects'],
    expandedCategories,
    searchQuery = '',
    activeOnly = false,
    selectedObjectId = null,
    onSelectCategory,
    onToggleTreeGroup,
    onToggleCategory,
    onSearch,
    onSelectObject,
    onInspectObject,
    onIsolateObject,
    onEditAnimation,
    onPlaceInCell,
    onSendToProgram,
    onNewObject,
    onContextMenu,
    onBeginDragObject,
    onEndDragObject,
  }
) {
  const doc = globalThis.document;
  const groupsKey = Array.isArray(expandedTreeGroups) ? expandedTreeGroups.join('|') : '';
  const catsKey = Array.isArray(expandedCategories) ? expandedCategories.join('|') : String(expandedCategories ?? '');
  const prevKey = hostEl._objRenderKey;
  if (
    prevKey &&
    prevKey.records === records &&
    prevKey.selectedCategory === selectedCategory &&
    prevKey.groupsKey === groupsKey &&
    prevKey.catsKey === catsKey &&
    prevKey.searchQuery === searchQuery &&
    prevKey.activeOnly === activeOnly &&
    hostEl.querySelector?.('.oasis-obj-tree')
  ) {
    if (hostEl.dataset) {
      hostEl.dataset.selectedObjectId = selectedObjectId || '';
    }
    for (const el of hostEl.querySelectorAll('[data-editor-id]')) {
      el.classList.toggle('is-selected', el.dataset.editorId === selectedObjectId);
    }
    return;
  }
  hostEl._objRenderKey = { records, selectedCategory, groupsKey, catsKey, searchQuery, activeOnly };

  const prevTreeScroll = hostEl.querySelector?.('.oasis-obj-tree')?.scrollTop ?? 0;
  const prevSelectedObjectId = hostEl.dataset?.selectedObjectId || '';
  if (hostEl.dataset) {
    hostEl.dataset.selectedObjectId = selectedObjectId || '';
  }
  hostEl.replaceChildren();

  const expandedGroupSet = new Set(expandedTreeGroups);
  const expandedCatSet = new Set(
    expandedCategories !== undefined
      ? expandedCategories
      : selectedCategory && selectedCategory !== 'All'
        ? [selectedCategory]
        : []
  );

  const wrap = doc.createElement('aside');
  wrap.className = 'oasis-object-window';
  wrap.setAttribute('aria-label', 'Object Window');

  const titlebar = doc.createElement('div');
  titlebar.className = 'oasis-window-titlebar';
  const titleSpan = doc.createElement('span');
  titleSpan.textContent = 'Object Window';
  const countSpan = doc.createElement('span');
  countSpan.className = 'oasis-muted';
  countSpan.textContent = `${records.length} forms`;
  titlebar.append(titleSpan, countSpan);
  wrap.appendChild(titlebar);

  const filterBar = doc.createElement('div');
  filterBar.className = 'oasis-obj-filter-bar';

  const search = doc.createElement('input');
  search.type = 'search';
  search.className = 'oasis-shader-search oasis-obj-search';
  search.placeholder = 'Filter EditorID or FormID...';
  search.value = searchQuery;
  search.addEventListener('input', (e) => onSearch?.(e.target.value));

  const newBtn = makeRowIconBtn(doc, {
    title: 'New Base Object',
    pathD: 'M7 2.5v9M2.5 7h9',
    action: 'new-object',
    accent: true,
    onClick: () => onNewObject?.(selectedCategory),
  });

  filterBar.append(search, newBtn);
  wrap.appendChild(filterBar);

  const q = String(searchQuery || '').trim().toLowerCase();
  const byCategory = new Map();
  for (const rec of records) {
    if (activeOnly && !isRecordActivePlugin(rec)) continue;
    const cat = recordCategory(rec);
    const localId = stripPluginPrefix(rec.editor_id);
    const hay = `${localId} ${rec.editor_id} ${formatFormIdHex(rec.form_id)} ${rec.form_id} ${cat}`.toLowerCase();
    if (q && !hay.includes(q)) continue;
    let bucket = byCategory.get(cat);
    if (!bucket) {
      bucket = [];
      byCategory.set(cat, bucket);
    }
    bucket.push(rec);
  }

  const tree = doc.createElement('div');
  tree.className = 'oasis-obj-tree';
  tree.setAttribute('role', 'tree');

  let selectedObjRowEl = null;

  for (const grp of TREE_GROUPS) {
    const grpCount = grp.children.reduce((sum, cat) => sum + (byCategory.get(cat)?.length || 0), 0);
    if (q && grpCount === 0) continue;
    const isGroupOpen = q ? grpCount > 0 : expandedGroupSet.has(grp.id);

    const grpEl = doc.createElement('div');
    grpEl.className = 'oasis-tree-group';

    const grpRow = doc.createElement('div');
    grpRow.className = selectedCategory === grp.id ? 'oasis-tree-group-row is-active' : 'oasis-tree-group-row';

    const twistyBtn = doc.createElement('button');
    twistyBtn.type = 'button';
    twistyBtn.className = 'oasis-tree-twisty';
    twistyBtn.dataset.treeToggle = grp.id;
    twistyBtn.setAttribute('aria-expanded', isGroupOpen ? 'true' : 'false');
    twistyBtn.setAttribute('aria-label', `${isGroupOpen ? 'Collapse' : 'Expand'} ${grp.label}`);
    twistyBtn.textContent = isGroupOpen ? '[-]' : '[+]';
    twistyBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      onToggleTreeGroup?.(grp.id);
    });

    const grpBtn = doc.createElement('button');
    grpBtn.type = 'button';
    grpBtn.className = selectedCategory === grp.id ? 'oasis-tree-node is-group is-active' : 'oasis-tree-node is-group';
    grpBtn.dataset.oasisCategory = grp.id;
    grpBtn.textContent = grp.label;
    grpBtn.addEventListener('click', () => (onSelectCategory ? onSelectCategory(grp.id) : onToggleTreeGroup?.(grp.id)));
    grpBtn.addEventListener('contextmenu', (e) => {
      e.preventDefault();
      e.stopPropagation();
      onContextMenu?.({
        x: e.clientX || 100,
        y: e.clientY || 100,
        editorId: null,
        recordType: null,
        category: grp.id,
      });
    });

    const grpBadge = doc.createElement('span');
    grpBadge.className = 'oasis-tree-cat-count oasis-muted';
    grpBadge.textContent = String(grpCount);

    grpRow.append(twistyBtn, grpBtn, grpBadge);
    grpEl.appendChild(grpRow);

    if (isGroupOpen) {
      const childList = doc.createElement('div');
      childList.className = 'oasis-tree-children';

      for (const child of grp.children) {
        const catRecords = byCategory.get(child) || [];
        if (q && catRecords.length === 0) continue;
        const isCatOpen = q ? catRecords.length > 0 : expandedCatSet.has(child);

        const catBlock = doc.createElement('div');
        catBlock.className = 'oasis-tree-cat';

        const catRow = doc.createElement('div');
        catRow.className = selectedCategory === child ? 'oasis-tree-group-row is-active' : 'oasis-tree-group-row';

        const catTwisty = doc.createElement('button');
        catTwisty.type = 'button';
        catTwisty.className = 'oasis-tree-twisty';
        catTwisty.dataset.treeToggle = child;
        catTwisty.setAttribute('aria-expanded', isCatOpen ? 'true' : 'false');
        catTwisty.setAttribute('aria-label', `${isCatOpen ? 'Collapse' : 'Expand'} ${child}`);
        catTwisty.textContent = isCatOpen ? '[-]' : '[+]';
        catTwisty.addEventListener('click', (e) => {
          e.stopPropagation();
          onToggleCategory?.(child);
        });

        const cBtn = doc.createElement('button');
        cBtn.type = 'button';
        cBtn.className = selectedCategory === child ? 'oasis-tree-node is-leaf is-active' : 'oasis-tree-node is-leaf';
        cBtn.dataset.oasisCategory = child;
        cBtn.textContent = child;
        cBtn.addEventListener('click', () => (onToggleCategory ? onToggleCategory(child) : onSelectCategory?.(child)));
        cBtn.addEventListener('contextmenu', (e) => {
          e.preventDefault();
          e.stopPropagation();
          onContextMenu?.({
            x: e.clientX || 100,
            y: e.clientY || 100,
            editorId: null,
            recordType: null,
            category: child,
          });
        });

        const catCount = doc.createElement('span');
        catCount.className = 'oasis-tree-cat-count oasis-muted';
        catCount.textContent = String(catRecords.length);

        catRow.append(catTwisty, cBtn, catCount);
        catBlock.appendChild(catRow);

        if (isCatOpen) {
          const formList = doc.createElement('div');
          formList.className = 'oasis-tree-form-list';

          for (const rec of catRecords) {
            const row = doc.createElement('div');
            const isSelObj = selectedObjectId === rec.editor_id;
            row.className = isSelObj ? 'oasis-object-item oasis-tree-form-row is-selected' : 'oasis-object-item oasis-tree-form-row';
            if (isSelObj) selectedObjRowEl = row;
            row.dataset.editorId = rec.editor_id;

            const placeable = isPlaceableRecord(rec);
            if (placeable) {
              row.draggable = true;
              row.title = 'Drag into 3D Preview to place, right-click for actions, or double-click to inspect';
              row.addEventListener('dragstart', (e) => {
                e.dataTransfer?.setData('text/oasis-editor-id', rec.editor_id);
                e.dataTransfer?.setData('text/plain', rec.editor_id);
                if (e.dataTransfer) e.dataTransfer.effectAllowed = 'copy';
                onBeginDragObject?.(rec);
              });
              row.addEventListener('dragend', () => {
                onEndDragObject?.(rec);
              });
            } else {
              row.title = 'Right-click for actions, or double-click to open Base Form Inspector';
            }
            row.addEventListener('click', () => onSelectObject?.(rec));
            row.addEventListener('dblclick', () => onInspectObject?.(rec));
            row.addEventListener('contextmenu', (e) => {
              e.preventDefault();
              e.stopPropagation();
              onSelectObject?.(rec);
              onContextMenu?.({
                x: e.clientX || 120,
                y: e.clientY || 120,
                editorId: rec.editor_id,
                recordType: rec.record_type,
                category: child,
              });
            });

            const main = doc.createElement('div');
            main.className = 'oasis-tree-form-main';
            main.title = `${rec.editor_id} · ${formatFormIdHex(rec.form_id)}`;
            const nameSpan = doc.createElement('span');
            nameSpan.className = 'oasis-object-link';
            nameSpan.textContent = stripPluginPrefix(rec.editor_id);
            main.appendChild(nameSpan);

            const actWrap = doc.createElement('div');
            actWrap.className = 'oasis-object-actions';

            if (rec.record_type === 'Animation') {
              actWrap.appendChild(
                makeRowIconBtn(doc, {
                  title: 'Open in 3D Studio',
                  pathD: 'M4 3l7.5 4L4 11V3z',
                  action: 'edit-animation-3d',
                  accent: true,
                  onClick: (e) => {
                    e.stopPropagation();
                    onEditAnimation?.(rec);
                  },
                })
              );
            } else if (
              rec.record_type === 'Actor' ||
              rec.record_type === 'Item' ||
              rec.record_type === 'Object' ||
              rec.record_type === 'Prefab' ||
              rec.record_type === 'Monster' ||
              rec.record_type === 'Light'
            ) {
              actWrap.appendChild(
                makeRowIconBtn(doc, {
                  title: 'Open in 3D Preview',
                  pathD: 'M1.8 7s2.2-3.5 5.2-3.5S12.2 7 12.2 7 10 10.5 7 10.5 1.8 7 1.8 7zM7 5.2a1.8 1.8 0 1 0 0 3.6 1.8 1.8 0 0 0 0-3.6z',
                  action: 'isolate-row-3d',
                  accent: rec.record_type === 'Actor',
                  onClick: (e) => {
                    e.stopPropagation();
                    onIsolateObject?.(rec);
                  },
                })
              );
            }

            if (placeable) {
              actWrap.appendChild(
                makeRowIconBtn(doc, {
                  title: 'Place in Active Cell',
                  pathD: 'M7 2.5v9M2.5 7h9',
                  action: 'place-row-in-cell',
                  onClick: (e) => {
                    e.stopPropagation();
                    onPlaceInCell?.(rec);
                  },
                })
              );
            }

            actWrap.appendChild(
              makeRowIconBtn(doc, {
                title: 'Send Form to Sanctuary Program',
                pathD: 'M2.5 7h8.5M7.5 3.5L11 7l-3.5 3.5',
                action: 'send-row-to-program',
                onClick: (e) => {
                  e.stopPropagation();
                  onSendToProgram?.(rec);
                },
              })
            );

            row.append(main, actWrap);
            formList.appendChild(row);
          }

          catBlock.appendChild(formList);
        }

        childList.appendChild(catBlock);
      }

      grpEl.appendChild(childList);
    }

    tree.appendChild(grpEl);
  }

  tree.addEventListener('contextmenu', (e) => {
    if (e.target !== tree) return;
    e.preventDefault();
    onContextMenu?.({
      x: e.clientX || 140,
      y: e.clientY || 140,
      editorId: null,
      recordType: null,
      category: selectedCategory,
    });
  });

  wrap.appendChild(tree);
  hostEl.appendChild(wrap);
  tree.scrollTop = prevTreeScroll;
  if (selectedObjRowEl && selectedObjectId && selectedObjectId !== prevSelectedObjectId) {
    selectedObjRowEl.scrollIntoView?.({ block: 'nearest' });
  }
}
