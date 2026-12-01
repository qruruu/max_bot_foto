// @vitest-environment jsdom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, expect, it, vi } from 'vitest';
import { useSequentialPreviews } from './useSequentialPreviews';

afterEach(() => vi.unstubAllGlobals());

it('waits for the entire preview before requesting the next and continues after a failed image', async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  let finishBody!: (image: Blob) => void;
  const body = new Promise<Blob>(resolve => {finishBody = resolve;});
  const fetchPreview = vi.fn()
    .mockResolvedValueOnce({ok: true, blob: () => body})
    .mockResolvedValueOnce({ok: false})
    .mockResolvedValueOnce({ok: false});
  vi.stubGlobal('fetch', fetchPreview);
  const objectUrl = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:preview');
  const revoke = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
  const element = document.createElement('div');
  const root = createRoot(element);
  function Gallery() {
    const previews = useSequentialPreviews(['/first', '/second', '/third']);
    return <span>{previews['/first']}</span>;
  }
  try {
    await act(async () => root.render(<Gallery/>));
    expect(fetchPreview.mock.calls.map(([url]) => url)).toEqual(['/first']);
    await act(async () => finishBody(new Blob()));
    expect(fetchPreview.mock.calls.map(([url]) => url)).toEqual(['/first', '/second', '/third']);
    expect(element.textContent).toBe('blob:preview');
  } finally {
    await act(async () => root.unmount());
    expect(revoke).toHaveBeenCalledWith('blob:preview');
    objectUrl.mockRestore();
    revoke.mockRestore();
  }
});
