import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { createRoot } from 'react-dom/client'
import {
  ArrowRight,
  Check,
  ChevronDown,
  CircleAlert,
  CircleHelp,
  Cpu,
  Database,
  GitFork,
  History,
  Home,
  KeyRound,
  Layers,
  Lightbulb,
  LoaderCircle,
  LockKeyhole,
  Network,
  Plus,
  Radio,
  RefreshCw,
  ScanLine,
  Server,
  ShieldCheck,
  Trash2,
  X,
} from 'lucide-react'
import {
  api,
  checkDevice,
  address,
  date,
  mac,
  type Candidate,
  type CanPlan,
  type Context,
  type Device,
  type Publication,
  type Snapshot,
} from './api'
import './style.css'
import { AttachDialog, BusSettings, NodeCard } from './Can'
import { CanKeys } from './CanService'
import { ProjectPage, PasteJSON, type Summary, type Project } from './projects'
import type { Boards } from './logic'
import {
  actions,
  Credentials,
  Health,
  IncludeRam,
  OperationOptions,
  Settings,
  Template,
  Journal,
  encodeImage,
  type Action,
} from './operations'

type Modal =
  | { kind: 'manual' | 'network' }
  | { kind: 'site'; devices: Device[] }
  | { kind: 'result'; message: string }
  | { kind: 'deleteProject'; project: Summary }
  | { kind: 'access'; target: Candidate; device?: Device; previous?: Summary }
  | { kind: 'history' | 'forget' | 'delete' | 'readopt'; device: Device }
  | { kind: 'logs'; device?: Device; devices: Device[] }
  | {
      kind: 'operate'
      device: Device
      project?: Summary
      offer?: { default: boolean; mqtt: boolean; auth: object; project?: string; message: string }
    }
  | { kind: 'publish'; device: Device; pub?: Publication; labels: Record<string, string>; channel?: string }
  | { kind: 'remove'; device: Device; pub: Publication }

const mqttLabel = { missing: 'Не настроен', offline: 'Нет связи', online: 'Подключён' }
const pubLabel: Record<string, string> = {
  manual: 'Пропущено · ручной MQTT',
  other: 'Другой брокер',
  sent: 'Принято брокером',
  remove: 'Удаление',
  publish: 'Ожидает отправки',
}
const errorText = (e: unknown) => (e instanceof Error ? e.message : 'Нет связи со Studio.')
const spin = <LoaderCircle className="spin" />
const board = <img className="board" src="./controller.svg" alt="" />

function Versions({ device }: { device: Device }) {
  const [list, setList] = useState<Snapshot[]>([])
  const [error, setError] = useState('')
  useEffect(() => {
    api<Snapshot[]>(`devices/${device.id}/snapshots`)
      .then(setList)
      .catch((e) => setError(errorText(e)))
  }, [device])
  return (
    <>
      <p>
        {device.name} · последнее чтение {date(device.snapshot.created)}
      </p>
      <p className="note">
        Flash: {device.snapshot.saved_etag || '—'} · RAM: {device.snapshot.etag || '—'}
        <br />
        CRC32 Flash / RAM: {device.snapshot.flash_crc32 || '—'} / {device.snapshot.ram_crc32 || '—'}
      </p>
      <p>
        Снимок перед операцией содержит прежнюю конфигурацию. ETag обозначает источник, CRC32 — фактические
        байты. Рабочие значения RAM могут меняться сами.
      </p>
      {error || (!list.length && spin)}
      {list.map((s, i) => (
        <details key={s.id} open={i === 0}>
          <summary>
            <LockKeyhole />
            {date(s.created)}
            {s.before && <small>до {s.before}</small>}
            <ChevronDown />
          </summary>
          <dl>
            {s.target && (
              <>
                <dt>Цель операции</dt>
                <dd>{s.target}</dd>
              </>
            )}
            <dt>Прошивка</dt>
            <dd>{s.fw}</dd>
            <dt>Flash</dt>
            <dd>{s.flash_size ? `${s.flash_size} Б · ${s.saved_etag || 'без ETag'}` : s.stored}</dd>
            <dt>RAM</dt>
            <dd>
              {s.ram_size
                ? `${s.ram_size} Б · ${s.etag || 'без ETag'}`
                : s.active
                  ? `без чтения · ${s.etag || 'без ETag'}`
                  : 'не активна'}
            </dd>
            <dt>CRC32 Flash / RAM</dt>
            <dd>
              {s.flash_crc32 || '—'} / {s.ram_crc32 || '—'}
            </dd>
            <dt>Каналы / входы</dt>
            <dd>
              {s.items} / {s.inputs}
            </dd>
            <dt>Различия в items</dt>
            <dd>{s.different ?? 'нет пары'}</dd>
          </dl>
        </details>
      ))}
    </>
  )
}

