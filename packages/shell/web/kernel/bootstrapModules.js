import { INSTALLED_WEB_MODULES } from '#shell/kernel/installedModulesManifest.js';
import {
  listModules,
  registerModule,
  resetModuleRegistryForTests,
} from '#shell/kernel/moduleRegistry.js';

let isolatedTestMode = false;

/**
 * Synchronously ensure all discovered on-disk modules are registered in the Shell Kernel,
 * unless a test explicitly enabled isolated module mode.
 */
export function ensureInstalledModulesRegistered() {
  if (isolatedTestMode) return listModules();
  if (listModules().length > 0) return listModules();
  for (const manifest of INSTALLED_WEB_MODULES) {
    // Registration of panes/intents/slots/services is synchronous inside registerModule
    // before any optional async onRegister hook awaits.
    void registerModule(manifest);
  }
  return listModules();
}

export function setIsolatedModuleModeForTests(enabled) {
  isolatedTestMode = Boolean(enabled);
  if (isolatedTestMode) {
    resetModuleRegistryForTests();
  }
}

export function getDiscoveredModules() {
  return [...INSTALLED_WEB_MODULES];
}

// Register discovered modules on initial kernel bootstrap so direct modal/screen
// entrypoints always see installed module tabs, panes, and services synchronously.
ensureInstalledModulesRegistered();
