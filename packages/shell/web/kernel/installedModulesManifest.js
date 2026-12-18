/**
 * Dynamic presence discovery of installed frontend modules (`packages/<id>/web/module.js`).
 *
 * - In Vite builds/dev: intercepted by `sanctuaryModulesDiscoveryPlugin()` in `vite.config.js`
 *   and replaced with static ES imports of whichever module directories exist on disk
 *   (optionally filtered by `SANCTUARY_MODULES`).
 * - In Node (`node --test`): scans `packages/<id>/web/module.js` dynamically on disk with zero
 *   static peer imports inside `packages/shell/`.
 */

async function discoverInNode() {
  if (typeof process === 'undefined' || !process.versions?.node) {
    return [];
  }
  const [{ default: fs }, { default: path }, { fileURLToPath, pathToFileURL }] = await Promise.all([
    import('node:fs'),
    import('node:path'),
    import('node:url'),
  ]);

  const here = path.dirname(fileURLToPath(import.meta.url));
  const packagesDir = path.resolve(here, '..', '..', '..');
  const rawFilter = String(process.env.SANCTUARY_MODULES || '').trim();
  const allow = rawFilter && rawFilter !== '*'
    ? new Set(rawFilter.split(',').map((s) => s.trim().toLowerCase()).filter(Boolean))
    : null;

  if (!fs.existsSync(packagesDir)) return [];

  const entries = fs
    .readdirSync(packagesDir, { withFileTypes: true })
    .filter((d) => d.isDirectory() && d.name !== 'shell' && !d.name.startsWith('.') && !d.name.startsWith('_'))
    .filter((d) => !allow || allow.has(d.name.toLowerCase()))
    .map((d) => ({
      id: d.name,
      entryPath: path.join(packagesDir, d.name, 'web', 'module.js'),
    }))
    .filter((item) => fs.existsSync(item.entryPath))
    .sort((a, b) => a.id.localeCompare(b.id));

  const loaded = [];
  for (const item of entries) {
    const mod = await import(pathToFileURL(item.entryPath).href);
    const manifest = mod?.moduleManifest || mod?.default;
    if (manifest) loaded.push(manifest);
  }
  return loaded;
}

export const INSTALLED_WEB_MODULES = await discoverInNode();
