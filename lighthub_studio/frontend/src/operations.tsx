import { useEffect, useRef, useState } from 'react'
import { api, date, encodeFile, type Device, type Snapshot, type Publication } from './api'
import type { Summary } from './projects'

export const actions = {
  load: 'Загрузить Flash в RAM',
  get: 'Получить конфигурацию с портала',
  push: 'Применить эталон Studio',
  restore: 'Восстановить Flash из снимка',
  log: 'Уровни логирования',
  reboot: 'Перезапустить',
  otapwd: 'Изменить пароль HTTP / OTA',
  pwd: 'Записать пароль MQTT из HA',
  firmware: 'Обновить прошивку',
  clear: 'Очистить настройки (clear)',
}
export type Action = keyof typeof actions

function uptime(seconds: number) {
  const days = Math.floor(seconds / 86400)
  const clock = [Math.floor(seconds / 3600) % 24, Math.floor(seconds / 60) % 60, seconds % 60]
    .map((n) => String(n).padStart(2, '0'))
    .join(':')
  return days ? `${days} д ${clock}` : clock
}

export function Health({ device }: { device: Device }) {
  const live = device.telemetry
  if (live) {
    const labels = {
      mismatch: 'Другой MAC',
      offline: 'Нет связи',
      online: 'На связи',
      retained: 'Сохранённые данные',
      stale: 'Данные устарели',
      busy: 'Занят',
      waiting: 'Ждём данные',
      broker_offline: 'Брокер недоступен',
      ambiguous: 'Общий адрес · ждём MAC',
    }
    const u = live.uptime
    const pull = device.portal.get === 1
    return (
      <>
        <small className="controller-health">
          <i
            className={
              live.state === 'mismatch'
                ? 'fault'
                : live.state === 'online'
                  ? pull
                    ? 'factory'
                    : 'online'
                  : 'offline'
            }
          />
          MQTT · {labels[live.state]}
          {pull ? ' · Автозагрузка с портала' : ''}
        </small>
        {u != null && <small className="controller-stat">Uptime {uptime(u)}</small>}
        {live.freeheap != null && (
          <small className="controller-stat">Свободно RAM: {live.freeheap.toLocaleString('ru-RU')} Б</small>
        )}
        {live.changed && (
          <small className="revision-warning">$info отличается от снимка · проверьте плату</small>
        )}
      </>
    )
  }
  const health = device.health
  const pull = device.portal.get === 1 && (health?.state === 'online' || health?.state === 'factory')
  const hint = pull
    ? `${health.detail.replace(/\.$/, '')}. При запуске плата запрашивает конфигурацию с ${device.portal.server || 'портала'}${device.portal.uri || ''}. Успешная запись во Flash из Studio отключает автозагрузку. Для применения в RAM нужен load.`
    : health?.detail
  const label = health
    ? {
        online: health.site ? 'Доступ сайта' : 'На связи',
        factory: 'Заводской пароль',
        offline: 'Нет связи',
        error: 'Ошибка доступа',
      }[health.state]
    : 'Не проверен'
  return (
    <small className="controller-health" title={hint}>
      <i className={health?.state === 'error' ? 'fault' : pull ? 'factory' : health?.state || 'offline'} />
      {label}
      {pull ? ' · Автозагрузка с портала' : ''}
    </small>
  )
}

function LogLevels({ device }: { device: Device }) {
  const ref = useRef<HTMLDivElement>(null)
  const [attempt, retry] = useState(0)
  const [result, setResult] = useState<{ log: Device['log']; legacy: boolean; default: boolean }>()
  const [error, setError] = useState('')
  useEffect(() => {
    let active = true
    const form = new FormData(ref.current?.closest('form') ?? undefined)
    const auth = {
      saved: form.has('saved'),
      automatic: form.has('automatic'),
      username: form.get('username') || '',
      password: form.get('password') || '',
    }
    api<NonNullable<typeof result>>(`devices/${device.id}/levels`, auth)
      .then((value) => {
        if (active) setResult(value)
      })
      .catch((e) => {
        if (active) setError(e.message)
      })
    return () => {
      active = false
    }
  }, [device.id, attempt])
  const levels = result?.log
  if (!result && !error) return <div ref={ref}>Читаем уровни с контроллера…</div>
  return (
    <>
      {result?.default && device.health?.state !== 'factory' && (
        <p className="access-warning">Вход с заводским паролем.</p>
      )}
      <p>
        {levels
          ? `${result?.legacy ? 'Сохранено в LHC3' : 'Сейчас на плате'}: Serial ${levels.serial} · UDP ${levels.udp}`
          : `${error} Уровни неизвестны. Введите оба значения.`}
      </p>
      <div className="fields">
        {(['serial', 'udp'] as const).map((name) => (
          <label key={name}>
            {name.toUpperCase()}
            <input name={name} type="number" min={0} max={9} required defaultValue={levels?.[name] ?? ''} />
          </label>
        ))}
      </div>
      <small>0 — выключено · 3 — ошибки · 6 — инфо · 7 — отладка. Оба уровня сохраняются на плате.</small>
      <button
        type="button"
        className="secondary"
        onClick={() => {
          setResult(undefined)
          setError('')
          retry((n) => n + 1)
        }}
      >
        Прочитать уровни заново
      </button>
    </>
  )
}

