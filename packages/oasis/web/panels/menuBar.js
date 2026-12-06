function buildMenus(state, actions) {
  const running = Boolean(state.gameStatus?.running);
  return [
    {
      id: 'file',
      label: 'File',
      items: [
        { label: 'New Base Object...', shortcut: 'Ctrl+N', onSelect: actions.newObject },
        { label: 'Data (Plugins & VFS)...', shortcut: 'Ctrl+O', onSelect: actions.openPlugins },
        { label: 'Save Staged Cell Edits (staging.oesl)', shortcut: 'Ctrl+S', onSelect: actions.saveStagedCell },
        { label: 'Export Pack (.oesl.zip)...', onSelect: actions.exportPack },
        { label: 'Import Pack (.oesl.zip)...', onSelect: actions.importPack },
        { label: 'Validate & Compile Archive (.opak)', shortcut: 'Ctrl+Shift+B', onSelect: actions.compileArchive },
        { type: 'sep' },
        {
          label: 'Reload Oasis',
          disabled: Boolean(state.compileProgress?.active),
          onSelect: actions.reloadOasis,
        },
      ],
    },
    {
      id: 'edit',
      label: 'Edit',
      items: [
        { label: 'Select Mode', shortcut: 'R', checked: state.gizmoMode === 'select', onSelect: () => actions.setGizmoMode('select') },
        { label: 'Move Mode', shortcut: 'E', checked: state.gizmoMode === 'translate', onSelect: () => actions.setGizmoMode('translate') },
        { label: 'Rotate Mode', shortcut: 'W', checked: state.gizmoMode === 'rotate', onSelect: () => actions.setGizmoMode('rotate') },
        { label: 'Scale Mode', shortcut: '2', checked: state.gizmoMode === 'scale', onSelect: () => actions.setGizmoMode('scale') },
        { type: 'sep' },
        { label: 'Snap to Grid', shortcut: 'Q', checked: Boolean(state.snapGrid), onSelect: actions.toggleSnapGrid },
        { label: 'Snap to Angle', checked: Boolean(state.snapAngle), onSelect: actions.toggleSnapAngle },
        { type: 'sep' },
        { label: 'Duplicate Selected Ref', shortcut: 'Ctrl+D', onSelect: actions.duplicateRef },
        { label: 'Drop Selected Ref to Floor', shortcut: 'F', onSelect: actions.dropFloor },
        { label: 'Toggle Disable Selected Ref', shortcut: 'Del', onSelect: actions.toggleDisableRef },
        { type: 'sep' },
        { label: 'Find Form in Object Window', shortcut: 'Ctrl+F', onSelect: actions.findForm },
      ],
    },
    {
      id: 'view',
      label: 'View',
      items: [
        { label: 'Object Window', checked: state.showObjectWindow !== false, onSelect: actions.toggleObjectWindow },
        { label: 'Cell View', checked: state.showCellView !== false, onSelect: actions.toggleCellView },
        { label: 'Viewport HUD', checked: state.showViewportHud !== false, onSelect: actions.toggleViewportHud },
        { type: 'sep' },
        { label: 'Center Camera on Selection', shortcut: 'C', onSelect: actions.centerCamera },
        { label: 'Top-Down Camera', shortcut: 'T', onSelect: actions.topCamera },
        { label: 'Reset Camera', shortcut: '0', onSelect: actions.resetCamera },
        { type: 'sep' },
        {
          label: state.previewMode === 'object' ? 'Return to Active Cell' : 'Isolate Selected Base Mesh',
          onSelect: actions.toggleIsolateMesh,
        },
      ],
    },
    {
      id: 'world',
      label: 'World',
      items: [
        { label: 'Resource Pools (Δmass = 0 mg)...', onSelect: actions.openPools },
        { label: 'Element Table (18 Primitives)...', onSelect: actions.openElements },
        { type: 'sep' },
        { label: 'Active Cell Properties...', onSelect: actions.inspectActiveCell },
        { label: '3D Modeling Pipeline (MCP / Terrain / TRELLIS)...', onSelect: actions.openModelingPipeline },
        { label: 'Weather Profiles', onSelect: () => actions.filterCategory('WeatherProfile') },
        { label: 'Location Grades', onSelect: () => actions.filterCategory('LocationGrade') },
      ],
    },
    {
      id: 'character',
      label: 'Character',
      items: [
        { label: 'Actor Forms', onSelect: () => actions.filterCategory('Actor') },
        { label: 'Monsters (Slimes, Wisps)', onSelect: () => actions.filterCategory('Monster') },
        { label: 'Animation Forms (3D Studio)', onSelect: () => actions.filterCategory('Animation') },
        { label: 'Behavior Packages', onSelect: () => actions.filterCategory('BehaviorPackage') },
        { label: 'Behavior Actions', onSelect: () => actions.filterCategory('BehaviorAction') },
        { label: 'Actor SLM Sidecar (:8082)...', onSelect: actions.openSlmSidecar },
        { label: 'Humanoid Skeleton & Animations...', onSelect: actions.openCharacterRig },
        { label: 'Inspect Embodied Actor (Sebile)...', onSelect: actions.openActorPerceive },
      ],
    },
    {
      id: 'gameplay',
      label: 'Gameplay',
      items: [
        { label: running ? 'Stop Oasis' : 'Launch Oasis', onSelect: actions.toggleGame },
        { label: 'Control Map (controls.yaml)...', onSelect: actions.openControlsMap },
        { label: 'Validate Load Order', onSelect: actions.validateLoadOrder },
      ],
    },
    {
      id: 'shaders',
      label: 'Shaders',
      items: [
        { label: 'Shaders Dock', checked: Boolean(state.shaderDockOpen), onSelect: actions.toggleShaderDock },
        { label: 'A/B Shader Bypass', shortcut: 'Num *', checked: Boolean(state.abBypass), onSelect: actions.toggleBypass },
        { label: 'Spells', onSelect: () => actions.filterCategory('Spell') },
        { label: 'Shader Feature Overrides', onSelect: () => actions.filterCategory('ShaderFeatureOverride') },
      ],
    },
  ];
}