function Dialog({
  modal,
  ctx,
  close,
  submit,
}: {
  modal: Modal
  ctx?: Context
  close: () => void
  submit: (data: FormData) => Promise<void>
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [channel, setChannel] = useState(
    modal.kind === 'publish'
      ? modal.pub?.key || modal.channel || modal.device.channels[0]?.key
      : '',
  )
  const [source, setSource] = useState('')
  const [canPublish, setCanPublish] = useState(false)
  const [operation, setOperation] = useState<Action>(
    modal.kind === 'operate' && modal.offer ? (modal.offer.default ? 'otapwd' : 'pwd') : 'get',
  )
  useEffect(() => {
    ref.current?.showModal()
  }, [])
  async function send(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    if (busy) return
    const data = new FormData(e.currentTarget)
    setBusy(true)
    setError('')
    try {
      await submit(data)
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }
  let title = '',
    action = '',
    body: ReactNode,
    danger = false
  if (modal.kind === 'manual') {
    title = 'Указать адрес'
    action = 'Проверить адрес'
    body = (
      <>
        <p>
          Введите IPv4 или DNS-имя и HTTP-порт LightHub. Поддерживаются маршрутизируемые сети. Сначала
          проверим MAC без пароля.
        </p>
        <div className="fields manual">
          <label>
            IPv4 или DNS
            <input required name="ip" placeholder="192.168.1.20" autoFocus maxLength={253} />
          </label>
          <label>
            Порт
            <input required name="port" type="number" defaultValue={80} min={1} max={65535} />
          </label>
        </div>
        <small>Интерфейс Studio: {ctx?.interfaces.join(', ') || 'не найден'}</small>
      </>
    )
  } else if (modal.kind === 'access') {
    const { device, target } = modal
    title = device ? 'Свойства и новый снимок' : 'Подключить контроллер'
    action =
      source === 'portal'
        ? 'Загрузить с портала по MAC'
        : device
          ? 'Сохранить и прочитать'
          : 'Проверить и импортировать'
    body = (
      <>
        <div className="identity">
          {board}
          <div>
            <strong>{address(target)}</strong>
            <code>{mac(target)}</code>
          </div>
        </div>
        <label>
          Название контроллера
          <input name="name" required maxLength={64} defaultValue={device?.name || target.name} />
        </label>
        <Credentials device={device} checkPending />
        {device?.pending && <p>Пароль ожидает проверки. Сохранённый доступ проверит новый пароль.</p>}
        <label className="check">
          <input type="checkbox" name="remember" defaultChecked={!!device?.remembered || !device} />
          Запомнить доступ в зашифрованном виде
        </label>
        <label>
          {modal.previous ? 'Добавить версию проекта' : 'Создать проект'}
          <select name="source" value={source} onChange={(e) => setSource(e.target.value)}>
            <option value="">Только снимок</option>
            <option value="file">Вставить JSON</option>
            <option value="portal">Портал по MAC</option>
            <option value="flash">Копия Flash</option>
            <option value="ram">Копия RAM</option>
          </select>
        </label>
        <div className="tools">
          <button className="secondary" type="button" onClick={() => setSource('file')}>
            Вставить JSON
          </button>
          <button className="secondary" type="button" onClick={() => setSource('portal')}>
            Портал по MAC
          </button>
        </div>
        {source === 'file' && <PasteJSON />}
        {source !== 'ram' && <IncludeRam />}
        {source === 'portal' && (
          <p>
            {ctx?.portal} · {mac(target)}
          </p>
        )}
        <div className="note">
          <ShieldCheck />
          {source === 'ram'
            ? 'Для импорта RAM Studio прочитает всю рабочую конфигурацию.'
            : 'По умолчанию Studio прочитает ревизии и доступную Flash.'}{' '}
          Снимок будет зашифрован.
        </div>
      </>
    )
  } else if (modal.kind === 'readopt') {
    const d = modal.device
    title = 'После перепрошивки · ' + d.name
    action = 'Подключить заново'
    body = (
      <>
        <p>
          {address(d)} · {mac(d)}
        </p>
        <p>
          Studio проверит MAC и MPU, попробует сохранённый доступ, а при отказе — заводской. Рабочий пароль
          будет сохранён в зашифрованном виде.
        </p>
        <p>
          Конфигурация с портала не заменит проект. Чтобы вернуть свою версию, откройте проект и нажмите
          «Отправить в контроллер».
        </p>
        <small>Если IP изменился, укажите новый адрес через «Указать адрес».</small>
        <OperationOptions action="readopt" backups={ctx?.backups || {}} />
      </>
    )
  } else if (modal.kind === 'deleteProject') {
    title = 'Удалить проект?'
    danger = true
    action = 'Удалить проект'
    body = (
      <p>
        «{modal.project.name}»: будут удалены все версии проекта, включая эталон. Это действие нельзя
        отменить.
      </p>
    )
  } else if (modal.kind === 'site') {
    title = 'Доступ сайта'
    action = 'Применить ко всем'
    body = (
      <>
        <p>
          Проверить и применить пароль сайта к контроллерам: {modal.devices.map((d) => d.name).join(', ')}.
        </p>
        <p>
          Платы с другим паролем будут перезапущены по очереди. Логин задаётся прошивкой и должен совпадать
          с логином сайта.
        </p>
        <OperationOptions action="otapwd" backups={ctx?.backups || {}} />
        {busy && <p role="status">Настраиваем доступ. Дождитесь отчёта по каждой плате…</p>}
      </>
    )
  } else if (modal.kind === 'result') {
    title = 'Результаты настройки'
    body = <p className="site-result">{modal.message}</p>
  } else if (modal.kind === 'delete') {
    title = 'Удалить контроллер?'
    danger = true
    const published = ctx?.publications.some((p) => p.device === modal.device.id)
    action = published ? '' : 'Удалить из Studio'
    body = (
      <p>
        {published
          ? 'Сначала удалите публикации этого контроллера из MQTT Discovery.'
          : `Удалятся доступ и снимки ${modal.device.name}. Проект и его версии сохранятся отдельно. Плата не изменится.`}
      </p>
    )
  } else if (modal.kind === 'logs') {
    title = 'Журнал контроллеров'
    body = <Journal device={modal.device} devices={modal.devices} />
  } else if (modal.kind === 'operate') {
    const { device, offer, project } = modal
    title = (offer ? 'Настроить доступ' : 'Управление') + ' · ' + device.name
    action = actions[operation]
    danger = operation === 'clear'
    body = (
      <>
        <p>
          {address(device)} · {device.snapshot.fw}
        </p>
        <Health device={device} />
        {offer ? (
          <>
            <p role="status">{offer.message}</p>
            {offer.default && (
              <div className="note">Вход с заводским паролем. Предлагаем заменить его.</div>
            )}
            {offer.mqtt && offer.default && (
              <p>Также найден совместимый пароль MQTT в HA. Записать его можно отдельно.</p>
            )}
          </>
        ) : (
          <Credentials device={device} />
        )}
        <label>
          Действие
          <select name="action" value={operation} onChange={(e) => setOperation(e.target.value as Action)}>
            {(Object.keys(actions) as Action[])
              .filter((k) =>
                offer
                  ? (k === 'otapwd' && offer.default) || (k === 'pwd' && offer.mqtt)
                  : (k !== 'push' || project?.baseline) && (k !== 'load' || device.snapshot.flash_size > 0),
              )
              .map((k) => (
                <option key={k} value={k}>
                  {actions[k]}
                </option>
              ))}
          </select>
        </label>
        <Settings
          key={operation}
          action={operation}
          device={device}
          project={project}
          site={ctx?.site_configured}
        />
        <OperationOptions action={operation} backups={ctx?.backups || {}} />
      </>
    )
  } else if (modal.kind === 'history') {
    title = 'История снимков'
    body = <Versions device={modal.device} />
  } else if (modal.kind === 'network') {
    title = 'Сеть и сервисы'
    body = (
      <>
        <dl>
          <dt>Studio 1.5.0</dt>
          <dd>{ctx?.dev ? 'Локальный запуск' : 'HA Ingress'}</dd>
          <dt>Интерфейс</dt>
          <dd>{ctx?.interfaces.join(', ') || 'не найден'}</dd>
          <dt>MQTT</dt>
          <dd>{ctx ? mqttLabel[ctx.mqtt] : 'Проверка…'}</dd>
          <dt>Защита снимков</dt>
          <dd>AES-256-GCM</dd>
        </dl>
        <h3>Ключи CAN OTA</h3>
        <CanKeys />
        <h3>Поиск устройств</h3>
        <p>
          Для mDNS нужна общая сеть с платой. Для отдельной LAN или VLAN укажите IP интерфейса Studio в
          настройке interface_ip и перезапустите приложение.
        </p>
        <h3>Подключение к Home Assistant</h3>
        <p>
          Подключите интеграцию MQTT к брокеру контроллера. Studio использует сервис MQTT Supervisor или
          адрес mqtt_host из настроек приложения. После изменения настроек перезапустите Studio.
        </p>
        <p>
          Для импорта нужна прошивка с API v1. Используйте доверенную сеть: плата принимает пароль по HTTP.
        </p>
      </>
    )
  } else if (modal.kind === 'publish') {
    const { device } = modal
    const existing = modal.pub
    const selectedChannel = device.channels.find((c) => c.key === channel)
    title = existing ? 'Изменить публикацию' : 'Опубликовать канал'
    action = ctx?.mqtt === 'online' ? 'Опубликовать' : ''
    body = (
      <>
        <p>
          {device.name} · MQTT Discovery
          {selectedChannel?.node
            ? ` · LightSpot ${selectedChannel.node.name || selectedChannel.node.mac} через мастер`
            : ''}
        </p>
        <label>
          Канал
          <select
            name="key"
            disabled={!!existing}
            value={channel}
            onChange={(e) => setChannel(e.target.value)}
          >
            {device.channels.map((r) => (
              <option key={r.key} value={r.key}>
                {modal.labels[r.key]}
              </option>
            ))}
          </select>
        </label>
        <label>
          Название сущности
          <input
            key={channel}
            name="name"
            required
            maxLength={64}
            defaultValue={existing?.name || channel}
          />
        </label>
        <Template
          key={channel}
          channel={channel}
          device={device}
          templates={ctx?.templates || {}}
          ready={setCanPublish}
          existing={existing}
        />
        {action ? (
          <>
            <Credentials device={device} />
            <div className="note">
              <Lightbulb />
              Проверим плату и отправим описание канала брокеру. Проверить сущность можно в разделе
              «Устройства и службы → MQTT».
            </div>
          </>
        ) : (
          <div className="note">
            <CircleAlert />
            Подключите Studio к брокеру контроллера в настройках приложения и повторите публикацию.
          </div>
        )}
      </>
    )
  } else if (modal.kind === 'remove') {
    title = 'Убрать канал из HA?'
    action = 'Удалить публикацию'
    danger = true
    body = (
      <p>
        Удалить описание «{modal.pub.name}» из MQTT Discovery? Связанные автоматизации HA могут перестать
        работать.
      </p>
    )
  } else if (modal.kind === 'forget') {
    title = 'Забыть доступ?'
    action = 'Забыть'
    danger = true
    body = (
      <p>
        Для следующего чтения {modal.device.name} потребуется снова ввести пароль. Снимки останутся
        доступны.
      </p>
    )
  }
  return (
    <dialog
      className={modal.kind === 'logs' ? 'journal-dialog' : undefined}
      ref={ref}
      aria-labelledby="modal-title"
      onCancel={(e) => {
        e.preventDefault()
        if (!busy) close()
      }}
    >
      <form onSubmit={send}>
        <div className="row">
          <h2 id="modal-title">{title}</h2>
          <button type="button" className="icon" aria-label="Закрыть" onClick={close} disabled={busy}>
            <X />
          </button>
        </div>
        {body}
        {error && (
          <div className="error" role="alert">
            {error}
          </div>
        )}
        <div className="actions">
          <button type="button" className="secondary" disabled={busy} onClick={close}>
            {action ? 'Отмена' : 'Закрыть'}
          </button>
          {action && (
            <button
              className={danger ? 'danger' : ''}
              disabled={busy || (modal.kind === 'publish' && !canPublish)}
            >
              {busy ? spin : null}
              {action}
            </button>
          )}
        </div>
      </form>
    </dialog>
  )
}

function App() {
  const [projects, setProjects] = useState<Summary[]>([])
  const [edit, setEdit] = useState<{
    device?: Device
    id?: string
    previous?: Summary
    scheme?: string
    plan?: CanPlan
  }>()
  const [attaching, setAttaching] = useState<string>()
  const [ctx, setCtx] = useState<Context>()
  const [devices, setDevices] = useState<Device[]>([])
  const [found, setFound] = useState<Candidate[]>([])
  const [scanning, setScanning] = useState(false)
  const [modal, setModal] = useState<Modal>()
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [connectionError, setConnectionError] = useState('')
  const [checking, setChecking] = useState('')

  async function refresh() {
    const [context, devices, projects] = await Promise.all([
      api<Context>('context'),
      api<Device[]>('devices'),
      api<Summary[]>('projects'),
    ])
    setProjects(projects)
    setCtx(context)
    setDevices(devices)
    setConnectionError('')
    return devices
  }
  async function scan() {
    setScanning(true)
    setError('')
    try {
      const discovery = api<Candidate[]>('discovery').then((list) =>
        setFound(list.sort((a, b) => a.ip.localeCompare(b.ip, 'en', { numeric: true }))),
      )
      await discovery
    } catch (e) {
      setError(errorText(e))
    } finally {
      setScanning(false)
    }
  }
  async function active(
    d: Device,
    kind: 'operate' | 'publish' | 'password' | 'check',
    project?: Summary,
    pub?: Publication,
    channel?: string,
  ) {
    if (checking) return
    setChecking(d.id)
    try {
      const device = await checkDevice(d.id)
      setDevices((current) => current.map((v) => (v.id === device.id ? device : v)))
      if (kind === 'check') {
        setNotice(device.health?.detail || 'Карточка обновлена')
      } else if (kind === 'publish') {
        if (!device.channels.length || (pub && !device.channels.some((c) => c.key === pub.key)))
          throw Error('Канал недоступен в текущей RAM.')
        const { boardOf, drivers, pinName } = await import('./logic')
        const [draft, boards] = project
          ? await Promise.all([api<Project>(`projects/${project.id}`), api<Boards>('boards')])
          : []
        const board = boards && draft ? boardOf(boards, draft.board) : undefined
        const labels = Object.fromEntries(
          device.channels.map((r) => {
            const nodeBoard =
              r.node && boards && draft
                ? boardOf(boards, draft.can_boards[r.node.mac] ?? null)
                : board
            const annotation = r.node
              ? draft?.annotations[`can:${r.node.mac}:item:${r.item ?? r.key}`]
              : draft?.annotations['item:' + r.key]
            return [
              r.key,
              [
                r.node?.name ? `${r.node.name} · ` : '',
                [r.item ?? r.key, annotation].filter(Boolean).join(' '),
                drivers[r.type] || `тип ${r.type}`,
                r.pin != null ? pinName(nodeBoard, r.pin) : '',
              ]
                .filter(Boolean)
                .join(' · '),
            ]
          }),
        )
        setModal({ kind, device, labels, pub, channel })
      } else if (kind === 'password') {
        if (device.health?.state !== 'factory') {
          setNotice(device.health?.detail || 'Обновите карточку контроллера.')
          return
        }
        setModal({
          kind: 'operate',
          device,
          offer: {
            default: true,
            mqtt: false,
            auth: { automatic: !device.remembered, saved: !!device.remembered },
            message: 'Замените заводской пароль HTTP / OTA.',
          },
        })
      } else setModal({ kind, device, project })
    } catch (e) {
      setConnectionError(errorText(e))
    } finally {
      setChecking('')
    }
  }
  useEffect(() => {
    const update = () => refresh().catch((e) => setConnectionError(errorText(e)))
    update()
    scan()
    const id = setInterval(() => {
      if (!document.hidden) update()
    }, 6000)
    return () => clearInterval(id)
  }, [])
  useEffect(() => {
    if (edit || modal) return
    const entered = () => {
      if (!document.hidden) refresh().catch((e) => setConnectionError(errorText(e)))
    }
    document.addEventListener('visibilitychange', entered)
    return () => document.removeEventListener('visibilitychange', entered)
  }, [edit, modal])
  useEffect(() => {
    const id = setTimeout(() => setNotice(''), 6500)
    return () => clearTimeout(id)
  }, [notice])

  function access(target: Candidate) {
    const device = devices.find((d) => d.mac === target.mac)
    setModal({
      kind: 'access',
      target,
      device,
      previous: device ? projects.find((p) => p.device === device.id) : undefined,
    })
  }
  async function submit(data: FormData) {
    if (!modal) return
    const values = Object.fromEntries(data)
    const auth = {
      username: values.username || '',
      password: values.password || '',
      saved: data.has('saved'),
      automatic: data.has('automatic'),
    }
    let message = ''
    if (modal.kind === 'manual') {
      const target = await api<Candidate>('probes', {
        ip: String(values.ip).trim(),
        port: Number(values.port),
      })
      access(target)
      return
    } else if (modal.kind === 'access') {
      const { ip, port, mac } = modal.target
      const result = await api<{
        id: string
        default: boolean
        mqtt: boolean
        warning?: string
        project?: string
      }>(`devices/${mac}/adopt`, {
        ip,
        port,
        mac,
        name: values.name,
        remember: data.has('remember'),
        include_ram: data.has('include_ram'),
        source: values.source || null,
        text: values.text,
        expected: modal.previous?.revision,
        ...auth,
      })
      message = result.warning || 'Доступ подтверждён. Зашифрованный снимок сохранён.'
      const device = (await refresh()).find((d) => d.id === result.id)!
      if (result.default || (result.mqtt && !modal.device)) {
        setNotice(message)
        setModal({
          kind: 'operate',
          device,
          offer: {
            ...result,
            auth: device.remembered ? { saved: true } : result.default ? { automatic: true } : auth,
            message,
          },
        })
        return
      }
      if (result.project) setEdit({ id: result.project })
    } else if (modal.kind === 'deleteProject') {
      await api(`projects/${modal.project.id}?revision=${modal.project.revision}`, undefined, 'DELETE')
      message = 'Проект удалён.'
    } else if (modal.kind === 'site') {
      const results: string[] = []
      for (const d of modal.devices) {
        try {
          const current = await checkDevice(d.id)
          if (current.health?.state === 'error' || current.health?.state === 'offline')
            throw Error(current.health.detail)
          const result = await api<{ message: string }>(`devices/${d.id}/operate`, {
            snapshot: current.snapshot.id,
            action: 'otapwd',
            use_site: true,
            backup: data.has('backup'),
            include_ram: data.has('include_ram'),
            saved: !!current.remembered,
            automatic: !current.remembered,
          })
          results.push(`${d.name}: ${result.message}`)
        } catch (e) {
          results.push(`${d.name}: ${errorText(e)}`)
        }
      }
      setModal({ kind: 'result', message: results.join('\n\n') })
      await refresh()
      return
    } else if (modal.kind === 'delete') {
      await api(`devices/${modal.device.id}`, undefined, 'DELETE')
      message = 'Контроллер удалён из Studio.'
    } else if (modal.kind === 'readopt') {
      const result = await api<{ default: boolean; mqtt: boolean }>(`devices/${modal.device.id}/readopt`, {
        backup: data.has('backup'),
        include_ram: data.has('include_ram'),
      })
      const device = (await refresh()).find((d) => d.id === modal.device.id)!
      message = `Доступ подтверждён · ${device.snapshot.fw}.${data.has('backup') ? ' Снимок сохранён отдельно от проекта.' : ''}`
      if (result.default || result.mqtt) {
        setModal({ kind: 'operate', device, offer: { ...result, message, auth: { saved: true } } })
        return
      }
    } else if (modal.kind === 'operate') {
      const { device, offer, project } = modal
      const file = data.get('file') as File | null
      const result = await api<{ message: string; default?: boolean; mqtt?: boolean }>(
        `devices/${device.id}/operate`,
        {
          ...(offer?.auth || auth),
          snapshot: device.snapshot.id,
          action: values.action,
          confirm_clear: data.has('confirm_clear'),
          use_site: data.has('use_site'),
          backup: data.has('backup'),
          include_ram: data.has('include_ram'),
          apply: data.has('apply'),
          new_password: values.new_password,
          serial: values.serial,
          udp: values.udp,
          server: values.server,
          origin: values.origin,
          project: project?.id,
          revision: project?.baseline,
          image: file ? await encodeImage(file) : undefined,
          mpu: device.snapshot.mpu,
        },
      )
      message = result.message
      if (values.action === 'firmware' && (result.default || result.mqtt)) {
        const updated = (await refresh()).find((d) => d.id === device.id)!
        setModal({
          kind: 'operate',
          device: updated,
          offer: {
            message,
            default: !!result.default,
            mqtt: !!result.mqtt,
            auth: updated.remembered ? { saved: true } : result.default ? { automatic: true } : auth,
          },
        })
        return
      }
      if (offer?.default && offer.mqtt) {
        const updated = (await refresh()).find((d) => d.id === device.id)!
        const changed = values.action === 'otapwd'
        setNotice(message)
        setModal({
          kind: 'operate',
          device: updated,
          offer: {
            ...offer,
            message,
            default: !changed,
            mqtt: changed,
            auth: changed ? { saved: true } : offer.auth,
          },
        })
        return
      }
      if (offer?.project) setEdit({ id: offer.project })
    } else if (modal.kind === 'publish') {
      const result = await api<{ default: boolean }>(`devices/${modal.device.id}/publish`, {
        ...auth,
        key: modal.pub?.key || values.key,
        publication_id: modal.pub?.id,
        state_topic: values.state_topic,
        template: values.template,
        subpath: values.subpath,
        allow_manual: data.has('allow_manual'),
        name: values.name,
        snapshot: modal.device.snapshot.id,
      })
      message = 'Брокер принял описание. Проверьте устройство в Home Assistant → MQTT.'
      if (result.default) message += ' Вход с заводским паролем. Смените его на карточке.'
    } else if (modal.kind === 'remove') {
      await api(`devices/${modal.device.id}/publications/${modal.pub.id}`, undefined, 'DELETE')
      message = 'Публикация удалена.'
    } else if (modal.kind === 'forget') {
      await api(`devices/${modal.device.id}/access/http`, undefined, 'DELETE')
      message = 'Доступ удалён.'
    }
    setModal(undefined)
    setNotice(message)
    await refresh().catch((e) => setConnectionError(errorText(e)))
  }
  const candidates = found.filter((c) => !devices.some((d) => d.mac === c.mac && address(c) === address(d)))
  const can = ctx?.can
  const nodes = can?.nodes.filter((n) => !n.candidate) ?? []
  const newNodes = can?.nodes.filter((n) => n.candidate) ?? []
  const selected = newNodes.find((n) => JSON.stringify([n.bus, n.mac]) === attaching)
  if (edit)
    return (
      <>
        <ProjectPage
          {...edit}
          can={can}
          controllers={devices}
          portal={ctx?.portal}
          back={() => {
            setEdit(undefined)
            refresh().catch((e) => setConnectionError(errorText(e)))
          }}
        />
        {notice && (
          <div className="toast" role="status">
            {notice}
          </div>
        )}
      </>
    )
  return (
    <>
      <header>
        <div className="wrap row">
          <div className="logo">
            <img src="./mark.svg" alt="" />
            LightHub <span>Studio</span>
          </div>
          <div className="tools">
            <button className="health" onClick={() => setModal({ kind: 'network' })}>
              <i className={ctx?.mqtt === 'online' && !connectionError ? 'online' : ''} />
              MQTT <span>{connectionError ? 'Нет связи' : ctx ? mqttLabel[ctx.mqtt] : '…'}</span>
            </button>
            <button
              className="icon"
              aria-label="Сеть и сервисы"
              title="Сеть и сервисы"
              onClick={() => setModal({ kind: 'network' })}
            >
              <CircleHelp />
            </button>
          </div>
        </div>
      </header>
      <main className="wrap">
        <div className="row heading">
          <div>
            <h1>Контроллеры</h1>
            <p>Подключение LightHub и импорт настроек в Home Assistant</p>
          </div>
          <div className="tools">
            <button className="secondary" onClick={() => setEdit({})}>
              <GitFork />
              Новый проект
            </button>
            <button className="secondary" disabled={scanning} onClick={scan}>
              <RefreshCw className={scanning ? 'spin' : ''} />
              {scanning ? 'Поиск…' : 'Повторить поиск'}
            </button>
            <button onClick={() => setModal({ kind: 'manual' })}>
              <Plus />
              Указать адрес
            </button>
          </div>
        </div>
        {connectionError && (
          <div role="alert" className="error">
            {connectionError}
          </div>
        )}
        {ctx?.sync_failed && (
          <div className="error">Не удалось повторить публикацию. Проверьте доступ к MQTT.</div>
        )}
        <datalist id="can-buses">
          {Array.from(
            new Set(
              Object.values(can?.masters ?? {})
                .map((m) => m.bus)
                .filter(Boolean),
            ),
          ).map((b) => (
            <option key={b} value={b} />
          ))}
        </datalist>
        {!!devices.length && (
          <section>
            <h2>
              <Layers />
              Мои контроллеры <b>{devices.length}</b>
            </h2>
            <div className="tools">
              <button className="secondary" onClick={() => setModal({ kind: 'logs', devices })}>
                <Radio />
                Общий журнал
              </button>
              {ctx?.site_configured && (
                <button className="secondary" onClick={() => setModal({ kind: 'site', devices })}>
                  <KeyRound />
                  Применить доступ сайта ко всем
                </button>
              )}
            </div>
            {devices.map((d) => {
              const s = d.snapshot
              const project = projects.find((p) => p.device === d.id)
              const pubs = ctx?.publications.filter((p) => p.device === d.id) || []
              return (
                <article className="device" key={d.id}>
                  <div className="deviceMain">
                    <div className="identity">
                      {board}
                      <div>
                        <h3>{d.name}</h3>
                        <Health device={d} />
                        <code>{address(d)}</code>
                        <small>{mac(d)}</small>
                      </div>
                    </div>
                    <div>
                      <strong>
                        <Cpu />
                        {s.mpu.toUpperCase()} · {s.items} кан. · {s.inputs} вх.
                      </strong>
                      <small>
                        Прошивка: <span className="firmware-version">{s.fw}</span>
                      </small>
                      <small>
                        {d.log
                          ? `Serial ${d.log.serial} · UDP ${d.log.udp}${d.log.paused ? ' · пауза' : d.log.ready === 0 ? ' · не запущен' : ''}`
                          : 'Уровни: см. «Управление»'}
                      </small>
                      {d.network && (
                        <small
                          title={`Сохранено: ${d.network.ip} · маска ${d.network.mask} · шлюз ${d.network.gw} · DNS ${d.network.dns}`}
                        >
                          {d.network.dhcp_fallback || d.network.ip === '0.0.0.0'
                            ? 'DHCP'
                            : 'Статический IP'}
                        </small>
                      )}
                    </div>
                    <div>
                      <strong>
                        <LockKeyhole />
                        Последнее чтение
                      </strong>
                      <small>{date(s.created)}</small>
                      <small>Flash: {s.saved_etag || '—'}</small>
                      <small>RAM: {s.etag || '—'}</small>
                      {s.source === 'flash' && <small>Каналы из Flash · ревизии совпадают</small>}
                      {s.stored === 'invalid' && <small className="error">Ошибка загрузки Flash</small>}
                      {s.etag && s.saved_etag && s.saved_etag !== s.etag && (
                        <small className="revision-warning">Ревизии различаются</small>
                      )}
                    </div>
                    {d.channels.length ? (
                      <button disabled={!!checking} onClick={() => active(d, 'publish', project)}>
                        <Home />
                        Опубликовать канал
                      </button>
                    ) : (
                      <small>
                        {s.active && !s.ram_size && !s.source
                          ? 'Для каналов нужен снимок RAM: «Свойства и снимок»'
                          : 'Нет каналов MQTT'}
                      </small>
                    )}
                  </div>
                  <div className="channel-summary">
                    {Object.entries(d.types).map(([type, count]) => (
                      <span key={type}>
                        {type} <b>{count}</b>
                      </span>
                    ))}
                    {d.portal.get === 1 && (
                      <small>
                        Портал: {d.portal.server}
                        {d.portal.uri} · автосохранение {d.portal.save ? 'вкл.' : 'выкл.'}
                      </small>
                    )}
                  </div>
                  {can?.masters[d.id] && (
                    <BusSettings id={d.id} master={can.masters[d.id]} refresh={refresh} />
                  )}
                  {d.health?.state === 'factory' && (
                    <div className="access-warning row">
                      <span>На плате действует заводской пароль HTTP / OTA.</span>
                      <button
                        className="secondary"
                        disabled={!!checking}
                        onClick={() => active(d, 'password')}
                      >
                        <KeyRound />
                        {ctx?.site_configured ? 'Применить пароль сайта' : 'Сменить пароль'}
                      </button>
                    </div>
                  )}
                  {d.health?.state === 'error' && <div className="error">{d.health.detail}</div>}
                  {pubs.map((pub) => (
                    <div className="publication" key={pub.id}>
                      <a
                        href={`/config/entities?search=${encodeURIComponent(pub.entity || pub.name)}`}
                        target="_blank"
                        rel="noopener"
                        title={
                          pub.entity
                            ? `Открыть ${pub.entity} в HA`
                            : 'Найти в HA · ожидается запись реестра'
                        }
                        onClick={(e) => {
                          if (!pub.entity || e.metaKey || e.ctrlKey || e.shiftKey) return
                          try {
                            const ha = window.top?.document.querySelector('home-assistant')
                            if (ha) {
                              ha.dispatchEvent(
                                new CustomEvent('hass-more-info', {
                                  detail: { entityId: pub.entity },
                                  bubbles: true,
                                  composed: true,
                                }),
                              )
                              e.preventDefault()
                            }
                          } catch {
                            /* Cross-origin embedding: use the HA search link. */
                          }
                        }}
                      >
                        <strong>
                          <Lightbulb />
                          {pub.name}
                          <small>
                            {pub.key} · {pub.state_topic || 'Только команда'}
                          </small>
                        </strong>
                        <span>{pubLabel[pub.action]}</span>
                        <span>
                          {pub.action === 'manual'
                            ? 'Старая запись могла сохраниться у брокера'
                            : pub.availability === 'disconnected'
                              ? 'Нет связи с платой'
                              : pub.value
                                ? `Статус MQTT: ${pub.value}`
                                : pub.state_topic
                                  ? 'Ждём значение MQTT'
                                  : 'Без обратной связи'}
                        </span>
                      </a>
                      <button
                        className="secondary"
                        disabled={
                          !!checking || !pub.settings || pub.action === 'other' || pub.action === 'remove'
                        }
                        onClick={() => active(d, 'publish', project, pub)}
                      >
                        Изменить
                      </button>
                      <button
                        className="icon"
                        aria-label={`Удалить ${pub.name}`}
                        onClick={() => setModal({ kind: 'remove', device: d, pub })}
                      >
                        <Trash2 />
                      </button>
                    </div>
                  ))}
                  <div className="foot">
                    <button
                      className="edit-project"
                      onClick={() => setEdit({ device: d, id: project?.id })}
                    >
                      <GitFork />
                      {project ? 'Редактировать' : 'Создать проект'}
                    </button>
                    {project && (
                      <button onClick={() => setEdit({ device: d, previous: project })}>
                        <RefreshCw />
                        Импорт
                      </button>
                    )}
                    <button disabled={!!checking} onClick={() => active(d, 'operate', project)}>
                      <Cpu />
                      {checking === d.id ? 'Проверка…' : 'Управление'}
                    </button>
                    <button disabled={!!checking} onClick={() => active(d, 'check')}>
                      <RefreshCw /> Проверить HTTP
                    </button>
                    <button onClick={() => setModal({ kind: 'logs', device: d, devices })}>
                      <Radio />
                      Журнал
                    </button>
                    <button onClick={() => access(d)}>
                      <Database />
                      Свойства и снимок
                    </button>
                    {(d.health?.state !== 'online' || d.pending || !s.active || s.stored === 'invalid') && (
                      <button onClick={() => setModal({ kind: 'readopt', device: d })}>
                        <RefreshCw />
                        После перепрошивки
                      </button>
                    )}
                    <button onClick={() => setModal({ kind: 'history', device: d })}>
                      <History />
                      История
                    </button>
                    {!!(d.remembered || d.pending) && (
                      <button onClick={() => setModal({ kind: 'forget', device: d })}>
                        <KeyRound />
                        Забыть доступ
                      </button>
                    )}
                    <button onClick={() => setModal({ kind: 'delete', device: d })}>
                      <Trash2 />
                      Удалить
                    </button>
                  </div>
                </article>
              )
            })}
          </section>
        )}
        {can && !!nodes.length && (
          <section>
            <h2>
              <Network />
              Устройства CAN <b>{nodes.length}</b>
            </h2>
            <div className="grid">
              {nodes.map((n) => {
                const project = projects.find((p) => p.device === n.owner && n.owner)
                const master = devices.find((d) => d.id === n.owner)
                return (
                  <NodeCard
                    key={JSON.stringify([n.bus, n.mac])}
                    node={n}
                    can={can}
                    device={master}
                    refresh={refresh}
                    open={
                      project ? () => setEdit({ id: project.id, scheme: n.scheme ?? undefined }) : undefined
                    }
                    onPublish={
                      master && project && n.active
                        ? (channel) => active(master, 'publish', project, undefined, channel)
                        : undefined
                    }
                  />
                )
              })}
            </div>
          </section>
        )}
        {projects.some((p) => !p.device) && (
          <section>
            <h2>
              <GitFork />
              Проекты без контроллера
            </h2>
            <div className="project-list">
              {projects
                .filter((p) => !p.device)
                .map((p) => (
                  <div className="project-entry" key={p.id}>
                    <button className="secondary" onClick={() => setEdit({ id: p.id })}>
                      {p.name}
                      <small>
                        Черновик {p.revision}
                        {p.baseline && ` · эталон ${p.baseline}`}
                      </small>
                      <ArrowRight />
                    </button>
                    <button
                      className="icon"
                      title="Удалить проект"
                      aria-label={`Удалить проект ${p.name}`}
                      onClick={() => setModal({ kind: 'deleteProject', project: p })}
                    >
                      <Trash2 />
                    </button>
                  </div>
                ))}
            </div>
          </section>
        )}
        <section>
          <div className="row group">
            <h2>
              <Radio />
              Обнаружено в сети <b>{candidates.length + newNodes.length}</b>
            </h2>
            <button className="interface" onClick={() => setModal({ kind: 'network' })}>
              <Network />
              {ctx?.interfaces.join(' · ') || 'Сеть'}
              <ChevronDown />
            </button>
          </div>
          {error && (
            <div role="alert" className="error">
              {error}
            </div>
          )}
          <div className="grid">
            {can &&
              newNodes.map((n) => {
                const key = JSON.stringify([n.bus, n.mac])
                return <NodeCard key={key} node={n} can={can} open={() => setAttaching(key)} />
              })}
            {candidates.map((c) => (
              <article key={address(c)} className="candidate">
                <div className="picture">{board}</div>
                <div className="status">
                  <i className="online" />
                  mDNS
                </div>
                <h3>{c.name}</h3>
                <div className="addr">
                  <Server />
                  {address(c)}
                </div>
                <code>MAC &nbsp;{mac(c)}</code>
                <button onClick={() => access(c)}>
                  {devices.some((d) => d.mac === c.mac) ? 'Сверить адрес' : 'Подключить'}
                  <ArrowRight />
                </button>
              </article>
            ))}
          </div>
          {!candidates.length && !newNodes.length && !error && (
            <article className="empty">
              {scanning ? spin : <ScanLine />}
              <h3>{scanning ? 'Ищем LightHub в локальной сети…' : 'Новых контроллеров не найдено'}</h3>
              {!scanning && <p>Проверьте питание и VLAN или укажите IP-адрес вручную.</p>}
            </article>
          )}
        </section>
        <footer>
          <ShieldCheck />
          При подключении Studio только читает настройки и сохраняет зашифрованный снимок.
        </footer>
      </main>
      {can && selected && (
        <AttachDialog
          can={can}
          node={selected}
          devices={devices}
          projects={projects}
          close={() => setAttaching(undefined)}
          add={(plan) => {
            setAttaching(undefined)
            setEdit({ id: plan.project, plan })
          }}
        />
      )}
      {modal && (
        <Dialog
          key={
            modal.kind === 'operate'
              ? `${modal.device.snapshot.id}:${modal.offer?.default}:${modal.offer?.mqtt}`
              : modal.kind
          }
          modal={modal}
          ctx={ctx}
          close={() => {
            if (modal.kind === 'operate' && modal.offer?.project) setEdit({ id: modal.offer.project })
            setModal(undefined)
            refresh().catch((e) => setConnectionError(errorText(e)))
          }}
          submit={submit}
        />
      )}
      {notice && (
        <div className="toast" role="status">
          <Check />
          {notice}
        </div>
      )}
    </>
  )
}

createRoot(document.getElementById('root')!).render(<App />)
