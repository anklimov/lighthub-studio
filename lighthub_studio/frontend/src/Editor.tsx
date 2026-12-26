import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import CodeMirror, { EditorView, type ReactCodeMirrorRef } from '@uiw/react-codemirror'
import { json } from '@codemirror/lang-json'
import { format, applyEdits } from 'jsonc-parser'
import {
  ArrowLeft,
  Braces,
  Check,
  CircuitBoard,
  Columns2,
  GitFork,
  History,
  Lightbulb,
  MousePointerClick,
  Redo2,
  Save,
  Undo2,
} from 'lucide-react'
import { api, date } from './api'
import { sources, type Project, type DocumentState } from './projects'
import Canvas from './Canvas'
import {
  at,
  boardOf,
  changeInputPin,
  connect,
  editWire,
  moveAction,
  patch,
  pinName,
  projectGraph,
  range,
  removeWire,
  type Boards,
  type Path,
  type Wire,
} from './logic'
import './editor.css'

const extensions = [json(), EditorView.lineWrapping]
const commands = ['TOGGLE', 'ON', 'OFF', 'HALT']
const modes = { graph: 'Схема', split: 'Вместе', json: 'JSON' }
type Mode = keyof typeof modes
type Panel = 'input' | 'relay' | 'versions' | 'inspect' | 'board'
const stateOf = ({ text, layout, board }: Project): DocumentState => ({ text, layout, board })
const same = (a: DocumentState, b: DocumentState) =>
  a.text === b.text && a.board === b.board && JSON.stringify(a.layout) === JSON.stringify(b.layout)

function Command({ value = 'TOGGLE' }: { value?: string }) {
  const [cmd, setCmd] = useState(commands.includes(value) ? value : '')
  return (
    <label>
      Команда
      <select name={cmd ? 'cmd' : undefined} value={cmd} onChange={(e) => setCmd(e.target.value)}>
        {commands.map((c) => (
          <option key={c}>{c}</option>
        ))}
        <option value="">Другая…</option>
      </select>
      {!cmd && <input name="cmd" defaultValue={commands.includes(value) ? '' : value} required />}
    </label>
  )
}