export function renderMenuBar(hostEl, { state, actions, statusText, onLaunchOrStopGame }) {
  const doc = globalThis.document;
  hostEl.replaceChildren();

  const bar = doc.createElement('div');
  bar.className = 'oasis-menubar';
  bar.setAttribute('role', 'menubar');

  const menuLeft = doc.createElement('div');
  menuLeft.className = 'oasis-menu-items';

  const menus = buildMenus(state, actions);
  for (const menu of menus) {
    const isOpen = state.openMenuId === menu.id;
    const anchor = doc.createElement('div');
    anchor.className = isOpen ? 'oasis-menu-anchor is-open' : 'oasis-menu-anchor';

    const hdrBtn = doc.createElement('button');
    hdrBtn.type = 'button';
    hdrBtn.className = isOpen ? 'oasis-menu-btn is-open' : 'oasis-menu-btn';
    hdrBtn.dataset.oasisMenu = menu.id;
    hdrBtn.setAttribute('aria-haspopup', 'menu');
    hdrBtn.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
    hdrBtn.textContent = menu.label;
    hdrBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      actions.setOpenMenu(isOpen ? null : menu.id);
    });
    hdrBtn.addEventListener('mouseenter', () => {
      if (state.openMenuId && state.openMenuId !== menu.id) {
        actions.setOpenMenu(menu.id);
      }
    });
    anchor.appendChild(hdrBtn);

    if (isOpen) {
      const dropdown = doc.createElement('div');
      dropdown.className = 'oasis-menu-dropdown';
      dropdown.setAttribute('role', 'menu');
      dropdown.dataset.menuPanel = menu.id;

      for (const item of menu.items) {
        if (item.type === 'sep') {
          const sep = doc.createElement('div');
          sep.className = 'oasis-menu-sep';
          sep.setAttribute('role', 'separator');
          dropdown.appendChild(sep);
          continue;
        }
        const itemBtn = doc.createElement('button');
        itemBtn.type = 'button';
        itemBtn.className = 'oasis-menu-item';
        itemBtn.setAttribute('role', 'menuitem');
        itemBtn.disabled = Boolean(item.disabled);

        const chk = doc.createElement('span');
        chk.className = 'oasis-menu-check';
        chk.textContent = item.checked ? '✓' : '';

        const lbl = doc.createElement('span');
        lbl.className = 'oasis-menu-label';
        lbl.textContent = item.label;

        const sc = doc.createElement('span');
        sc.className = 'oasis-menu-shortcut';
        sc.textContent = item.shortcut || '';

        itemBtn.append(chk, lbl, sc);
        itemBtn.addEventListener('click', (e) => {
          e.stopPropagation();
          actions.setOpenMenu(null);
          item.onSelect?.();
        });
        dropdown.appendChild(itemBtn);
      }
      anchor.appendChild(dropdown);
    }

    menuLeft.appendChild(anchor);
  }

  const right = doc.createElement('div');
  right.className = 'oasis-menu-right';
  const sub = doc.createElement('span');
  sub.className = 'oasis-subtitle';
  sub.textContent = statusText;

  const running = Boolean(state.gameStatus?.running);
  const launching = Boolean(state.gameStatus?.launching);
  const launchBtn = doc.createElement('button');
  launchBtn.type = 'button';
  launchBtn.disabled = launching;
  launchBtn.className = running ? 'oasis-btn oasis-btn-accent is-active' : 'oasis-btn oasis-btn-accent';
  launchBtn.textContent = launching
    ? 'Launching Oasis…'
    : running
      ? `Stop Oasis${state.gameStatus?.pid ? ` (PID ${state.gameStatus.pid})` : ''}`
      : 'Launch Oasis';
  launchBtn.addEventListener('click', () => onLaunchOrStopGame?.());

  right.append(sub, launchBtn);
  bar.append(menuLeft, right);
  hostEl.appendChild(bar);
}
