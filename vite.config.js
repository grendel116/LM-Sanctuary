import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vite';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PACKAGES_DIR = path.resolve(__dirname, 'packages');
const SHELL_WEB_DIR = path.resolve(__dirname, 'packages/shell/web');
const INSTALLED_MANIFEST_PATH = path.resolve(SHELL_WEB_DIR, 'kernel/installedModulesManifest.js');
const DIST_WEB_DIR = path.resolve(__dirname, 'dist/web');
const API_TARGET = process.env.SANCTUARY_API_ORIGIN || 'http://127.0.0.1:5000';

function parseEnabledModulesEnv() {
  const raw = String(process.env.SANCTUARY_MODULES || '').trim();
  if (!raw || raw === '*') return null;
  const list = raw.split(',').map((s) => s.trim().toLowerCase()).filter(Boolean);
  return list.length > 0 ? new Set(list) : null;
}

function discoverInstalledFrontendModules() {
  if (!fs.existsSync(PACKAGES_DIR)) return [];
  const allow = parseEnabledModulesEnv();
  return fs
    .readdirSync(PACKAGES_DIR, { withFileTypes: true })
    .filter((d) => d.isDirectory() && d.name !== 'shell' && !d.name.startsWith('.') && !d.name.startsWith('_'))
    .filter((d) => !allow || allow.has(d.name.toLowerCase()))
    .map((d) => ({
      id: d.name,
      entryPath: path.join(PACKAGES_DIR, d.name, 'web', 'module.js'),
    }))
    .filter((m) => fs.existsSync(m.entryPath))
    .sort((a, b) => a.id.localeCompare(b.id));
}

function buildDynamicPackageAliases() {
  const aliases = { '#shell': SHELL_WEB_DIR };
  if (fs.existsSync(PACKAGES_DIR)) {
    for (const d of fs.readdirSync(PACKAGES_DIR, { withFileTypes: true })) {
      if (!d.isDirectory() || d.name === 'shell' || d.name.startsWith('.') || d.name.startsWith('_')) continue;
      const webDir = path.join(PACKAGES_DIR, d.name, 'web');
      if (fs.existsSync(webDir)) {
        aliases[`#${d.name}`] = webDir;
      }
    }
  }
  return aliases;
}

/**
 * Replaces `#shell/kernel/installedModulesManifest.js` at Vite dev/build time with
 * static ES imports of whichever `packages/<id>/web/module.js` manifests exist on disk
 * (filtered by optional `SANCTUARY_MODULES`), keeping `node:fs` out of browser bundles.
 */
