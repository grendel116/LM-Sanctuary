import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vite';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SHELL_WEB_DIR = path.resolve(__dirname, 'packages/shell/web');
const DIST_WEB_DIR = path.resolve(__dirname, 'dist/web');
const API_TARGET = process.env.SANCTUARY_API_ORIGIN || 'http://127.0.0.1:5000';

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
  plugins: [sanctuaryShellAssetsPlugin()],
  resolve: {
    alias: {
      '#shell': path.resolve(__dirname, 'packages/shell/web'),
      '#sanctuary': path.resolve(__dirname, 'packages/sanctuary/web'),
      '#browser': path.resolve(__dirname, 'packages/browser/web'),
      '#fediverse': path.resolve(__dirname, 'packages/fediverse/web'),
      '#oasis': path.resolve(__dirname, 'packages/oasis/web'),
    },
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
