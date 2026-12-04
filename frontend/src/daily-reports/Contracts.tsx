import { useEffect, useState } from 'react';
import { Plus, Trash2 } from 'lucide-react';
import { api } from '../api';
import { ErrorBox, useApp } from '../App';
import type { Config, Setup } from './types';
import './daily-reports.css';

export default function Contracts() {
  const {meta,refresh,notify}=useApp();
  const [setup,setSetup]=useState<Setup|null>(null);
  const [savedSetup,setSavedSetup]=useState<Setup|null>(null);
  const [busy,setBusy]=useState(false),[error,setError]=useState('');
  useEffect(()=>{
    const request=new AbortController();
    api<Setup>('/daily-reports/settings','GET',undefined,request.signal).then(value => {setSetup(value); setSavedSetup(value);}).catch(e=>{if(!request.signal.aborted)setError(e.message);});
    return ()=>request.abort();
  },[]);
  async function save(){
    setBusy(true);setError('');
    try {
      const value = await api<Setup>('/daily-reports/settings','PUT',setup);
      setSetup(value);
      setSavedSetup(value);
      notify('Контракты сохранены');
      await refresh();
    } catch(e){setError((e as Error).message);} finally{setBusy(false);}
  }
  if(!setup || !savedSetup)return error?<ErrorBox error={error}/>:<p>Загрузка контрактов…</p>;
  const {config}=setup;
  const savedConfig = savedSetup.config;
  const changedContracts = [...new Set([...config.contracts, ...savedConfig.contracts].map(contract => contract.id))]
    .filter(id => {
      const current = config.contracts.find(contract => contract.id === id);
      const saved = savedConfig.contracts.find(contract => contract.id === id);
      const areas = config.areas.filter(area => area.contract_id === id);
      const savedAreas = savedConfig.areas.filter(area => area.contract_id === id);
      return JSON.stringify([current, areas]) !== JSON.stringify([saved, savedAreas]);
    });
  const changedId = changedContracts[0];
  const changedNumber = (config.contracts.find(contract => contract.id === changedId)
    ?? savedConfig.contracts.find(contract => contract.id === changedId))?.number;
  const onlyTerritories = JSON.stringify(config.contracts) === JSON.stringify(savedConfig.contracts);
  const changesLabel = changedContracts.length === 1 && changedNumber
    ? `${onlyTerritories ? 'Изменены территории контракта' : 'Изменения в контракте'} ${changedNumber}`
    : 'Есть несохранённые изменения в контрактах';
  function change(config:Config){setSetup(current=>current && {...current,config});}
  const districts=meta.districts.filter(d=>d.active||config.areas.some(a=>a.district_ids.includes(d.id)));
  function districtSelection(areaId:string,ids:number[]) {
    const name=ids.map(id=>meta.districts.find(d=>d.id===id)?.name).filter(Boolean).join(', ')||'Микрорайоны не выбраны';
    change({...config,areas:config.areas.map(a=>a.id===areaId?{...a,district_ids:ids,name}:a)});
  }
  const removeArea=(id:string)=>change({...config,areas:config.areas.filter(a=>a.id!==id),works:config.works.map(w=>({...w,assignments:w.assignments.filter(a=>a.area_id!==id)}))});
  function removeContract(id:string, number:string){
    if (!window.confirm(`Удалить контракт «${number}» и его группы микрорайонов? После сохранения архив фотографий обновится автоматически.`)) return;
    const removed = new Set(config.areas.filter(area=>area.contract_id===id).map(area=>area.id));
    change({...config, contracts:config.contracts.filter(contract=>contract.id!==id),
      areas:config.areas.filter(area=>!removed.has(area.id)),
      works:config.works.map(work=>({...work,assignments:work.assignments.filter(a=>!removed.has(a.area_id))}))});
  }
  return <div className="daily-reports"><header className="page-header"><h1>Контракты</h1></header><fieldset className="daily-setup" disabled={busy}>
    <section className="panel"><div className="section-title"><h2>Контракты и микрорайоны</h2><button type="button" onClick={()=>change({...config,contracts:[...config.contracts,{id:crypto.randomUUID(),number:'Новый контракт',prefix:'',next_number:1}]})}><Plus size={16}/>Добавить контракт</button></div>
      <p className="hint">После сохранения фотографии изменённых микрорайонов автоматически переместятся на Яндекс Диске. Перенос выполняется в фоне.</p>
      {config.contracts.map(contract=><div className="daily-contract-setup" key={contract.id}>
        <div className="daily-form-grid"><label>Номер контракта<input value={contract.number} onChange={e=>change({...config,contracts:config.contracts.map(c=>c.id===contract.id?{...c,number:e.target.value}:c)})}/></label>
          <label>Начало номера письма<input value={contract.prefix} placeholder="МК-58-" onChange={e=>change({...config,contracts:config.contracts.map(c=>c.id===contract.id?{...c,prefix:e.target.value}:c)})}/></label>
          <label>Следующий порядковый номер<input type="number" min="1" value={contract.next_number} onChange={e=>change({...config,contracts:config.contracts.map(c=>c.id===contract.id?{...c,next_number:Number(e.target.value)}:c)})}/></label>
        </div>
        {config.areas.filter(a=>a.contract_id===contract.id).map(area=><div className="daily-area" key={area.id}><strong>Микрорайоны контракта · выбрано {area.district_ids.length}</strong><p className="hint">Из раздела «Микрорайоны» этой организации. Этот выбор используется в письме и для подбора фотографий.</p>
          <div className="daily-checkbox-grid">{districts.map(d=><label className="checkbox" key={d.id}><input aria-label={contract.number+': '+d.name} type="checkbox" checked={area.district_ids.includes(d.id)} onChange={e=>districtSelection(area.id,e.target.checked?[...area.district_ids,d.id]:area.district_ids.filter(id=>id!==d.id))}/>{d.name}{!d.active?' (неактивен)':''}</label>)}</div>
          {!districts.length&&<p className="daily-warning">В организации пока нет микрорайонов. Добавьте их в разделе «Микрорайоны».</p>}
          <p className="hint">В письме: {area.district_ids.length?area.name:'выберите микрорайоны выше'}</p>
          <button className="text-button" type="button" onClick={()=>removeArea(area.id)}><Trash2 size={14}/>Удалить группу микрорайонов</button></div>)}
        <div className="daily-inline"><button type="button" onClick={()=>change({...config,areas:[...config.areas,{id:crypto.randomUUID(),contract_id:contract.id,name:'Микрорайоны не выбраны',district_ids:[]}]})}><Plus size={14}/>Выбрать микрорайоны</button>
          <button className="text-button" type="button" onClick={()=>removeContract(contract.id,contract.number)}><Trash2 size={14}/>Удалить контракт</button></div>
      </div>)}<p className="hint">Несколько микрорайонов можно объединить одной строкой отчёта или разделить на группы с собственными объёмами. Названия берутся из справочника. Письма нумеруются при утверждении.</p></section>
    {changedContracts.length > 0 && <div className="daily-bottom-bar contract-save-bar">
      <span role="status">{changesLabel}</span>
      <div className="daily-inline">
        <button type="button" className="primary" onClick={()=>void save()}>{busy ? 'Сохраняем…' : 'Сохранить'}</button>
        <button type="button" onClick={() => {setSetup(savedSetup); setError('');}}>Отменить</button>
      </div>
      {error && <ErrorBox error={error}/>}
    </div>}
    {!changedContracts.length && <ErrorBox error={error}/>}
    </fieldset></div>;
}
