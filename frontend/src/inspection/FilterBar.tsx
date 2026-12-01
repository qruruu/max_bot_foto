import { PhotoPeriod } from '../PhotoFiltersLayout';
import type { InspectionMeta } from './types';

export const inspectionFilterKeys=['date_from','date_to','contract_id','district_id','work_type','is_defect','photo_id'];

export default function InspectionFilters({meta,filters,change}: {
  meta: InspectionMeta; filters: Record<string,string>; change: (values: Record<string,string>)=>void;
}) {
  return <div className="filter-panel photo-filters">
    <PhotoPeriod today={meta.today} from={filters.date_from} to={filters.date_to} change={change}/>
    <div className="filters inspection-archive-filters"><label>Дата съёмки с<input type="date" value={filters.date_from||''} onChange={e=>change({date_from:e.target.value})}/></label>
      <label>Дата съёмки по<input type="date" value={filters.date_to||''} onChange={e=>change({date_to:e.target.value})}/></label>
      {!!meta.contracts?.length && <label>Контракт<select value={filters.contract_id||''} onChange={e=>change({contract_id:e.target.value})}><option value="">Все контракты</option>{meta.contracts.map(c=><option key={c.id} value={c.id}>{c.number}</option>)}</select></label>}
      <label>Микрорайон<select aria-label="Микрорайон" value={filters.district_id||''} onChange={e=>change({district_id:e.target.value})}><option value="">Все микрорайоны</option><option value="0">Не определён</option>{meta.districts.map(d=><option key={d.id} value={d.id}>{d.name}</option>)}</select></label>
      <label>Вид работы<select aria-label="Вид работы" value={filters.work_type||''} onChange={e=>change({work_type:e.target.value})}>
        <option value="">Все виды работ</option><option value="NONE">Не определён</option>
        {meta.work_types.map(work=><option key={work.code} value={work.code}>{work.name}</option>)}
      </select></label>
      <label>Повреждения<select value={filters.is_defect||''} onChange={e=>change({is_defect:e.target.value})}><option value="">Все фотографии</option><option value="true">С повреждениями</option><option value="false">Без повреждений</option></select></label>
    </div>
  </div>;
}
