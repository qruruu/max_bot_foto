// @vitest-environment jsdom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import type { Root } from 'react-dom/client';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import OwnerAppeals from './OwnerAppeals';
import { AppContextProvider, PhotoList } from '../App';
import { ResponsePhotoDraftProvider } from './ResponsePhotoDraft';
import type { Meta, User } from '../types';
import { api, ApiError } from '../api';

vi.mock('../api', async () => ({...await vi.importActual('../api'), api: vi.fn()}));
let root: Root, element: HTMLDivElement, messages: number;
const tick = () => new Promise(resolve => setTimeout(resolve, 0));
const row = {id: 42, number: 'ОБ-000042', status: 'NEW', version: 1, photo_count: 1, organization_name: 'Организация', organization_id: 'organization-one', work_type_name: '',
  city: 'Сургут', address: 'Сквер', place: 'У входа', description: 'Мусор', category: 'WASTE', created_at: '2026-10-28T10:00:00Z', owner_note: '',
  preview_url: '/preview', photos: [{id: 'one', url: '/photo', preview_url: '/preview', original_url: '/original'}], task: null, can_manage: true, can_execute: false};
let current: typeof row & {archived_at?: string};
beforeEach(() => {
  HTMLDialogElement.prototype.showModal = function () {this.setAttribute('open', '');};
  HTMLDialogElement.prototype.close = function () {this.removeAttribute('open');};
  messages = 2; current = {...row}; vi.clearAllMocks();
  vi.mocked(api).mockImplementation(async (path, method, body) => {
    if (method === 'PATCH') {
      const fields = body as {category?: string};
      current = {...current, ...fields, work_type_name: fields.category === 'BIN_EMPTYING' ? 'УРНЫ' : fields.category === '' ? '' : current.work_type_name, version: current.version + 1};
      return current;
    }
    if (method === 'POST') {messages = 0; return {id: 3};}
    if (path.includes('/events')) return {items: [], has_more: false, can_comment: true};
    if (path.endsWith('/operators')) return [];
    if (path.endsWith('/work-types')) return [{code: 'BIN_EMPTYING', name: 'УРНЫ'}, {code: 'CUSTOM', name: 'Особая работа организации'}];
    if (path.includes('?page=')) return {items: [{...current, unanswered_comments: messages}], total: 1, page: 1, page_size: 20, can_manage: current.can_manage, can_execute: current.can_execute};
    return {...current, unanswered_comments: messages};
  });
  (globalThis as {IS_REACT_ACT_ENVIRONMENT?: boolean}).IS_REACT_ACT_ENVIRONMENT = true;
  element = document.createElement('div'); document.body.append(element); root = createRoot(element);
});
afterEach(async () => {await act(async () => root.unmount()); element.remove();});

async function clickButton(text: string) {
  const button = [...element.querySelectorAll('button')].find(item => item.textContent === text)!;
  await act(async () => {button.click(); await tick();});
}

it('selects tasks from the context menu and forwards them to the chosen administrator', async () => {
  const endpoint = '/inspection/organizations/company/appeals';
  const fallback = vi.mocked(api).getMockImplementation()!;
  vi.mocked(api).mockImplementation(async (path, method, body, signal) => {
    if (path.startsWith(endpoint + '?page=')) return {items: [{...row, can_share: true}, {...row, id: 43, can_share: true}],
      total: 2, page: 1, page_size: 20};
    if (path.startsWith(endpoint + '/share-recipients?')) return [{key: 'a:company:7', name: 'Ирина', label: 'Администратор'}];
    return fallback(path, method, body, signal);
  });
  await act(async () => {root.render(<MemoryRouter><OwnerAppeals endpoint={endpoint} readOnly/></MemoryRouter>); await tick();});
  const [first, second] = element.querySelectorAll<HTMLButtonElement>('.owner-appeal-card-open');
  const menu = () => first.dispatchEvent(new MouseEvent('contextmenu', {bubbles: true, cancelable: true}));
  const choose = (text: string) => [...document.querySelectorAll<HTMLButtonElement>('[role=menuitem]')]
    .find(item => item.textContent === text)!.click();
  await act(async () => {menu();});
  await act(async () => {choose('Выбрать');});
  await act(async () => {second.click();});
  expect(element.querySelectorAll('.owner-appeal-card[aria-pressed=true]')).toHaveLength(2);
  await act(async () => {menu();});
  await act(async () => {choose('Переслать'); await tick(); await tick();});
  await act(async () => {element.querySelector<HTMLButtonElement>('dialog .forward-destinations button')!.click();});
  await clickButton('Переслать');
  expect(api).toHaveBeenCalledWith(endpoint + '/share', 'POST', {appeal_ids: [42, 43], recipient: 'a:company:7', client_id: expect.any(String)});
  expect(element.textContent).toContain('Задачи пересланы');
});

