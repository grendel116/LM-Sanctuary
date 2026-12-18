import { applyRootProgramTheme } from '#shell/constants/theme.js';
import { bumpProgramAvatarVersion, connectionStore } from '#sanctuary/state/connection.js';
import { sessionStore } from '#sanctuary/state/sessionModel.js';
import {
  createProgramFromDescription,
  fetchProgramTheme,
  importTavernCard,
  renameProgram,
  selectProgram,
  updateProgramPalette,
} from '#sanctuary/queries/sanctuary.js';
import { createArchiveEntryModal } from '#shell/components/ArchiveModal.js';
import { invalidateArchiveClientCache } from '#shell/queries/archiveClient.js';
import {
  createClassicModalDialog,
  showAlert,
} from '#shell/components/SanctuaryDialog.js';

const PALETTE_SVG = `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="var(--primary-accent)" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 22C17.5228 22 22 17.5228 22 12C22 6.47715 17.5228 2 12 2C6.47715 2 2 6.47715 2 12C2 14.7255 3.09032 17.1962 4.85857 19C5.34776 19.4929 6.09675 19.3881 6.55163 18.88C7.11822 18.2467 7.90993 17.8462 8.79374 17.8462C10.5645 17.8462 12 19.2816 12 21.0524C12 21.5794 12 22 12 22Z"/><circle cx="7.5" cy="10.5" r="1.2" fill="currentColor"/><circle cx="11.5" cy="7.5" r="1.2" fill="currentColor"/><circle cx="16.5" cy="9.5" r="1.2" fill="currentColor"/><circle cx="15.5" cy="14.5" r="1.2" fill="currentColor"/></svg>`;
const CREATE_SVG = `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="var(--primary-accent)" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M16 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"></path><circle cx="8.5" cy="7" r="4"></circle><line x1="20" y1="8" x2="20" y2="14"></line><line x1="23" y1="11" x2="17" y2="11"></line></svg>`;

const PALETTE_PRESETS = [
  { name: 'Amethyst', hex: '#a855f7' },
  { name: 'Moonlit', hex: '#9370db' },
  { name: 'Rose Pink', hex: '#f43f5e' },
  { name: 'Emerald', hex: '#10b981' },
  { name: 'Amber', hex: '#f97316' },
  { name: 'Crimson', hex: '#ef4444' },
  { name: 'Yellow', hex: '#eab308' },
  { name: 'Pure White', hex: '#ffffff' },
];

/**
 * Unified Program Card modal backed by /api/archive/entries/archive:program_card:<id>.
 */
export function openProgramCardModal({
  programId,
  onSaved,
  onDeleted,
} = {}) {
  let currentProgramId = programId;
  return createArchiveEntryModal({
    entryId: `archive:program_card:${programId}`,
    kind: 'program_card',
    initialTab: 'page',
    titleInputId: 'comp-name',
    onRenameTitle: async (newName) => {
      const ren = await renameProgram(currentProgramId, newName);
      if (ren?.new_id) currentProgramId = ren.new_id;
      invalidateArchiveClientCache();
      return `archive:program_card:${currentProgramId}`;
    },
    onSaved: (savedEntry) => {
      invalidateArchiveClientCache();
      void onSaved?.({
        program_id: currentProgramId,
        character_name: savedEntry?.title || currentProgramId,
      });
    },
    onDeleted: (deletedId) => {
      invalidateArchiveClientCache();
      void onDeleted?.(deletedId || currentProgramId);
    },
  });
}

/**
 * Classic Customize Program Theme modal with 8 preset swatches & hex color picker.
 */
