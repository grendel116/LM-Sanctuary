import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vite';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const API_TARGET = process.env.SANCTUARY_API_ORIGIN || 'http://127.0.0.1:5000';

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
  root: path.resolve(__dirname, 'packages/shell/web'),
  base: './',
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