it('opens only the request tab in the shared task view', async () => {
  Object.assign(current, {submitted_by_inspector_name: 'Ирина', can_manage: false});
  await act(async () => {
    root.render(<MemoryRouter initialEntries={['/appeals/shared?appeal=42']}>
      <OwnerAppeals endpoint="/appeals/shared-view" sharedOnly readOnly/>
    </MemoryRouter>); await tick();
  });
  expect([...element.querySelectorAll('[role=tab]')].map(tab => tab.textContent)).toEqual(['О задаче']);
  expect(vi.mocked(api).mock.calls.some(([path]) => path.includes('/events'))).toBe(false);
});

it('shows the document count and keeps the PDF, Word and Excel download links', async () => {
  const names = ['Документ.PDF', 'План.doc', 'Акт.docx', 'Таблица.xls', 'Отчёт.xlsx'];
  Object.assign(current, {files: names.map((name, index) => ({id: String(index), name, url: '/files/' + index,
    ...(index === 0 ? {size_bytes: 2048, preview_url: '/files/0?preview=true'} : {}),
  }))});
  await act(async () => {
    root.render(<MemoryRouter initialEntries={['/appeals?appeal=42']}><OwnerAppeals organization/></MemoryRouter>);
    await tick();
  });
  expect(element.querySelector('.appeal-tab-documents')?.textContent).toBe('5');
  const links = [...element.querySelectorAll('.appeal-documents a[aria-label^="Скачать"]')];
  expect(links.map(link => link.getAttribute('aria-label'))).toEqual(names.map(name => 'Скачать ' + name));
  expect(links.map(link => link.getAttribute('href'))).toEqual(names.map((_, index) => '/files/' + index));
  const documents = [...element.querySelectorAll('.appeal-document')];
  expect(documents.map(row => row.getAttribute('data-format'))).toEqual(['pdf', 'word', 'word', 'excel', 'excel']);
  expect(documents.map(row => row.querySelector('.appeal-document-extension')?.textContent))
    .toEqual(['PDF · 2 КБ', 'DOC', 'DOCX', 'XLS', 'XLSX']);
  expect([...element.querySelectorAll('.appeal-documents a[target="_blank"]')].map(link => link.getAttribute('href')))
    .toEqual(['/files/0?preview=true']);
});

it('downloads only the marked response photos from the shared task context menu', async () => {
  Object.assign(current, {status: 'RESOLVED', is_final: true, public_response: 'Работа выполнена',
    response_photos: ['first', 'second', 'third'].map(id => ({id, url: '/' + id, preview_url: '/preview/' + id}))});
  const fetchDownload = vi.fn(async () => new Response('photos', {
    headers: {'Content-Disposition': 'attachment; filename="response.zip"'},
  }));
  const filenames: string[] = [];
  const save = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
    filenames.push(this.download);
  });
  const createUrl = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:response');
  const revokeUrl = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
  vi.stubGlobal('fetch', fetchDownload);
  try {
    await act(async () => {
      root.render(<MemoryRouter initialEntries={['/appeals/shared?appeal=42']}>
        <OwnerAppeals endpoint="/appeals/shared-view" sharedOnly readOnly/>
      </MemoryRouter>); await tick();
    });
    const photos = element.querySelectorAll('.appeal-response-photo');
    const openMenu = (index: number) => photos[index].dispatchEvent(new MouseEvent('contextmenu', {
      bubbles: true, cancelable: true,
    }));
    const choose = (label: string) => [...document.querySelectorAll<HTMLButtonElement>('[role=menuitem]')]
      .find(item => item.textContent === label)!.click();
    const leftClick = (index: number) => photos[index].querySelector('img')!.dispatchEvent(
      new MouseEvent('click', {button: 0, bubbles: true, cancelable: true}));
    const markedPhotos = () => [...element.querySelectorAll('.appeal-response-photo[data-selected=true]')]
      .map(photo => photo.getAttribute('href'));
    expect(photos).toHaveLength(3);
    expect(element.querySelector('.appeal-evidence button')).toBeNull();
    await act(async () => {openMenu(0);});
    await act(async () => {choose('Выбрать');});
    for (const index of [1, 2, 1]) {
      await act(async () => {expect(leftClick(index)).toBe(false);});
    }
    expect(markedPhotos()).toEqual(['/first', '/third']);
    await act(async () => {openMenu(2);});
    await act(async () => {choose('Скачать выбранные фотографии');});
    expect(fetchDownload).toHaveBeenCalledWith(
      '/api/appeals/shared-view/42/response-photos/download?photo_id=first&photo_id=third', expect.anything());
    expect(filenames).toEqual(['response.zip']);
    for (const index of [0, 2]) {
      await act(async () => {expect(leftClick(index)).toBe(false);});
    }
    expect(markedPhotos()).toEqual([]);
    await act(async () => {expect(leftClick(1)).toBe(false);});
    await act(async () => {element.querySelector<HTMLButtonElement>('[aria-label="Закрыть просмотр"]')!.click();});
    expect(markedPhotos()).toEqual([]);
    await act(async () => {openMenu(0);});
    await act(async () => {choose('Выбрать');});
    await act(async () => {openMenu(1);});
    await act(async () => {choose('Отменить выбор');});
    expect(markedPhotos()).toEqual([]);
  } finally {
    vi.unstubAllGlobals();
    save.mockRestore();
    createUrl.mockRestore();
    revokeUrl.mockRestore();
  }
});

