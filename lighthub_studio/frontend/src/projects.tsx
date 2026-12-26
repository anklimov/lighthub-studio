import { lazy, Suspense, useEffect, useState, type FormEvent } from 'react'
import { ArrowLeft, ArrowRight, FilePlus2, GitFork, LoaderCircle, LockKeyhole } from 'lucide-react'
import { api, type Device } from './api'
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
export type DocumentState = { text: string; layout: Layout; board: string | null }
export type Project = Summary &
  DocumentState & {
    source: string
    hardware: Hardware
    versions: { revision: number; approved: number; created: string }[]
  }
export const sources: Record<string, string> = {
  empty: 'Чистый проект',
  example: 'Кнопка → свет',
  file: 'Мой JSON',
  flash: 'Копия Flash',
  ram: 'Копия RAM',
}

export function ProjectPage({ device, id, back }: { device?: Device; id?: string; back: () => void }) {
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
      if (file && file.size > 262144) throw Error('Размер файла превышает 256 КиБ.')
      setProject(
        await api<Project>('projects', {
          name: data.get('name'),
          device: device?.id,
          snapshot: device?.snapshot.id,
          source,
          text: await file?.text(),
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
        <Editor initial={project} boards={boards} back={back} />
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
              Новый проект {device && `· ${device.name}`}
            </h2>
            <label>
              Название
              <input name="name" required maxLength={64} defaultValue={device?.name || 'Свет у двери'} />
            </label>
            <label>Источник черновика</label>
            <div className="sources">
              {Object.entries(sources).map(([key, title]) => {
                if (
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
              <label>
                Исходник LightHub
                <input type="file" name="file" accept=".json,application/json" required />
              </label>
            )}
            <p>
              {source === 'flash' || source === 'ram'
                ? 'В снимке могут быть рабочие значения. Они попадут только в черновик. Проверьте их перед утверждением.'
                : source === 'example'
                  ? 'Пример: вход 42 управляет реле door на пине 25. Подберите пины своей платы.'
                  : 'Редактируются разделы items и in. Остальные разделы хранятся на сервере в защищённом виде.'}
            </p>
            <div className="note">
              <LockKeyhole />
              Проект хранится в Studio. Создание и правки не изменяют контроллер.
            </div>
            <div className="actions">
              <button disabled={busy || !boards}>
                <FilePlus2 />
                Создать черновик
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
