import { lazy, Suspense, useEffect, useState, type FormEvent } from 'react'
import { ArrowLeft, ArrowRight, FilePlus2, GitFork, LoaderCircle, LockKeyhole } from 'lucide-react'
import { api, encodeFile, type Device, type CanPlan, type CanView } from './api'
import type { Boards, Hardware, Layout } from './logic'
import './projects.css'

const Editor = lazy(() => import('./Editor'))
export type Summary = {
  id: string
  name: string
  device: string | null
  revision: number
  baseline: number | null
}
export type DocumentState = {
  can_boards: Record<string, string>
  text: string
  layout: Layout
  annotations: Record<string, string>
  board: string | null
  base: number
}
export type Project = Summary &
  DocumentState & {
    source: string
    can_plan?: Pick<CanPlan, 'mac' | 'device' | 'id' | 'bus' | 'etag'> | null
    hardware: Hardware
    versions: { revision: number; approved: number; created: string }[]
  }
export const sources: Record<string, string> = {
  empty: 'Чистый проект',
  example: 'Кнопка → свет',
  file: 'Мой JSON',
  portal: 'Портал по MAC',
  flash: 'Копия Flash',
  ram: 'Копия RAM',
  backup: 'Архив .lhbak',
}

export function PasteJSON({ required = true }: { required?: boolean }) {
  const [text, setText] = useState('')
  const [hint, setHint] = useState('')
  return (
    <>
      <label>
        Вставьте JSON · Ctrl/⌘+V
        <textarea
          name="text"
          spellCheck={false}
          rows={6}
          required={required}
          maxLength={262144}
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder='{"items": {}, "in": {}}'
        />
      </label>
      {navigator.clipboard?.readText && (
        <button
          className="secondary"
          type="button"
          onClick={async () => {
            try {
              setText(await navigator.clipboard.readText())
              setHint('')
            } catch {
              setHint('Вставьте текст вручную в поле выше.')
            }
          }}
        >
          Вставить из буфера
        </button>
      )}
      <small>{hint}</small>
    </>
  )
}

export function ProjectPage({
  scheme,
  plan,
  can,
  controllers,
  device,
  id,
  back,
  previous,
  portal,
}: {
  scheme?: string
  plan?: CanPlan
  can?: CanView
  controllers: Device[]
  device?: Device
  id?: string
  back: () => void
  previous?: Summary
  portal?: string
}) {
  const [project, setProject] = useState<Project>()
  const [boards, setBoards] = useState<Boards>()
  const [source, setSource] = useState(device ? 'file' : 'example')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    api<Boards>('boards')
      .then(setBoards)
      .catch((e) => setError(e.message))
    if (id)
      api<Project>(`projects/${id}`)
        .then(setProject)
        .catch((e) => setError(e.message))
  }, [id])
  async function create(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    setBusy(true)
    setError('')
    try {
      const data = new FormData(e.currentTarget)
      const file = data.get('file') as File | null
      if (source === 'backup' && file) {
        if (file.size > 8388658) throw Error('Размер архива превышает 8 МиБ.')
        setProject(
          await api<Project>('restore', {
            name: data.get('name'),
            device: device?.id,
            expected: previous?.revision,
            password: data.get('passphrase'),
            archive: await encodeFile(file),
          }),
        )
        return
      }
      const pasted = String(data.get('text') || '').trim()
      if (file?.size && pasted) throw Error('Выберите один источник: файл или текст.')
      if (file && file.size > 262144) throw Error('Размер файла превышает 256 КиБ.')
      setProject(
        await api<Project>('projects', {
          name: data.get('name'),
          device: device?.id,
          snapshot: device?.snapshot.id,
          source,
          expected: previous?.revision,
          text: pasted || (file?.size ? await file.text() : undefined),
        }),
      )
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  if (boards && project)
    return (
      <Suspense
        fallback={
          <div className="empty">
            <LoaderCircle className="spin" />
          </div>
        }
      >
        <Editor
          initial={project}
          boards={boards}
          back={back}
          scheme={scheme}
          plan={plan}
          can={can}
          controllers={controllers}
        />
      </Suspense>
    )
  return (
    <main className="wrap project-create">
      <button className="secondary" onClick={back}>
        <ArrowLeft />
        Контроллеры
      </button>
      {!id && (
        <article>
          <form onSubmit={create}>
            <h2>
              <GitFork />
              {previous ? 'Повторный импорт' : 'Новый проект'} {device && `· ${device.name}`}
            </h2>
            <label>
              Название
              <input
                name="name"
                readOnly={!!previous}
                required
                maxLength={64}
                defaultValue={previous?.name || device?.name || 'Свет у двери'}
              />
            </label>
            <label>Источник черновика</label>
            <div className="sources">
              {Object.entries(sources).map(([key, title]) => {
                if (
                  (key === 'portal' && !device) ||
                  (key === 'flash' && !device?.snapshot.flash_size) ||
                  (key === 'ram' && !device?.snapshot.ram_size)
                )
                  return null
                return (
                  <button
                    type="button"
                    aria-pressed={key === source}
                    className={key === source ? '' : 'secondary'}
                    key={key}
                    onClick={() => setSource(key)}
                  >
                    {title}
                  </button>
                )
              })}
            </div>
            {source === 'file' && (
              <>
                <label>
                  Исходник LightHub
                  <input type="file" name="file" accept=".json,application/json" />
                </label>
                <PasteJSON required={false} />
              </>
            )}
            {source === 'portal' && (
              <p>
                {portal} · {device?.mac}
              </p>
            )}
            {source === 'backup' && (
              <>
                <label>
                  Файл .lhbak
                  <input type="file" name="file" accept=".lhbak" required />
                </label>
                <label>
                  Пароль архива
                  <input
                    type="password"
                    autoComplete="off"
                    name="passphrase"
                    required
                    minLength={12}
                    maxLength={256}
                  />
                </label>
                <p>
                  История архива добавится как черновики. После импорта проверьте настройки и утвердите
                  эталон.
                </p>
              </>
            )}
            <p>
              {source === 'flash' || source === 'ram'
                ? 'В снимке могут быть рабочие значения. Они попадут только в черновик. Проверьте их перед утверждением.'
                : source === 'example'
                  ? 'Пример: вход 42 управляет реле door на пине 25. Подберите пины своей платы.'
                  : 'Доступны все разделы JSON. Пароли в известных полях скрываются после сохранения.'}
            </p>
            <div className="note">
              <LockKeyhole />
              {previous
                ? 'Будет добавлена новая версия. История и эталон сохранятся.'
                : 'Проект хранится в Studio. Создание и правки не изменяют контроллер.'}
            </div>
            <div className="actions">
              <button disabled={busy || !boards}>
                <FilePlus2 />
                {source === 'portal'
                  ? 'Загрузить по MAC'
                  : previous
                    ? 'Импортировать версию'
                    : 'Создать черновик'}
                <ArrowRight />
              </button>
            </div>
          </form>
        </article>
      )}
      {error && <div className="error">{error}</div>}
    </main>
  )
}