it('opens and pages through final response photos over the appeal', async () => {
  Object.assign(current, {status: 'RESOLVED', is_final: true, public_response: 'Готово',
    response_photos: ['first', 'second'].map(id => ({id, url: '/' + id, preview_url: '/preview/' + id}))});
  await act(async () => {
    root.render(<MemoryRouter initialEntries={['/appeals?appeal=42']}><OwnerAppeals organization/></MemoryRouter>);
    await tick();
  });
  const first = element.querySelector<HTMLAnchorElement>('#appeal-panel-request .appeal-response-photo')!;
  const click = new MouseEvent('click', {bubbles: true, cancelable: true});
  await act(async () => {first.dispatchEvent(click);});
  expect(click.defaultPrevented).toBe(true);
  const viewer = element.querySelector<HTMLDialogElement>('dialog.chat-photo-viewer')!;
  expect(viewer.open).toBe(true);
  expect(viewer.querySelector('img')?.getAttribute('src')).toBe('/first');
  await act(async () => {viewer.dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowRight', bubbles: true}));});
  expect(viewer.querySelector('img')?.getAttribute('src')).toBe('/second');
  await act(async () => {viewer.querySelector<HTMLButtonElement>('[aria-label="Закрыть просмотр"]')!.click();});
  expect(element.querySelector('dialog.chat-photo-viewer')).toBeNull();
});

it('keeps the photo selection within an appeal and clears it on exit', async () => {
  Object.assign(current, {status: 'RESOLVED', is_final: true, public_response: 'Работа выполнена',
    response_photos: [{id: 'first', url: '/first', preview_url: '/preview/first'}]});
  await act(async () => {
    root.render(<MemoryRouter initialEntries={['/appeals?appeal=42']}><OwnerAppeals organization/></MemoryRouter>);
    await tick();
  });
  const marked = (panel: string) => element.querySelector('#appeal-panel-' + panel + ' [data-selected=true]');
  await act(async () => {
    element.querySelector('#appeal-panel-request .appeal-response-photo')!
      .dispatchEvent(new MouseEvent('contextmenu', {bubbles: true, cancelable: true}));
  });
  await act(async () => {document.querySelector<HTMLButtonElement>('[role=menuitem]')!.click();});
  expect(marked('request')).not.toBeNull();
  await act(async () => {element.querySelector<HTMLButtonElement>('#appeal-tab-executor')!.click();});
  expect(marked('work')).not.toBeNull();
  await clickButton('Все обращения');
  await act(async () => {element.querySelector<HTMLButtonElement>('.owner-appeal-card-open')!.click(); await tick();});
  expect(element.querySelector('.appeal-response-photo')).not.toBeNull();
  expect(marked('request')).toBeNull();
});

it('keeps message notifications after opening and clears them after a reply without losing the drafted administrator answer', async () => {
  await act(async () => {root.render(<MemoryRouter><OwnerAppeals organization endpoint="/appeals"/></MemoryRouter>); await tick();});
  expect(element.textContent).toContain('Новые сообщения: 2'); expect(element.querySelector('img')?.getAttribute('src')).toBe('/preview');
  expect(element.textContent).not.toContain('Показать фото');
  expect(element.querySelector('button button')).toBeNull();
  await act(async () => {element.querySelector<HTMLButtonElement>('.owner-appeal-card-open')!.click(); await tick();});
  expect(element.textContent).toContain('Новые сообщения: 2');
  expect(element.querySelector('.owner-appeal-photos img')?.getAttribute('src')).toBe('/photo');
  expect(element.querySelector<HTMLAnchorElement>('.owner-appeal-photos .button')?.getAttribute('href')).toBe('/original');
  expect(element.textContent).not.toContain('Показать фото');
  await clickButton('Закрыть обращение');
  const answer = element.querySelector<HTMLTextAreaElement>('dialog textarea')!;
  const chat = element.querySelector<HTMLTextAreaElement>('[aria-label="Сообщение по обращению"]')!;
  await act(async () => {
    for (const [field, text] of [[answer, 'Черновик ответа'], [chat, 'Проверяем']] as const) {
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!.call(field, text); field.dispatchEvent(new Event('input', {bubbles: true}));
    }
  });
  await clickButton('Отмена');
  await act(async () => {element.querySelector<HTMLButtonElement>('.chat-composer button[type=submit]')!.click(); await tick();});
  expect(element.textContent).not.toContain('Новые сообщения'); expect(answer.value).toBe('Черновик ответа');
  expect(chat.value).toBe('');
  messages = 1;
  await act(async () => {window.dispatchEvent(new Event('focus')); await tick();});
  expect(element.textContent).toContain('Новые сообщения: 1');
  await clickButton('Закрыть обращение');
  expect(element.querySelector<HTMLTextAreaElement>('dialog textarea')?.value).toBe('Черновик ответа');
});

it.each(['/appeals', '/platform/appeals'])('assigns original organization work types and can clear them through %s', async endpoint => {
  current.category = '';
  await act(async () => {root.render(<MemoryRouter><OwnerAppeals organization endpoint={endpoint}/></MemoryRouter>); await tick();});
  expect(element.querySelector('.appeal-list-title')!.textContent).toBe('Мусор');
  await act(async () => {element.querySelector<HTMLButtonElement>('.owner-appeal-card-open')!.click(); await tick();});
  expect(element.textContent).toContain('Обработка обращения');
  expect(element.querySelector('select[name=work_type]')).toBeNull();
  await clickButton('Редактировать');
  let select = element.querySelector<HTMLSelectElement>('select[name=work_type]')!;
  expect([...select.options].map(option => option.text)).toEqual(['Не назначен', 'УРНЫ', 'Особая работа организации']);
  expect(element.textContent).not.toContain('Переполненная урна');
  await act(async () => {select.value = 'BIN_EMPTYING'; select.dispatchEvent(new Event('change', {bubbles: true}));});
  await act(async () => {element.querySelector<HTMLButtonElement>('.owner-appeal-edit button')!.click(); await tick();});
  expect(api).toHaveBeenCalledWith(endpoint + '/42', 'PATCH', {category: 'BIN_EMPTYING', status: 'NEW', owner_note: '', expected_version: 1});
  expect(element.querySelector('dialog')).toBeNull();
  expect(element.querySelector('.appeal-processing-summary')?.textContent).toContain('УРНЫ');
  await clickButton('Редактировать');
  expect(element.querySelector<HTMLSelectElement>('select[name=work_type]')!.value).toBe('BIN_EMPTYING');
  expect(element.querySelector('.appeal-detail-header h1')!.textContent).toContain('Мусор');
  select = element.querySelector<HTMLSelectElement>('select[name=work_type]')!;
  await act(async () => {select.value = ''; select.dispatchEvent(new Event('change', {bubbles: true}));});
  await act(async () => {element.querySelector<HTMLButtonElement>('.owner-appeal-edit button')!.click(); await tick();});
  expect(api).toHaveBeenCalledWith(endpoint + '/42', 'PATCH', {category: '', status: 'NEW', owner_note: '', expected_version: 2});
  expect(element.querySelector('.appeal-processing-summary')?.textContent).toContain('Не назначен');
});

it('saves the executor deadline and task edits together from the settings dialog', async () => {
  Object.assign(current, {status: 'ASSIGNED', source: 'admin', subject: 'Уборка двора', inspector_due_date: '2030-12-31',
    task: {id: 1, operator_id: 7, operator_name: 'Исполнитель', status: 'ASSIGNED', photos: [], due_date: null}});
  await act(async () => {root.render(<MemoryRouter><OwnerAppeals organization endpoint="/appeals"/></MemoryRouter>); await tick();});
  await act(async () => {element.querySelector<HTMLButtonElement>('.owner-appeal-card-open')!.click(); await tick();});
  await clickButton('Редактировать');
  const deadline = element.querySelector<HTMLInputElement>('dialog input[type=date]')!;
  expect(deadline.max).toBe('2030-12-31');
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(deadline, '2030-12-15');
    deadline.dispatchEvent(new Event('input', {bubbles: true}));
  });
  await clickButton('Сохранить');
  expect(api).toHaveBeenCalledWith('/appeals/42', 'PATCH', {due_date: '2030-12-15', status: 'ASSIGNED', owner_note: '', expected_version: 1});
});

