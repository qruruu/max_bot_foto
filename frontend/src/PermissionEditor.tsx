import type { PermissionDefinition } from './types';
import { changePermission } from './permissions';

export default function PermissionEditor({catalog, value, onChange, administrator}: {
  catalog: PermissionDefinition[];
  value: string[];
  onChange: (value: string[]) => void;
  administrator: boolean;
}) {
  const scopeCode = 'appeals_view_all';
  const functions = catalog.filter(item => item.code !== scopeCode);
  return <section className="permissions-editor" aria-labelledby="permissions-title">
    <h3 id="permissions-title">Доступные функции</h3>
    {administrator ? <p className="hint">Администратор имеет полный доступ, включая управление операторами и выдачу прав.</p> : <>
      <p className="hint">Отметьте разрешённые функции. Необходимые права на просмотр включаются вместе с изменением.</p>
      <div className="permission-actions">
        <button type="button" onClick={() => onChange(catalog.filter(item => item.default_operator).map(item => item.code))}>Обычный оператор</button>
        <button type="button" onClick={() => onChange(catalog.filter(item => ['reports_view','photos_view','spam_view','districts_view'].includes(item.code)).map(item => item.code))}>Только просмотр</button>
        <button type="button" onClick={() => onChange([])}>Снять все</button>
      </div>
      {catalog.some(item => item.code === scopeCode) && <label>Доступные обращения
        <select value={value.includes(scopeCode) ? 'all' : 'assigned'} onChange={event => onChange(changePermission(value, scopeCode, event.target.value === 'all', catalog))}>
          <option value="assigned">Только назначенные оператору</option>
          <option value="all">Все обращения организации</option>
        </select>
      </label>}
      <div className="permission-groups">{[...new Set(functions.map(item => item.group))].map(group => <fieldset key={group}>
        <legend>{group}</legend>
        {functions.filter(item => item.group === group).map(item => <label className="checkbox" key={item.code}>
          <input type="checkbox" checked={value.includes(item.code)} onChange={event => onChange(changePermission(value, item.code, event.target.checked, catalog))}/>
          {item.name}
        </label>)}
      </fieldset>)}</div>
      <p className="hint">Без права «Изменение сортировки фотографий» всегда действует порядок «Сначала поздние фотографии», а выбор сортировки скрыт.</p>
      <p className="hint">«Проверка и закрытие дней» позволяет подтверждать фотографии по всем доступным оператору чатам. Новые поступления в закрытый день проверяются отдельно.</p>
      <p className="hint">Ежедневные отчёты по контрактам выдаются отдельно. Для них нужен доступ ко всем чатам организации: письма содержат её общий факт и план.</p>
      <p className="hint">Для переноса в спам также нужно право на изменение фото. Управление операторами и выдача прав доступны только администратору. После изменения прав оператору нужно войти снова.</p>
    </>}
  </section>;
}
