/* SPDX-License-Identifier: AGPL-3.0-or-later */

export const MODAL_ACTOR = "SanctuaryModalStyle";
export const MODAL_SHEET_URI =
  "chrome://browser/content/sanctuary/modals/modals.css";

export const MODAL_ACTOR_MATCHES = [
  "chrome://mozapps/content/handling/*",
  "chrome://mozapps/content/downloads/*",
  "chrome://mozapps/content/preferences/*",
  "chrome://mozapps/content/update/*",
  "chrome://global/content/commonDialog.xhtml*",
  "chrome://global/content/selectDialog.xhtml*",
  "chrome://global/content/appPicker.xhtml*",
  "chrome://global/content/print.html*",
  "chrome://pippki/content/*",
  "chrome://browser/content/places/*",
  "chrome://browser/content/pageinfo/*",
  "chrome://browser/content/preferences/dialogs/*",
  "chrome://browser/content/aboutDialog.xhtml*",
  "chrome://browser/content/safeMode.xhtml*",
  "chrome://browser/content/sanitize_v2.xhtml*",
  "chrome://browser/content/search/addEngine.xhtml*",
  "chrome://browser/content/webrtcIndicator.xhtml*",
  "chrome://browser/content/contentsharing/*",
  "chrome://browser/content/qrcode/*",
  "about:httpsonlyerror*",
  "about:certerror*",
  "about:neterror*",
  "about:blocked*",
  "about:restricted*",
  "about:tabcrashed*",
  "about:framecrashed*",
];

export const MODAL_ACTOR_CONFIG = {
  child: {
    esModuleURI:
      "moz-src:///browser/components/sanctuary/SanctuaryModalStyleChild.sys.mjs",
    events: {
      DOMDocElementInserted: { capture: true },
    },
  },
  matches: MODAL_ACTOR_MATCHES,
  allFrames: true,
  includeChrome: true,
};

let actorRegistered = false;
let currentThemeSheetUri = "";

function sanitizeCssToken(val) {
  const s = String(val || "").trim();
  return /^[#(),.%a-zA-Z0-9\s/_-]+$/.test(s) ? s : "";
}

function resolveThemeSheetFromOpenBrowser() {
  if (currentThemeSheetUri) {
    return currentThemeSheetUri;
  }
  try {
    const win = Services?.wm?.getMostRecentWindow?.("navigator:browser");
    const rootStyle = win?.document?.documentElement?.style;
    if (!rootStyle) {
      return "";
    }
    const tokens = {
      primary_accent: rootStyle.getPropertyValue("--primary-accent"),
      primary_glow: rootStyle.getPropertyValue("--primary-glow"),
      accent_border: rootStyle.getPropertyValue("--accent-border"),
      accent_bg: rootStyle.getPropertyValue("--accent-bg"),
      bg_canvas: rootStyle.getPropertyValue("--bg-color"),
    };
    return buildThemeSheetUri(tokens);
  } catch {
    return "";
  }
}

export function buildThemeSheetUri(tokens = {}) {
  const rules = [];
  const pairs = [
    ["--primary-accent", tokens.primary_accent],
    ["--primary-glow", tokens.primary_glow],
    ["--accent-border", tokens.accent_border],
    ["--accent-bg", tokens.accent_bg],
    ["--bg-color", tokens.bg_canvas || tokens.bg_color],
  ];
  for (const [prop, raw] of pairs) {
    const clean = sanitizeCssToken(raw);
    if (clean) {
      rules.push(`${prop}:${clean}!important;`);
    }
  }
  if (!rules.length) {
    return "";
  }
  return `data:text/css;charset=utf-8,${encodeURIComponent(`:root{${rules.join("")}}`)}`;
}

export function applyModalSheetsToWindow(win) {
  const utils = win?.windowUtils;
  if (!utils || typeof utils.loadSheetUsingURIString !== "function") {
    return;
  }
  try {
    utils.loadSheetUsingURIString(MODAL_SHEET_URI, utils.USER_SHEET);
  } catch {
    // Sheet already loaded or unavailable in test stub
  }
  const themeUri = resolveThemeSheetFromOpenBrowser();
  if (themeUri) {
    try {
      utils.loadSheetUsingURIString(themeUri, utils.USER_SHEET);
    } catch {
      // Ignore duplicate data URI sheet load
    }
  }
}

/**
 * Styles any SubDialog frame (tab-modal or window-modal) in Sanctuary's design system.
 * Replaces SvalPageStyle.styleDialog so SubDialog.sys.mjs never loads Sval sheets.
 */
export function styleDialog(frame) {
  const win = frame?.contentWindow;
  if (!win) {
    return;
  }
  applyModalSheetsToWindow(win);
}

export const SanctuaryModalStyle = {
  registerActor() {
    if (actorRegistered) {
      return;
    }
    try {
      if (typeof ChromeUtils?.registerWindowActor === "function") {
        ChromeUtils.registerWindowActor(MODAL_ACTOR, MODAL_ACTOR_CONFIG);
        actorRegistered = true;
      }
    } catch {
      // Actor already registered via BrowserGlue or unavailable in minimal test harness
      actorRegistered = true;
    }
  },

  setThemeTokens(tokens = {}) {
    currentThemeSheetUri = buildThemeSheetUri(tokens);
    return currentThemeSheetUri;
  },

  getThemeSheetUri() {
    return resolveThemeSheetFromOpenBrowser();
  },
};