it.each(['operator', 'inspector', 'archived'])('does not offer work type editing for %s', async role => {
  if (role === 'operator') current = {...current, can_manage: false, can_execute: true};
  if (role === 'archived') current = {...current, archived_at: '2026-10-29T12:00:00Z'};
  await act(async () => {root.render(<MemoryRouter><OwnerAppeals organization endpoint="/appeals" readOnly={role === 'inspector'}/></MemoryRouter>); await tick();});
  await act(async () => {element.querySelector<HTMLButtonElement>('.owner-appeal-card-open')!.click(); await tick();});
  expect(element.querySelector('select[name=work_type]')).toBeNull();
  expect(vi.mocked(api).mock.calls.some(([path]) => path.endsWith('/work-types'))).toBe(false);
});

it('shows operators only the execution deadline in their list and task', async () => {
  Object.assign(current, {can_execute: true, can_manage: false, operator_name: 'Иван Исполнитель', inspector_due_date: '2030-12-31',
    submitted_by_inspector_name: 'Проверяющий', status: 'ASSIGNED', due_date: '2030-12-15',
    task: {id: 1, status: 'ASSIGNED', operator_id: 7, operator_name: 'Иван Исполнитель', photos: [], due_date: '2030-12-15'}});
  await act(async () => {root.render(<MemoryRouter><OwnerAppeals organization endpoint="/appeals"/></MemoryRouter>); await tick();});
  expect(element.textContent).toContain('15.12.2030');
  expect(element.textContent).not.toContain('Иван Исполнитель');
  expect(element.textContent).not.toContain('31.12.2030');
  await act(async () => {element.querySelector<HTMLButtonElement>('.owner-appeal-card-open')!.click(); await tick();});
  await act(async () => {element.querySelector<HTMLButtonElement>('#appeal-tab-executor')!.click();});
  expect(element.textContent).toContain('15.12.2030');
  expect(element.textContent).not.toContain('Иван Исполнитель');
  expect(element.textContent).not.toContain('31.12.2030');
});

