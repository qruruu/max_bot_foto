// @vitest-environment jsdom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { expect,it,vi } from 'vitest';
import { api } from '../api';
import InspectionChats from './Chats';
import InspectionOwner from './Owner';
import { OperatorChatsProvider } from '../OperatorChatsProvider';

vi.mock('../api',async importOriginal=>({...await importOriginal<typeof import('../api')>(),api:vi.fn()}));

it('lets the owner choose the role when creating an account and save a new login', async () => {
  (globalThis as {IS_REACT_ACT_ENVIRONMENT?:boolean}).IS_REACT_ACT_ENVIRONMENT = true;
  const element = document.createElement('div');
  document.body.append(element);
  const root = createRoot(element);
  const agency = {id: 'agency', name: 'Администрация', active: true, accounts: 1};
  let existing = {id: 1, name: 'Сотрудник', login: 'employee', active: true, can_create_accounts: false};
  const accounts = '/platform/inspection/agencies/agency/accounts';
  const edit = '/platform/inspection/accounts/1';
  vi.mocked(api).mockImplementation(async (path, method, body) => {
    if (path === '/platform/inspection/agencies') return [agency];
    if (path === accounts) return method === 'POST' ? {} : [existing];
    if (path === edit && method === 'PATCH') {
      existing = {...existing, login: (body as {login: string}).login};
      return existing;
    }
    if (path === edit + '/grants') return [];
    if (path === edit + '/messages') return {items: [], next_before_id: null};
    throw new Error(path);
  });
  const button = (container: Element, label: string) =>
    [...container.querySelectorAll('button')].find(item => item.textContent === label)!;
  const field = (form: Element, label: string) =>
    [...form.querySelectorAll('label')].find(item => item.textContent === label)!.querySelector('input')!;
  const fill = (input: HTMLInputElement, value: string) => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, value);
    input.dispatchEvent(new Event('input', {bubbles: true}));
  };
  try {
    await act(async () => root.render(<InspectionOwner organizations={[]}/>));
    await act(async () => button(element, 'Открыть').click());
    const create = element.querySelector('form')!;
    const role = create.querySelector('select')!;
    expect(role.value).toBe('USER');
    await act(async () => {
      fill(field(create, 'Имя'), 'Новый администратор');
      fill(field(create, 'Логин'), 'new-admin');
      fill(field(create, 'Пароль'), 'local-test-password');
      role.value = 'ADMIN';
      role.dispatchEvent(new Event('change', {bubbles: true}));
    });
    await act(async () => button(create, 'Создать аккаунт').click());
    expect(api).toHaveBeenCalledWith(accounts, 'POST', {
      name: 'Новый администратор', login: 'new-admin', password: 'local-test-password', role: 'ADMIN',
    });
    await act(async () => button(element, 'Управлять').click());
    const form = [...element.querySelectorAll('form')].find(item => item.textContent?.includes('Новый пароль'))!;
    expect(field(form, 'Логин').value).toBe('employee');
    await act(async () => fill(field(form, 'Логин'), 'employee-new'));
    await act(async () => button(form, 'Сохранить').click());
    expect(api).toHaveBeenCalledWith(edit, 'PATCH', {name: 'Сотрудник', login: 'employee-new'});
    expect(element.querySelector('table small')?.textContent).toBe('employee-new');
  } finally {
    await act(async () => root.unmount());
    element.remove();
    vi.mocked(api).mockReset();
  }
});

it('lets the owner read and reply in a separate inspector conversation',async()=>{
  (globalThis as {IS_REACT_ACT_ENVIRONMENT?:boolean}).IS_REACT_ACT_ENVIRONMENT=true;
  const element=document.createElement('div');document.body.append(element);const root=createRoot(element);
  vi.mocked(api).mockImplementation(async(path,method)=>{
    if(path==='/platform/inspection/agencies')return [];
    if(path.endsWith('/chat/unread'))return {unread:1};
    if(path.endsWith('/chat/contacts'))return [{key:'i:2',name:'Проверяющий',kind:'Проверяющий',organization_name:'Группа',unread:1,last_message:null}];
    if(path.includes('/chat/messages/read?'))return {ok:true};
    if(path.includes('/chat/messages?')){const item={id:1,body:method==='POST'?'Ответ владельца':'Вопрос',created_at:'2026-10-26T10:00:00Z',outgoing:method==='POST',read_at:null};return method==='POST'?item:{items:[item],next_before_id:null,has_newer:false,peer_read_through_id:0};}
    throw new Error(path);
  });
  try{
    await act(async()=>root.render(<MemoryRouter initialEntries={['/?section=inspectors&inspection_tab=messages&with=i%3A2']}><OperatorChatsProvider endpoint="/platform/inspection/chat/unread"><InspectionChats base="/platform/inspection/chat"/></OperatorChatsProvider></MemoryRouter>));
    expect(element.querySelector('.operator-message-list')?.textContent).toContain('Вопрос');
    const field=element.querySelector('textarea')!;
    await act(async()=>{Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value')!.set!.call(field,'Ответ владельца');field.dispatchEvent(new Event('input',{bubbles:true}));});
    await act(async()=>field.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true})));
    expect(api).toHaveBeenCalledWith('/platform/inspection/chat/messages?peer=i%3A2','POST',{body:'Ответ владельца',client_id:expect.any(String)});
    const message = element.querySelector('[data-message-id="1"]')!;
    expect(message.querySelector('button[aria-label*="Переслать"]')).toBeNull();
    await act(async () => {message.dispatchEvent(new MouseEvent('contextmenu', {bubbles: true, cancelable: true}));});
    expect(document.querySelector('[role="menu"]')?.textContent).toContain('Переслать');
  }finally{await act(async()=>root.unmount());element.remove();vi.mocked(api).mockReset();}
});