export function IncludeRam() {
  return (
    <label className="check">
      <input type="checkbox" name="include_ram" />
      Прочитать всю RAM · рабочие значения, медленно на удалённых платах
    </label>
  )
}

export function OperationOptions({
  action,
  backups,
}: {
  action: Action | 'deploy' | 'readopt'
  backups: Record<string, boolean>
}) {
  const [values, setValues] = useState<Record<string, boolean>>({})
  const backup = values[action] ?? backups[action] ?? !['log', 'reboot', 'pwd', 'otapwd'].includes(action)
  const [problem, setProblem] = useState('')
  async function prefer(backup: boolean) {
    setValues((v) => ({ ...v, [action]: backup }))
    setProblem('')
    try {
      await api('preferences/backup', { action, backup }, 'PUT')
    } catch (e) {
      setProblem((e as Error).message)
    }
  }
  return (
    <div key={action}>
      {['deploy', 'push', 'restore'].includes(action) && (
        <label className="check">
          <input name="apply" type="checkbox" defaultChecked />
          Применить после записи (load)
        </label>
      )}
      <label className="check">
        <input name="backup" type="checkbox" checked={backup} onChange={(e) => prefer(e.target.checked)} />
        Сохранить снимок Flash
      </label>
      {(backup || action === 'pwd' || action === 'readopt') && <IncludeRam />}
      {problem && <small role="alert">Настройка не сохранена: {problem}</small>}
    </div>
  )
}

export function Credentials({ device, checkPending = false }: { device?: Device; checkPending?: boolean }) {
  const known = Boolean(device?.remembered || (checkPending && device?.pending))
  const [saved, setSaved] = useState(true)
  return (
    <>
      <label className="check">
        <input
          type="checkbox"
          name={known ? 'saved' : 'automatic'}
          checked={saved}
          onChange={(e) => setSaved(e.target.checked)}
        />
        {known ? 'Использовать сохранённый доступ' : 'Проверить реквизиты сайта и заводской доступ'}
      </label>
      {device?.health?.state === 'factory' && (
        <p className="access-warning">
          Используется заводской пароль. Его можно заменить на карточке контроллера.
        </p>
      )}
      {device?.health?.state === 'error' && <p className="error">{device.health.detail}</p>}
      {!saved && (
        <div className="fields">
          <label>
            Логин
            <input name="username" required maxLength={64} autoComplete="username" />
          </label>
          <label>
            Пароль
            <input type="password" name="password" maxLength={128} autoComplete="current-password" />
          </label>
        </div>
      )}
    </>
  )
}

