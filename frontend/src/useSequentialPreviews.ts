import { useEffect, useRef, useState } from 'react';

export function useSequentialPreviews(urls: string[]) {
  const owned = useRef(new Set<string>());
  const [images, setImages] = useState<Record<string, string | null>>({});
  const [active, setActive] = useState<string>();

  useEffect(() => () => {
    for (const url of owned.current) URL.revokeObjectURL(url);
    owned.current.clear();
  }, []);

  useEffect(() => {
    if (!active) setActive(urls.find(url => !Object.hasOwn(images, url)));
  }, [active, images, urls]);

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    async function load(url: string) {
      let preview = null;
      try {
        const response = await fetch(url, {signal: controller.signal});
        if (!response.ok) throw new Error('Preview unavailable');
        const blob = await response.blob();
        if (controller.signal.aborted) return;
        preview = URL.createObjectURL(blob);
        owned.current.add(preview);
      } catch {
        if (controller.signal.aborted) return;
      }
      setImages(current => ({...current, [url]: preview}));
      setActive(undefined);
    }
    void load(active);
    return () => controller.abort();
  }, [active]);

  return images;
}
