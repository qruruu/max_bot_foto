import LinkedText from '../LinkedText';
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { Archive, ArchiveRestore, ArrowLeft, ArrowUpRight, Building2, CalendarDays, Camera, ChevronDown, ChevronLeft, ChevronRight, Copy, FilterX, Inbox, LockKeyhole, MapPin, Maximize2, MessageCircle, Paperclip, Plus, RefreshCw, Search, Send, Settings, UserRound, Users, X } from 'lucide-react';
import { api, query as urlQuery } from '../api';
import AppealActions from './AppealActions';
import AppealModal from './AppealModal';
import ResponsePhotoGallery from './ResponsePhotoGallery';
import TaskDocuments from './TaskDocuments';
import { useResponsePhotoDraft } from './ResponsePhotoDraft';
import type { ResponsePhotoDraft } from './ResponsePhotoDraft';
import AdminTaskForm from './AdminTaskForm';
import type { WorkflowAppeal } from './AppealActions';
import AppealDiscussion from './AppealDiscussion';
import AppealForward, { AppealForwardMenu, MAX_SHARED_TASKS, type AppealMenuTarget } from './AppealForward';
import { workspaceUrl } from '../workspace';
import AppealLocation from './AppealLocation';
import AppealStatistics from './AppealStatistics';
import AppealSourceFilter from './AppealSourceFilter';
import type { AppealSource } from './AppealSourceFilter';
import type { AppealFilterOptions } from './AppealStatistics';
import { SignalShare } from './AppealShare';
import { appealStatuses } from './Wall';
import { hasAppealDecision, isFinalAppeal } from './statuses';
import './owner-appeals.css';

type Status = 'NEW' | 'IN_REVIEW' | 'ASSIGNED' | 'IN_PROGRESS' | 'COMPLETED' | 'REJECTED' | 'CANCELLED' | 'RESOLVED' | 'DECLINED' | 'SPAM';
type Appeal = {id: number; number: string; city: string; address: string; place: string; category: string; subject?: string; description: string;
  organization_id: string | null; organization_name: string; work_type_name: string;
  organization_hint: string; contact: string; photo_count: number; status: Status; owner_note: string; version: number;
  created_at: string; updated_at: string; preview_url: string; source?: AppealSource; submitted_by_inspector_name?: string; unanswered_comments?: number;
  parent_id?: number | null; inspector_due_date?: string | null; child_count?: number; due_date?: string | null; operator_name?: string; overdue?: boolean; can_share?: boolean};
type Photo = {stamp_latitude?: number | null; stamp_longitude?: number | null; stamp_pending?: boolean; id: string; url: string; preview_url: string; original_url: string; captured_at: string; latitude: number; longitude: number; accuracy: number};
type Detail = Appeal & WorkflowAppeal & {photos: Photo[]; cancelled_by_inspector?: boolean; latitude?: number; longitude?: number; yandex_maps_api_key?: string};
const quickChoices = {result: 'Есть результат', today: 'Срок сегодня', overdue: 'Просрочено'} as const;
type QuickFilter = keyof typeof quickChoices;
type Page = {quick_counts?: Record<QuickFilter, number>; items: Appeal[]; total: number; page: number; page_size: number; categories: Record<string, string>; public_url: string; yandex_maps_api_key?: string; can_manage?: boolean; can_execute?: boolean; filter_options?: AppealFilterOptions};
type WorkType = {code: string; name: string};
const statuses = appealStatuses;
const moment = (value: string) => new Date(value).toLocaleString('ru-RU', {dateStyle: 'short', timeStyle: 'short'});

