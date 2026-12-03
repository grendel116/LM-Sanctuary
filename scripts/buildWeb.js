#!/usr/bin/env node

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { build } from 'vite';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const REPO_ROOT = path.resolve(__dirname, '..');
const SHELL_WEB_DIR = path.join(REPO_ROOT, 'packages', 'shell', 'web');
const DIST_WEB_DIR = path.join(REPO_ROOT, 'dist', 'web');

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

export async function buildWeb(repoRoot = REPO_ROOT) {
  const shellWeb = path.join(repoRoot, 'packages', 'shell', 'web');
  const distWeb = path.join(repoRoot, 'dist', 'web');

  await build({
    configFile: path.join(repoRoot, 'vite.config.js'),
    logLevel: 'info',
  });

  // Copy static shell assets referenced directly by index.html / manifest.json
  fs.copyFileSync(path.join(shellWeb, 'manifest.json'), path.join(distWeb, 'manifest.json'));
  copyDirRecursive(path.join(shellWeb, 'assets', 'img'), path.join(distWeb, 'assets', 'img'));
  copyDirRecursive(path.join(shellWeb, 'assets', 'vendor'), path.join(distWeb, 'assets', 'vendor'));

  const distAssetsDir = path.join(distWeb, 'assets');
  for (const name of fs.readdirSync(distAssetsDir)) {
    if (/^manifest-.*\.json$/i.test(name)) {
      fs.unlinkSync(path.join(distAssetsDir, name));
    }
  }

  const distIndexPath = path.join(distWeb, 'index.html');
  let distIndexHtml = fs.readFileSync(distIndexPath, 'utf8');
  distIndexHtml = distIndexHtml.replace(
    /<link rel="manifest" href="\.\/assets\/manifest-[^"]+\.json">/,
    '<link rel="manifest" href="./manifest.json">'
  );
  if (/<link[^>]+href="#/i.test(distIndexHtml)) {
    throw new Error('Built dist/web/index.html contains an unresolved "#" fragment <link> href.');
  }
  fs.writeFileSync(distIndexPath, distIndexHtml, 'utf8');

  const cssFiles = fs
    .readdirSync(distAssetsDir)
    .filter((name) => /^index-.*\.css$/i.test(name));
  if (cssFiles.length === 0) {
    throw new Error('Vite build did not emit dist/web/assets/index-*.css.');
  }
  const combinedCss = cssFiles
    .map((name) => fs.readFileSync(path.join(distAssetsDir, name), 'utf8'))
    .join('\n');
  for (const requiredSelector of ['.edit-btn', '.action-icon-btn', '.edit-btn-group', '--feed-media-max-h']) {
    if (!combinedCss.includes(requiredSelector)) {
      throw new Error(`Built CSS bundle is missing expected selector/token: ${requiredSelector}`);
    }
  }

  const assets = ['./', ...collectRelativeAssets(distWeb).sort()];
  const swTemplate = fs.readFileSync(path.join(shellWeb, 'sw.js'), 'utf8');
  const assetListLiteral = `export const APP_SHELL_ASSETS = [\n${assets.map((a) => `  '${a}',`).join('\n')}\n];`;
  const updatedSw = swTemplate.replace(
    /export const APP_SHELL_ASSETS = \[[\s\S]*?\];/,
    assetListLiteral
  );
  if (updatedSw === swTemplate) {
    throw new Error('Failed to inject APP_SHELL_ASSETS into dist/web/sw.js');
  }
  fs.writeFileSync(path.join(distWeb, 'sw.js'), updatedSw, 'utf8');

  return { distWeb, assetCount: assets.length };
}

const isEntrypoint =
  process.argv[1] && path.resolve(process.argv[1]) === path.resolve(__filename);

if (isEntrypoint) {
  buildWeb(REPO_ROOT)
    .then(({ distWeb, assetCount }) => {
      console.log(`WEB_BUNDLE_BUILT: ${distWeb} (${assetCount} shell assets)`);
    })
    .catch((err) => {
      console.error(err?.stack || err?.message || err);
      process.exit(1);
    });
}
