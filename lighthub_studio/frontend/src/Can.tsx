import { useState, useRef, useEffect } from 'react'
import { Cable, GitFork, Home, Radio, X } from 'lucide-react'
import { api, type CanMaster, type CanNode, type CanView, type CanPlan, type Device } from './api'
import type { Summary } from './projects'
import { NodeService, PackagePicker } from './CanService'
import { panelPackage } from './esphome'
import './can.css'

function age(s: number) {
  if (s < 60) return `${s} с`
  if (s < 3600) return `${Math.floor(s / 60)} мин`
  if (s < 86400) return `${Math.floor(s / 3600)} ч ${Math.floor(s / 60) % 60} мин`
  return `${Math.floor(s / 86400)} д ${Math.floor(s / 3600) % 24} ч`
}

export function BusSettings({
  id,
  master,
  refresh,
}: {
  id: string
  master: CanMaster
  refresh: () => Promise<unknown>
}) {
  const [msg, setMsg] = useState('')
  const [busy, setBusy] = useState(false)
  return (
    <details className="can-settings">
      <summary>
        <Cable />
        CAN {master.addr ?? '—'} · {master.bus || 'Шина не задана'} ·{' '}
        {master.events ? 'Мост событий' : 'Мост событий не подтверждён'}
      </summary>
      <form
        onSubmit={async (e) => {
          e.preventDefault()
          const bus = String(new FormData(e.currentTarget).get('bus')).trim()
          setBusy(true)
          try {
            await api(`devices/${id}/can`, { bus }, 'PUT')
            await refresh()
            setMsg('Группа сохранена в Studio.')
          } catch (e) {
            setMsg((e as Error).message)
          } finally {
            setBusy(false)
          }
        }}
      >
        <label>
          Физическая шина CAN
          <input
            key={master.bus}
            name="bus"
            maxLength={48}
            defaultValue={master.bus}
            placeholder="Например, Дом"
            list="can-buses"
          />
        </label>
        <button disabled={busy} className="secondary">
          Сохранить группу
        </button>
      </form>
      <small>
        Задайте одинаковое название только контроллерам на одной шине. Без группы события по ID видит
        лишь сам наблюдатель. Опрос узлов: {master.node ? 'да' : 'нет'}. Прошивка по CAN:{' '}
        {master.ota ? 'да' : 'нет'}.
      </small>
      {master.problems.map((p) => (
        <small className="can-alert" key={p}>
          {p}
        </small>
      ))}
      {msg && <small role="status">{msg}</small>}
    </details>
  )
}

export function NodeCard({
  node: n,
  can,
  open,
  device,
  refresh,
  onPublish,
}: {
  node: CanNode
  can: CanView
  open?: () => void
  device?: Device
  refresh?: () => Promise<unknown>
  onPublish?: (channel: string) => void
}) {
  const p = n.profile
  const owner = n.owner && can.masters[n.owner]
  const channels = device?.channels.filter((c) => c.node?.mac === n.mac) ?? []
  const esp = p.target === 2
  const model = esp ? 'ESPHome · LightHub' : p.target === 1 ? 'LightSpot F103RB' : p.target ? `Цель ${p.target}` : 'Узел CAN'
  const yaml = owner && owner.etag && !owner.problems.length && device && !device.pending &&
    device.snapshot.etag === owner.etag && panelPackage(n, device.id, channels)
  return (
    <article className="can-card">
      <div className="can-top">
        <span>
          <Cable /> CAN {n.id ?? 'без ID'}{esp && ' · ESPHome'}
        </span>
        <small>{n.bus || 'Без группы'}</small>
      </div>
      <h3>{n.name || model}</h3>
      <code>{n.mac}</code>
      {owner && (
        <div>
          Мастер: <strong>{owner.name}</strong> · CAN {owner.addr ?? '—'}
        </div>
      )}
      <div className={`can-state ${n.state}`}>
        <Radio />
        {{ unknown: 'Связь неизвестна', fresh: 'Есть активность', stale: 'Нет свежих данных' }[n.state]}
        {n.age != null && ` · ${age(n.age)} назад`}
      </div>
      {n.uptime != null && (
        <div>
          Uptime: {age(n.uptime)} · {n.uptime} с
        </div>
      )}
      {n.freeheap != null && (
        <div>
          Свободно RAM: <strong>{n.freeheap.toLocaleString('ru-RU')} Б</strong>
        </div>
      )}
      <small className={p.mode === 'recovery' ? 'can-alert' : ''}>
        {n.name && `${model} · `}
        {p.mode
          ? { app: 'Приложение', boot: 'Загрузчик', recovery: 'Требуется восстановление' }[p.mode]
          : 'Режим неизвестен'}
        {p.age != null && ` · ${age(p.age)} назад`}
        {esp ? ' · Обновление через ESPHome' : p.ota_capable != null && ` · OTA узла: ${p.ota_capable ? 'да' : 'нет'}`}
      </small>
      {!!n.sources.length && (
        <small>
          Наблюдатели:{' '}
          {n.sources
            .map(
              (s) =>
                `${can.masters[s.device].name} (${age(s.age)} назад${s.known == null ? '' : s.known ? ', знает MAC' : ', нет записи'})`,
            )
            .join(', ')}
        </small>
      )}
      {n.waiting && (
        <div className="note">Мастер применил проект. Ожидаем новый lookup узла с назначенным ID.</div>
      )}
      {n.confirmed && !n.waiting && (
        <small className="can-state fresh">Назначение ID подтверждено по lookup мастера.</small>
      )}
      {n.problems.map((p) => (
        <small key={p} className="can-alert">
          {p}
        </small>
      ))}
      {n.candidate && p.target === 1 && p.ota_capable && (
        <details className="can-service">
          <summary>Проверить пакет LightSpot до привязки</summary>
          <PackagePicker />
        </details>
      )}
      {esp && (
        <small>Адрес задаётся в YAML: controller_id должен совпадать с CAN ID у мастера.</small>
      )}
      {owner && n.active && channels.length > 0 && (
        <details className="can-service">
          <summary>Каналы CAN и привязки ESPHome · {channels.length}</summary>
          {channels.map((c) => (
            <div key={c.key}>
              <code>{n.id}:{c.can_item_id ?? '—'}</code> · {c.item} · {c.template}
            </div>
          ))}
          {yaml ? (
            <>
              <p>Пакет для отдельной панели с шиной lh_bus. Только реле, RGB и числовые каналы с уникальным ID. Сущности скрыты от HA.</p>
              <a download={`lh-${n.id}.yaml`} href={`data:text/yaml;charset=utf-8,${encodeURIComponent(yaml)}`}>
                Скачать пакет YAML
              </a>
              <pre className="can-diff">{yaml}</pre>
            </>
          ) : (
            <small>Нужны подтверждённая привязка без конфликтов, активное приложение и поддерживаемые каналы с уникальным ID.</small>
          )}
        </details>
      )}
      {!esp && owner && n.active && device && refresh && (
        <NodeService
          key={`${device.id}/${n.id}/${owner.etag}`}
          node={n}
          master={owner}
          device={device}
          refresh={refresh}
        />
      )}
      {owner && n.active && channels.length > 0 && onPublish && (
        <button className="secondary" onClick={() => onPublish(channels[0].key)}>
          <Home />
          Опубликовать канал · {channels.length}
        </button>
      )}
      {open ? (
        <button className={n.candidate ? '' : 'secondary'} onClick={open}>
          <GitFork />
          {n.candidate ? 'Привязать к мастеру' : n.scheme ? 'Открыть схему' : 'Открыть проект'}
        </button>
      ) : (
        <small>Импортируйте активную конфигурацию в проект мастера.</small>
      )}
    </article>
  )
}