it('keeps the selected work type and note after a version conflict', async () => {
  const original = vi.mocked(api).getMockImplementation()!;
  vi.mocked(api).mockImplementation(async (path, method, ...args) => {
    if (method === 'PATCH') throw new ApiError(409, 'Обращение изменилось. Обновите карточку.');
    return original(path, method, ...args);
  });
  await act(async () => {root.render(<MemoryRouter><OwnerAppeals organization endpoint="/appeals"/></MemoryRouter>); await tick();});
  await act(async () => {element.querySelector<HTMLButtonElement>('.owner-appeal-card-open')!.click(); await tick();});
  await clickButton('Редактировать');
  const select = element.querySelector<HTMLSelectElement>('select[name=work_type]')!;
  const note = element.querySelector<HTMLTextAreaElement>('.owner-appeal-edit textarea')!;
  await act(async () => {
    select.value = 'BIN_EMPTYING'; select.dispatchEvent(new Event('change', {bubbles: true}));
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!.call(note, 'Проверить урну');
    note.dispatchEvent(new Event('input', {bubbles: true}));
  });
  await act(async () => {element.querySelector<HTMLButtonElement>('.owner-appeal-edit button')!.click(); await tick();});
  expect(element.textContent).toContain('Обращение изменилось');
  expect(select.value).toBe('BIN_EMPTYING'); expect(note.value).toBe('Проверить урну');
});

it.each([
  ['administrator', '/appeals', false], ['operator', '/appeals', false],
  ['inspector', '/inspection/organizations/one/appeals', true], ['owner', '/platform/appeals', false],
] as const)('searches appeal text and dates for the %s and preserves archive and status filters', async (_role, endpoint, readOnly) => {
  await act(async () => {root.render(<MemoryRouter><OwnerAppeals organization endpoint={endpoint} readOnly={readOnly}/></MemoryRouter>); await tick();});
  const input = element.querySelector<HTMLInputElement>('input[type=search]')!;
  const submit = async (query: string) => {
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, query);
      input.dispatchEvent(new Event('input', {bubbles: true}));
    });
    await act(async () => {element.querySelector('form[role=search]')!.dispatchEvent(new Event('submit', {bubbles: true, cancelable: true})); await tick();});
  };
  const lastSearch = () => vi.mocked(api).mock.calls.filter(([path]) => path.startsWith(endpoint + '?')).at(-1)![0];
  for (const query of ['Мусор у входа', '21 10 2026', 'ОБ-000042']) {
    await submit(query);
    expect(new URLSearchParams(lastSearch().split('?')[1]).get('q')).toBe(query);
    expect(new URLSearchParams(lastSearch().split('?')[1]).get('page')).toBe('1');
  }
  await act(async () => {element.querySelectorAll<HTMLButtonElement>('[role=tab]')[1].click(); await tick();});
  await act(async () => {
    const status = element.querySelector<HTMLSelectElement>('.appeal-list-filters select[name=status]')!;
    status.value = 'SPAM'; status.dispatchEvent(new Event('change', {bubbles: true})); await tick();
  });
  expect(Object.fromEntries(new URLSearchParams(lastSearch().split('?')[1]))).toMatchObject({q: 'ОБ-000042', archived: 'true', status: 'SPAM', page: '1'});
  await act(async () => {element.querySelector<HTMLButtonElement>('[aria-label="Очистить поиск"]')!.click(); await tick();});
  const params = new URLSearchParams(lastSearch().split('?')[1]);
  expect(params.has('q')).toBe(false); expect(params.get('status')).toBe('SPAM'); expect(params.get('archived')).toBe('true');
});