export default function OwnerAppeals({organization = false, endpoint: customEndpoint, readOnly = false, sharedOnly = false, canAttachPhotos = false, refreshKey = 0, onCreate, composer}: {
  organization?: boolean; endpoint?: string; readOnly?: boolean; sharedOnly?: boolean; canAttachPhotos?: boolean; refreshKey?: number; onCreate?: () => void; composer?: ReactNode;
}) {
  const endpoint = customEndpoint || (organization ? '/appeals' : '/platform/appeals');
  const [sharingOpen, setSharingOpen] = useState(false);
  const [editing, setEditing] = useState(false);
  const [creatingTask, setCreatingTask] = useState(false);
  const [data, setData] = useState<Page | null>(null), [status, setStatus] = useState(''), [page, setPage] = useState(1);
  const [detail, setDetail] = useState<Detail | null>(null);
  const [params, setParams] = useSearchParams();
  const location = useLocation(), navigate = useNavigate();
  const responseDraft = useResponsePhotoDraft();
  const appealParam = params.get('appeal') || '';
  const selected = /^[1-9]\d*$/.test(appealParam) && Number(appealParam) <= 2147483647 ? Number(appealParam) : null;
  const listPosition = useRef<{id: number; scrollY: number} | null>(null);
  const detailHeading = useRef<HTMLHeadingElement>(null);
  const focusedCard = useRef<number | null>(null);
  const [copyStatus, setCopyStatus] = useState('');
  const [taskMenu, setTaskMenu] = useState<AppealMenuTarget | null>(null);
  const [selectedTasks, setSelectedTasks] = useState<number[]>([]);
  const [forwardTasks, setForwardTasks] = useState<number[]>([]);
  const [forwardStatus, setForwardStatus] = useState('');
  const [nextStatus, setNextStatus] = useState<Status>('NEW'), [note, setNote] = useState('');
  const [editDueDate, setEditDueDate] = useState('');
  const [subject, setSubject] = useState(''), [description, setDescription] = useState('');
  const [workType, setWorkType] = useState(''), [workTypes, setWorkTypes] = useState<WorkType[] | null>(null);
  const [workTypesError, setWorkTypesError] = useState('');
  const [error, setError] = useState(''), [busy, setBusy] = useState(false), [revision, setRevision] = useState(0);
  const [archived, setArchived] = useState(false);
  const [showStatistics, setShowStatistics] = useState(false), [categoryFilter, setCategoryFilter] = useState(''), [operatorFilter, setOperatorFilter] = useState(''), [deadlineFilter, setDeadlineFilter] = useState('any');
  const [quickFilter, setQuickFilter] = useState<QuickFilter | ''>('');
  const [source, setSource] = useState<AppealSource>('all');
  const [filterOptions, setFilterOptions] = useState<AppealFilterOptions | null>(null);
  const [selectedResponsePhotos, setSelectedResponsePhotos] = useState<string[]>([]);
  const [detailTab, setDetailTab] = useState<'request' | 'inspector' | 'executor'>('request');
  const [unread, setUnread] = useState({inspector:0, executor:0});
  useEffect(() => {setUnread({inspector:0, executor:0});}, [selected, endpoint]);
  const [descriptionOpen, setDescriptionOpen] = useState(false);
  const [requestedTab, setRequestedTab] = useState<typeof detailTab>(() => params.get('tab') === 'inspector' ? 'inspector' : params.get('tab') === 'executor' ? 'executor' : 'request');
  useEffect(() => {setDetailTab(requestedTab); setRequestedTab('request'); setDescriptionOpen(false); setEditing(false); setCopyStatus(''); setSelectedResponsePhotos([]);}, [selected, endpoint]);
  const [search, setSearch] = useState(''), [query, setQuery] = useState('');
  const active = useRef(true);
  useEffect(() => {active.current = true; return () => {active.current = false;};}, []);
  useEffect(() => {
    const timer = window.setTimeout(() => {setQuery(search.trim()); setPage(1);}, 300);
    return () => window.clearTimeout(timer);
  }, [search]);
  useEffect(() => {
    if (sharedOnly) return;
    const controller = new AbortController(); setError(''); setData(null); let refreshing = false;
    async function refresh(initial = false) {
      if (refreshing || document.hidden && !initial) return;
      refreshing = true;
      try {
        const params = new URLSearchParams({page: String(page)});
        if (source !== 'all') params.set('source', source);
        if (status) params.set('status', status);
        if (archived) params.set('archived', 'true');
        if (query) params.set('q', query);
        if (categoryFilter) params.set('category', categoryFilter);
        if (operatorFilter) params.set('operator', operatorFilter);
        if (readOnly && quickFilter) params.set('quick', quickFilter);
        if (deadlineFilter !== 'any') params.set('deadline', deadlineFilter);
        const result = await api<Page>(`${endpoint}?${params}`, 'GET', undefined, controller.signal);
        if (controller.signal.aborted) return;
        const lastPage = Math.max(1, Math.ceil(result.total / result.page_size));
        if (page > lastPage) setPage(lastPage);
        else {setData(result); if (result.filter_options) setFilterOptions(result.filter_options);}
      } catch (error) {if (!controller.signal.aborted && initial) setError((error as Error).message);}
      finally {refreshing = false;}
    }
    void refresh(true);
    const changed = () => {void refresh();}, timer = window.setInterval(changed, 10_000);
    for (const event of ['focus', 'online', 'appeal-discussion-changed']) window.addEventListener(event, changed);
    return () => {controller.abort(); window.clearInterval(timer); for (const event of ['focus', 'online', 'appeal-discussion-changed']) window.removeEventListener(event, changed);};
  }, [page, status, archived, query, revision, endpoint, refreshKey, categoryFilter, operatorFilter, deadlineFilter, quickFilter, source, sharedOnly, readOnly]);
  useEffect(() => {setPage(1); setSearch(''); setQuery(''); setCategoryFilter(''); setOperatorFilter(''); setDeadlineFilter('any'); setQuickFilter(''); setFilterOptions(null); setShowStatistics(false); setSource('all');}, [endpoint]);
  useEffect(() => {
    const refresh = () => {setRevision(value => value + 1);};
    window.addEventListener('refresh-appeals', refresh);
    return () => window.removeEventListener('refresh-appeals', refresh);
  }, []);
  useEffect(() => {
    if (selected === null) {setDetail(null); return;}
    const controller = new AbortController(); setError(''); setDetail(current => current?.id === selected ? current : null); setWorkTypes(null); setWorkTypesError('');
    api<Detail>(endpoint + '/' + selected, 'GET', undefined, controller.signal).then(item => {
      if (controller.signal.aborted) return;
      setDetail(item); setNextStatus(item.status); setNote(item.owner_note); setWorkType(item.category); setSubject(item.subject || ''); setDescription(item.description);
      if (!readOnly && item.can_manage !== false && !item.can_execute && !item.archived_at && item.organization_id) {
        void api<WorkType[]>(endpoint + '/' + selected + '/work-types', 'GET', undefined, controller.signal)
          .then(value => {if (!controller.signal.aborted) setWorkTypes(value);})
          .catch(error => {if (!controller.signal.aborted) setWorkTypesError(error.message);});
      }
    }).catch(error => {if (error.name !== 'AbortError') setError(error.message);});
    const timer = readOnly ? window.setInterval(async () => {
      if (document.hidden) return;
      try {
        const item = await api<Detail>(endpoint + '/' + selected, 'GET', undefined, controller.signal);
        if (!controller.signal.aborted) setDetail(current => !current || current.version !== item.version ? item : current);
      } catch { /* Keep the current card when a background refresh fails. */ }
    }, 10_000) : undefined;
    return () => {controller.abort(); window.clearInterval(timer);};
  }, [selected, revision, endpoint, refreshKey, readOnly]);

  const pendingStamps = detail?.id === selected && detail?.photos.some(photo => photo.stamp_pending);
  useEffect(() => {
    if (!pendingStamps || !selected) return;
    const controller = new AbortController();
    const timer = window.setInterval(async () => {
      if (document.hidden) return;
      try {
        const item = await api<Detail>(endpoint + '/' + selected, 'GET', undefined, controller.signal);
        if (!controller.signal.aborted) setDetail(current => current?.id === selected ? {...current, photos: item.photos} : current);
      } catch { /* Retry on the next refresh. */ }
    }, 15000);
    return () => {controller.abort(); window.clearInterval(timer);};
  }, [pendingStamps, selected, endpoint]);

  const appealPath = endpoint + '/' + selected;
  const responsePhotos = detail?.id === selected && <ResponsePhotoGallery key={appealPath} path={appealPath}
    photos={detail.response_photos} selected={selectedResponsePhotos} setSelected={setSelectedResponsePhotos}/>;

  const canEditDeadline = !!detail?.task && !isFinalAppeal(detail)
    && ['ASSIGNED', 'IN_PROGRESS'].includes(detail.task.status) && ['ASSIGNED', 'IN_PROGRESS'].includes(nextStatus);
  const dueDateChanged = canEditDeadline && editDueDate !== (detail?.task?.due_date || '');

  async function save() {
    if (!detail || readOnly) return;
    setBusy(true); setError('');
    try {
      await api(endpoint + '/' + detail.id, 'PATCH', {status: nextStatus, owner_note: note,
        expected_version: detail.version,
        ...(dueDateChanged ? {due_date: editDueDate || null} : {}),
        ...(subject !== (detail.subject || '') ? {subject} : {}),
        ...(description !== detail.description ? {description} : {}),
        ...(workType !== detail.category ? {category: workType} : {})});
      window.dispatchEvent(new Event('appeals-changed'));
      if (active.current) {setEditing(false); setRevision(value => value + 1);}
    } catch (error) {if (active.current) setError((error as Error).message);}
    finally {if (active.current) setBusy(false);}
  }
  async function toggleArchive() {
    if (!detail || busy) return;
    setBusy(true);
    setError('');
    try {
      await api(endpoint + '/' + detail.id + '/archive', 'POST', {
        archived: !detail.personal_archived,
      });
      closeTask();
      setRevision(value => value + 1);
      window.dispatchEvent(new Event('appeals-changed'));
    } catch (reason) {
      setError((reason as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const manageDetail = !!detail && !detail.archived_at && !readOnly && detail.can_manage !== false && !detail.can_execute;
  const taskTitle = detail?.subject?.trim() || 'Задача';
  const taskAddress = detail && ([detail.city, detail.address === 'Без территории' ? '' : detail.address].filter(Boolean).join(', ') || '—');
  const taskContext = detail && <section className="panel appeal-description-panel appeal-task-context">
    <h3>{detail.source === 'admin' || detail.submitted_by_inspector_name ? taskTitle : 'Описание обращения'}</h3>
    <p className="owner-appeal-text"><LinkedText>{detail.description}</LinkedText></p>
    <dl className="appeal-request-facts"><div><dt><MapPin size={18}/>Адрес</dt>
      <dd>{taskAddress}{detail.place && <small>{detail.place}</small>}</dd></div></dl>
  </section>;
  const isTask = detail?.source === 'admin' || !!detail?.submitted_by_inspector_name;
  const editingForm = detail && manageDetail && editing ? <AppealModal title={isTask ? 'Редактирование задачи' : 'Редактирование обращения'}
    close={() => setEditing(false)} busy={busy}><section className="owner-appeal-edit">
    {error && <p className="error" role="alert">{error}</p>}
    {isTask && <>
      <label>Название<input value={subject} maxLength={80} disabled={busy} onChange={event => setSubject(event.target.value)}/></label>
      <label>Описание<textarea value={description} maxLength={4000} rows={4} disabled={busy} onChange={event => setDescription(event.target.value)}/></label>
    </>}
    <div className="appeal-edit-fields">
      {detail.organization_id && <label>Вид работ<select name="work_type" disabled={busy || workTypes === null} value={workType} onChange={event => setWorkType(event.target.value)}>
        <option value="">Не назначен</option>
        {detail.category && !workTypes?.some(work => work.code === detail.category) && <option value={detail.category} disabled>{detail.work_type_name || detail.category}</option>}
        {workTypes?.map(work => <option key={work.code} value={work.code}>{work.name}</option>)}
      </select></label>}
      <label>Состояние<select disabled={busy} value={nextStatus} onChange={event => setNextStatus(event.target.value as Status)}>
        {Object.entries(statuses).filter(([key]) => ['NEW','IN_REVIEW','SPAM'].includes(key) || key === detail.status).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
      </select></label>
    </div>
    {canEditDeadline && <label>Срок исполнения<input type="date" value={editDueDate} disabled={busy}
      max={detail.inspector_due_date || undefined} onChange={event => setEditDueDate(event.target.value)}/></label>}
    {workTypesError && <p className="error" role="alert">{workTypesError}</p>}
    <label>Внутренняя заметка<textarea disabled={busy} rows={3} maxLength={4000} placeholder="Введите заметку по обращению…" value={note} onChange={event => setNote(event.target.value)}/></label>
    <footer><p className="hint">Только для администраторов и владельца сервиса.</p>
      <button className="primary" disabled={busy || (isTask && ((!subject.trim() && subject !== (detail.subject || '')) || !description.trim()))
        || (!dueDateChanged && nextStatus === detail.status && note === detail.owner_note && workType === detail.category
          && subject === (detail.subject || '') && description === detail.description)}
        onClick={() => void save()}>{busy ? 'Сохраняем…' : 'Сохранить'}</button>
    </footer>
  </section></AppealModal> : null;
  const processingSummary = detail && manageDetail ? <section className="panel appeal-processing-summary">
    <h3>Обработка обращения</h3>
    <dl className="appeal-edit-fields">
      <div><dt>Вид работ</dt><dd>{detail.work_type_name || 'Не назначен'}</dd></div>
      <div><dt>Состояние</dt><dd>{statuses[detail.status] || detail.status}</dd></div>
      <div><dt>Внутренняя заметка</dt><dd className="owner-appeal-text"><LinkedText>{detail.owner_note || '—'}</LinkedText></dd></div>
    </dl>
  </section> : null;
  const operatorList = data?.can_execute === true;
  const filterCount = [status, categoryFilter, operatorFilter, quickFilter, deadlineFilter !== 'any', source !== 'all'].filter(Boolean).length;
  const canCreateTask = organization && !readOnly && data?.can_manage === true;
  const manageTask = !!detail && !readOnly && detail.can_manage !== false && !detail.can_execute;
  const canDiscussWithInspector = !sharedOnly && !!detail?.submitted_by_inspector_name && !detail.can_execute && (readOnly || manageTask);
  const showWork = !readOnly || canDiscussWithInspector;
  const inspectionTask = readOnly && !!detail?.submitted_by_inspector_name;
  const inspectorChatTitle = readOnly ? 'Чат с администраторами' : 'Чат с проверяющим';
  const resumedDraft = responseDraft?.current?.appealId === detail?.id ? responseDraft?.current || undefined : undefined;
  function chooseGeneral(draft: ResponsePhotoDraft) {
    if (!responseDraft) return;
    responseDraft.current = draft;
    navigate('/photos?' + urlQuery({attach_task: String(draft.appealId), attach_reply: '1',
      task_channel: detailTab === 'inspector' ? 'inspector' : 'executor', all_dates: '1'}));
  }
  function attachFromArchive(channel: 'inspector' | 'executor') {
    if (!detail) return;
    navigate('/photos?' + urlQuery({attach_task: String(detail.id), task_channel: channel, all_dates: '1'}));
  }

  function openTask(id: number, tab: typeof detailTab = 'request') {
    if (id === selected) {setDetailTab(tab); return;}
    if (selected === null) listPosition.current = {id, scrollY: window.scrollY};
    const next = new URLSearchParams(params);
    next.set('appeal', String(id));
    setRequestedTab(tab);
    setParams(next, {replace: selected !== null, state: {appealFromList: selected === null || !!location.state?.appealFromList}});
  }
  function closeTask() {
    if (location.state?.appealFromList) {navigate(-1); return;}
    if (sharedOnly) {
      const next = new URLSearchParams({with: params.get('with') || ''});
      if (endpoint === '/inspection/shared-appeals') next.set('tab', 'messages');
      navigate((next.has('tab') ? '/inspection?' : '/messages?') + next, {replace: true});
      return;
    }
    const next = new URLSearchParams(params);
    next.delete('appeal');
    setParams(next, {replace: true});
  }
  useLayoutEffect(() => {
    if (selected === null && data && listPosition.current) {
      const position = listPosition.current;
      listPosition.current = null;
      focusedCard.current = null;
      if (window.scrollY !== position.scrollY) window.scrollTo({top: position.scrollY, behavior: 'instant'});
      document.getElementById('appeal-row-' + position.id)?.focus({preventScroll: true});
    } else if (selected !== null && detail?.id === selected && focusedCard.current !== selected) {
      focusedCard.current = selected;
      if (window.scrollY) window.scrollTo({top: 0, behavior: 'instant'});
      detailHeading.current?.focus({preventScroll: true});
    }
  }, [selected, detail?.id, data]);
  async function copyTaskLink() {
    try {await navigator.clipboard.writeText(window.location.href); setCopyStatus('Ссылка скопирована');}
    catch {setCopyStatus('Скопируйте ссылку из адресной строки');}
  }
  function toggleTask(id: number) {
    setSelectedTasks(current => current.includes(id) ? current.filter(value => value !== id)
      : current.length < MAX_SHARED_TASKS ? [...current, id] : current);
  }
  return <section className={`owner-appeals${readOnly ? ' inspector-task-view' : ''}`}>
    {selected === null && <header className="page-header"><h1>{sharedOnly ? 'Пересланные задачи' : showStatistics ? 'Статистика обращений' : 'Обращения'}</h1>
      <div className="appeal-header-actions">
      {!showStatistics && data?.public_url && <button type="button" aria-label="Страница для жителей" aria-expanded={sharingOpen} aria-controls="appeal-public-sharing"
        onClick={() => setSharingOpen(open => !open)}><Users size={16}/><span className="appeal-header-label">Страница для жителей</span><span className="appeal-header-short">Для жителей</span></button>}
      {onCreate && <button className="primary" onClick={onCreate}><Plus size={17}/>Создать задачу</button>}
      {canCreateTask && !creatingTask && <button className="primary" aria-label="Назначить задачу" onClick={() => setCreatingTask(true)}><Plus size={17}/><span className="appeal-header-label">Назначить задачу</span><span className="appeal-header-short">Назначить</span></button>}
      </div>
    </header>}
    {creatingTask && selected === null && <AdminTaskForm endpoint={endpoint + '/internal-tasks'}
      onClose={() => setCreatingTask(false)} onCreated={id => {
        setCreatingTask(false);
        openTask(id);
        setRevision(value => value + 1);
        window.dispatchEvent(new Event('appeals-changed'));
      }}/>}
    {composer}
    {forwardStatus && <p className="hint" role="status">{forwardStatus}</p>}
    {!!forwardTasks.length && <AppealForward endpoint={endpoint} ids={forwardTasks} close={() => setForwardTasks([])}
      sent={() => {setForwardStatus(forwardTasks.length === 1 ? 'Задача переслана' : 'Задачи пересланы'); setForwardTasks([]); setSelectedTasks([]);}}/>}
    {taskMenu && <AppealForwardMenu target={taskMenu} selecting={selectedTasks.length > 0} close={() => setTaskMenu(null)}
      select={() => {if (!selectedTasks.includes(taskMenu.id)) toggleTask(taskMenu.id);}}
      cancel={() => setSelectedTasks([])} forward={() => {setForwardStatus(''); setForwardTasks(selectedTasks.length ? selectedTasks : [taskMenu.id]);}}/>}
    {error && <p className="error" role="alert">{error}</p>}
    {selected !== null ? <>
      <header className="appeal-detail-header">
        <button className="owner-appeal-back" aria-label={sharedOnly ? 'К переписке' : readOnly ? 'К списку' : 'Все обращения'}
          disabled={busy} onClick={() => closeTask()}><ArrowLeft size={16}/><span className="appeal-action-text">{sharedOnly ? 'К переписке' : readOnly ? 'К списку' : 'Все обращения'}</span></button>
        {detail?.id === selected && <><h1 ref={detailHeading} tabIndex={-1}><span>{detail.number}</span>{appealTitle(detail)}</h1><button type="button" className="appeal-copy-link" aria-label="Скопировать ссылку на обращение" title="Скопировать ссылку" onClick={() => void copyTaskLink()}><Copy size={16}/></button>
          {detail.can_share && <button type="button" className="appeal-copy-link" aria-label="Переслать задачу" title="Переслать задачу"
            onClick={() => {setForwardStatus(''); setForwardTasks([detail.id]);}}><Send size={16}/></button>}
          <AppealBadges status={detail.status} messages={data?.items.find(item => item.id === detail.id)?.unanswered_comments ?? detail.unanswered_comments}/>
          <div className="owner-appeal-header-actions">
            {manageDetail && <button disabled={busy} aria-label="Редактировать" title="Редактировать" onClick={() => {
              setNextStatus(detail.status); setNote(detail.owner_note); setWorkType(detail.category);
              setEditDueDate(detail.task?.due_date || '');
              setSubject(detail.subject || ''); setDescription(detail.description); setError(''); setEditing(true);
            }}><Settings size={16}/><span className="appeal-action-text">Редактировать</span></button>}
            {(detail.can_archive || detail.personal_archived) && <button disabled={busy} onClick={() => void toggleArchive()}
              aria-label={detail.personal_archived ? 'Вернуть из архива' : 'Перенести в архив'} title={detail.personal_archived ? 'Вернуть из архива' : 'Перенести в архив'}>
              {detail.personal_archived ? <ArchiveRestore className="appeal-mobile-icon" size={16}/> : <Archive className="appeal-mobile-icon" size={16}/>}
              <span className="appeal-action-text">{detail.personal_archived ? 'Вернуть из архива' : 'Перенести в архив'}</span></button>}
          </div></>}
      </header>
      {editingForm}
      {copyStatus && <p className="hint appeal-copy-status" role="status">{copyStatus}</p>}
      {!detail || detail.id !== selected ? !error && <p className="loading">Открываем обращение…</p> : <>
        <div className="appeal-detail-tabs" role="tablist" aria-label="Разделы обращения" onKeyDown={event => {
          if (showWork && (event.key === 'ArrowLeft' || event.key === 'ArrowRight')) {
            event.preventDefault(); const tabs: ('request' | 'inspector' | 'executor')[] = ['request', ...(canDiscussWithInspector ? ['inspector' as const] : []), ...(!readOnly ? ['executor' as const] : [])];
            const next = tabs[(tabs.indexOf(detailTab) + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length]; setDetailTab(next);
            document.getElementById('appeal-tab-' + next)?.focus();
          }
        }}>
          <button id="appeal-tab-request" role="tab" aria-selected={detailTab === 'request'} aria-controls="appeal-panel-request" tabIndex={detailTab === 'request' ? 0 : -1} onClick={() => setDetailTab('request')}>
            {inspectionTask ? 'О задаче' : 'Заявка'}
            {!!detail.files?.length && <>
              <span className="appeal-tab-documents" aria-hidden="true"><Paperclip size={15}/>{detail.files.length}</span>
              <span className="appeal-sr-only">Прикреплённых документов: {detail.files.length}</span>
            </>}
          </button>
          {canDiscussWithInspector && <button id="appeal-tab-inspector" role="tab" aria-selected={detailTab === 'inspector'} aria-controls="appeal-panel-work" tabIndex={detailTab === 'inspector' ? 0 : -1} onClick={() => setDetailTab('inspector')}>{readOnly ? inspectorChatTitle : 'Работа с проверяющим'}{unread.inspector > 0 && <span className="appeal-tab-count" aria-label={'Сообщений без ответа: ' + unread.inspector}>{unread.inspector}</span>}</button>}
          {!readOnly && <button id="appeal-tab-executor" role="tab" aria-selected={detailTab === 'executor'} aria-controls="appeal-panel-work" tabIndex={detailTab === 'executor' ? 0 : -1} onClick={() => setDetailTab('executor')}>{detail.can_execute ? 'Выполнение задачи' : 'Работа с исполнителем'}{unread.executor > 0 && <span className="appeal-tab-count" aria-label={'Сообщений без ответа: ' + unread.executor}>{unread.executor}</span>}</button>}

        </div>
        <div id="appeal-panel-request" role="tabpanel" aria-labelledby="appeal-tab-request" hidden={showWork && detailTab !== 'request'} className="owner-appeal-detail appeal-request-layout">
          <div className="appeal-request-copy">
            <section className="panel appeal-description-panel"><h3>{detail.source === 'admin' || detail.submitted_by_inspector_name ? taskTitle : 'Описание жителя'}</h3>
              <p className="appeal-source-label">{sourceLabel(detail)}</p>
              <p className={'owner-appeal-text appeal-description' + (descriptionOpen ? ' is-expanded' : '')}><LinkedText>{detail.description}</LinkedText></p>
              {detail.description.length > 450 && <button className="appeal-description-toggle" aria-expanded={descriptionOpen} onClick={() => setDescriptionOpen(value => !value)}>{descriptionOpen ? 'Свернуть текст' : 'Показать весь текст'}<ChevronDown size={15}/></button>}
              <dl className="appeal-request-facts">
                <div><dt><MapPin size={18}/>Адрес:</dt><dd>{taskAddress}{detail.place && <small>{detail.place}</small>}</dd></div>
                <div><dt><Building2 size={17}/>{inspectionTask ? 'Кому передано' : 'Организация'}</dt><dd>{inspectionTask ? recipient(detail) : detail.organization_name || detail.organization_hint || 'Не назначена'}</dd></div>

                {inspectionTask && detail.inspector_due_date && <div><dt><CalendarDays size={17}/>Срок задачи</dt><dd>{deadlineLabel(detail.inspector_due_date)}</dd></div>}
                {detail.source !== 'admin' && !detail.submitted_by_inspector_name && !readOnly && detail.can_manage !== false && !detail.can_execute && <div><dt><UserRound size={18}/>Контакт:</dt><dd>{detail.contact || 'Не оставлен'}</dd></div>}
                <div><dt><CalendarDays size={18}/>Получено:</dt><dd>{moment(detail.created_at)}{detail.personal_archived && <small>В моём архиве</small>}</dd></div>
              </dl>
            </section>
            {!!detail.files?.length && <TaskDocuments files={detail.files}/>}
            {detail.public_response && hasAppealDecision(detail) && <section className="panel"><h3>Итоговый ответ администратора</h3><p className="owner-appeal-text"><LinkedText>{detail.public_response}</LinkedText></p>{responsePhotos}</section>}
            {(detail.parent || !!detail.children?.length) && <section className="panel"><h3>Связанные задачи</h3>{detail.parent && <button onClick={() => openTask(detail.parent!.id)}>Родительская задача {detail.parent.number}</button>}{detail.children?.map(child => <div className="appeal-task" key={child.id}><button onClick={() => openTask(child.id)}>{child.number} · {child.subject}</button><p>{appealStatuses[child.status]}{!readOnly && ' · ' + (child.operator_name || 'Без исполнителя')}{child.due_date ? ' · до ' + new Date(child.due_date + 'T00:00:00').toLocaleDateString('ru-RU') : ''}</p>{(child.result || child.operator_result) && <p className="owner-appeal-text"><LinkedText>{child.result || child.operator_result}</LinkedText></p>}</div>)}</section>}
            {processingSummary}
            {detail.photos.some(p => p.stamp_latitude != null && p.stamp_longitude != null) &&
              <a className="button primary appeal-photo-map-link" target="_blank" rel="noopener noreferrer"
                href={workspaceUrl('/appeal-photo-map?' + new URLSearchParams({endpoint, appeal: String(detail.id)}))}>
                Посмотреть карту с фотографиями
              </a>}
            {!readOnly && <TaskChanges key={detail.id + ':' + detail.version} endpoint={endpoint + '/' + detail.id}/>}
          </div>
          <div className="owner-appeal-photos">
            {detail.photos.length ? detail.photos.map((photo, index) => <section className="panel appeal-resident-photo" key={photo.id}>
              <header><h3>{detail.source === 'admin' ? 'Вложение к задаче' : detail.submitted_by_inspector_name ? 'Фотография от проверяющего' : 'Фотография от жителя'}{detail.photos.length > 1 && <span> · {index + 1} из {detail.photos.length}</span>}</h3></header>
              <div className="appeal-resident-photo-image"><a href={photo.url} target="_blank" rel="noreferrer"><img src={photo.url} alt={`Фотография обращения ${detail.number}, снимок ${index + 1}`}/></a>
                <a className="button" href={photo.original_url || photo.url} target="_blank" rel="noreferrer"><Maximize2 size={15}/>Открыть фотографию</a></div>
            </section>) : null}
            {detail.longitude != null && detail.latitude != null && <AppealLocation longitude={detail.longitude}
              latitude={detail.latitude} apiKey={detail.yandex_maps_api_key || data?.yandex_maps_api_key || ''}/>}
          </div>
        </div>
        {showWork && <div id="appeal-panel-work" role="tabpanel" aria-labelledby={'appeal-tab-' + (detailTab === 'inspector' ? 'inspector' : 'executor')} hidden={detailTab === 'request'}>
          <AppealActions key={detail.id} appeal={detail} responsePhotos={responsePhotos} taskContext={taskContext} chooseGeneral={canAttachPhotos && responseDraft ? chooseGeneral : undefined}
            resumedDraft={resumedDraft} consumeDraft={() => {if (responseDraft) responseDraft.current = null;}} workspace={detailTab === 'executor' ? 'executor' : 'inspector'} endpoint={endpoint} readOnly={readOnly} openTask={openTask} changed={() => setRevision(value => value + 1)}
            inspectorDiscussion={canDiscussWithInspector ? <AppealDiscussion key={detail.id + ':inspector'} endpoint={endpoint + '/' + detail.id} channel="inspector" attachFromArchive={canAttachPhotos ? () => attachFromArchive('inspector') : undefined} forwardToContacts={organization && manageTask} visibleTab={detailTab === 'inspector'} onUnreadChange={count => setUnread(current => current.inspector === count ? current : {...current, inspector:count})} title={inspectorChatTitle} openTask={id => openTask(id, detailTab)} archived={!!detail.archived_at}/> : undefined}
            discussion={!readOnly && detail.children?.length ? <section className="panel"><h3>Переписка по подзадачам</h3><p className="hint">Откройте нужную подзадачу слева. У каждого исполнителя своя переписка, срок и результат.</p></section> : !readOnly ? <AppealDiscussion key={detail.id + ':executor'} endpoint={endpoint + '/' + detail.id} channel="executor" attachFromArchive={canAttachPhotos && detail.task ? () => attachFromArchive('executor') : undefined} forwardToContacts={organization && manageTask} visibleTab={detailTab === 'executor'} onUnreadChange={count => setUnread(current => current.executor === count ? current : {...current, executor:count})} title={detail.can_execute ? 'Чат с администратором' : 'Чат с исполнителем'} openTask={id => openTask(id, detailTab)} readonlyReason={detail.can_manage === false && !detail.can_execute ? 'Обращение доступно для просмотра.' : !detail.task ? 'Переписка откроется после назначения исполнителя. Для подзадач откройте нужную карточку.' : undefined} archived={!!detail.archived_at || (!!detail.submitted_by_inspector_name && !detail.task)}/> : undefined}/>
        </div>}
      </>}
    </> : <>
      {!showStatistics && data && data.public_url && <div id="appeal-public-sharing" hidden={!sharingOpen}><section className="panel owner-appeal-public">
        <Users className="appeal-public-icon" size={36}/><div className="appeal-public-copy"><h2>Страница для жителей</h2><p>Откройте форму подачи обращений для жителей. Скопируйте ссылку или поделитесь в социальных сетях.</p></div>
        <div className="owner-signal-share"><a className="button primary" href={data.public_url} target="_blank" rel="noreferrer"><ArrowUpRight size={17}/>Открыть форму</a><SignalShare url={data.public_url}/></div>
      </section></div>}
      {!sharedOnly && <div className="appeal-folder-tabs" role="tablist" aria-label="Раздел обращений">{[false, true].map(value => <button key={String(value)} role="tab" aria-selected={!showStatistics && archived === value} onClick={() => {setShowStatistics(false); setArchived(value); setPage(1); setStatus('');}}>{value ? 'Архив' : 'Рабочий список'}{data && archived === value && <span className="appeal-folder-count">{data.total}</span>}</button>)}<button role="tab" aria-selected={showStatistics} onClick={() => setShowStatistics(true)}>Статистика</button></div>}
      {showStatistics ? <AppealStatistics key={endpoint} endpoint={endpoint} includeAdmin={!readOnly} showAssignments={!readOnly && !operatorList} source={source} onSourceChange={setSource}/> : <>
      <div className="owner-appeal-toolbar">
        <form className="owner-appeal-search" role="search" onSubmit={event => {event.preventDefault(); setQuery(search.trim()); setPage(1);}}>
          <Search size={20} aria-hidden="true"/><input type="search" aria-label="Поиск обращений" maxLength={200} value={search} onChange={event => setSearch(event.target.value)} placeholder="Поиск по тексту, номеру или дате"/>
          {search && <button type="button" aria-label="Очистить поиск" onClick={() => {setSearch(''); setQuery(''); setPage(1);}}><X size={18}/></button>}
        </form>
        <div className="appeal-list-tools">
        <button className="appeal-list-refresh" type="button" aria-label="Сбросить фильтры" title="Сбросить фильтры" disabled={!filterCount && !search} onClick={() => {setStatus(''); setCategoryFilter(''); setOperatorFilter(''); setDeadlineFilter('any'); setQuickFilter(''); setSource('all'); setSearch(''); setQuery(''); setPage(1);}}><FilterX size={17} aria-hidden="true"/></button>
          <button className="appeal-list-refresh" type="button" disabled={busy} aria-label="Обновить обращения" title="Обновить обращения" onClick={() => setRevision(value => value + 1)}><RefreshCw size={17} aria-hidden="true"/></button>
          <span className="appeal-total hint">{data ? appealCount(data.total) : 'Загружаем…'}</span>
        </div>
      </div>
      <div className="appeal-list-filters">
        {!sharedOnly && <AppealSourceFilter includeAdmin={!readOnly} value={source} onChange={value => {setSource(value); setPage(1);}}/>}
        <label>Состояние<select name="status" value={status} onChange={event => {setStatus(event.target.value); setPage(1);}}><option value="">Все обращения</option>{Object.entries(statuses).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label>
        {!sharedOnly && <label>Вид работ<select value={categoryFilter} onChange={event => {setCategoryFilter(event.target.value); setPage(1);}}><option value="">Все виды</option>{filterOptions?.work_types.map(w => <option key={w.code} value={w.code}>{w.name}</option>)}</select></label>}
        {!readOnly && !operatorList && <label>Исполнитель<select value={operatorFilter} onChange={event => {setOperatorFilter(event.target.value); setPage(1);}}><option value="">Все исполнители</option>{filterOptions?.operators.map(o => <option key={o.value} value={o.value}>{o.name}</option>)}</select></label>}
        {!readOnly && <label>Срок исполнения<select value={deadlineFilter} onChange={event => {setDeadlineFilter(event.target.value); setPage(1);}}><option value="any">Любой срок</option><option value="none">Не установлен</option><option value="overdue">Просрочено</option><option value="today">Сегодня</option><option value="week">Ближайшие 7 дней</option></select></label>}
      </div>
      {readOnly && !sharedOnly && <div className="appeal-quick-filters" role="group" aria-label="Быстрые фильтры обращений">
        {(Object.keys(quickChoices) as QuickFilter[]).map(choice => <button key={choice} type="button"
          aria-pressed={quickFilter === choice} onClick={() => {setQuickFilter(current => current === choice ? '' : choice); setPage(1);}}>
          {quickChoices[choice]} <span className="appeal-folder-count">{data?.quick_counts?.[choice] ?? '…'}</span>
        </button>)}
      </div>}
      <div className={'appeal-list-columns' + (operatorList ? ' appeal-operator-row' : '')} aria-hidden="true"><span>Обращение</span><span>Вид работ</span><span>{readOnly ? 'Срок задачи' : 'Срок исполнения'}</span>{!operatorList && <span>{readOnly ? 'Кому передано' : 'Исполнитель'}</span>}<span>Состояние</span><span/></div>
      {!data ? !error && <p className="loading">Загружаем обращения…</p> : !data.items.length ? <div className="panel empty"><Inbox size={32}/><h3>{query || quickFilter ? 'Ничего не найдено' : sharedOnly ? 'Пересланных задач пока нет' : 'Обращений пока нет'}</h3>{!sharedOnly && <p>{quickFilter ? 'Снимите быстрый фильтр, чтобы вернуться к списку.' : query ? 'Попробуйте другие слова, адрес, номер или дату.' : 'Новые анкеты жителей появятся здесь.'}</p>}</div> : <div className="owner-appeal-list">{data.items.map(item => <button className={'panel owner-appeal-card owner-appeal-card-open' + (operatorList ? ' appeal-operator-row' : '') + (selectedTasks.includes(item.id) ? ' is-selected' : '')} key={item.id} id={'appeal-row-' + item.id}
        aria-pressed={item.can_share && selectedTasks.length ? selectedTasks.includes(item.id) : undefined}
        aria-haspopup={item.can_share ? 'menu' : undefined}
        onContextMenu={item.can_share ? event => {
          event.preventDefault(); setTaskMenu({id: item.id, anchor: event.currentTarget, x: event.clientX, y: event.clientY});
        } : undefined}
        onKeyDown={item.can_share ? event => {
          if (event.key !== 'ContextMenu' && !(event.shiftKey && event.key === 'F10')) return;
          event.preventDefault();
          const bounds = event.currentTarget.getBoundingClientRect();
          setTaskMenu({id: item.id, anchor: event.currentTarget, x: bounds.left + 12, y: bounds.top + 12});
        } : undefined}
        onClick={() => item.can_share && selectedTasks.length ? toggleTask(item.id) : openTask(item.id)}>
        <span className="appeal-list-main">
        <span className="appeal-list-photo">{item.preview_url ? <img src={item.preview_url} alt="" loading="lazy"/> : <Camera size={26}/>}</span>
        <span className="appeal-list-copy"><span className="owner-appeal-card-top"><strong>{item.number}</strong><span className="appeal-list-title">{appealTitle(item)}</span></span>
          <span className="appeal-list-meta"><span title={item.address}><MapPin size={17}/><span>{item.address}</span></span><span><CalendarDays size={17}/><span>{moment(item.created_at)}</span></span>{!readOnly && <span title={item.organization_name || 'Без назначенной организации'}><Building2 size={17}/><span>{item.organization_name || 'Без назначенной организации'}</span></span>}</span>
          <span className="owner-appeal-source appeal-source-label">{(item.submitted_by_inspector_name || item.source === 'admin') && <LockKeyhole size={13}/>}{sourceLabel(item)}</span>
          {item.parent_id && <span className="owner-appeal-source">Подзадача ОБ-{String(item.parent_id).padStart(6, '0')}</span>}
          {!!item.child_count && <span className="owner-appeal-source">Подзадач: {item.child_count}</span>}
          <span className="owner-appeal-excerpt">{item.description}</span>
        </span>
        </span>
        <span className="appeal-list-field"><small>Вид работ</small>{item.work_type_name || 'Не указан'}</span>
        <span className={'appeal-list-field' + (item.overdue ? ' appeal-overdue' : '')}><small>{readOnly ? 'Срок задачи' : 'Срок исполнения'}</small>
          <span>{deadlineLabel(readOnly ? item.inspector_due_date || item.due_date : item.due_date)}</span>
          {!readOnly && !operatorList && item.inspector_due_date && <small>Срок от проверяющего: {deadlineLabel(item.inspector_due_date)}</small>}{item.overdue && <b>Просрочено</b>}</span>
        {!operatorList && <span className="appeal-list-field"><small>{readOnly ? 'Кому передано' : 'Исполнитель'}</small>
          <span>{readOnly ? (item.submitted_by_inspector_name ? recipient(item) : item.organization_name || '—') : item.operator_name || 'Не назначен'}</span>
</span>}
        <AppealBadges status={item.status} messages={item.unanswered_comments}/><ChevronRight className="appeal-card-chevron" size={22}/>
      </button>)}</div>}
      {data && data.total > data.page_size && <div className="owner-appeal-pagination"><button aria-label="Предыдущая страница обращений" disabled={page <= 1} onClick={() => setPage(value => value - 1)}><ChevronLeft size={17}/></button>
        <span>{page} / {Math.ceil(data.total / data.page_size)}</span><button aria-label="Следующая страница обращений" disabled={page * data.page_size >= data.total} onClick={() => setPage(value => value + 1)}><ChevronRight size={17}/></button></div>}
      </>}
    </>}
  </section>;
}

function recipient(appeal: Appeal) {
  const organization = appeal.organization_name || appeal.organization_hint;
  return organization ? `Администраторы «${organization}»` : 'Администраторы организации';
}
function deadlineLabel(value?: string | null) {
  return value ? new Date(value + 'T00:00:00').toLocaleDateString('ru-RU') : '—';
}

function sourceLabel(appeal: Appeal) {
  if (appeal.source === 'admin') return 'От администратора · внутренняя задача';
  if (appeal.submitted_by_inspector_name) return 'От проверяющего · ' + appeal.submitted_by_inspector_name;
  return 'Из Сигнала · обращение жителя';
}

function appealTitle(item: Appeal) {
  return item.subject || item.description.split('\n')[0].slice(0, 100) || 'Обращение жителя';
}
function appealCount(count: number) {
  const mod = count % 100, digit = count % 10;
  return `${count} ${mod >= 11 && mod <= 14 ? 'обращений' : digit === 1 ? 'обращение' : digit >= 2 && digit <= 4 ? 'обращения' : 'обращений'}`;
}
function AppealBadges({status, messages = 0}: {status: string; messages?: number}) {
  return <span className="appeal-badges"><span className={'badge appeal-status-' + status}>{statuses[status]}</span>
    {messages > 0 && <span className="appeal-message-notification" role="status"><MessageCircle size={14}/><span className="appeal-message-copy">Новые сообщения: </span>{messages}</span>}</span>;
}

const changeLabels: Record<string, string> = {
  subject: 'Название', description: 'Описание', status: 'Статус',
  work_type_name: 'Вид работ', owner_note: 'Внутренняя заметка', due_date: 'Срок исполнения',
};

type TaskChange = {id: number; at: string; actor?: string; changes: Record<string, [string, string]>};

function TaskChanges({endpoint}: {endpoint: string}) {
  const [changes, setChanges] = useState<TaskChange[] | null>(null);
  const [error, setError] = useState('');
  return <details className="panel history" onToggle={event => {
    if (!event.currentTarget.open || changes) return;
    setError('');
    void api<TaskChange[]>(endpoint + '/changes').then(setChanges).catch(error => setError(error.message));
  }}>
    <summary>История изменений</summary>
    {error ? <p className="error">{error}</p> : !changes ? <p>Загружаем…</p> : !changes.length ? <p>Изменений ещё не было</p> :
      changes.map(entry => <details key={entry.id}><summary>{moment(entry.at)} · {entry.actor || 'Система'}</summary>
        {Object.entries(entry.changes).map(([field, [before, after]]) => <div key={field}>
          <strong>{changeLabels[field]}</strong>
          <p className="owner-appeal-text">Было {field === 'status' ? appealStatuses[before] || before : before || '—'}</p>
          <p className="owner-appeal-text">Стало {field === 'status' ? appealStatuses[after] || after : after || '—'}</p>
        </div>)}
      </details>)}
  </details>;
}
