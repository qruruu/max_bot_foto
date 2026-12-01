import { useEffect, useRef, useState } from 'react';
import PhotoViewer from './PhotoViewer';

export type ChatPhoto = {url: string; label: string; name: string};

export function messagePhotos(message: {id: number; screenshots?: string[]; photoPreview?: ChatPhoto}): ChatPhoto[] {
  const photos = (message.screenshots || []).map((url, index) => ({
    url, label: 'Скриншот ' + (index + 1), name: `chat-${message.id}-${index + 1}.jpg`,
  }));
  if (message.photoPreview) photos.push(message.photoPreview);
  return photos;
}

export function useChatPhotos(chat: string, groups: Map<number, ChatPhoto[]>) {
  const [active, setActive] = useState<{chat: string; message: number; photo: number} | null>(null);
  const [downloadError, setDownloadError] = useState('');
  const transfer = useRef<AbortController | null>(null);

  useEffect(() => {
    setActive(null);
    setDownloadError('');
    return () => {
      transfer.current?.abort();
      transfer.current = null;
    };
  }, [chat]);

  const photos = Array.from(groups).flatMap(([message, items]) => items.map((item, photo) => ({...item, message, photo})));
  const index = active?.chat === chat ? photos.findIndex(item => item.message === active.message && item.photo === active.photo) : -1;

  async function download(items: ChatPhoto[]) {
    if (!items.length || transfer.current) return;
    const controller = new AbortController();
    transfer.current = controller;
    setDownloadError('');
    try {
      const file = items.length === 1
        ? await fetchPhoto(items[0], controller.signal)
        : await zipPhotos(items, controller.signal);
      if (controller.signal.aborted) return;
      const url = URL.createObjectURL(file);
      const link = document.createElement('a');
      link.href = url;
      link.download = items.length === 1 ? photoFilename(items[0], file) : 'chat-photos.zip';
      document.body.append(link);
      link.click();
      link.remove();
      window.setTimeout(URL.revokeObjectURL.bind(URL, url), 1000);
    } catch {
      if (!controller.signal.aborted) setDownloadError('Не удалось скачать фотографии. Попробуйте ещё раз.');
    } finally {
      if (transfer.current === controller) transfer.current = null;
    }
  }

  return {
    open: (message: number, photo: number) => setActive({chat, message, photo}),
    download,
    downloadError,
    viewer: index >= 0 && <PhotoViewer photos={photos} index={index}
      change={next => setActive({chat, message: photos[next].message, photo: photos[next].photo})}
      close={() => setActive(null)}/>,
  };
}

async function fetchPhoto(photo: ChatPhoto, signal: AbortSignal) {
  const response = await fetch(photo.url, {credentials: 'same-origin', signal});
  if (!response.ok) throw new Error('Photo download failed');
  return response.blob();
}

function photoFilename(photo: ChatPhoto, file: Blob) {
  return file.type === 'image/webp' ? photo.name.replace(/\.jpg$/i, '.webp') : photo.name;
}

async function zipPhotos(photos: ChatPhoto[], signal: AbortSignal) {
  const {Zip, ZipPassThrough} = await import('fflate');
  const chunks: BlobPart[] = [];
  const zip = new Zip((error, chunk) => {
    if (error) throw error;
    chunks.push(Uint8Array.from(chunk));
  });
  for (const [index, photo] of photos.entries()) {
    const file = await fetchPhoto(photo, signal);
    const entry = new ZipPassThrough(`${index + 1}-${photoFilename(photo, file)}`);
    zip.add(entry);
    entry.push(new Uint8Array(await file.arrayBuffer()), true);
  }
  zip.end();
  return new Blob(chunks, {type: 'application/zip'});
}