it('keeps editing behind a dialog and retains the chat draft when switching tabs', async () => {
  Object.assign(current, {source: 'admin', subject: 'Проверить уборку'});
  await act(async () => {root.render(<MemoryRouter><OwnerAppeals organization endpoint="/appeals"/></MemoryRouter>); await tick();});
  await act(async () => {element.querySelector<HTMLButtonElement>('.owner-appeal-card-open')!.click(); await tick();});
  const request = element.querySelector<HTMLElement>('#appeal-panel-request')!;
  const work = element.querySelector<HTMLElement>('#appeal-panel-work')!;
  expect(request.hidden).toBe(false); expect(work.hidden).toBe(true);
  expect(request.textContent).toContain('Проверить уборку');
  expect(request.querySelector('.appeal-processing-summary')).not.toBeNull();
  expect(element.querySelector('dialog')).toBeNull();
  await act(async () => {element.querySelector<HTMLButtonElement>('#appeal-tab-executor')!.click();});
  expect(request.hidden).toBe(true); expect(work.hidden).toBe(false);
  expect(work.textContent).toContain('Проверить уборку');
  expect(work.textContent).toContain('Сургут, Сквер');
  await clickButton('Редактировать');
  expect(element.querySelector('dialog[open] .owner-appeal-edit')).not.toBeNull();
  await act(async () => {element.querySelector<HTMLButtonElement>('dialog header button')!.click();});
  const field = element.querySelector<HTMLTextAreaElement>('[aria-label="Сообщение по обращению"]')!;
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!.call(field, 'Неотправленное сообщение');
    field.dispatchEvent(new Event('input', {bubbles: true}));
  });
  await act(async () => {element.querySelector<HTMLButtonElement>('#appeal-tab-request')!.click();});
  expect(request.hidden).toBe(false); expect(work.hidden).toBe(true);
  await act(async () => {element.querySelector<HTMLButtonElement>('#appeal-tab-executor')!.click();});
  expect(field.value).toBe('Неотправленное сообщение');
  expect(vi.mocked(api).mock.calls.filter(([, method]) => method === 'POST')).toHaveLength(0);
});

it('shows citizen requests and the final answer to inspectors without processing controls or chat', async () => {
  Object.assign(current, {status: 'RESOLVED', public_response: 'Площадку убрали, работу приняли.', is_final: true});
  await act(async () => {root.render(<MemoryRouter><OwnerAppeals organization endpoint="/inspection/organizations/one/appeals" readOnly/></MemoryRouter>); await tick();});
  await act(async () => {element.querySelector<HTMLButtonElement>('.owner-appeal-card-open')!.click(); await tick();});
  expect(element.textContent).toContain('Итоговый ответ администратора');
  expect(element.textContent).toContain('Площадку убрали, работу приняли.');
  expect(element.querySelector('#appeal-tab-executor')).toBeNull();
  expect(element.querySelector('#appeal-tab-inspector')).toBeNull();
  expect(element.querySelector('.appeal-discussion')).toBeNull();
  expect(vi.mocked(api).mock.calls.some(([path]) => path.includes('/events'))).toBe(false);
});

it('keeps separate inspector and executor chats and preserves both drafts when switching workspaces', async () => {
  Object.assign(current, {submitted_by_inspector_name: 'Проверяющий', is_public: false, status: 'ASSIGNED', task: {id:1, operator_id:2, operator_name:'Оператор', status:'ASSIGNED', result_comment:'', photos:[], created_at:current.created_at}});
  await act(async () => {root.render(<MemoryRouter><OwnerAppeals organization endpoint="/appeals"/></MemoryRouter>); await tick();});
  await act(async () => {element.querySelector<HTMLButtonElement>('.owner-appeal-card-open')!.click(); await tick();});
  await act(async () => {element.querySelector<HTMLButtonElement>('#appeal-tab-executor')!.click();});
  const checking = element.querySelector<HTMLTextAreaElement>('[aria-label="Чат с проверяющим"] textarea')!;
  const executor = element.querySelector<HTMLTextAreaElement>('[aria-label="Чат с исполнителем"] textarea')!;
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!.call(checking, 'Уточнение проверяющему');
    checking.dispatchEvent(new Event('input', {bubbles:true}));
  });
  await act(async () => {[...element.querySelectorAll<HTMLButtonElement>('[role=tab]')].find(button => button.textContent === 'Работа с исполнителем')!.click();});
  expect(checking.isConnected).toBe(true);
  expect(checking.value).toBe('Уточнение проверяющему');
  expect(executor.disabled).toBe(false);
  expect(vi.mocked(api).mock.calls.some(([path]) => path === '/appeals/42/events?channel=inspector')).toBe(true);
  expect(vi.mocked(api).mock.calls.some(([path]) => path === '/appeals/42/events?channel=executor')).toBe(true);
});

