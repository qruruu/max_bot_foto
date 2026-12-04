// @vitest-environment jsdom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { expect, it, vi } from 'vitest';
import PhotoMapPanel from './PhotoMapPanel';

vi.mock('./yandexMaps', async importOriginal => ({
  ...await importOriginal<typeof import('./yandexMaps')>(),
  loadYandexMaps: async () => ({
    Map: class {
      geoObjects = {add() {}};
      getBounds() {return [[72, 61], [73, 62]];}
      destroy() {}
    },
    ObjectManager: class {
      objects = {};
      add() {}
      removeAll() {}
    },
  }),
}));

vi.mock('./photoMapData', async importOriginal => ({
  ...await importOriginal<typeof import('./photoMapData')>(),
  loadPhotoMap: async () => ({
    items: [7, 8, 9].map(id => ({
      id, latitude: 61.1, longitude: 72.5, photo_date: null,
      received_at: '2026-12-04T10:00:00Z', preview_url: id === 8 ? null : '/preview',
    })),
    next_after_id: null,
  }),
}));

it('opens and pages through available previews while keeping the map and its selection', async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const dialog = HTMLDialogElement.prototype;
  const previousShow = Object.getOwnPropertyDescriptor(dialog, 'showModal');
  const previousClose = Object.getOwnPropertyDescriptor(dialog, 'close');
  Object.defineProperties(dialog, {
    showModal: {configurable: true, value: function (this: HTMLDialogElement) {this.setAttribute('open', '');}},
    close: {configurable: true, value: function (this: HTMLDialogElement) {this.removeAttribute('open');}},
  });
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  try {
    await act(async () => root.render(<PhotoMapPanel previewInViewer endpoint="/photos/map" filterQuery="chat_id=8"
      apiKey="test" revision={0} timezone="Asia/Yekaterinburg" photoHref={id => '/photos/' + id} listAction={null}/>));
    const canvas = container.querySelector('.photo-map-canvas');
    const card = container.querySelector<HTMLButtonElement>('[data-map-photo="7"] button')!;
    await act(async () => card.click());
    expect(container.querySelector('dialog img')?.getAttribute('src')).toBe('/api/photos/7/preview');
    await act(async () => container.querySelector<HTMLButtonElement>('[aria-label="Следующая фотография"]')!.click());
    expect(container.querySelector('dialog img')?.getAttribute('src')).toBe('/api/photos/9/preview');
    await act(async () => container.querySelector<HTMLButtonElement>('[aria-label="Закрыть просмотр"]')!.click());
    expect(container.querySelector('dialog')).toBeNull();
    expect(container.querySelector('.photo-map-canvas')).toBe(canvas);
    expect(card.getAttribute('aria-pressed')).toBe('true');
    expect(container.querySelector('[data-map-photo="7"] a')?.getAttribute('href')).toBe('/photos/7');
  } finally {
    await act(async () => root.unmount());
    container.remove();
    if (previousShow) Object.defineProperty(dialog, 'showModal', previousShow);
    else Reflect.deleteProperty(dialog, 'showModal');
    if (previousClose) Object.defineProperty(dialog, 'close', previousClose);
    else Reflect.deleteProperty(dialog, 'close');
    vi.unstubAllGlobals();
  }
});
