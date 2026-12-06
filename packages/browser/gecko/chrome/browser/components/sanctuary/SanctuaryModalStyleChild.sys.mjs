/* SPDX-License-Identifier: AGPL-3.0-or-later */

const MODAL_SHEET_URI =
  "chrome://browser/content/sanctuary/modals/modals.css";

const lazy = {};
globalThis.ChromeUtils?.defineESModuleGetters?.(lazy, {
  SanctuaryModalStyle:
    "moz-src:///browser/components/sanctuary/SanctuaryModalStyle.sys.mjs",
});

/**
 * Injects LM-Sanctuary's dark modal & interstitial user stylesheet before first paint
 * on standalone Gecko dialog windows, SubDialog frames, and about: error pages.
 */
export class SanctuaryModalStyleChild extends JSWindowActorChild {
  handleEvent(event) {
    const doc = this.document;
    if (event?.type !== "DOMDocElementInserted" || event.target !== doc) {
      return;
    }
    const win = this.contentWindow;
    const utils = win?.windowUtils;
    if (!utils || typeof utils.loadSheetUsingURIString !== "function") {
      return;
    }
    try {
      utils.loadSheetUsingURIString(MODAL_SHEET_URI, utils.USER_SHEET);
    } catch {
      // Ignore duplicate load or test harness stub
    }
    try {
      const themeUri = lazy.SanctuaryModalStyle?.getThemeSheetUri?.() || "";
      if (themeUri) {
        utils.loadSheetUsingURIString(themeUri, utils.USER_SHEET);
      }
    } catch {
      // Theme sheet optional in content processes and test stubs
    }
  }
}