export function AttachDialog({
  can,
  node,
  devices,
  projects,
  close,
  add,
}: {
  can: CanView
  node: CanNode
  devices: Device[]
  projects: Summary[]
  close: () => void
  add: (plan: CanPlan) => void
}) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    ref.current?.showModal()
  }, [])
  const options = devices.filter(
    (d) => node.choices.includes(d.id) && projects.some((p) => p.device === d.id),
  )
  const [device, setDevice] = useState(options.length === 1 ? options[0].id : '')
  const [addr, setAddr] = useState('')
  const [name, setName] = useState('')
  const master = can.masters[device]
  const project = projects.find((p) => p.device === device)
  const etag = options.find((d) => d.id === device)?.snapshot.etag
  const id = Number(addr)
  const defaultName = `${node.profile.target === 2 ? 'esphome' : 'lightspot'}${addr}`
  const label = name.trim() || defaultName
  return (
    <dialog ref={ref} onCancel={close} aria-label="Привязать по CAN">
      <form
        onSubmit={(e) => {
          e.preventDefault()
          if (master && project && etag && id && !master.used.includes(id))
            add({
              mac: node.mac,
              device,
              bus: master.bus,
              id,
              name: label,
              project: project.id,
              revision: project.revision,
              etag,
            })
        }}
      >
        <div className="row">
          <h2>Привязать по CAN</h2>
          <button type="button" className="icon" aria-label="Закрыть" onClick={close}>
            <X />
          </button>
        </div>
        <code>{node.mac}</code>
        <label>
          Мастер
          <select
            required
            value={device}
            onChange={(e) => {
              setDevice(e.target.value)
              setAddr('')
            }}
          >
            <option value="">Выберите контроллер</option>
            {options.map((d) => (
              <option key={d.id} value={d.id}>
                {d.name} · CAN {can.masters[d.id].addr} · {d.ip}
              </option>
            ))}
          </select>
        </label>
        {!options.length && (
          <p className="note">
            Проверьте MQTT и HTTP мастера, группу шины и наличие привязанного проекта из активной
            конфигурации.
          </p>
        )}
        {master && (
          <>
            <label>
              Свободный CAN ID
              <select required value={addr} onChange={(e) => setAddr(e.target.value)}>
                <option value="">Выберите ID (1–255)</option>
                {Array.from({ length: 255 }, (_, i) => i + 1)
                  .filter((i) => !master.used.includes(i))
                  .map((i) => (
                    <option key={i}>{i}</option>
                  ))}
              </select>
            </label>
            {node.profile.target === 2 && <small>Выберите controller_id из YAML ESPHome.</small>}
            <small>Заняты: {master.used.join(', ') || '—'}</small>
            <label>
              Имя узла
              <input
                value={name}
                onChange={(e) => setName(e.target.value)}
                pattern="[a-zA-Z0-9_]+"
                maxLength={31}
                placeholder={defaultName}
              />
            </label>
            {addr && (
              <pre className="can-diff">{`+ can.conf["${node.mac}"]\n${JSON.stringify({ can: { addr: id, name: label } }, null, 2)}`}</pre>
            )}
            <p>
              Откроется черновик мастера. Для записи на плату проверьте весь проект и нажмите «Отправить
              в контроллер».
            </p>
          </>
        )}
        <div className="actions">
          <button type="button" className="secondary" onClick={close}>
            Отмена
          </button>
          <button disabled={!project || !etag || !addr || master?.used.includes(id)}>
            Добавить в схему
          </button>
        </div>
      </form>
    </dialog>
  )
}