function generate() {
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-'
  return Array.from(crypto.getRandomValues(new Uint8Array(15)), (b) => alphabet[b % 64]).join('')
}
export function Settings({
  action,
  device,
  project,
  site,
}: {
  action: Action
  device: Device
  project?: Summary
  site?: boolean
}) {
  const [useSite, setUseSite] = useState(!!site)
  const [password, setPassword] = useState(generate)
  const [show, setShow] = useState(false)
  const [history, setHistory] = useState<Snapshot[]>([])
  const [error, setError] = useState('')
  useEffect(() => {
    if (action === 'restore')
      api<Snapshot[]>(`devices/${device.id}/snapshots`)
        .then(setHistory)
        .catch((e) => setError(e.message))
  }, [action, device.id])
  const portal = device.portal
  return (
    <>
      {action === 'clear' && (
        <>
          <p className="error">
            Будут стёрты Flash и системные настройки, включая сеть, адрес портала и пароли. Снимок Flash
            сохраняет только конфигурацию JSON. Плата не перезапустится автоматически. После перезапуска
            адрес и доступ могут измениться.
          </p>
          <label className="check">
            <input type="checkbox" name="confirm_clear" required />
            Подтверждаю очистку {device.name} · {device.mac}
          </label>
        </>
      )}
      {action === 'restore' && (
        <label>
          Снимок Flash
          <select required name="origin" defaultValue="">
            <option value="">Выберите снимок</option>
            {history
              .filter((s) => s.flash_size)
              .map((s) => (
                <option key={s.id} value={s.id}>
                  {date(s.created)} · {s.saved_etag || s.fw}
                </option>
              ))}
          </select>
          {error}
        </label>
      )}
      {action === 'push' && (
        <p>
          Эталон №{project?.baseline} · {project?.name}
        </p>
      )}
      {(action === 'push' || action === 'restore') && (
        <p>
          Push заменит Flash и отключит автозагрузку с портала. Без применения текущая RAM останется
          активной.
        </p>
      )}
      {action === 'load' && (
        <p>Текущие рабочие значения будут заменены конфигурацией Flash · {device.snapshot.saved_etag}.</p>
      )}
      {action === 'get' && (
        <>
          <p>
            Плата запросит конфигурацию и применит её. Автосохранение Flash:{' '}
            {portal.save ? 'вкл.' : 'выкл.'}
          </p>
          <label>
            Новый портал · необязательно
            <input
              name="server"
              maxLength={31}
              placeholder={(portal.server || 'host') + (portal.uri || '/cnf')}
            />
          </label>
          <small>
            Пустое поле — текущий портал. Новый host[:port][/base] сохранится и включит Pull при старте.
          </small>
        </>
      )}
      {action === 'log' && <LogLevels device={device} />}
      {action === 'otapwd' && (
        <>
          {site && (
            <label className="check">
              <input
                name="use_site"
                type="checkbox"
                checked={useSite}
                onChange={(e) => setUseSite(e.target.checked)}
              />
              Использовать пароль сайта
            </label>
          )}
          {useSite ? (
            <p>
              Логин сайта должен совпадать с логином прошивки. Studio запишет пароль, перезапустит плату и
              проверит вход.
            </p>
          ) : (
            <>
              <label>
                Новый пароль
                <input
                  name="new_password"
                  value={password}
                  type={show ? 'text' : 'password'}
                  onChange={(e) => setPassword(e.target.value)}
                  minLength={8}
                  maxLength={15}
                  autoComplete="new-password"
                  required
                />
              </label>
              <div className="tools">
                <button type="button" className="secondary" onClick={() => setShow(!show)}>
                  {show ? 'Скрыть' : 'Показать'}
                </button>
                <button type="button" className="secondary" onClick={() => setPassword(generate())}>
                  Сгенерировать
                </button>
              </div>
              <p>Сохраните пароль. Studio перезапустит плату, проверит вход и запомнит новый пароль.</p>
            </>
          )}
        </>
      )}
      {action === 'pwd' && (
        <p>
          Записать через pwd пароль совпадающего брокера и пользователя из HA? Пароль сохранится на плате и
          будет использован при следующем подключении MQTT.
        </p>
      )}
      {action === 'firmware' && (
        <>
          <label>
            Образ приложения · {device.snapshot.mpu}
            <input name="file" type="file" accept=".bin" required />
          </label>
          <p>
            Текущая версия: {device.snapshot.fw}. Используйте .bin для своей сборки. После OTA плата
            перезапустится.
          </p>
        </>
      )}
      {action === 'reboot' && (
        <p>При перезапуске возможна загрузка с портала и изменение состояния выходов.</p>
      )}
    </>
  )
}

export async function encodeImage(file: File) {
  if (file.size > 3145728 || !file.name.toLowerCase().endsWith('.bin')) throw Error('Нужен .bin до 3 МиБ.')
  return encodeFile(file)
}

