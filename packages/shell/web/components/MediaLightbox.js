/**
 * Generic Shell media lightbox dialog for images and videos.
 * Feature modules (e.g. Sanctuary portrait actions) may override via the `media.openLightbox` intent.
 */

function isVideoMedia(item) {
  const type = String(item?.type || '').toLowerCase();
  const mime = String(item?.mimeType || '').toLowerCase();
  const url = String(item?.url || '').toLowerCase();
  return type === 'video' || mime.startsWith('video/') || /\.(mp4|webm|mov|m4v)(\?|$)/i.test(url);
}

export function openShellMediaLightbox(imageUrl, ctx = {}) {
  const doc = globalThis.document;
  if (!doc) return { close() {} };
  let closed = false;

  const seed = Array.isArray(ctx.galleryItems) && ctx.galleryItems.length > 0
    ? ctx.galleryItems.map((it) => ({
        url: String(it.url || ''),
        alt: String(it.alt || it.prompt || ''),
        type: String(it.type || ''),
        mimeType: String(it.mimeType || ''),
      }))
    : [{ url: String(imageUrl || ''), alt: String(ctx.prompt || ctx.alt || ''), type: String(ctx.type || ''), mimeType: String(ctx.mimeType || '') }];

  const items = seed.filter((it) => it.url);
  if (items.length === 0) return { close() {} };

  let currentIdx = Number.isInteger(ctx.initialIndex) && ctx.initialIndex >= 0 && ctx.initialIndex < items.length
    ? ctx.initialIndex
    : Math.max(0, items.findIndex((it) => it.url === imageUrl));

  const dialog = doc.createElement('dialog');
  dialog.id = 'media-lightbox-dialog';
  dialog.className = 'image-modal-dialog';

  const stage = doc.createElement('div');
  stage.className = 'image-modal-stage';

  const mediaSlot = doc.createElement('div');
  mediaSlot.className = 'image-modal-media-slot';

  const closeBtn = doc.createElement('button');
  closeBtn.type = 'button';
  closeBtn.className = 'image-modal-close';
  closeBtn.setAttribute('aria-label', 'Close media viewer');
  closeBtn.textContent = '×';

  const prevBtn = doc.createElement('button');
  prevBtn.type = 'button';
  prevBtn.className = 'image-modal-nav is-prev';
  prevBtn.setAttribute('aria-label', 'Previous media');
  prevBtn.textContent = '‹';

  const nextBtn = doc.createElement('button');
  nextBtn.type = 'button';
  nextBtn.className = 'image-modal-nav is-next';
  nextBtn.setAttribute('aria-label', 'Next media');
  nextBtn.textContent = '›';

  stage.append(closeBtn, prevBtn, mediaSlot, nextBtn);
  dialog.appendChild(stage);

  function render() {
    const item = items[currentIdx];
    mediaSlot.replaceChildren();
    if (isVideoMedia(item)) {
      const video = doc.createElement('video');
      video.src = item.url;
      video.controls = true;
      video.autoplay = true;
      video.playsInline = true;
      video.className = 'image-modal-media';
      mediaSlot.appendChild(video);
    } else {
      const img = doc.createElement('img');
      img.src = item.url;
      img.alt = item.alt || 'Media preview';
      img.className = 'image-modal-media';
      mediaSlot.appendChild(img);
    }
    const multi = items.length > 1;
    prevBtn.hidden = !multi;
    nextBtn.hidden = !multi;
  }

  function step(delta) {
    if (items.length <= 1) return;
    currentIdx = (currentIdx + delta + items.length) % items.length;
    render();
  }

  function close() {
    if (closed) return;
    closed = true;
    doc.removeEventListener?.('keydown', onKeyDown);
    try {
      dialog.close?.();
    } catch {
      // Ignore non-open dialog close
    }
    dialog.remove();
  }

  function onKeyDown(e) {
    if (e.key === 'Escape') close();
    else if (e.key === 'ArrowLeft') step(-1);
    else if (e.key === 'ArrowRight') step(1);
  }

  closeBtn.addEventListener('click', close);
  prevBtn.addEventListener('click', () => step(-1));
  nextBtn.addEventListener('click', () => step(1));
  dialog.addEventListener('click', (e) => {
    if (e.target === dialog) close();
  });
  dialog.addEventListener('close', close);
  doc.addEventListener?.('keydown', onKeyDown);

  render();
  doc.body.appendChild(dialog);
  if (typeof dialog.showModal === 'function') {
    dialog.showModal();
  } else {
    dialog.setAttribute('open', '');
  }
  return { close, dialog };
}
