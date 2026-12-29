import { useEffect, useRef, useState } from 'react'
import { KeyRound, Wrench, X } from 'lucide-react'
import {
  api,
  encodeFile,
  type CanImage,
  type CanInfo,
  type CanJob,
  type CanKeysInfo,
  type CanMaster,
  type CanNode,
  type Device,
} from './api'
import { Credentials } from './operations'

const stages: Record<string, string> = {
  checking: 'Проверка мастера и узла',
  entering: 'Вход в загрузчик',
  manifest: 'Авторизация и передача образа',
  writing: 'Запись Flash',
  verifying: 'Проверка образа',
  trial: 'Пробный запуск',
  rechecking: 'Проверка результата на узле',
}
const modes = { app: 'Приложение', boot: 'Загрузчик', recovery: 'Восстановление' }

export function CanKeys() {
  const [status, setStatus] = useState<CanKeysInfo>()
  const [firmware, setFirmware] = useState<File>()
  const [operator, setOperator] = useState<File>()
  const [version, setVersion] = useState(0)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  async function load() {
    try {
      setStatus(await api<CanKeysInfo>('can/keys'))
    } catch (e) {
      setError((e as Error).message)
    }
  }
  useEffect(() => {
    load()
  }, [])

  async function save() {
    if (!firmware && !operator) {
      setError('Выберите firmware.pub, operator.pem или оба файла.')
      return
    }
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const data: { firmware?: string; operator?: string } = {}
      if (firmware) {
        if (firmware.size > 8192) throw Error('Файл ключа больше 8 КБ.')
        data.firmware = await firmware.text()
      }
      if (operator) {
        if (operator.size > 8192) throw Error('Файл ключа больше 8 КБ.')
        data.operator = await operator.text()
      }
      const next = await api<CanKeysInfo>('can/keys', data)
      setStatus(next)
      setFirmware(undefined)
      setOperator(undefined)
      setVersion((v) => v + 1)
      setNotice(next.ready ? 'Ключи сохранены. Можно выбирать пакет .lhfw.' : 'Ключи сохранены.')
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  const entry = (
    label: string,
    value?: { present: boolean; valid: boolean; fingerprint: string | null },
  ) => (
    <div className="can-key-state">
      <strong>
        <KeyRound /> {label}
      </strong>
      {!value ? (
        <small>Проверка…</small>
      ) : value.valid ? (
        <small title={value.fingerprint || ''}>SHA-256: {value.fingerprint}</small>
      ) : value.present ? (
        <small className="can-alert">Файл повреждён или не подходит</small>
      ) : (
        <small>Не загружен</small>
      )}
    </div>
  )

  return (
    <div className="can-keys">
      <div className="can-key-status">
        {entry('firmware.pub · открытый ключ выпуска', status?.firmware)}
        {entry('operator.pem · закрытый ключ оператора', status?.operator)}
      </div>
      {status?.ready && (
        <small className="can-state fresh">Ключи готовы к проверке пакетов и установке.</small>
      )}
      {status?.error && <small className="can-alert">{status.error}</small>}
      <div key={version} className="can-key-form">
        <label>
          Открытый ключ выпуска · firmware.pub
          <input
            type="file"
            accept=".pub,.pem,text/plain,application/x-pem-file"
            disabled={busy}
            onChange={(e) => setFirmware(e.target.files?.[0])}
          />
        </label>
        <label>
          Закрытый ключ оператора · operator.pem
          <input
            type="file"
            accept=".pem,.pub,text/plain,application/x-pem-file"
            disabled={busy}
            onChange={(e) => setOperator(e.target.files?.[0])}
          />
        </label>
        <button
          type="button"
          className="secondary"
          onClick={save}
          disabled={busy || (!firmware && !operator)}
        >
          {busy ? 'Сохранение ключей…' : 'Сохранить ключи'}
        </button>
      </div>
      <small>
        Файлы сохраняются на сервере Studio в каталоге can-ota. Закрытый ключ не передаётся обратно в
        браузер. Для подписи новых пакетов используется отдельный firmware.pem вне Studio.
      </small>
      {notice && <small role="status">{notice}</small>}
      {error && (
        <small role="alert" className="error">
          {error}
        </small>
      )}
    </div>
  )
}

export function PackagePicker({ select }: { select?: (value: string) => void }) {
  const [image, setImage] = useState<CanImage>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  return (
    <>
      <label>
        Подписанный пакет LightSpot F103RB
        <input
          type="file"
          accept=".lhfw"
          disabled={busy}
          onChange={async (e) => {
            const file = e.target.files?.[0]
            select?.('')
            setImage(undefined)
            setError('')
            if (!file) return
            setBusy(true)
            try {
              if (!/\.lhfw$/i.test(file.name) || file.size > 108100)
                throw Error('Выберите файл .lhfw до 108 100 байт.')
              const encoded = await encodeFile(file)
              setImage(await api<CanImage>('can/package', { image: encoded }))
              select?.(encoded)
            } catch (e) {
              setError((e as Error).message)
            } finally {
              setBusy(false)
            }
          }}
        />
      </label>
      {busy && <small>Проверка файла и подписи…</small>}
      {error && <small role="alert">{error}</small>}
      {image && (
        <div className="can-image">
          <strong>Новая сборка: {image.fw}</strong> · {image.length} Б · подпись проверена
          <small>SHA-256: {image.image_id}</small>
        </div>
      )}
    </>
  )
}

function Transfer({ job, cancel }: { job: CanJob; cancel: () => void }) {
  const n = job.verified_bytes
  return (
    <div role="status" className="can-image">
      <strong>{job.fw}</strong> · {job.running ? stages[job.stage] : job.message}
      {job.running && (
        <>
          <progress
            aria-label="Подтверждено во Flash"
            max={job.length}
            value={job.fresh || n ? n : undefined}
          />
          {n > 0 && (
            <small>
              Flash: {n} / {job.length} Б · {Math.floor((100 * n) / job.length)}%
            </small>
          )}
          {!job.fresh && job.stage !== 'rechecking' && <small>Ожидание результата от мастера…</small>}
          {job.stage !== 'rechecking' && (
            <button type="button" className="secondary" disabled={job.cancelling} onClick={cancel}>
              {job.cancelling ? 'Остановка…' : 'Остановить передачу'}
            </button>
          )}
        </>
      )}
    </div>
  )
}

export function NodeService({
  node,
  master,
  device,
  refresh,
}: {
  node: CanNode
  master: CanMaster
  device: Device
  refresh: () => Promise<unknown>
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [opened, setOpened] = useState(false)
  const [info, setInfo] = useState<CanInfo>()
  const [image, setImage] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const path = `devices/${device.id}/can/`
  const job = node.job
  const profile = node.profile
  const incompatible =
    (profile.age ?? 91) <= 90 && (profile.ota_capable === false || (profile.target ?? 0) > 1)

  async function submit(action: string, form: FormData) {
    setBusy(true)
    setError('')
    setNotice('')
    const data = {
      mac: node.mac,
      id: node.id,
      bus: node.bus,
      etag: master.etag,
      saved: form.has('saved'),
      automatic: form.has('automatic'),
      username: form.get('username') || '',
      password: form.get('password') || '',
    }
    try {
      if (action === 'node') {
        setInfo(undefined)
        setImage('')
        setInfo(await api<CanInfo>(path + 'node', data))
      } else if (action === 'get') {
        setNotice((await api<{ message: string }>(path + 'get', data)).message)
      } else if (action === 'ota' && info && image) {
        await api(path + 'ota', { ...data, current: info.image_id, image })
        dialog.current?.close()
        await refresh()
      }
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  async function cancel() {
    if (
      !job ||
      !window.confirm(
        'Остановить передачу? Уже принятые данные могут дойти до узла. Studio проверит результат.',
      )
    )
      return
    try {
      await api(`${path}ota/${job.job}/cancel`, {})
      await refresh()
    } catch (e) {
      setError((e as Error).message)
    }
  }

  return (
    <div className="can-service">
      {job && <Transfer job={job} cancel={cancel} />}
      {!opened && error && <small role="alert">{error}</small>}
      {!job?.running && (master.node || master.command) && (
        <button
          className="secondary"
          disabled={!master.etag}
          onClick={() => {
            setOpened(true)
            setInfo(undefined)
            setImage('')
            setError('')
            setNotice('')
            dialog.current?.showModal()
          }}
        >
          <Wrench /> Обслуживание CAN
        </button>
      )}
      <dialog ref={dialog} aria-label="Обслуживание CAN" onClose={() => setOpened(false)}>
        {opened && (
          <form
            onSubmit={(e) => {
              e.preventDefault()
              const button = (e.nativeEvent as SubmitEvent).submitter
              if (button instanceof HTMLButtonElement) submit(button.value, new FormData(e.currentTarget))
            }}
          >
            <div className="row">
              <h2>
                {node.name || 'LightSpot'} · CAN {node.id}
              </h2>
              <button
                type="button"
                aria-label="Закрыть"
                className="icon"
                onClick={() => dialog.current?.close()}
              >
                <X />
              </button>
            </div>
            <code>{node.mac}</code>
            <p>
              Мастер: {device.name} · {device.ip} · CAN {master.addr}
            </p>
            <Credentials device={device} checkPending />
            <div className="actions">
              {master.node && (
                <button value="node" disabled={busy}>
                  Проверить узел
                </button>
              )}
              {master.command && (
                <button className="secondary" value="get" disabled={busy || (info && info.mode !== 'app')}>
                  Запросить конфигурацию (get)
                </button>
              )}
            </div>
            {master.command && (
              <small>get просит приложение заново получить конфигурацию от мастера.</small>
            )}
            {info && (
              <div className="can-image">
                <strong>
                  {modes[info.mode]} · {info.fw || 'нет образа'}
                </strong>
                {info.reason && <small>{info.reason}</small>}
                {info.image_id && (
                  <small>
                    {info.confirmed ? 'Запуск подтверждён' : 'Запуск не подтверждён'} · SHA-256:{' '}
                    {info.image_id}
                  </small>
                )}
                <small>
                  Загрузчик v{info.boot} · разметка {info.layout} · слот {info.max} Б
                </small>
              </div>
            )}
            {(!master.node || !master.ota) && <p>Для прошивки нужны can_node:1 и can_ota:1 на мастере.</p>}
            {incompatible && (
              <p>
                По последнему lookup узел не поддерживает этот профиль OTA. Для первой установки LightSpot
                нужен UART.
              </p>
            )}
            {master.node && master.ota && !incompatible && !info && (
              <p>Для установки .lhfw сначала проверьте узел.</p>
            )}
            {info && master.ota && !incompatible && (
              <>
                <details className="can-keys-block" open>
                  <summary>Ключи CAN OTA</summary>
                  <CanKeys />
                </details>
                <PackagePicker select={setImage} />
                <p>
                  При обрыве повторите установку с начала файла. Автоматического отката нет. После запуска
                  задания вкладку можно закрыть.
                </p>
                <button value="ota" disabled={busy || !image || job?.running}>
                  {info.mode === 'recovery' ? 'Восстановить по CAN' : 'Прошить по CAN'}
                </button>
              </>
            )}
            {busy && <p role="status">Запрос к мастеру…</p>}
            {notice && <p role="status">{notice}</p>}
            {error && (
              <p className="error" role="alert">
                {error}
              </p>
            )}
          </form>
        )}
      </dialog>
    </div>
  )
}