it('puts separate chat badges on the top tabs and clears only the answered channel', async () => {
  Object.assign(current, {submitted_by_inspector_name:'Проверяющий', is_public:false, task:{id:1,operator_id:2,operator_name:'Оператор',status:'ASSIGNED',result_comment:'',photos:[]}});
  const original = vi.mocked(api).getMockImplementation()!;
  const counts = {inspector:2,executor:3};
  vi.mocked(api).mockImplementation(async (path, method, body, ...args) => {
    if (path.includes('/events?')) return {items:[], has_more:false, can_comment:true, unanswered_comments:counts[path.includes('channel=inspector') ? 'inspector' : 'executor']};
    if (path.endsWith('/comments') && method === 'POST') counts[(body as {channel:'inspector'|'executor'}).channel] = 0;
    return original(path,method,body,...args);
  });
  await act(async () => {root.render(<MemoryRouter><OwnerAppeals organization endpoint="/appeals"/></MemoryRouter>); await tick();});
  await act(async () => {element.querySelector<HTMLButtonElement>('.owner-appeal-card-open')!.click(); await tick();});
  expect(element.querySelector('#appeal-tab-inspector .appeal-tab-count')?.textContent).toBe('2');
  expect(element.querySelector('#appeal-tab-executor .appeal-tab-count')?.textContent).toBe('3');
  expect(element.textContent).not.toContain('Работа с обращением');
  await act(async () => {element.querySelector<HTMLButtonElement>('#appeal-tab-inspector')!.click();});
  const text = element.querySelector<HTMLTextAreaElement>('[aria-label="Чат с проверяющим"] textarea')!;
  await act(async () => {Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value')!.set!.call(text,'Приняли'); text.dispatchEvent(new Event('input',{bubbles:true}));});
  await act(async () => {element.querySelector<HTMLButtonElement>('[aria-label="Чат с проверяющим"] form button[type=submit], [aria-label="Чат с проверяющим"] form button.primary')!.click(); await tick();});
  expect(element.querySelector('#appeal-tab-inspector .appeal-tab-count')).toBeNull();
  expect(element.querySelector('#appeal-tab-executor .appeal-tab-count')?.textContent).toBe('3');
});

it.each(['operator','inspector','administrator'])('shares the citizen page and preserves the source filter in the archive for %s', async role => {
  Object.assign(current, {can_manage:role === 'administrator',can_execute:role === 'operator'});
  const original = vi.mocked(api).getMockImplementation()!;
  vi.mocked(api).mockImplementation(async (...args) => {const result = await original(...args); return args[0].includes('?page=') ? {...result as object,public_url:'https://signal.example/'} : result;});
  await act(async () => {root.render(<MemoryRouter><OwnerAppeals organization endpoint="/appeals" readOnly={role === 'inspector'}/></MemoryRouter>); await tick();});
  expect(element.querySelector('a[href="https://signal.example/"]')).not.toBeNull();
  await act(async () => {const select = element.querySelector<HTMLSelectElement>('select[name=source]')!; select.value='inspector'; select.dispatchEvent(new Event('change',{bubbles:true})); await tick();});
  await act(async () => {[...element.querySelectorAll<HTMLButtonElement>('[role=tab]')].find(button => button.textContent === 'Архив')!.click(); await tick();});
  const query = vi.mocked(api).mock.calls.filter(([path]) => path.includes('?page=')).at(-1)![0];
  expect(Object.fromEntries(new URLSearchParams(query.split('?')[1]))).toMatchObject({source:'inspector',archived:'true'});
});

it('opens a shared task URL and returns to its list without retaining the task parameter', async () => {
  await act(async () => {
    root.render(<MemoryRouter initialEntries={['/appeals?appeal=42']}><OwnerAppeals organization endpoint="/appeals"/></MemoryRouter>);
    await tick();
  });
  expect(vi.mocked(api).mock.calls.some(([path]) => path === '/appeals/42')).toBe(true);
  expect(element.querySelector('h1')?.textContent).toContain('ОБ-000042');
  expect(document.activeElement).toBe(element.querySelector('h1'));
  await act(async () => element.querySelector<HTMLButtonElement>('.owner-appeal-back')!.click());
  expect(element.querySelector('#appeal-row-42')).not.toBeNull();
});

it('returns keyboard focus to the task that was opened from the list', async () => {
  await act(async () => {root.render(<MemoryRouter><OwnerAppeals organization endpoint="/appeals"/></MemoryRouter>); await tick();});
  await act(async () => {element.querySelector<HTMLButtonElement>('#appeal-row-42')!.click(); await tick();});
  await act(async () => element.querySelector<HTMLButtonElement>('.owner-appeal-back')!.click());
  expect(document.activeElement?.id).toBe('appeal-row-42');
});

it('keeps the chat draft when the open task is refreshed at a newer version', async () => {
  await act(async () => {root.render(<MemoryRouter initialEntries={['/appeals?appeal=42']}><OwnerAppeals organization endpoint="/appeals"/></MemoryRouter>); await tick();});
  await act(async () => element.querySelector<HTMLButtonElement>('#appeal-tab-executor')!.click());
  const draft = element.querySelector<HTMLTextAreaElement>('[aria-label="Сообщение по обращению"]')!;
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!.call(draft, 'Черновик');
    draft.dispatchEvent(new Event('input', {bubbles: true}));
  });
  current = {...current, version: current.version + 1};
  await act(async () => {window.dispatchEvent(new Event('refresh-appeals')); await tick();});
  expect(element.querySelector('[aria-label="Сообщение по обращению"]')).toBe(draft);
  expect(draft.value).toBe('Черновик');
});