export default function Editor({
  initial,
  boards,
  back,
}: {
  initial: Project
  boards: Boards
  back: () => void
}) {
  const [project, setProject] = useState(initial)
  const [history, setHistory] = useState<DocumentState[]>([stateOf(initial)])
  const [index, setIndex] = useState(0)
  const [mode, setMode] = useState<Mode>('graph')
  const [panel, setPanel] = useState<Panel>('inspect')
  const [selected, setSelected] = useState<string>()
  const [focus, setFocus] = useState<{ id: string }>()
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [selection, setSelection] = useState<{ anchor: number; head: number }>()
  const editor = useRef<ReactCodeMirrorRef>(null)
  const current = history[index]
  const { text, layout, board: profile } = current
  const dirty = !same(current, stateOf(project))
  const board = useMemo(() => boardOf(boards, profile), [boards, profile])
  const parsed = useMemo(() => {
    try {
      return { graph: projectGraph(text, board, project.hardware), problem: '' }
    } catch (e) {
      return { graph: null, problem: (e as Error).message }
    }
  }, [text, board, project.hardware])
  const lastGood = useRef(parsed.graph)
  useEffect(() => {
    if (parsed.graph) lastGood.current = parsed.graph
  }, [parsed])
  const graph = parsed.graph || lastGood.current
  const locked = busy || !parsed.graph
  const code = mode !== 'graph'
  const vertex = graph?.vertices.find((v) => v.id === selected)
  const wire = graph?.wires.find((w) => w.id === selected)
  const hw = project.hardware
  const supported = Object.entries(boards.profiles).filter(([, p]) => !hw.mpu || p.mpu.includes(hw.mpu))

  function change(part: Partial<DocumentState>) {
    if (busy) return
    const newState = { ...current, ...part }
    if (same(current, newState)) return
    const next = [...history.slice(0, index + 1).slice(-79), newState]
    setHistory(next)
    setIndex(next.length - 1)
    setError('')
    setMessage('')
  }
  function undo(delta: number) {
    setIndex((i) => Math.min(history.length - 1, Math.max(0, i + delta)))
    setMessage('')
    setError('')
  }
  useEffect(() => {
    function warn(e: BeforeUnloadEvent) {
      if (dirty) {
        e.preventDefault()
        e.returnValue = true
      }
    }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirty])
  useEffect(() => {
    if (!selection || !code) return
    const timer = setTimeout(() => {
      const view = editor.current?.view
      if (view && selection.head <= view.state.doc.length)
        view.dispatch({ selection, scrollIntoView: true })
    }, 60)
    return () => clearTimeout(timer)
  }, [selection, mode])
  function show(path: Path) {
    if (locked) return
    if (!code) setMode(window.innerWidth < 900 ? 'json' : 'split')
    setSelection(range(text, path))
  }
  function choose(id?: string, center = false) {
    setSelected(id)
    setPanel('inspect')
    setError('')
    if (!id || !graph) return
    const v = graph.vertices.find((v) => v.id === id)
    const w = graph.wires.find((w) => w.id === id)
    if (center) setFocus({ id: w?.source || id })
    if (code && (v || w) && v?.kind !== 'missing') show((v || w)!.path)
  }
  function operate(fn: () => string) {
    if (locked) return
    try {
      const updated = fn()
      projectGraph(updated, board, hw)
      change({ text: updated })
    } catch (e) {
      setError((e as Error).message)
    }
  }
  async function save(approve = false) {
    if (locked) return
    if (
      approve &&
      !window.confirm(
        'Сохранить эту версию как эталон Studio? Проверьте уставки и рабочие значения. Контроллер не изменится.',
      )
    )
      return
    setBusy(true)
    setError('')
    setMessage('')
    try {
      const next = await api<Project>(
        'projects/' + project.id,
        { ...current, revision: project.revision, approve },
        'PUT',
      )
      setProject(next)
      setMessage(approve ? `Утверждён эталон ${next.revision}` : 'Черновик сохранён')
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  async function loadVersion(revision: number) {
    try {
      setBusy(true)
      const prev = await api<Project>(`projects/${project.id}?revision=${revision}`)
      change(stateOf(prev))
      choose()
      setMessage(`Версия ${revision} открыта в черновике`)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  if (!graph)
    return (
      <main className="wrap">
        <button onClick={back}>Назад</button>
        <div className="error">{parsed.problem}</div>
      </main>
    )
  const targets = graph.vertices.filter((v) => v.kind === 'relay' || v.kind === 'item')
  const pins =
    board?.pins.filter(
      (p) => p[1] != null && (panel === 'input' ? p[2].startsWith('opto') : p[2].startsWith('power')),
    ) || []
  function add(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const data = new FormData(e.currentTarget)
    const pin = Number(data.get('pin'))
    const key = String(data.get('key') || '').trim()
    const input = panel === 'input'
    if (
      graph!.occupied.has(pin) ||
      board?.reserved.includes(pin) ||
      hw.protected?.includes(pin) ||
      pin === hw.cs
    ) {
      setError(`Пин ${pin} занят или зарезервирован`)
      return
    }
    if (!input && Object.hasOwn(graph!.doc.items || {}, key)) {
      setError('Канал уже существует')
      return
    }
    const array = Array.isArray(graph!.doc.in)
    const path: Path = input
      ? ['in', array ? (graph!.doc.in as unknown[]).length : String(pin)]
      : ['items', key]
    operate(() => {
      const value = input
        ? { ...(array ? { '#': pin } : {}), T: Number(data.get('type')) }
        : [6, data.has('invert') ? -pin : pin]
      const updated = patch(text, path, value)
      const v = projectGraph(updated).vertices.find(
        (v) => v.kind === (input ? 'input' : 'relay') && Math.abs(v.pin!) === pin,
      )
      if (!v) throw Error('Не удалось создать узел')
      if (mode === 'json') setMode('graph')
      setSelected(v.id)
      setPanel('inspect')
      setFocus({ id: v.id })
      return updated
    })
  }
  function link(id: string, event: string, target: string, cmd = 'TOGGLE') {
    const v = graph!.vertices.find((n) => n.id === id)
    if (!v || !targets.some((t) => t.id === target)) return
    operate(() => {
      const updated = connect(text, [...v.path, event], target.slice(5), cmd)
      const w = projectGraph(updated)
        .wires.filter((w) => w.source === id && w.event === event)
        .at(-1)
      if (!w) throw Error('Не удалось добавить эту связь')
      setSelected(w.id)
      setPanel('inspect')
      return updated
    })
  }
  function deleteNode() {
    if (!vertex || !window.confirm(`Удалить узел «${vertex.title}» со всеми его полями?`)) return
    operate(() => patch(text, vertex.path, undefined))
    choose()
  }
  function actionForm(w: Wire) {
    const siblings = w.order == null ? [] : (at(graph!.doc, w.path.slice(0, -1)) as unknown[])
    const destination = w.target.slice(5) + w.suffix
    return (
      <form
        key={w.id + destination + w.command}
        onSubmit={(e) => {
          e.preventDefault()
          const data = new FormData(e.currentTarget)
          operate(() =>
            editWire(
              text,
              w,
              String(data.get('target')) + String(data.get('suffix')),
              String(data.get('cmd')),
            ),
          )
        }}
      >
        <h3>Связь · {w.event}</h3>
        <label>
          Канал
          <select name="target" defaultValue={w.target.slice(5)}>
            {!targets.some((t) => t.id === w.target) && (
              <option value={w.target.slice(5)}>{w.target.slice(5)} · не найден</option>
            )}
            {targets.map((t) => (
              <option key={t.id} value={t.title}>
                {t.title}
              </option>
            ))}
          </select>
        </label>
        <label>
          Суффикс
          <input name="suffix" defaultValue={w.suffix} placeholder="/cmd" />
        </label>
        <Command value={w.command} />
        <button>Изменить связь</button>
        {w.order !== undefined && (
          <div className="sources">
            <button
              type="button"
              className="secondary"
              disabled={!w.order}
              onClick={() => {
                operate(() => moveAction(text, w.path, -1))
                choose()
              }}
            >
              Раньше
            </button>
            <button
              type="button"
              className="secondary"
              disabled={w.order === siblings.length - 1}
              onClick={() => {
                operate(() => moveAction(text, w.path, 1))
                choose()
              }}
            >
              Позже
            </button>
          </div>
        )}
        <button type="button" className="secondary" onClick={() => show(w.path)}>
          Показать в JSON
        </button>
        {w.extra ? (
          <p>Есть дополнительные поля. Для удаления откройте JSON.</p>
        ) : (
          <button
            type="button"
            className="remove"
            onClick={() => {
              operate(() => removeWire(text, w))
              choose()
            }}
          >
            Удалить связь
          </button>
        )}
      </form>
    )
  }
  return (
    <div
      className="workspace"
      onKeyDownCapture={(e) => {
        if (!(e.ctrlKey || e.metaKey) || busy) return
        const k = e.code
        if (['KeyS', 'KeyZ', 'KeyY'].includes(k)) {
          e.preventDefault()
          e.stopPropagation()
          if (k === 'KeyS') {
            if (dirty) save()
          } else undo(k === 'KeyY' || e.shiftKey ? 1 : -1)
        }
      }}
    >
      <div className="workspace-bar">
        <button
          className="icon"
          title="К контроллерам"
          onClick={() => {
            if (!dirty || window.confirm('Выйти без сохранения изменений?')) back()
          }}
          disabled={busy}
        >
          <ArrowLeft />
        </button>
        <div className="project-title">
          <strong>
            {project.name}
            {dirty ? ' •' : ''}
          </strong>
          <small>
            {sources[project.source]} · черновик {project.revision}
            {project.baseline ? ` · эталон ${project.baseline}` : ''}
          </small>
        </div>
        <div className="switch-mode">
          {(Object.keys(modes) as Mode[]).map((m, i) => {
            const Icon = [GitFork, Columns2, Braces][i]
            return (
              <button key={m} aria-pressed={mode === m} onClick={() => setMode(m)}>
                <Icon />
                {modes[m]}
              </button>
            )
          })}
        </div>
        <div className="workspace-actions">
          <button title="Отменить" className="icon" disabled={busy || !index} onClick={() => undo(-1)}>
            <Undo2 />
          </button>
          <button
            title="Вернуть"
            className="icon"
            disabled={busy || index === history.length - 1}
            onClick={() => undo(1)}
          >
            <Redo2 />
          </button>
          <button disabled={locked || !dirty} onClick={() => save()}>
            <Save />
            Сохранить
          </button>
        </div>
      </div>
      <div className="palette">
        <button disabled={locked} onClick={() => setPanel('input')}>
          <MousePointerClick />
          Вход +
        </button>
        <button disabled={locked} onClick={() => setPanel('relay')}>
          <Lightbulb />
          Реле +
        </button>
        <button onClick={() => setPanel('board')}>
          <CircuitBoard />
          {board ? `LH ${board.revision}` : 'Плата'}
        </button>
        <button onClick={() => setPanel('versions')}>
          <History />
          Версии
        </button>
        <select
          aria-label="Найти узел"
          value={vertex?.id || ''}
          onChange={(e) => choose(e.target.value, true)}
        >
          <option value="">Найти узел · {graph.vertices.length}</option>
          {graph.vertices.map((v) => (
            <option key={v.id} value={v.id}>
              {v.title}
            </option>
          ))}
        </select>
        {code && (
          <button
            disabled={locked}
            onClick={() =>
              operate(() => applyEdits(text, format(text, undefined, { insertSpaces: true, tabSize: 2 })))
            }
          >
            Формат JSON
          </button>
        )}
      </div>
      <div className="workspace-grid">
        <div className={'edit-area ' + mode}>
          {mode !== 'json' && (
            <Canvas
              graph={graph}
              board={board}
              layout={layout}
              locked={locked}
              selected={selected}
              focus={focus}
              select={choose}
              move={(id, p) => change({ layout: { ...layout, [id]: p } })}
              link={link}
            />
          )}
          {code && (
            <CodeMirror
              className="logic-code"
              ref={editor}
              value={text}
              height="100%"
              extensions={extensions}
              basicSetup={{ history: false, historyKeymap: false }}
              editable={!busy}
              onChange={(s) => change({ text: s })}
            />
          )}
        </div>
        <aside>
          <fieldset disabled={locked && panel !== 'versions'}>
            {panel === 'input' || panel === 'relay' ? (
              <form key={panel} onSubmit={add}>
                <h3>{panel === 'input' ? 'Добавить вход' : 'Добавить реле'}</h3>
                {panel === 'relay' && (
                  <label>
                    Имя item
                    <input name="key" pattern="[A-Za-z0-9_]+" maxLength={40} required placeholder="door" />
                  </label>
                )}
                <label>
                  Пин MPU
                  <input
                    required
                    name="pin"
                    type="number"
                    min={1}
                    max={255}
                    list="pin-options"
                    placeholder={panel === 'input' ? '42' : '25'}
                  />
                </label>
                <datalist id="pin-options">
                  {board?.evidence === 'published' &&
                    pins.map((p) => (
                      <option key={p[0]} value={p[1]!}>
                        {p[0]} · {p[3]}
                      </option>
                    ))}
                </datalist>
                {panel === 'input' ? (
                  <label>
                    Активный уровень
                    <select name="type">
                      <option value="0">Низкий · T=0</option>
                      <option value="2">Высокий · T=2</option>
                    </select>
                  </label>
                ) : (
                  <label className="check">
                    <input name="invert" type="checkbox" />
                    Инверсия
                  </label>
                )}
                <button>Добавить</button>
              </form>
            ) : panel === 'board' ? (
              <>
                <h3>Разъёмы {hw.mpu?.toUpperCase()}</h3>
                <label>
                  Шаблон платы
                  <select value={profile || ''} onChange={(e) => change({ board: e.target.value || null })}>
                    <option value="">Только MPU</option>
                    {supported.map(([id, p]) => (
                      <option key={id} value={id}>
                        LH {p.revision}
                        {p.evidence !== 'published' ? ' · эскиз' : ''}
                      </option>
                    ))}
                  </select>
                </label>
                {board?.note && <p className="warn">{board.note} Только предпросмотр.</p>}
                {board?.pins.map(([name, pin, type, x, contact, returns, alias]) => {
                  const v = graph.vertices.find((v) => v.pin != null && Math.abs(v.pin) === pin)
                  return (
                    <button
                      key={name + x + contact}
                      className={'pin-row' + (v ? ' used' : '')}
                      type="button"
                      disabled={!v}
                      onClick={() => v && choose(v.id, true)}
                    >
                      <strong>
                        {name} · {x}
                        {contact != null ? ':' + contact : ''}
                        {alias && ` / ${alias}`}
                        {pin != null ? ` · ${pin}` : ''}
                      </strong>
                      <small>
                        {boards.types[type]}
                        {returns.length ? ` · пара ${returns.join(', ')}` : ''}
                        {v && ` · ${v.title}`}
                      </small>
                    </button>
                  )
                })}
              </>
            ) : panel === 'versions' ? (
              <>
                <h3>Версии проекта</h3>
                <p>Открытие версии меняет только черновик. Для записи в историю нажмите «Сохранить».</p>
                <button
                  disabled={
                    locked || !!graph.issues.length || (!dirty && project.baseline === project.revision)
                  }
                  onClick={() => save(true)}
                >
                  <Check />
                  Утвердить эталон
                </button>
                {project.versions.map((v) => (
                  <button
                    className="pin-row"
                    key={v.revision}
                    disabled={busy}
                    onClick={() => loadVersion(v.revision)}
                  >
                    <strong>
                      № {v.revision} ·{' '}
                      {project.baseline === v.revision ? 'Эталон' : v.approved ? 'Утверждено' : 'Черновик'}
                    </strong>
                    <small>{date(v.created)}</small>
                  </button>
                ))}
              </>
            ) : wire ? (
              actionForm(wire)
            ) : vertex ? (
              <>
                <h3>{vertex.title}</h3>
                <p>
                  {vertex.description}
                  {vertex.pin != null && ` · ${pinName(board, vertex.pin)}`}
                </p>
                {vertex.kind === 'input' && vertex.pin != null && (
                  <form
                    key={vertex.id + ':pin'}
                    onSubmit={(e) => {
                      e.preventDefault()
                      const pin = Number(new FormData(e.currentTarget).get('pin'))
                      if (pin === vertex.pin) return
                      if (graph.occupied.has(pin)) {
                        setError(`MPU ${pin} занят`)
                        return
                      }
                      try {
                        const next = changeInputPin(text, vertex, pin)
                        const nextId = `in:${pin}:0`,
                          newLayout = { ...layout }
                        if (layout[vertex.id]) {
                          newLayout[nextId] = layout[vertex.id]
                          delete newLayout[vertex.id]
                        }
                        change({ text: next, layout: newLayout })
                        setSelected(nextId)
                      } catch (e) {
                        setError((e as Error).message)
                      }
                    }}
                  >
                    <label>
                      Пин MPU
                      <input
                        name="pin"
                        type="number"
                        min={1}
                        max={255}
                        required
                        defaultValue={vertex.pin}
                      />
                    </label>
                    <button className="secondary">Изменить пин</button>
                  </form>
                )}
                {vertex.kind === 'input' && vertex.events.length > 0 && (
                  <form
                    key={vertex.id}
                    onSubmit={(e) => {
                      e.preventDefault()
                      const d = new FormData(e.currentTarget)
                      link(vertex.id, String(d.get('event')), String(d.get('target')), String(d.get('cmd')))
                    }}
                  >
                    <label>
                      Событие
                      <select name="event">
                        {vertex.events.map((ev) => (
                          <option key={ev}>{ev}</option>
                        ))}
                      </select>
                    </label>
                    <label>
                      Канал
                      <select name="target" required>
                        {targets.map((t) => (
                          <option key={t.id} value={t.id}>
                            {t.title}
                          </option>
                        ))}
                      </select>
                    </label>
                    <Command />
                    <button disabled={!targets.length}>Связать</button>
                  </form>
                )}
                {vertex.kind === 'relay' && (
                  <form
                    key={vertex.id + ':' + vertex.pin}
                    onSubmit={(e) => {
                      e.preventDefault()
                      const d = new FormData(e.currentTarget)
                      operate(() => patch(text, [...vertex.path, 1], Number(d.get('pin'))))
                    }}
                  >
                    <label>
                      Пин MPU · минус для инверсии
                      <input
                        name="pin"
                        type="number"
                        min="-255"
                        max="255"
                        required
                        defaultValue={vertex.pin}
                      />
                    </label>
                    <button>Изменить пин</button>
                  </form>
                )}
                {graph.wires
                  .filter((w) => w.source === vertex.id || w.target === vertex.id)
                  .map((w) => (
                    <button key={w.id} className="pin-row" onClick={() => choose(w.id)}>
                      {w.event} → {w.target.slice(5)}
                      {w.suffix} · {w.command}
                    </button>
                  ))}
                {vertex.kind !== 'missing' && (
                  <>
                    <button className="secondary" onClick={() => show(vertex.path)}>
                      Показать в JSON
                    </button>
                    <button className="remove" onClick={deleteNode}>
                      Удалить узел
                    </button>
                  </>
                )}
              </>
            ) : (
              <>
                <h3>Инспектор</h3>
                <p>Протяните линию от события входа к каналу. Выберите линию, чтобы задать команду.</p>
                <p>На телефоне нажмите на вход и выберите канал в инспекторе.</p>
                <p>
                  Схема и JSON меняют один черновик. Разделы ⟪Studio: …⟫ хранятся отдельно, их менять
                  нельзя.
                </p>
              </>
            )}
          </fieldset>
          {graph.issues.map((v, i) => (
            <p className="warn" key={i}>
              {v}
            </p>
          ))}
        </aside>
      </div>
      <div role="status" className={'editor-status' + (parsed.problem || error ? ' failed' : '')}>
        {parsed.problem ||
          error ||
          message ||
          `${graph.vertices.length} узлов · ${graph.wires.length} связей · ${graph.issues.length} замечаний`}
        <span>{busy ? 'Сохранение…' : dirty ? 'Есть изменения' : 'Сохранено в Studio'}</span>
      </div>
    </div>
  )
}
