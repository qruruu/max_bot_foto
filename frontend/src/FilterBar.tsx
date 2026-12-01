import { apiUrl } from './workspace';
import { useEffect, useState } from 'react';
import { ArrowDownToLine } from 'lucide-react';
import { useApp } from './App';
import { api, query, statusNames } from './api';
import { filterOptionLabel, senderFilterOptions } from './filterCounts';
import { hasPermission } from './permissions';
import { photoSortFilters, photoSortForUser, photoSortOptions, photoSortValue } from './photoSorting';
import type { FilterCounts, Filters } from './types';
import CountedSelect from './CountedSelect';
import { PhotoPeriod } from './PhotoFiltersLayout';

export default function FilterBar({filters, change, fixedStatus = false, hideWork = false, refreshKey = 0, mapView = false}: {
  filters: Filters;
  change: (values: Filters) => void;
  fixedStatus?: boolean;
  hideWork?: boolean;
  refreshKey?: number;
  mapView?: boolean;
}) {
  const {meta, user} = useApp();
  const canSort = hasPermission(user, 'photos_sort');
  const sortValue = photoSortValue(photoSortForUser(filters, user));
  const key = query(filters);
  const [loaded, setLoaded] = useState<{key: string; counts: FilterCounts} | null>(null);
  const [error, setError] = useState(''), [retry, setRetry] = useState(0);
  const counts = loaded?.key === key ? loaded.counts : undefined;
  useEffect(() => {
    const controller = new AbortController();
    setLoaded(null); setError('');
    api<FilterCounts>((mapView ? '/photos/map-filter-counts?' : '/photos/filter-counts?') + key, 'GET', undefined, controller.signal)
      .then(value => {if (!controller.signal.aborted) setLoaded({key, counts: value});})
      .catch(e => {if (!controller.signal.aborted) setError(e.message);});
    return () => controller.abort();
  }, [key, refreshKey, retry, mapView]);
  const label = (name: string, facet: keyof FilterCounts, value?: string) => filterOptionLabel(name, counts?.[facet], value);
  const workOptions = [{value:'',name:'Все виды работ',description:''}, {value:'NONE',name:'Не определён',description:''}, ...meta.work_types.map(work => ({value:work.code,name:work.name,description:work.description||''}))]
    .map(option => ({value:option.value,name:option.name,description:option.description,label:label(option.name,'work_type',option.value||undefined),
      count:counts ? option.value ? counts.work_type.values[option.value]??0 : counts.work_type.total : undefined}));
  const senders = senderFilterOptions(counts?.sender_id, filters.sender_id);

  return <div className="filter-panel photo-filters">
    <PhotoPeriod today={meta.today} from={filters.date_from} to={filters.date_to} change={change}>
      <div className="photo-period-dates">
      <label>Дата от<input type="date" value={filters.date_from || ''} onChange={e => change({date_from: e.target.value})}/></label>
      <label>Дата до<input type="date" value={filters.date_to || ''} onChange={e => change({date_to: e.target.value})}/></label>
      </div>
      {hasPermission(user, 'reports_export') && <a className="button export" href={apiUrl('/export.xlsx?' + key)}
        aria-label="Скачать Excel" title="Скачать Excel"><ArrowDownToLine size={16}/><span>Скачать Excel</span></a>}
    </PhotoPeriod>
    <div className="filters" aria-busy={!counts && !error}>
      {!!meta.contracts?.length && <label>Контракт<select value={filters.contract_id||''} onChange={e=>change({contract_id:e.target.value})}><option value="">Все контракты</option>{meta.contracts.map(c=><option key={c.id} value={c.id}>{c.number}</option>)}</select></label>}
      <label>Микрорайон<select aria-label="Микрорайон" value={filters.district_id || ''} onChange={e => change({district_id: e.target.value})}>
        <option value="">{label('Все микрорайоны', 'district_id')}</option>
        <option value="0">{label('Не определён', 'district_id', '0')}</option>
        {meta.districts.map(d => <option key={d.id} value={d.id}>{label(d.name, 'district_id', String(d.id))}</option>)}
      </select></label>
      <label>Чат<select aria-label="Чат" value={filters.chat_id || ''} onChange={e => change({chat_id: e.target.value})}>
        <option value="">{label('Все чаты', 'chat_id')}</option>
        {meta.chats.map(c => <option key={c.id} value={c.max_chat_id}>{label(c.name, 'chat_id', c.max_chat_id)}</option>)}
      </select></label>
      {!hideWork && <CountedSelect label="Вид работы" value={filters.work_type || ''} options={workOptions} onChange={value => change({work_type:value})}/>}
      {!hideWork && <label>Повреждения<select value={filters.is_defect || ''} onChange={e => change({is_defect: e.target.value})}>
        <option value="">Все фотографии</option><option value="true">С повреждениями</option><option value="false">Без повреждений</option>
      </select></label>}
      <label>Статус<select aria-label="Статус" disabled={fixedStatus} value={filters.accepted_only === 'true' ? 'ACCEPTED_ALL' : filters.status || ''}
        onChange={e => change({status: e.target.value === 'ACCEPTED_ALL' ? '' : e.target.value, accepted_only: e.target.value === 'ACCEPTED_ALL' ? 'true' : ''})}>
        <option value="">{label(filters.work_only === 'true' ? 'Основная лента' : 'Все статусы', 'status')}</option>
        {filters.accepted_only === 'true' && <option value="ACCEPTED_ALL">{label('Принято и требует проверки', 'status', 'ACCEPTED_ALL')}</option>}
        {meta.statuses.filter(s => s !== 'SPAM' || hasPermission(user, 'spam_view')).map(s => <option key={s} value={s}>{label(statusNames[s], 'status', s)}</option>)}
      </select></label>
      <label>Оператор<select aria-label="Оператор" value={filters.operator_id || ''} onChange={e => change({operator_id: e.target.value})}>
        <option value="">{label('Все операторы', 'operator_id')}</option>
        <option value="0">{label('Без ручного изменения', 'operator_id', '0')}</option>
        {meta.operators.map(o => <option key={o.id} value={o.id}>{label(o.name, 'operator_id', String(o.id))}</option>)}
      </select></label>
      <label>Отправитель<select aria-label="Отправитель" value={filters.sender_id || ''} onChange={e => change({sender_id: e.target.value})}>
        <option value="">{label('Все отправители', 'sender_id')}</option>
        <option value="0">{label('Не указан', 'sender_id', '0')}</option>
        {filters.sender_id && filters.sender_id !== '0' && !senders.some(sender => sender.value === filters.sender_id) && <option value={filters.sender_id}>Отправитель №{filters.sender_id}</option>}
        {senders.map(sender => <option key={sender.value} value={sender.value}>{label(sender.name, 'sender_id', sender.value)}</option>)}
      </select></label>
      {canSort && <label>Сортировка<select aria-label="Сортировка" value={sortValue} onChange={e => change(photoSortFilters(e.target.value))}>
        {photoSortOptions.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
      </select></label>}
      {hasPermission(user, 'days_review') && <label>Проверка дня<select aria-label="Проверка дня" value={filters.day_review || ''} onChange={e => change({day_review: e.target.value})}>
        <option value="">Все фотографии режима</option><option value="confirmed">Только проверенные</option><option value="pending">Ещё не подтверждены</option>
      </select></label>}
    </div>

    {error && <p className="hint filter-counts-error" role="status">Не удалось обновить количество фото. <button type="button" className="text-button" onClick={() => setRetry(value => value + 1)}>Повторить</button></p>}
  </div>;
}