it('returns from the shared photos page with the answer and checked photo still in the closing form', async () => {
  const fallback = vi.mocked(api).getMockImplementation()!;
  vi.mocked(api).mockImplementation(async (path, ...args) => {
    if (path.startsWith('/photos/filter-counts')) return null;
    if (path.startsWith('/photos?')) return {items: [{id: 10, preview_url: '/preview/10',
      received_at: '2026-11-09T09:00:00Z', status: 'ACCEPTED'}], page: 1, page_size: 20, total: 1};
    return fallback(path, ...args);
  });
  const user = {id: 1, role: 'ADMIN_OPERATOR', permissions: ['photos_view']} as User;
  const meta = {organization: {id: 'one'}, today: '2026-11-09', work_types: [], districts: [],
    chats: [], statuses: [], operators: []} as unknown as Meta;
  await act(async () => {
    root.render(<MemoryRouter initialEntries={['/appeals?appeal=42&tab=executor']}>
      <AppContextProvider value={{user, meta, refresh: async () => {}, notify: () => {}, updateUser: () => {}}}>
        <ResponsePhotoDraftProvider><Routes>
          <Route path="/appeals" element={<OwnerAppeals organization canAttachPhotos/>}/>
          <Route path="/photos" element={<PhotoList/>}/>
        </Routes></ResponsePhotoDraftProvider>
      </AppContextProvider>
    </MemoryRouter>);
    await tick();
  });
  await clickButton('Закрыть обращение');
  await act(async () => {
    const answer = element.querySelector<HTMLTextAreaElement>('dialog textarea')!;
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!.call(answer, 'Проверено');
    answer.dispatchEvent(new Event('input', {bubbles: true}));
    element.querySelector<HTMLButtonElement>('dialog [aria-label="Прикрепить фото"]')!.click();
  });
  await clickButton('Общие фотографии');
  expect(element.querySelector('dialog')).toBeNull();
  await act(async () => element.querySelector<HTMLInputElement>('[aria-label="Выбрать фото №10"]')!.click());
  await clickButton('Добавить в ответ');
  expect(element.querySelector<HTMLTextAreaElement>('dialog textarea')?.value).toBe('Проверено');
  expect(element.querySelector('dialog img[src="/preview/10"]')).not.toBeNull();
  expect(vi.mocked(api).mock.calls.some(([path, method]) => method === 'POST' && /close$|photo-comments$/.test(path))).toBe(false);
});

it('links the appeal map to a separate browser tab', async () => {
  current.photos = [{...row.photos[0], ...{stamp_latitude: 61, stamp_longitude: 72}}];
  await act(async () => {
    root.render(<MemoryRouter initialEntries={['/appeals?appeal=42']}><OwnerAppeals organization/></MemoryRouter>);
    await tick();
  });
  const link = [...element.querySelectorAll('a')].find(item => item.textContent?.includes('Посмотреть карту с фотографиями'));
  expect(link?.getAttribute('href')).toBe('/appeal-photo-map?endpoint=%2Fappeals&appeal=42');
  expect(link?.target).toBe('_blank');
  expect(element.querySelector('.photo-map-panel')).toBeNull();
});

it('toggles a quick filter while retaining counts for the selected organization', async () => {
  const endpoint = '/inspection/organizations/company/appeals';
  vi.mocked(api).mockImplementation(async path => {
    const filtered = path.includes('quick=overdue');
    return {items: filtered ? [] : [row], total: filtered ? 0 : 1, page: 1, page_size: 20,
      quick_counts: {result: 1, today: 0, overdue: 0}};
  });
  await act(async () => {root.render(<MemoryRouter><OwnerAppeals endpoint={endpoint} readOnly/></MemoryRouter>); await tick();});
  const overdue = [...element.querySelectorAll<HTMLButtonElement>('.appeal-quick-filters button')]
    .find(button => button.textContent?.includes('Просрочено'))!;
  expect(overdue.textContent).toContain('0');
  await act(async () => {overdue.click(); await tick();});
  expect(api).toHaveBeenLastCalledWith(endpoint + '?page=1&quick=overdue', 'GET', undefined, expect.any(AbortSignal));
  expect(overdue.getAttribute('aria-pressed')).toBe('true');
  expect(element.textContent).toContain('Ничего не найдено');
  await act(async () => {overdue.click(); await tick();});
  expect(api).toHaveBeenLastCalledWith(endpoint + '?page=1', 'GET', undefined, expect.any(AbortSignal));
  expect(overdue.getAttribute('aria-pressed')).toBe('false');
});