export function openPaletteModal({
  programId,
  programName = programId,
  activeUser = '',
  activeProgramId = '',
  onUpdated,
} = {}) {
  const doc = globalThis.document;
  const modal = createClassicModalDialog({
    id: 'program-palette-dialog',
    maxWidth: '420px',
    onClose: () => modal.dialog.remove(),
  });

  const heading = doc.createElement('h3');
  heading.id = modal.titleId;
  heading.className = 'classic-modal-title';
  heading.innerHTML = `${PALETTE_SVG}<span>Customize Program Theme</span>`;

  const desc = doc.createElement('p');
  desc.className = 'classic-modal-desc';
  desc.textContent = `Select a preset color theme or custom hex color for ${programName}.`;

  const presetSection = doc.createElement('div');
  presetSection.className = 'palette-modal-section';

  const presetLbl = doc.createElement('label');
  presetLbl.className = 'palette-section-label';
  presetLbl.textContent = 'Preset Themes';

  const presetGrid = doc.createElement('div');
  presetGrid.className = 'classic-palette-grid';
  presetSection.append(presetLbl, presetGrid);

  const colorPicker = doc.createElement('input');
  colorPicker.type = 'color';
  colorPicker.id = 'custom-palette-color-picker';
  colorPicker.className = 'classic-color-picker';
  colorPicker.setAttribute('aria-label', 'Pick custom theme color');
  colorPicker.value = '#9370db';

  const hexInput = doc.createElement('input');
  hexInput.type = 'text';
  hexInput.id = 'custom-palette-color-text';
  hexInput.className = 'onboarding-input';
  hexInput.style.textTransform = 'uppercase';
  hexInput.maxLength = 7;
  hexInput.placeholder = '#9370DB';
  hexInput.value = '#9370DB';

  const applyBtn = doc.createElement('button');
  applyBtn.type = 'button';
  applyBtn.className = 'edit-btn edit-save-btn palette-apply-btn';
  applyBtn.textContent = 'Apply Theme';

  const presetButtons = [];
  const selectColor = (hex) => {
    const clean = hex.startsWith('#') ? hex : `#${hex}`;
    colorPicker.value = clean;
    hexInput.value = clean.toUpperCase();
    modal.dialog.style.setProperty('--palette-preview-accent', clean);
    for (const { btn, hex: pHex } of presetButtons) {
      btn.classList.toggle('is-selected', pHex.toLowerCase() === clean.toLowerCase());
    }
  };

  for (const preset of PALETTE_PRESETS) {
    const btn = doc.createElement('button');
    btn.type = 'button';
    btn.className = 'classic-swatch-btn';
    btn.style.setProperty('--swatch-color', preset.hex);
    const dot = doc.createElement('span');
    dot.className = 'classic-swatch-dot';
    dot.style.backgroundColor = preset.hex;
    const lbl = doc.createElement('span');
    lbl.className = 'classic-swatch-label';
    lbl.textContent = preset.name;
    btn.append(dot, lbl);
    btn.addEventListener('click', () => selectColor(preset.hex));
    presetGrid.appendChild(btn);
    presetButtons.push({ btn, hex: preset.hex });
  }

  colorPicker.addEventListener('input', () => selectColor(colorPicker.value));
  hexInput.addEventListener('input', () => {
    let hex = hexInput.value.trim();
    if (hex && !hex.startsWith('#')) hex = `#${hex}`;
    if (/^#[0-9a-fA-F]{6}$/.test(hex)) {
      colorPicker.value = hex;
      modal.dialog.style.setProperty('--palette-preview-accent', hex);
      for (const { btn, hex: pHex } of presetButtons) {
        btn.classList.toggle('is-selected', pHex.toLowerCase() === hex.toLowerCase());
      }
    }
  });

  const customGrp = doc.createElement('div');
  customGrp.className = 'palette-modal-section palette-custom-section';
  const customLbl = doc.createElement('label');
  customLbl.className = 'palette-section-label';
  customLbl.setAttribute('for', 'custom-palette-color-text');
  customLbl.textContent = 'Custom Theme Color';
  const pickerRow = doc.createElement('div');
  pickerRow.className = 'classic-picker-row';
  pickerRow.append(colorPicker, hexInput);
  customGrp.append(customLbl, pickerRow);

  const footer = doc.createElement('div');
  footer.className = 'classic-modal-footer-end';
  const cancelBtn = doc.createElement('button');
  cancelBtn.type = 'button';
  cancelBtn.className = 'edit-btn edit-cancel-btn';
  cancelBtn.textContent = 'Cancel';
  cancelBtn.addEventListener('click', () => modal.close());

  applyBtn.addEventListener('click', async () => {
    const color = hexInput.value.trim();
    if (!/^#[0-9a-fA-F]{6}$/.test(color)) {
      showAlert('Error', 'Please enter a valid hex color code (e.g. #9370DB).');
      return;
    }
    applyBtn.disabled = true;
    applyBtn.textContent = 'Applying...';
    try {
      const res = await updateProgramPalette(programId, color);
      const updatedTheme = res?.theme || color;
      connectionStore.set((prev) => ({
        programs: Array.isArray(prev.programs)
          ? prev.programs.map((p) =>
              p?.id === programId
                ? { ...p, accent_color: color, theme_color: color, theme: res?.theme || p.theme }
                : p
            )
          : prev.programs,
      }));
      const latestConn = connectionStore.get();
      const latestSess = sessionStore.get();
      const isCurrentActive =
        programId === latestConn.activeProgram ||
        programId === latestSess.activeProgramId ||
        (!latestConn.activeProgram && !activeProgramId) ||
        programId === activeProgramId;
      if (isCurrentActive && updatedTheme) {
        if (programId === latestSess.activeProgramId) {
          sessionStore.set({ theme: res?.theme || updatedTheme });
        }
        applyRootProgramTheme(updatedTheme);
      }
      modal.close();
      await onUpdated?.(res);
    } catch (err) {
      showAlert('Error', err?.message || 'Failed to save color palette.');
    } finally {
      applyBtn.disabled = false;
      applyBtn.textContent = 'Apply Theme';
    }
  });

  footer.append(cancelBtn, applyBtn);
  modal.card.append(heading, desc, presetSection, customGrp, footer);
  modal.open();

  const initConn = connectionStore.get();
  const progSummary = initConn.programs?.find((p) => p?.id === programId);
  const seededColor =
    progSummary?.theme?.primary_accent ||
    progSummary?.accent_color ||
    progSummary?.theme_color ||
    '#9370db';
  selectColor(seededColor);

  void fetchProgramTheme(programId)
    .then((tData) => {
      const current = tData?.theme?.primary_accent || seededColor;
      selectColor(current);
    })
    .catch(() => {});

  return modal;
}

