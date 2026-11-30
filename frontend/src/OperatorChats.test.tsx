// @vitest-environment jsdom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import { unzipSync } from 'fflate';
import OperatorChats from './OperatorChats';
import { api } from './api';

const {refreshUnread, workspace} = vi.hoisted(()=>({refreshUnread:vi.fn(async()=>{}), workspace:{enabled:false}}));
vi.mock('./OperatorChatsProvider',()=>({useOperatorChats:()=>({refreshUnread})}));
vi.mock('./App',()=>({useApp:()=>({user:{id:1},meta:{timezone:'Asia/Yekaterinburg', organization:workspace.enabled?{id:'workspace'}:null}}),ErrorBox:({error}:{error:string})=>error?<p role="alert">{error}</p>:null}));
vi.mock('./api', async importOriginal=>({...await importOriginal<typeof import('./api')>(),api:vi.fn()}));
let unmount:()=>Promise<void> = async()=>{};
afterEach(async()=>{await unmount();workspace.enabled=false;vi.clearAllMocks();});

it('shows the real administrator once when the alternate inbox is empty', async () => {
  (globalThis as {IS_REACT_ACT_ENVIRONMENT?:boolean}).IS_REACT_ACT_ENVIRONMENT = true;
  workspace.enabled = true;
  const element = document.createElement('div');
  document.body.append(element);
  const root = createRoot(element);
  unmount = async () => {await act(async () => root.unmount()); element.remove();};
  vi.mocked(api).mockImplementation(async path => {
    if (path === '/operator-chats') return {items: [{id: 2, name: 'Администратор', role: 'ADMIN_OPERATOR',
      active: true, avatar_url: null, unread: 0, last_message: null, platform_owner_key: 'o:34'}]};
    if (path === '/inspection-admin/owners/contacts') return [
      {key: 'o:34', name: 'Администратор', kind: 'Владелец сервиса', unread: 0, last_message: null, last_message_at: null},
      {key: 'o:35', name: 'Разработчик', kind: 'Владелец сервиса', unread: 0, last_message: null, last_message_at: null},
    ];
    throw new Error(path);
  });
  await act(async () => root.render(<MemoryRouter initialEntries={['/messages']}><OperatorChats/></MemoryRouter>));
  const contacts = [...element.querySelectorAll('.operator-chat-contact')];
  expect(contacts).toHaveLength(2);
  expect(contacts.filter(button => button.textContent?.includes('Администратор'))).toHaveLength(1);
  expect(contacts.some(button => button.textContent?.includes('Разработчик'))).toBe(true);
});

it('preserves operator photo attachments, read acknowledgement and compose controls in the shared view',async()=>{
  (globalThis as {IS_REACT_ACT_ENVIRONMENT?:boolean}).IS_REACT_ACT_ENVIRONMENT=true;
  const element=document.createElement('div');document.body.append(element);const root=createRoot(element);
  unmount=async()=>{await act(async()=>root.unmount());element.remove();};
  vi.mocked(api).mockImplementation(async(path)=>{
    if(path==='/operator-chats')return {items:[{id:2,name:'Администратор',role:'ADMIN_OPERATOR',active:true,avatar_url:null,unread:1,last_message:null}],unread:1};
    if(path==='/operator-chats/2/messages')return {items:[{id:10,sender_id:2,recipient_id:1,body:'Посмотрите фото',created_at:'2026-10-25T10:00:00Z',read_at:null,photo:{id:48,available:true,preview_url:'/api/photos/48/preview'}}],has_older:false,peer_read_through_id:0};
    if(path==='/operator-chats/2/read')return {ok:true};
    throw new Error(path);
  });
  await act(async()=>root.render(<MemoryRouter initialEntries={['/messages?with=2']}><OperatorChats/></MemoryRouter>));
  expect(element.querySelector('.operator-message-photo')?.getAttribute('href')).toBe('/photos/48?operator_chat=2');
  expect(element.querySelector('button.chat-message-image img')?.getAttribute('src')).toBe('/api/photos/48/preview');
  expect(element.querySelector('textarea[aria-label="Сообщение"]')).not.toBeNull();
  expect(element.querySelector('.operator-conversation-header')?.textContent).toContain('Администратор');
  expect(api).toHaveBeenCalledWith('/operator-chats/2/read','POST',{through_id:10},expect.any(AbortSignal));
  expect(refreshUnread).toHaveBeenCalled();
});