const priorities = ['EMERG', 'ALERT', 'CRIT', 'ERROR', 'WARN', 'NOTICE', 'INFO', 'DEBUG']
function LogMessage({ value, source }: { value: string; source: string }) {
  const body = source === 'UDP' ? value.replace(/^<\d{1,3}>\S+ \S+\[0\]:\s*/, '') : value
  return (
    <>
      {body.split(/(\b(?:[A-Z][A-Z0-9_-]{1,14}|Modbus|Syslog|1-Wire):)/g).map((part, i) =>
        i % 2 ? (
          <b className="log-key" data-key={part.toUpperCase()} key={i}>
            {part}
          </b>
        ) : (
          part
        ),
      )}
    </>
  )
}

export function Journal({ device, devices }: { device?: Device; devices: Device[] }) {
  const [log, setLog] = useState<{
    state: string
    port: number
    limit: number
    persist: boolean
    days: number
    archive_limit: number
    dropped: number
    storage_error: boolean
    filtered: number
    unknown: number
    rotated: number
    cursor: number
    more: boolean
    entries: {
      seq: number
      name: string
      source: string
      topic: string
      value: string
      time: string
      severity: number | null
    }[]
  }>()
  const [selected, setSelected] = useState(device?.id || '')
  const [words, setWords] = useState('')
  const [source, setSource] = useState('')
  const [levels, setLevels] = useState('')
  const [archive, setArchive] = useState(false)
  const [from, setFrom] = useState('')
  const [to, setTo] = useState('')
  const [until, setUntil] = useState<number>()
  const [pages, setPages] = useState<number[]>([])
  const live = !archive && until === undefined
  const current = devices.find((d) => d.id === selected)
  const [error, setError] = useState('')
  useEffect(() => {
    let active = true
    if (archive) setLog(undefined)
    const query = new URLSearchParams({ device: selected, q: words, source, levels })
    if (archive) {
      query.set('archive', 'true')
      if (from) query.set('start', String(new Date(from + 'T00:00:00').getTime() * 1000))
      if (to) {
        const end = new Date(to + 'T00:00:00')
        end.setDate(end.getDate() + 1)
        query.set('until', String(end.getTime() * 1000 - 1))
      }
    } else if (until !== undefined) query.set('until', String(until))
    if (pages.length) query.set('before', String(pages[pages.length - 1]))
    async function update() {
      try {
        const value = await api<NonNullable<typeof log>>(`logs?${query}`)
        if (active) {
          setLog(value)
          setError('')
        }
      } catch (e) {
        if (active) setError((e as Error).message)
      }
      if (active && live) timer = window.setTimeout(update, 2000)
    }
    let timer = window.setTimeout(update, archive ? 350 : 150)
    return () => {
      active = false
      window.clearTimeout(timer)
    }
  }, [selected, words, source, levels, archive, from, to, until, pages, live])
  return (
    <>
      <div className="journal-filters">
        <label>
          Контроллер
          <select
            value={selected}
            onChange={(e) => {
              setSelected(e.target.value)
              setPages([])
            }}
          >
            <option value="">Все контроллеры</option>
            {devices.map((d) => (
              <option key={d.id} value={d.id}>
                {d.name} · {d.ip}
              </option>
            ))}
          </select>
        </label>
        <label>
          Источник
          <select
            value={source}
            onChange={(e) => {
              setSource(e.target.value)
              setPages([])
            }}
          >
            <option value="">UDP и MQTT</option>
            <option>UDP</option>
            <option>MQTT</option>
          </select>
        </label>
        <label>
          Важность
          <select
            value={levels}
            onChange={(e) => {
              setLevels(e.target.value)
              setPages([])
            }}
          >
            <option value="">Все уровни</option>
            <option value="0123">Ошибки и выше</option>
            <option value="01234">WARN и выше</option>
            <option value="0123456">INFO и выше</option>
            {priorities.map((p, i) => (
              <option key={p} value={i}>
                {i} · {p}
              </option>
            ))}
            <option value="x">Без уровня</option>
          </select>
        </label>
        <label>
          Поиск
          <input
            type="search"
            maxLength={128}
            placeholder="Имя, топик, слова…"
            value={words}
            onChange={(e) => {
              setWords(e.target.value)
              setPages([])
            }}
            onKeyDown={(e) => {
              if (e.key === 'Enter') e.preventDefault()
            }}
          />
        </label>
      </div>
      <div className="row">
        <label className="check">
          <input
            type="checkbox"
            checked={archive}
            onChange={(e) => {
              setArchive(e.target.checked)
              setPages([])
              setUntil(undefined)
              setLog(undefined)
            }}
          />
          Архив
        </label>
        {!archive && (
          <>
            <label className="check">
              <input
                type="checkbox"
                checked={live}
                disabled={!log}
                onChange={(e) => {
                  setUntil(e.target.checked ? undefined : log?.cursor)
                  setPages([])
                }}
              />
              Живой журнал
            </label>
            <small>
              {log?.state || '…'} · {live ? 'обновление 2 с' : 'пауза просмотра'}
            </small>
          </>
        )}
        {archive && (
          <>
            <label>
              С
              <input
                type="date"
                min="1970-01-01"
                max={to || undefined}
                value={from}
                onChange={(e) => {
                  setFrom(e.target.value)
                  setPages([])
                }}
              />
            </label>
            <label>
              По
              <input
                type="date"
                min={from || '1970-01-01'}
                value={to}
                onChange={(e) => {
                  setTo(e.target.value)
                  setPages([])
                }}
              />
            </label>
            <button type="button" className="secondary" onClick={() => setPages([])}>
              Обновить
            </button>
          </>
        )}
      </div>
      {log && (
        <small>
          {archive
            ? `До ${log.days} дн. и ${log.archive_limit} событий на плату · даты по местному времени`
            : `В памяти до ${log.limit} на плату · за сеанс: вытеснено ${log.rotated}, скрыто ${log.filtered}, неизвестных UDP ${log.unknown}`}
          {' · '}
          {log.persist ? 'архив шифруется каждые 5 с' : 'запись в архив выключена'}
        </small>
      )}
      {current && (
        <small>
          {current.log
            ? `UDP ${current.log.udp} · ${current.log.paused ? 'пауза отправителя' : current.log.ready === 1 ? 'отправитель запущен' : current.log.ready === 0 ? 'отправитель не запущен' : 'нет статуса'}`
            : ''}{' '}
          {current.syslog_port ? ` · порт платы ${current.syslog_port}` : ' · порт syslog неизвестен'}
        </small>
      )}
      {current?.syslog_port && log && current.syslog_port !== log.port ? (
        <p className="access-warning">Порт платы и syslog_port Studio не совпадают.</p>
      ) : null}
      {log?.storage_error && (
        <p className="error">Ошибка хранения журнала. Проверьте диск и ключ Studio.</p>
      )}
      {!!log?.dropped && <p className="error">Переполнение очереди архива: {log.dropped}</p>}
      {error && <p className="error">{error}</p>}
      <div
        className="journal"
        key={`${selected}:${source}:${words}:${levels}:${archive}:${from}:${to}:${pages.length}`}
      >
        {log?.entries.map((e) => (
          <div key={e.seq} data-level={e.severity ?? 'none'}>
            <small>
              <b className="severity">{e.severity == null ? '—' : priorities[e.severity]}</b> {date(e.time)}{' '}
              · {e.name} · {e.source} · {e.topic}
            </small>
            <LogMessage source={e.source} value={e.value} />
          </div>
        ))}
        {!log?.entries.length && <p>{!log ? 'Загрузка…' : 'Нет событий по выбранным условиям'}</p>}
      </div>
      <div className="tools">
        {!!pages.length && (
          <button type="button" className="secondary" onClick={() => setPages((p) => p.slice(0, -1))}>
            Новее
          </button>
        )}
        {log?.more && (
          <button
            type="button"
            className="secondary"
            onClick={() => {
              if (live) setUntil(log.cursor)
              setPages((p) => [...p, log.entries[log.entries.length - 1].seq])
            }}
          >
            Старее
          </button>
        )}
      </div>
    </>
  )
}