/**
 * Classic Create / Import Program modal supporting Character Card (.png / .json) or Text Description.
 */
export function openImportProgramModal({ onCreated } = {}) {
  const doc = globalThis.document;
  let activeTab = 'tavern';
  let selectedFile = null;

  const modal = createClassicModalDialog({
    id: 'import-program-dialog',
    maxWidth: '520px',
    onClose: () => modal.dialog.remove(),
  });

  const heading = doc.createElement('h3');
  heading.id = modal.titleId;
  heading.className = 'classic-modal-title';
  heading.innerHTML = `${CREATE_SVG}<span>Create / Import Program</span>`;

  const desc = doc.createElement('p');
  desc.textContent = 'Procedurally import a new program from a character card (PNG or JSON) or describe a new character persona using text.';

  const tabBar = doc.createElement('div');
  tabBar.className = 'classic-modal-tabs';
  const tavernBtn = doc.createElement('button');
  tavernBtn.type = 'button';
  tavernBtn.className = 'modal-tab-btn active';
  tavernBtn.textContent = 'Character Card';
  const descBtn = doc.createElement('button');
  descBtn.type = 'button';
  descBtn.className = 'modal-tab-btn';
  descBtn.textContent = 'Text Description';
  tabBar.append(tavernBtn, descBtn);

  // Tavern Card tab
  const tavernPanel = doc.createElement('div');
  const fileIn = doc.createElement('input');
  fileIn.type = 'file';
  fileIn.accept = 'image/png,.png,application/json,.json';
  fileIn.className = 'visually-hidden';
  fileIn.hidden = true;
  fileIn.id = 'import-tavern-file';

  const pickBtn = doc.createElement('button');
  pickBtn.type = 'button';
  pickBtn.className = 'dashed-action-btn';
  pickBtn.style.display = 'block';
  pickBtn.style.textAlign = 'center';
  pickBtn.style.marginBottom = '12px';
  pickBtn.textContent = '+ Select Card (PNG / JSON)';
  pickBtn.addEventListener('click', () => fileIn.click());

  fileIn.addEventListener('change', () => {
    selectedFile = fileIn.files?.[0] || null;
    if (selectedFile) {
      pickBtn.textContent = selectedFile.name;
      pickBtn.style.color = 'var(--primary-accent)';
    }
  });

  const impFooter = doc.createElement('div');
  impFooter.className = 'classic-modal-footer-end';
  const impBtn = doc.createElement('button');
  impBtn.type = 'button';
  impBtn.className = 'onboarding-btn';
  impBtn.textContent = 'Import Program';
  impBtn.addEventListener('click', async () => {
    if (!selectedFile) {
      showAlert('Error', 'Please select a character card (PNG or JSON) first.');
      return;
    }
    impBtn.disabled = true;
    impBtn.textContent = 'Importing...';
    try {
      const res = await importTavernCard(selectedFile);
      invalidateArchiveClientCache();
      if (res?.program_id) {
        bumpProgramAvatarVersion(res.program_id);
        await selectProgram(res.program_id);
      }
      if (typeof globalThis.CustomEvent === 'function') {
        globalThis.dispatchEvent?.(
          new globalThis.CustomEvent('sanctuary:archive-updated', {
            detail: { programId: res?.program_id || '' },
          })
        );
      }
      modal.close();
      await onCreated?.(res);
    } catch (err) {
      showAlert('Error', err?.message || 'Failed to import character card.');
    } finally {
      impBtn.disabled = false;
      impBtn.textContent = 'Import Program';
    }
  });
  impFooter.appendChild(impBtn);
  tavernPanel.append(fileIn, pickBtn, impFooter);

  // Text Description tab
  const descPanel = doc.createElement('div');
  descPanel.hidden = true;

  const pNameGroup = doc.createElement('div');
  pNameGroup.className = 'input-group';
  const pNameLbl = doc.createElement('label');
  pNameLbl.setAttribute('for', 'describe-program-name');
  pNameLbl.textContent = 'Program Name';
  const pNameIn = doc.createElement('input');
  pNameIn.type = 'text';
  pNameIn.id = 'describe-program-name';
  pNameIn.className = 'onboarding-input';
  pNameIn.placeholder = 'e.g. Marie the Librarian';
  pNameGroup.append(pNameLbl, pNameIn);

  const pDescGroup = doc.createElement('div');
  pDescGroup.className = 'input-group';
  const pDescLbl = doc.createElement('label');
  pDescLbl.setAttribute('for', 'describe-program-desc');
  pDescLbl.textContent = 'Character Persona Description';
  const pDescTa = doc.createElement('textarea');
  pDescTa.id = 'describe-program-desc';
  pDescTa.className = 'onboarding-input';
  pDescTa.style.height = '120px';
  pDescTa.placeholder = 'A calm, analytical archivist...';
  pDescGroup.append(pDescLbl, pDescTa);

  const genFooter = doc.createElement('div');
  genFooter.className = 'classic-modal-footer-end';
  const genBtn = doc.createElement('button');
  genBtn.type = 'button';
  genBtn.className = 'onboarding-btn';
  genBtn.textContent = 'Generate Program';
  genBtn.addEventListener('click', async () => {
    const name = pNameIn.value.trim();
    const description = pDescTa.value.trim();
    if (!name || !description) {
      showAlert('Error', 'Please provide a name and character description.');
      return;
    }
    genBtn.disabled = true;
    genBtn.textContent = 'Generating Persona...';
    try {
      const res = await createProgramFromDescription({ name, description });
      invalidateArchiveClientCache();
      if (res?.program_id) await selectProgram(res.program_id);
      if (typeof globalThis.CustomEvent === 'function') {
        globalThis.dispatchEvent?.(
          new globalThis.CustomEvent('sanctuary:archive-updated', {
            detail: { programId: res?.program_id || '' },
          })
        );
      }
      modal.close();
      await onCreated?.(res);
    } catch (err) {
      showAlert('Error', err?.message || 'Failed to generate program.');
    } finally {
      genBtn.disabled = false;
      genBtn.textContent = 'Generate Program';
    }
  });
  genFooter.appendChild(genBtn);
  descPanel.append(pNameGroup, pDescGroup, genFooter);

  function switchTab(next) {
    activeTab = next;
    tavernBtn.classList.toggle('active', next === 'tavern');
    descBtn.classList.toggle('active', next === 'describe');
    tavernPanel.hidden = next !== 'tavern';
    descPanel.hidden = next !== 'describe';
  }
  tavernBtn.addEventListener('click', () => switchTab('tavern'));
  descBtn.addEventListener('click', () => switchTab('describe'));

  modal.card.append(heading, desc, tabBar, tavernPanel, descPanel);
  modal.open();
  return modal;
}