it('downloads photos from every selected message even when the menu opens on an unselected message', async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const element = document.createElement('div');
  document.body.append(element);
  const root = createRoot(element);
  unmount = async () => {
    await act(async () => root.unmount());
    element.remove();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  };
  const photos = ['/one.jpg', '/two.jpg', '/three.jpg', '/unselected.jpg'];
  const fetchPhoto = vi.fn(async (path: string) => new Response(new Uint8Array([255, 216, 255, 217]), {
    headers: {'Content-Type': path === '/three.jpg' ? 'image/webp' : 'image/jpeg'},
  }));
  vi.stubGlobal('fetch', fetchPhoto);
  const createObjectURL = vi.fn((_blob: Blob | MediaSource) => 'blob:chat-photos');
  vi.stubGlobal('URL', class extends URL {
    static createObjectURL = createObjectURL;
    static revokeObjectURL = vi.fn();
  });
  const save = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
  vi.mocked(api).mockImplementation(async path => {
    if (path === '/operator-chats') return {items: [{id: 2, name: 'Администратор', role: 'ADMIN_OPERATOR', active: true, unread: 0}]};
    if (path === '/operator-chats/2/messages') return {items: [
      {id: 11, screenshots: photos.slice(0, 2)},
      {id: 12, screenshots: photos.slice(2, 3)},
      {id: 13, screenshots: photos.slice(3)},
    ].map(message => ({...message, sender_id: 2, recipient_id: 1, body: '', created_at: '2026-10-25T10:00:00Z', read_at: '2026-10-25T10:00:01Z'}))};
    if (path === '/operator-chats/2/read') return {ok: true};
    throw new Error(path);
  });
  await act(async () => root.render(<MemoryRouter initialEntries={['/messages?with=2']}><OperatorChats/></MemoryRouter>));
  const row = (id: number) => element.querySelector<HTMLElement>(`[data-message-id="${id}"]`)!;
  const menu = (label: string) => [...document.querySelectorAll<HTMLButtonElement>('[role="menuitem"]')]
    .find(button => button.textContent === label)!;
  const contextMenu = (target: HTMLElement) => target.dispatchEvent(new MouseEvent('contextmenu', {bubbles: true, cancelable: true}));
  await act(async () => {contextMenu(row(11));});
  await act(async () => {menu('Выбрать').click();});
  await act(async () => {row(12).click();});
  await act(async () => {contextMenu(row(13).querySelector('button.chat-message-image')!);});
  await act(async () => {menu('Скачать').click();});
  await vi.waitFor(() => expect(save).toHaveBeenCalledOnce());

  expect(fetchPhoto.mock.calls.map(([path]) => path)).toEqual(photos.slice(0, 3));
  expect((save.mock.instances[0] as HTMLAnchorElement).download).toBe('chat-photos.zip');
  const [archive] = createObjectURL.mock.calls[0];
  const bytes = await new Promise<ArrayBuffer>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as ArrayBuffer);
    reader.onerror = () => reject(reader.error);
    reader.readAsArrayBuffer(archive as Blob);
  });
  expect(Object.keys(unzipSync(new Uint8Array(bytes)))).toEqual(['1-chat-11-1.jpg', '2-chat-11-2.jpg', '3-chat-12-1.webp']);
});

it('shows operators and inspectors together and opens the authorized inspection conversation', async () => {
  (globalThis as {IS_REACT_ACT_ENVIRONMENT?:boolean}).IS_REACT_ACT_ENVIRONMENT = true;
  const element = document.createElement('div');
  document.body.append(element);
  const root = createRoot(element);
  unmount = async () => {await act(async () => root.unmount()); element.remove();};
  const date = '2026-10-25T10:00:00Z';
  vi.mocked(api).mockImplementation(async path => {
    if (path === '/operator-chats') return {items: [{id: 2, name: 'Оператор', role: 'OPERATOR',
      active: true, avatar_url: null, unread: 0, last_message: null}]};
    if (path === '/inspection-admin/contacts') return [{key: 'i:2', name: 'Проверяющий', kind: 'Проверяющий',
      organization_name: 'Проверяющая группа', unread: 1, last_message: 'Есть замечание', last_message_at: date}];
    if (path === '/inspection-admin/messages?peer=i%3A2') return {items: [{id: 1, body: 'Есть замечание',
      outgoing: false, created_at: date, read_at: null}], next_before_id: null, peer_read_through_id: 0};
    if (path === '/inspection-admin/messages/read?peer=i%3A2') return {ok: true};
    throw new Error(path);
  });
  await act(async () => root.render(<MemoryRouter initialEntries={['/messages']}><OperatorChats includeInspectors/></MemoryRouter>));
  const contacts = [...element.querySelectorAll<HTMLButtonElement>('.operator-chat-contact')];
  expect(contacts).toHaveLength(2);
  await act(async () => contacts.find(button => button.textContent?.includes('Проверяющий'))!.click());
  expect(element.querySelector('[role="log"]')?.textContent).toContain('Есть замечание');
  expect(api).toHaveBeenCalledWith('/inspection-admin/messages/read?peer=i%3A2', 'POST', {through_id: 1}, expect.any(AbortSignal));
});
