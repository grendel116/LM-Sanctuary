#!/usr/bin/env node

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { build } from 'vite';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const REPO_ROOT = path.resolve(__dirname, '..');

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
  const distWeb = path.join(repoRoot, 'dist', 'web');

  await build({
    configFile: path.join(repoRoot, 'vite.config.js'),
    logLevel: 'info',
  });

  const distAssetsDir = path.join(distWeb, 'assets');
  const distIndexHtml = fs.readFileSync(path.join(distWeb, 'index.html'), 'utf8');
  if (/<link[^>]+href="#/i.test(distIndexHtml)) {
    throw new Error('Built dist/web/index.html contains an unresolved "#" fragment <link> href.');
  }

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

  if (!fs.existsSync(path.join(distWeb, 'sw.js'))) {
    throw new Error('Failed to generate dist/web/sw.js during Vite build');
  }
  const assets = ['./', ...collectRelativeAssets(distWeb).sort()];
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
