import test from 'node:test';
import assert from 'node:assert/strict';

import { installMockDom } from '#mocks/mockDom.js';
import { syncCkModalDialog } from '#oasis/panels/ckModalDialogs.js';
import { renderObjectWindow } from '#oasis/panels/objectWindow.js';
import { mountOasisScreen } from '#oasis/app/oasis.js';
import { oasisStore, resetOasisStoreForTests } from '#oasis/state/oasisStore.js';

function findButton(root, text) {
  for (const b of root.querySelectorAll('button')) {
    if (b.textContent === text) return b;
  }
  return null;
}

const monsterRec = {
  editor_id: 'core:monster_pool_slime',
  form_id: 12345,
  record_type: 'Monster',
  data: { mesh_path: 'meshes/monsters/pool_slime.glb' },
};

test('Monster forms get Place / Isolate buttons in Object Window and Form Inspector', () => {
  const dom = installMockDom();

  // Object Window row: draggable + "+ Place" button
  const objHost = dom.document.createElement('div');
  dom.document.body.appendChild(objHost);
  renderObjectWindow(objHost, {
    records: [monsterRec],
    selectedCategory: 'Monster',
    onPlaceInCell: () => {},
    onContextMenu: () => {},
  });
  assert.ok(objHost.querySelector('[data-ck-action="place-row-in-cell"]'), 'Monster row should expose Place icon button');

  // Form Inspector: Isolate Mesh in 3D + Place in Active Cell
  const dialog = dom.document.createElement('dialog');
  dom.document.body.appendChild(dialog);
  syncCkModalDialog(dialog, {
    state: {
      activeModal: 'form_inspector',
      inspectedFormId: monsterRec.editor_id,
      catalog: { records: [monsterRec] },
    },
    onIsolateMesh: () => {},
    onPlaceInCell: () => {},
    onSendToProgram: () => {},
  });
  assert.ok(findButton(dialog, 'Open in 3D Preview'), 'Inspector should show Open in 3D Preview button for Monster');
  assert.ok(findButton(dialog, '+ Place in Cell'), 'Inspector should show Place button for Monster');
});

test('Context menu offers Isolate / Place for Monster forms', () => {
  const dom = installMockDom();
  resetOasisStoreForTests();
  const host = dom.document.createElement('div');
  dom.document.body.appendChild(host);
  const handle = mountOasisScreen(host, { skipInitialFetch: true });
  try {
    oasisStore.set({
      status: 'ready',
      records: [monsterRec],
      catalog: { records: [monsterRec] },
      contextMenu: { x: 10, y: 10, editorId: monsterRec.editor_id, recordType: 'Monster' },
    });
    const pool = host.parentElement || doc.body;
    assert.ok(findButton(pool, 'Open in 3D Preview'), 'context menu should offer Open in 3D Preview for Monster');
    assert.ok(findButton(pool, '+ Place in Active Cell'), 'context menu should offer Place for Monster');
  } finally {
    handle.destroy();
  }
});