function sanctuaryModulesDiscoveryPlugin() {
  return {
    name: 'sanctuary-modules-discovery',
    enforce: 'pre',
    load(id) {
      const cleanId = id.split('?')[0];
      if (path.resolve(cleanId) !== INSTALLED_MANIFEST_PATH) return null;
      const discovered = discoverInstalledFrontendModules();
      const imports = discovered.map((m, idx) => `import mod_${idx} from ${JSON.stringify(`#${m.id}/module.js`)};`);
      const list = discovered.map((_m, idx) => `mod_${idx}`).join(', ');
      return `${imports.join('\n')}\nexport const INSTALLED_WEB_MODULES = [${list}];\n`;
    },
  };
}

function copyDirRecursive(srcDir, dstDir) {
  if (!fs.existsSync(srcDir)) return;
  fs.mkdirSync(dstDir, { recursive: true });
  for (const entry of fs.readdirSync(srcDir, { withFileTypes: true })) {
    const srcPath = path.join(srcDir, entry.name);
    const dstPath = path.join(dstDir, entry.name);
    if (entry.isDirectory()) {
      copyDirRecursive(srcPath, dstPath);
    } else if (entry.isFile()) {
      fs.copyFileSync(srcPath, dstPath);
    }
  }
}

function collectRelativeAssets(rootDir, currentDir = rootDir, out = []) {
  for (const entry of fs.readdirSync(currentDir, { withFileTypes: true })) {
    const full = path.join(currentDir, entry.name);
    if (entry.isDirectory()) {
      collectRelativeAssets(rootDir, full, out);
    } else if (entry.isFile()) {
      const rel = path.relative(rootDir, full).replace(/\\/g, '/');
      if (rel === 'sw.js') continue;
      out.push(`./${rel}`);
    }
  }
  return out;
}

/**
 * Finalizes dist/web/ on every Vite build (including raw `npx vite build`) so
 * non-module vendor scripts (`marked.min.js`, `highlight.min.js`, `cropper.min.js`),
 * static icons, `manifest.json`, and `sw.js` are never wiped by `emptyOutDir: true`.
 */
function sanctuaryShellAssetsPlugin() {
  return {
    name: 'sanctuary-shell-assets',
    closeBundle() {
      if (!fs.existsSync(DIST_WEB_DIR)) return;
      fs.copyFileSync(path.join(SHELL_WEB_DIR, 'manifest.json'), path.join(DIST_WEB_DIR, 'manifest.json'));
      copyDirRecursive(path.join(SHELL_WEB_DIR, 'assets', 'img'), path.join(DIST_WEB_DIR, 'assets', 'img'));
      copyDirRecursive(path.join(SHELL_WEB_DIR, 'assets', 'vendor'), path.join(DIST_WEB_DIR, 'assets', 'vendor'));

      const distAssetsDir = path.join(DIST_WEB_DIR, 'assets');
      if (fs.existsSync(distAssetsDir)) {
        for (const name of fs.readdirSync(distAssetsDir)) {
          if (/^manifest-.*\.json$/i.test(name)) {
            fs.unlinkSync(path.join(distAssetsDir, name));
          }
        }
      }

      const distIndexPath = path.join(DIST_WEB_DIR, 'index.html');
      if (fs.existsSync(distIndexPath)) {
        const distIndexHtml = fs
          .readFileSync(distIndexPath, 'utf8')
          .replace(
            /<link rel="manifest" href="\.\/assets\/manifest-[^"]+\.json">/,
            '<link rel="manifest" href="./manifest.json">'
          );
        fs.writeFileSync(distIndexPath, distIndexHtml, 'utf8');
      }

      const swSrcPath = path.join(SHELL_WEB_DIR, 'sw.js');
      if (fs.existsSync(swSrcPath)) {
        const assets = ['./', ...collectRelativeAssets(DIST_WEB_DIR).sort()];
        const assetDigest = crypto
          .createHash('sha256')
          .update(assets.join('\n'))
          .digest('hex')
          .slice(0, 8);
        const swTemplate = fs.readFileSync(swSrcPath, 'utf8');
        const assetListLiteral = `export const APP_SHELL_ASSETS = [\n${assets.map((a) => `  '${a}',`).join('\n')}\n];`;
        const updatedSw = swTemplate
          .replace(
            /export const CACHE_NAME = '[^']+';/,
            `export const CACHE_NAME = 'sanctuary-shell-v124-${assetDigest}';`
          )
          .replace(
            /export const APP_SHELL_ASSETS = \[[\s\S]*?\];/,
            assetListLiteral
          );
        fs.writeFileSync(path.join(DIST_WEB_DIR, 'sw.js'), updatedSw, 'utf8');
      }
    },
  };
}

const PROXY_PATHS = [
  '/api',
  '/v1',
  '/images',
  '/programs',
  '/speech_cache',
  '/chat',
  '/edit',
  '/continue',
  '/delete',
  '/reset',
  '/update_message',
  '/history',
  '/approve_tool',
  '/pending_tool_call',
  '/upload_media',
  '/delete_image',
  '/regenerate_image',
  '/list_images',
  '/models',
  '/profile.png',
  '/sparkle.mp3',
];

const proxy = Object.fromEntries(
  PROXY_PATHS.map((prefix) => [
    prefix,
    {
      target: API_TARGET,
      changeOrigin: false,
      secure: false,
    },
  ])
);

export default defineConfig({
  root: SHELL_WEB_DIR,
  base: './',
  plugins: [sanctuaryModulesDiscoveryPlugin(), sanctuaryShellAssetsPlugin()],
  resolve: {
    alias: buildDynamicPackageAliases(),
  },
  build: {
    outDir: path.resolve(__dirname, 'dist/web'),
    emptyOutDir: true,
    sourcemap: false,
    assetsDir: 'assets',
  },
  server: {
    port: 5173,
    fs: {
      allow: [path.resolve(__dirname, 'packages')],
    },
    proxy,
  },
});
