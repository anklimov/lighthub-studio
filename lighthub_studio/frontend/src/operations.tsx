import { useEffect, useState } from 'react'
import { api, date, encodeFile, type Device, type Snapshot } from './api'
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
}
export type Action = keyof typeof actions

export function Credentials({ device, checkPending = false }: { device?: Device; checkPending?: boolean }) {
  const known = Boolean(device?.remembered || (checkPending && device?.pending))
  const [saved, setSaved] = useState(known)
  return (
    <>
      {known && (
        <label className="check">
          <input
            type="checkbox"
            name="saved"
            checked={saved}
            onChange={(e) => setSaved(e.target.checked)}
          />
          Использовать сохранённый доступ
        </label>
      )}
      {!saved && (
        <div className="fields">
          <label>
            Логин
            <input name="username" required defaultValue="arduino" maxLength={64} autoComplete="username" />
          </label>
          <label>
            Пароль
            <input
              type="password"
              name="password"
              defaultValue="password"
              maxLength={128}
              autoComplete="current-password"
            />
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
}: {
  action: Action
  device: Device
  project?: Summary
}) {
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
          Push заменит Flash и отключит автозагрузку с портала. После проверки записи Studio вызовет load.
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
      {action === 'log' && (
        <>
          <div className="fields">
            {['serial', 'udp'].map((name) => (
              <label key={name}>
                {name.toUpperCase()}
                <input
                  name={name}
                  type="number"
                  min={0}
                  max={9}
                  required
                  defaultValue={name === 'serial' ? 7 : 0}
                />
              </label>
            ))}
          </div>
          <small>0–9 · 7 debug · 9 trace. Оба уровня сохраняются в контроллере.</small>
        </>
      )}
      {action === 'otapwd' && (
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

export function Journal({ device }: { device: Device }) {
  const [log, setLog] = useState<{
    state: string
    entries: { topic: string; value: string; time: string }[]
  }>()
  const [error, setError] = useState('')
  useEffect(() => {
    const update = () =>
      api<NonNullable<typeof log>>(`devices/${device.id}/logs`)
        .then(setLog)
        .catch((e) => setError(e.message))
    update()
    const id = setInterval(update, 3000)
    return () => clearInterval(id)
  }, [device.id])
  return (
    <>
      <p>MQTT опубликованных каналов · {log?.state || error || '…'}</p>
      <small>Для syslog задайте порт syslog_port в Studio и адрес получателя в конфигурации платы.</small>
      <div className="journal">
        {log?.entries.map((e, i) => (
          <div key={i}>
            <small>
              {date(e.time)} · {e.topic}
            </small>
            {e.value}
          </div>
        ))}
        {!log?.entries.length && <p>Пока нет событий</p>}
      </div>
    </>
  )
}

type Preview = {
  domain: string
  fields: Record<string, string>
  matches: string[]
  status: string
  skip: boolean
}
export function Template({
  device,
  channel,
  templates,
  ready,
}: {
  device: Device
  channel: string
  templates: Record<string, string>
  ready: (ok: boolean) => void
}) {
  const [template, setTemplate] = useState(device.channels.find((c) => c.key === channel)!.template)
  const [subpath, setSubpath] = useState('')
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
        })
          .then((p) => {
            if (active) {
              setPreview(p)
              ready(!p.skip || p.matches.length === 0)
            }
          })
          .catch((e) => active && setError(e.message)),
      160,
    )
    return () => {
      active = false
      clearTimeout(timer)
    }
  }, [channel, template, subpath, device, ready])
  return (
    <>
      <label>
        Шаблон
        <select name="template" value={template} onChange={(e) => setTemplate(e.target.value)}>
          {Object.entries(templates).map(([k, v]) => (
            <option key={k} value={k}>
              {v}
            </option>
          ))}
        </select>
      </label>
      <label>
        Подканал · необязательно
        <input
          name="subpath"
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
          {!!preview.matches.length && (
            <div className="error">
              Уже в MQTT YAML: {preview.matches.join(', ')}.{' '}
              {preview.skip
                ? 'Публикация заблокирована настройкой skip_manual_mqtt.'
                : 'Повторная публикация создаст дубликат.'}
            </div>
          )}
          {preview.status !== 'checked' ? (
            <p>Проверка MQTT YAML {preview.status === 'partial' ? 'неполная' : 'недоступна'}.</p>
          ) : (
            !preview.matches.length && <p>В MQTT YAML совпадений не найдено.</p>
          )}
          {preview.matches.length > 0 && !preview.skip && (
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