type Preview = {
  domain: string
  fields: Record<string, string>
  matches: string[]
  groups: string[]
  conflict?: string
  status: string
  skip: boolean
}
export function Template({
  device,
  channel,
  templates,
  ready,
  existing,
}: {
  device: Device
  channel: string
  templates: Record<string, string>
  ready: (ok: boolean) => void
  existing?: Publication
}) {
  const item = device.channels.find((c) => c.key === channel)!
  const [template, setTemplate] = useState(existing?.settings?.template || item.template)
  const [subpath, setSubpath] = useState(existing?.settings?.subpath || '')
  const [stateTopic, setStateTopic] = useState(existing?.settings?.state_topic || '')
  const sensor = ['sensor', 'value', 'temperature', 'humidity', 'binary_sensor'].includes(template)
  const [preview, setPreview] = useState<Preview>()
  const [error, setError] = useState('')
  useEffect(() => {
    let active = true
    ready(false)
    setPreview(undefined)
    setError('')
    const timer = setTimeout(
      () =>
        api<Preview>(`devices/${device.id}/preview`, {
          snapshot: device.snapshot.id,
          key: channel,
          template,
          subpath,
          state_topic: stateTopic,
          publication_id: existing?.id,
        })
          .then((p) => {
            if (active) {
              setPreview(p)
              ready(!p.conflict && (!p.skip || p.matches.length + p.groups.length === 0))
            }
          })
          .catch((e) => active && setError(e.message)),
      160,
    )
    return () => {
      active = false
      clearTimeout(timer)
    }
  }, [channel, template, subpath, stateTopic, device, ready, existing])
  return (
    <>
      <label>
        Шаблон
        <select
          name="template"
          value={template}
          onChange={(e) => {
            setTemplate(e.target.value)
            if (e.target.value === 'button') setStateTopic('')
          }}
        >
          {Object.entries(templates).map(([k, v]) => (
            <option key={k} value={k}>
              {v}
            </option>
          ))}
        </select>
      </label>
      {template !== 'button' && (
        <label>
          {sensor ? 'Полный топик состояния' : 'Базовый топик состояния'} · необязательно
          <input
            name="state_topic"
            value={stateTopic}
            maxLength={63}
            onChange={(e) => setStateTopic(e.target.value)}
            placeholder={item.state + (subpath ? '/' + subpath : '') + (template === 'value' ? '/set' : '')}
          />
          {!!item.emits.length && (
            <select
              aria-label="Выбрать emit"
              value={item.emits.includes(stateTopic) ? stateTopic : ''}
              onChange={(e) => {
                setStateTopic(e.target.value)
                if (sensor) setSubpath('')
              }}
            >
              <option value="">Выбрать emit из конфигурации · {item.emits.length}</option>
              {item.emits.map((t) => (
                <option key={t} value={t}>
                  {t}
                </option>
              ))}
            </select>
          )}
          <small>
            {sensor
              ? 'Укажите адрес целиком, например th/2hum. Он заменит вычисленный топик.'
              : 'Суффиксы шаблона добавляются автоматически.'}
          </small>
        </label>
      )}
      <label>
        Подканал · необязательно
        <input
          name="subpath"
          disabled={sensor && !!stateTopic}
          value={subpath}
          maxLength={50}
          placeholder="Например, temp"
          onChange={(e) => setSubpath(e.target.value)}
        />
      </label>
      {preview ? (
        <>
          <details open>
            <summary>Топики · {preview.domain}</summary>
            <pre className="topics">
              {Object.entries(preview.fields)
                .filter(([k]) => k.endsWith('_topic'))
                .map(([k, v]) => `${k}: ${v}`)
                .join('\n')}
            </pre>
          </details>
          {preview.conflict && <div className="error">{preview.conflict}</div>}
          {sensor && item.emits.length > 0 && !stateTopic && !subpath && (
            <p className="revision-warning">
              Канал содержит emit. Выберите нужное значение из списка или укажите его полный топик.
            </p>
          )}
          {!!(preview.matches.length + preview.groups.length) && (
            <div className="error">
              {!!preview.matches.length && <>Уже в MQTT YAML: {preview.matches.join(', ')}. </>}
              {!!preview.groups.length && (
                <>Канал входит в группу из MQTT YAML: {preview.groups.join(', ')}. </>
              )}
              {preview.skip
                ? 'Публикация заблокирована настройкой skip_manual_mqtt.'
                : 'Повторная публикация создаст дубликат.'}
            </div>
          )}
          {preview.status !== 'checked' ? (
            <p>Проверка MQTT YAML {preview.status === 'partial' ? 'неполная' : 'недоступна'}.</p>
          ) : (
            !preview.matches.length && !preview.groups.length && <p>В MQTT YAML совпадений не найдено.</p>
          )}
          {preview.matches.length + preview.groups.length > 0 && !preview.skip && (
            <label className="check">
              <input type="checkbox" name="allow_manual" required />
              Опубликовать несмотря на совпадение
            </label>
          )}
        </>
      ) : (
        <p>{error || 'Проверка конфигурации HA…'}</p>
      )}
    </>
  )
}
