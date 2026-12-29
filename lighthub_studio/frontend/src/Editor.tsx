import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
  type ReactNode,
} from 'react'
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
  Send,
  Undo2,
} from 'lucide-react'
import {
  api,
  date,
  address,
  mac,
  checkDevice,
  type Device,
  type Context,
  type CanPlan,
  type CanView,
} from './api'
import { AttachDialog } from './Can'
import { Credentials, Health, OperationOptions } from './operations'
import { sources, type Project, type DocumentState } from './projects'
import Canvas from './Canvas'
import {
  at,
  drivers,
  driver,
  applyDefaults,
  initialCommands,
  itemPins,
  pinCount,
  lockModes,
  contactRole,
  canControllers,
  attachCan,
  controllerGraph,
  controllerData,
  parseProject,
  type ContactMode,
  inputTypes,
  virtualInput,
  raw,
  replaceRaw,
  isObject,
  boardOf,
  changeInputPin,
  connectPort,
  setIntervalMap,
  editWire,
  moveAction,
  patch,
  pinName,
  heading,
  nodeLabel,
  remapNode,
  projectGraph,
  range,
  removeWire,
  removeMissing,
  emitRoute,
  type Boards,
  type Point,
  type Path,
  type Wire,
} from './logic'
import './editor.css'

const extensions = [json(), EditorView.lineWrapping]
const commands = ['TOGGLE', 'ON', 'OFF', 'HALT']
const modes = { graph: 'Схема', split: 'Вместе', json: 'JSON' }
type Mode = keyof typeof modes
type Panel = 'input' | 'relay' | 'versions' | 'inspect' | 'board'
const stateOf = ({ text, layout, annotations, board, can_boards, base }: Project): DocumentState => ({
  text,
  layout,
  annotations,
  board,
  can_boards,
  base,
})
const examples = [
  '1',
  '10',
  '15',
  '9',
  '[96,0,0,255]',
  '[24,33]',
  '25',
  '["lamp1","lamp2"]',
  '"fm"',
  '[96,"fan"]',
  '1',
  '[7,8]',
  '[9,10,11,0,255,30000]',
  '[[500,100,10800,50,200,200,30],{"item":"heat/set"}]',
  '[96,"template",{}]',
  '{"baud":9600}',
  '[22,60]',
  '30',
  '{"":{"boost":230},"zone":{"set":22,"V":60,"pid":[2,1,0,5]}}',
  '{"serial":"8N1","baud":19200}',
  '[1,60]',
  '[[22,23,54,120,15,50,5,25],{"zone":{"pin":24,"N":1}}]',
  '[1,9600,"8N1",2,"XXXXXX",10000]',
  '{"":{"vIn":22,"rPump":23,"wMin":42},"zone":{"pin":24}}',
]
const driverHints = [
  'Стартовый адрес DMX. Число — диммер, массив адресов из 3 / 4 / 5 элементов — RGB / RGBW / RGBWW в указанном порядке.',
  'Стартовый адрес красного. Далее идут зелёный, синий и белый (4 адреса). Для раздельных адресов: [R,G,B,W].',
  'Стартовый адрес RGB (3 адреса подряд) или массив [R,G,B].',
  'Один PWM-пин либо массив пинов в порядке цветов: [R,G,B], [R,G,B,W] или [R,G,B,W1,W2].',
  '[Адрес Modbus, регистр, маска, максимум, тип регистра]. Последний элемент необязателен.',
  '[Пин выхода, предел перегрева в °C]. В новых сборках предел задаётся прошивкой. Рабочая уставка задаётся ниже.',
  'Номер пина реле. Отрицательный номер инвертирует выход. Для защищённого реле действуют ограничения прошивки.',
  'Имена участников в порядке выполнения команды. Допускаются вложенные группы.',
  'Имя связанного канала привода Vacom в двойных кавычках.',
  '[Адрес устройства Modbus, имя связанного канала].',
  'Номер последовательного порта Haier (UART 0–3, 9600 бод).',
  '[Пин данных, число светодиодов, тип ленты]. Тип необязателен.',
  '[Пин открытия, пин закрытия, пин обратной связи, показания открыто и закрыто, лимит хода в мс].',
  '[[Kp, Ki, Kd, шаг в с, таймаут в с, аварийное значение, минимум, максимум], действие выхода, действие каскада]. Отрицательный Kp меняет направление. Уставка задаётся ниже.',
  '[Адрес Modbus, имя шаблона, параметры подстановки]. Шаблон должен существовать в разделе modbus.',
  'serial — порт, baud — скорость, ip и port — адрес и порт UDP, bond — связанный порт, log — журнал.',
  '[Пин реле, период цикла в секундах]. Без периода — 5 с. Уставка задаёт долю включения.',
  'Стартовый адрес RGBWW или массив из пяти адресов: красный, зелёный, синий, тёплый и холодный белый.',
  'Ключ "" — общая установка, boost — порог усиления. В каждой зоне set — уставка, V — расход воздуха, pid — [Kp, Ki, Kd, шаг в с].',
  'Параметры лифта: serial — формат кадра, baud — скорость, log — журнал. Нужен модуль ELEVATOR.',
  '[Прибавка за импульс, период автоматического прибавления в секундах]. При 0 автосуммирование отключено.',
  '[[Насос, промывка, датчик давления, лимит работы в с, простой в с, производительность, минимум, старт, вход запрета], зоны, действие насоса, действие аварии]. В зоне pin — клапан, N — число форсунок.',
  '[Адрес счётчика, скорость, формат кадра, уровень доступа, пароль из 6 символов или 6 байтов, период опроса в мс]. Замените XXXXXX.',
  'В ключе "" — vIn (впуск), rPump и rDren (насосы), wMin/wMax (уровни), fbPump/fbDren (обратная связь), wCtr (счётчик). В каждой зоне pin — клапан, set — уставка.',
]
type PinOption = { pin: number; label: string; unavailable: boolean }
const PinOptions = createContext<PinOption[]>([])

function Inspector({
  pins,
  disabled,
  children,
}: {
  pins: PinOption[]
  disabled: boolean
  children: ReactNode
}) {
  return (
    <PinOptions.Provider value={pins}>
      <fieldset disabled={disabled}>{children}</fieldset>
    </PinOptions.Provider>
  )
}

function PinSelect({
  label,
  value,
  choose,
}: {
  label: string
  value?: number
  choose: (pin: number) => void
}) {
  const options = useContext(PinOptions)
  const selected = options.find((o) => o.pin === Math.abs(value ?? 0))
  return (
    <select
      className="pin-choice"
      aria-label={label}
      value={selected?.pin ?? ''}
      onChange={(e) => choose(Number(e.target.value))}
    >
      <option value="" disabled>
        {label}
      </option>
      {options.map((o) => (
        <option key={o.pin} value={o.pin} disabled={o.unavailable}>
          {o.label}
        </option>
      ))}
    </select>
  )
}

function PinField({
  name,
  label,
  initial,
  virtual = false,
}: {
  name: string
  label: string
  initial?: number
  virtual?: boolean
}) {
  const [value, setValue] = useState(String(initial ?? ''))
  return (
    <>
      <label>
        {label}
        <input
          required
          name={name}
          type="number"
          min={virtual ? 0 : 1}
          max={255}
          value={value}
          onChange={(e) => setValue(e.target.value)}
          placeholder="Номер"
        />
      </label>
      {!virtual && (
        <PinSelect
          label={`Выбрать: ${label}`}
          value={Number(value)}
          choose={(pin) => setValue(String(pin))}
        />
      )}
    </>
  )
}

function DriverArgument({ type, initial }: { type: number; initial?: string }) {
  const [arg, setArg] = useState(initial ?? '')
  let parsed: unknown
  try {
    parsed = JSON.parse(arg)
  } catch {
    /* editable JSON may be incomplete */
  }
  const array = Array.isArray(parsed)
  const values: unknown[] = array ? (parsed as unknown[]) : [parsed]
  const indices = type === 3 && array ? [...values.keys(), values.length] : [0]
  function choose(index: number, pin: number) {
    const n = Number(values[index]) < 0 ? -pin : pin
    if (array) setArg(patch(arg, [index], n))
    else if (!arg.trim() && (type === 5 || type === 16)) setArg(patch(examples[type], [0], n))
    else setArg(String(n))
  }
  return (
    <>
      <label>
        {type === 6
          ? 'Пин MPU · минус для инверсии'
          : type === 3
            ? 'Пин PWM или массив пинов'
            : 'Аргумент драйвера · JSON'}
        <textarea
          rows={type === 6 ? 1 : 3}
          name="arg"
          required
          value={arg}
          onChange={(e) => setArg(e.target.value)}
          placeholder={examples[type]}
        />
      </label>
      {[3, 5, 6, 16].includes(type) &&
        (array || !arg.trim() || typeof parsed === 'number') &&
        indices.map((i) => (
          <PinSelect
            key={i}
            label={
              array && type === 3
                ? i === values.length
                  ? 'Добавить пин PWM'
                  : `Пин PWM ${i + 1}`
                : 'Выбрать пин MPU'
            }
            value={Number(values[i])}
            choose={(pin) => choose(i, pin)}
          />
        ))}
    </>
  )
}
function DriverFields({
  initial = 6,
  argument,
  preset = '',
  word,
  can = false,
  header,
}: {
  initial?: number
  argument?: string
  preset?: string
  word?: unknown
  can?: boolean
  header?: unknown
}) {
  const [type, setType] = useState(initial)
  const numeric = typeof word === 'number' && Number.isSafeInteger(word) && word >= 0
  const command = numeric ? word & 255 : null
  return (
    <>
      <label>
        Драйвер
        <select name="driver" value={type} onChange={(e) => setType(Number(e.target.value))}>
          {!drivers[initial] && <option value={initial}>Тип {initial}</option>}
          {drivers.map((name, i) => (
            <option value={i} key={name}>
              {i} · {name}
            </option>
          ))}
        </select>
      </label>
      <DriverArgument key={type} type={type} initial={initial === type ? argument : undefined} />
      {examples[type] && (
        <div className="driver-help">
          <small>Пример аргумента:</small>
          <code>{examples[type]}</code>
          <small>{driverHints[type]}</small>
        </div>
      )}
      {(can || Array.isArray(header)) &&
        (!Array.isArray(header) || (header.length === 2 && Number.isInteger(header[1]))) && (
          <label>
            CAN · ItemID
            <input
              type="number"
              min={0}
              max={1023}
              name="canItem"
              defaultValue={Array.isArray(header) ? header[1] : ''}
              placeholder="Необязательно"
            />
          </label>
        )}
      <details open={!!preset || word != null}>
        <summary>Начальное состояние</summary>
        <label>
          Значение по умолчанию · JSON
          <textarea rows={1} name="preset" defaultValue={preset} placeholder="Число или массив" />
        </label>
        {word == null || numeric ? (
          <>
            <label>
              Команда по умолчанию
              <select name="initialCommand" defaultValue={command ?? ''}>
                <option value="">Не задана · OFF</option>
                {command != null && !initialCommands[command] && (
                  <option value={command}>Код {command}</option>
                )}
                {initialCommands.map(
                  (label, i) =>
                    label && (
                      <option key={i} value={i}>
                        {label} · {i}
                      </option>
                    ),
                )}
              </select>
            </label>
            <label>
              Блокировка
              <select name="lock" defaultValue={numeric ? (word >> 9) & 3 : 0}>
                {lockModes.map((label, i) => (
                  <option key={i} value={i}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
            <label className="check">
              <input type="checkbox" name="disabledFlag" defaultChecked={numeric && !!(word & 256)} />
              DISABLE · запретить канал
            </label>
          </>
        ) : (
          <small>Нестандартное поле команды. Измените его в JSON.</small>
        )}
        <small>Сохранённое состояние MQTT может заменить начальные значения при запуске.</small>
      </details>
    </>
  )
}
function InputFields({
  initial = 0,
  emit = '',
  adding = false,
  pins,
}: {
  initial?: number
  emit?: string
  adding?: boolean
  pins?: number[]
}) {
  const [type, setType] = useState(initial)
  return (
    <>
      <label>
        Тип входа
        <select name="type" value={type} onChange={(e) => setType(Number(e.target.value))}>
          {!inputTypes[initial] && <option value={initial}>T={initial}</option>}
          {Object.entries(inputTypes).map(([k, v]) => (
            <option key={k} value={k}>
              {v} · {k}
            </option>
          ))}
        </select>
      </label>
      {adding && (
        <PinField
          name="pin"
          label={virtualInput(type) ? 'Номер входа' : 'Пин MPU'}
          virtual={virtualInput(type)}
        />
      )}
      {type === 32 && (
        <>
          <PinField name="a" label="Энкодер A" initial={pins?.[1]} />
          <PinField name="b" label="Энкодер B" initial={pins?.[2]} />
        </>
      )}
      <label>
        Публикация emit
        <input name="emit" defaultValue={emit} placeholder="Необязательно" />
      </label>
    </>
  )
}
function encoder(data: FormData, pin: number) {
  const pair = [Number(data.get('a')), Number(data.get('b'))]
  if (
    [pin, ...pair].some((n) => !Number.isInteger(n) || n < 1 || n > 255) ||
    new Set([pin, ...pair]).size !== 3
  )
    throw Error('Проверьте пины энкодера')
  return [pin, ...pair]
}
const same = (a: DocumentState, b: DocumentState) =>
  JSON.stringify(a.can_boards) === JSON.stringify(b.can_boards) &&
  a.text === b.text &&
  a.board === b.board &&
  JSON.stringify(a.layout) === JSON.stringify(b.layout) &&
  JSON.stringify(a.annotations) === JSON.stringify(b.annotations)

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
  scheme,
  plan,
  can,
  controllers,
  initial,
  boards,
  back,
}: {
  scheme?: string
  plan?: CanPlan
  can?: CanView
  controllers: Device[]
  initial: Project
  boards: Boards
  back: () => void
}) {
  const [project, setProject] = useState(initial)
  const [history, setHistory] = useState<DocumentState[]>([stateOf(initial)])
  const [index, setIndex] = useState(0)
  const [mode, setMode] = useState<Mode>('graph')
  const [panel, setPanel] = useState<Panel>('inspect')
  const [controller, setController] = useState(scheme ?? '')
  const [adding, setAdding] = useState<string>()
  const [assigned, setAssigned] = useState<Project['can_plan']>(initial.can_plan)
  const staged = useRef(false)
  const available =
    can?.nodes.filter((n) => n.candidate && project.device && n.choices.includes(project.device)) ?? []
  const candidate = available.find((n) => n.mac === adding)
  const [contactMode, setContactMode] = useState<ContactMode>('auto')
  const [selected, setSelected] = useState<string>()
  const [focus, setFocus] = useState<{ id: string }>()
  const [busy, setBusy] = useState(false)
  const [devices, setDevices] = useState<Device[]>([])
  const [destination, setDestination] = useState('')
  const targetDevice = devices.find((d) => d.id === destination)
  const deployment = useRef<HTMLDialogElement>(null)
  const [backups, setBackups] = useState<Record<string, boolean>>({})
  const [checking, setChecking] = useState(false)
  const [delivery, setDelivery] = useState<{ ok: boolean; text: string }>()
  useEffect(() => {
    if (!destination) return
    let active = true
    setChecking(true)
    checkDevice(destination)
      .then((updated) => {
        if (active) setDevices((list) => list.map((d) => (d.id === destination ? updated : d)))
      })
      .catch((e) => {
        if (active) setDelivery({ ok: false, text: (e as Error).message })
      })
      .finally(() => {
        if (active) setChecking(false)
      })
    return () => {
      active = false
    }
  }, [destination])
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [selection, setSelection] = useState<{ anchor: number; head: number }>()
  const editor = useRef<ReactCodeMirrorRef>(null)
  const current = history[index]
  const root = useMemo(() => {
    try {
      const doc = parseProject(current.text)
      const addr = at(doc, ['can', 'addr'])
      const choices = [
        { key: '', label: `Мастер · CAN ${Number.isInteger(addr) ? addr : '—'}` },
        ...canControllers(doc),
      ]
      const controllers = choices.map(({ key, label }) => {
        const profile = key ? (current.can_boards[key] ?? null) : current.board
        const board = boardOf(boards, profile)
        const hw: Project['hardware'] = key ? {} : project.hardware
        const notes = controllerData(current.annotations, key)
        const data = key ? at(doc, ['can', 'conf', key]) : doc
        const graph = controllerGraph(data, board, hw, notes.local)
        return { key, label, profile, board, hw, notes, graph }
      })
      return { controllers, problem: '' }
    } catch (e) {
      return { controllers: [], problem: (e as Error).message }
    }
  }, [current.text, current.can_boards, current.board, current.annotations, boards, project.hardware])
  const active = controller ? root.controllers.find((c) => c.key === controller) : undefined
  const view = active ?? root.controllers[0]
  const pending = assigned && root.controllers.some((c) => c.key === assigned.mac) ? assigned : undefined
  const key = active?.key ?? ''
  const scope: Path = key ? ['can', 'conf', key] : []
  const positions = useMemo(() => controllerData(current.layout, key), [current.layout, key])
  const notes = view?.notes ?? controllerData(current.annotations, key)
  const layout = positions.local,
    annotations = notes.local
  const { profile, hw, board } = view ?? { profile: null, hw: project.hardware, board: undefined }
  const dirty = !same(current, stateOf(project))
  const parsed = { graph: view?.graph, problem: root.problem }
  const text = useMemo(
    () => (key ? raw(current.text, ['can', 'conf', key]) : current.text),
    [current.text, key],
  )
  const lastGood = useRef(parsed.graph)
  useEffect(() => {
    if (parsed.graph) lastGood.current = parsed.graph
  }, [parsed.graph])
  const graph = parsed.graph || lastGood.current
  const locked = busy || !parsed.graph
  const code = mode !== 'graph'
  const vertex = graph?.vertices.find((v) => v.id === selected)
  const wire = graph?.wires.find((w) => w.id === selected)
  const supported = Object.entries(boards.profiles).filter(([, p]) => !hw.mpu || p.mpu.includes(hw.mpu))

  function change(part: Partial<DocumentState>) {
    const update = { ...part }
    if (key && part.text !== undefined) update.text = replaceRaw(current.text, scope, part.text)
    if (part.annotations) update.annotations = notes.merge(part.annotations)
    if (part.layout) update.layout = positions.merge(part.layout)
    if (key && part.board !== undefined) {
      delete update.board
      const templates = { ...current.can_boards }
      if (part.board) templates[key] = part.board
      else delete templates[key]
      update.can_boards = templates
    }
    changeFull(update)
  }
  function changeFull(part: Partial<DocumentState>) {
    if (busy) return
    const newState = { ...current, ...part }
    if (same(current, newState)) return
    const next = [...history.slice(0, index + 1).slice(-79), newState]
    setHistory(next)
    setIndex(next.length - 1)
    setError('')
    setMessage('')
  }
  function addCan(next: CanPlan) {
    setAdding(undefined)
    try {
      if (
        next.project !== project.id ||
        next.revision !== project.revision ||
        next.device !== project.device
      )
        throw Error('Проект изменился. Откройте актуальную версию и выберите узел ещё раз.')
      const text = attachCan(current.text, next)
      changeFull({ text })
      setAssigned(next)
      setController(next.mac)
      setSelected(undefined)
      setPanel('inspect')
      setFocus(undefined)
      setSelection(range(text, ['can', 'conf', next.mac]))
      setMode(window.innerWidth < 900 ? 'json' : 'split')
    } catch (e) {
      setError((e as Error).message)
    }
  }
  useEffect(() => {
    if (plan && !staged.current) {
      staged.current = true
      addCan(plan)
    }
  }, [plan])
  function switchController(next: string) {
    setController(next)
    setSelected(undefined)
    setFocus(undefined)
    setPanel('inspect')
    setContactMode('auto')
    setError('')
    setSelection(next ? range(current.text, ['can', 'conf', next]) : { anchor: 0, head: 0 })
  }
  useEffect(() => {
    if (controller && !root.problem && !active) switchController('')
  }, [controller, root, active])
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
    setSelection(range(current.text, [...scope, ...path]))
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
  async function persist(approve: boolean) {
    const next = await api<Project>(
      'projects/' + project.id,
      { ...current, revision: project.revision, approve, can_plan: pending },
      'PUT',
    )
    setProject(next)
    setHistory(history.map((s, i) => (i === index ? stateOf(next) : s)))
    return next
  }
  async function prepareDeployment() {
    setBusy(true)
    setMessage('')
    setError('')
    setDelivery(undefined)
    try {
      const [all, context] = await Promise.all([api<Device[]>('devices'), api<Context>('context')])
      setBackups(context.backups)
      const list = all.filter((d) => !project.device || d.id === project.device)
      setDevices(list)
      setDestination(project.device || '')
      deployment.current?.showModal()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  async function deploy(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    if (!targetDevice || locked || checking || delivery) return
    const data = new FormData(e.currentTarget)
    setBusy(true)
    setError('')
    try {
      const version = dirty ? await persist(false) : project
      const result = await api<{ message: string }>(`devices/${targetDevice.id}/operate`, {
        action: 'deploy',
        can_plan: pending,
        project: version.id,
        revision: version.revision,
        snapshot: targetDevice.snapshot.id,
        apply: !!pending || data.has('apply'),
        backup: !!pending || data.has('backup'),
        include_ram: data.has('include_ram'),
        automatic: data.has('automatic'),
        saved: data.has('saved'),
        username: data.get('username') || '',
        password: data.get('password') || '',
      })
      const text = `${targetDevice.name} · версия ${version.revision}. ${result.message}`
      setMessage(text)
      setDelivery({ ok: true, text })
      setAssigned(undefined)
    } catch (e) {
      const text = (e as Error).message
      setError(text)
      setDelivery({ ok: false, text })
    } finally {
      setBusy(false)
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
      const next = await persist(approve)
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
      changeFull(stateOf(prev))
      switchController('')
      choose()
      setMessage(`Версия ${revision} открыта в черновике`)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  async function backup(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const form = e.currentTarget
    const data = new FormData(form)
    if (data.get('password') !== data.get('repeat')) {
      setError('Пароли архива не совпадают')
      return
    }
    setBusy(true)
    setError('')
    try {
      const { archive } = await api<{ archive: string }>(`projects/${project.id}/backup`, {
        expected: project.revision,
        password: data.get('password'),
      })
      const link = document.createElement('a')
      link.href = URL.createObjectURL(
        new Blob([Uint8Array.from(atob(archive), (c) => c.charCodeAt(0))], {
          type: 'application/octet-stream',
        }),
      )
      link.download = `LightHub-${project.name}-${project.revision}.lhbak`
      link.click()
      setTimeout(() => URL.revokeObjectURL(link.href), 30000)
      form.reset()
      setMessage('Зашифрованный архив подготовлен')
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
  const spec = vertex ? at(graph.doc, vertex.path) : undefined
  const titleOf = (id: string) => {
    const v = graph.vertices.find((v) => v.id === id)
    return v ? heading(v) : id
  }
  const interval =
    vertex?.kind === 'branch' && isObject(spec) && Array.isArray(spec.map) && spec.map.length === 2
      ? spec.map
      : null
  const canSplit =
    vertex?.kind === 'input' &&
    isObject(spec) &&
    [0, 1, 2, 3, 7].includes(Number(spec.T ?? 0)) &&
    (spec.act === undefined || Array.isArray(spec.act))
  const keys =
    vertex?.kind === 'input'
      ? graph.vertices.filter((v) => v.kind === 'branch' && v.path[1] === vertex.path[1])
      : []
  function drop(index: number, point?: Point) {
    const row = board?.pins[index]
    if (
      !row ||
      board?.evidence !== 'published' ||
      locked ||
      row[1] == null ||
      ['ref', 'bus'].includes(row[2])
    )
      return
    const [name, pin, type] = row
    if (graph!.occupied.has(pin) || board.reserved.includes(pin) || hw.cs === pin) {
      setError(`MPU ${pin} занят`)
      return
    }
    const role = contactRole(type, contactMode)
    const output = role !== 'input'
    const key = name.replace(/[^a-zA-Z0-9_]/g, '_')
    const array = Array.isArray(graph!.doc.in)
    if (
      output
        ? Object.hasOwn(graph!.doc.items || {}, key)
        : !array && Object.hasOwn(graph!.doc.in || {}, String(pin))
    ) {
      setError('Имя уже занято')
      return
    }
    const id = output ? `item:${key}` : `in:${pin}:0`
    try {
      const updated = output
        ? patch(text, ['items', key], [role === 'pwm' ? 3 : 6, pin])
        : patch(text, ['in', array ? (graph!.doc.in as unknown[]).length : String(pin)], {
            ...(array ? { '#': pin } : {}),
            T: type === 'analog' ? 66 : type.startsWith('opto') ? 2 : 0,
          })
      projectGraph(updated, board, hw)
      change({ text: updated, layout: point ? { ...layout, [id]: point } : layout })
      if (mode === 'json') setMode('graph')
      setSelected(id)
      setPanel('inspect')
      if (!point) setFocus({ id })
    } catch (e) {
      setError((e as Error).message)
    }
  }
  const numbers =
    board?.evidence === 'published'
      ? board.pins.flatMap(([, pin, type]) => (pin != null && !['ref', 'bus'].includes(type) ? [pin] : []))
      : Array.from({ length: pinCount(hw.mpu) - 1 }, (_, i) => i + 1)
  const pins = [...new Set(numbers)].map((pin) => {
    const owner = graph.occupied.get(pin)
    const reserved = board?.reserved.includes(pin) || hw.cs === pin
    const label = [
      pinName(board?.evidence === 'published' ? board : undefined, pin),
      reserved ? 'резерв' : owner ? `занят: ${heading(owner)}` : '',
      hw.protected?.includes(pin) ? 'подпись' : '',
    ]
      .filter(Boolean)
      .join(' · ')
    return { pin, label, unavailable: reserved || (!!owner && (panel !== 'inspect' || owner !== vertex)) }
  })
  function checkPins(numbers: number[], previous?: typeof vertex) {
    const used = new Set<number>()
    for (const n of numbers) {
      const pin = Math.abs(n)
      const owner = graph!.occupied.get(pin)
      if (
        !previous?.pins?.some((p) => Math.abs(p) === pin) &&
        (owner || board?.reserved.includes(pin) || hw.cs === pin)
      )
        throw Error(`MPU ${pin}: ${owner ? 'занят · ' + heading(owner) : 'зарезервирован'}`)
      if (used.has(pin)) throw Error(`MPU ${pin} назначен дважды`)
      used.add(pin)
    }
  }
  function add(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const data = new FormData(e.currentTarget)
    const pin = Number(data.get('pin'))
    const key = String(data.get('key') || '').trim()
    if (data.has('rom')) {
      const rom = String(data.get('rom')).toUpperCase()
      operate(() => {
        const ow = graph!.doc.ow
        if (ow !== undefined && !isObject(ow)) throw Error('Проверьте раздел ow в JSON.')
        if (Object.keys(ow || {}).some((k) => k.toUpperCase() === rom))
          throw Error('Такой датчик уже существует.')
        const emit = String(data.get('emit') || '')
        const updated = patch(text, ['ow', rom], emit ? { emit } : {})
        if (mode === 'json') setMode('graph')
        setSelected('ow:' + rom)
        setPanel('inspect')
        setFocus({ id: 'ow:' + rom })
        return updated
      })
      return
    }
    const input = panel === 'input'
    if (
      input &&
      !virtualInput(Number(data.get('type'))) &&
      (graph!.occupied.has(pin) || board?.reserved.includes(pin) || pin === hw.cs)
    ) {
      setError(`Пин ${pin} занят или зарезервирован`)
      return
    }
    if (
      (!input && Object.hasOwn(graph!.doc.items || {}, key)) ||
      (input && !Array.isArray(graph!.doc.in) && Object.hasOwn(graph!.doc.in || {}, String(pin)))
    ) {
      setError('Канал уже существует')
      return
    }
    const array = Array.isArray(graph!.doc.in)
    const path: Path = input
      ? ['in', array ? (graph!.doc.in as unknown[]).length : String(pin)]
      : ['items', key]
    operate(() => {
      const emit = String(data.get('emit') || '')
      const value = input
        ? {
            ...(data.has('a') ? { '#': encoder(data, pin) } : array ? { '#': pin } : {}),
            T: Number(data.get('type')),
            ...(emit ? { emit } : {}),
          }
        : [Number(data.get('driver')), null]
      let updated = patch(text, path, value)
      if (!input) {
        const arg = String(data.get('arg'))
        checkPins(itemPins(Number(data.get('driver')), JSON.parse(arg), hw.mpu))
        updated = applyDefaults(replaceRaw(updated, [...path, 1], arg), path, data)
      } else if (data.has('a')) checkPins(encoder(data, pin))
      const v = projectGraph(updated).vertices.find((v) => v.path[0] === path[0] && v.path[1] === path[1])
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
      if (id === target) throw Error('Нельзя замкнуть канал на себя.')
      const updated = connectPort(text, v, event, target.slice(5), cmd)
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
    if (!vertex) return
    const missing = vertex.kind === 'missing'
    if (
      !window.confirm(
        missing
          ? `Убрать «${heading(vertex)}» и все входящие связи (${graph!.wires.filter((w) => w.target === vertex.id).length})?`
          : `Удалить узел «${heading(vertex)}» со всеми его полями?`,
      )
    )
      return
    try {
      const updated = missing ? removeMissing(text, vertex.id) : patch(text, vertex.path, undefined)
      projectGraph(updated, board, hw)
      const shift =
        (vertex.kind === 'branch' || vertex.kind === 'sensor') && typeof vertex.path.at(-1) === 'number'
      change({
        text: updated,
        annotations: remapNode(annotations, vertex.id, undefined, shift),
        layout: remapNode(layout, vertex.id, undefined, shift),
      })
      choose()
    } catch (e) {
      setError((e as Error).message)
    }
  }
  function actionForm(w: Wire) {
    if (w.role === 'branch')
      return (
        <>
          <h3>
            {titleOf(w.source)} → {w.command}
          </h3>
          <button onClick={() => choose(w.target, true)}>Открыть клавишу</button>
          <button className="secondary" onClick={() => show(w.path)}>
            Показать в JSON
          </button>
        </>
      )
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
        <button type="button" className="pin-row" onClick={() => choose(w.source, true)}>
          Из: {titleOf(w.source)}
        </button>
        <button type="button" className="pin-row" onClick={() => choose(w.target, true)}>
          В: {titleOf(w.target)}
        </button>
        <label>
          Канал
          <select name="target" defaultValue={w.target.slice(5)}>
            {!targets.some((t) => t.id === w.target) && (
              <option value={w.target.slice(5)}>{w.target.slice(5)} · не найден</option>
            )}
            {targets.map((t) => (
              <option key={t.id} value={t.title}>
                {nodeLabel(t, board)}
              </option>
            ))}
          </select>
        </label>
        <label>
          Суффикс
          <input name="suffix" defaultValue={w.suffix} placeholder="/cmd" />
        </label>
        {!w.ref && <Command value={w.command} />}
        {w.reverse && <p>Обратная команда · {w.reverse}</p>}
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
          <button disabled={locked} onClick={prepareDeployment}>
            <Send /> Отправить в контроллер
          </button>
        </div>
      </div>
      <div className="palette">
        {available.length > 0 && !pending && (
          <select
            aria-label="Добавить устройство CAN"
            value=""
            disabled={locked}
            onChange={(e) => setAdding(e.target.value)}
          >
            <option value="">CAN + · {available.length}</option>
            {available.map((n) => (
              <option key={n.mac} value={n.mac}>
                {n.mac}
              </option>
            ))}
          </select>
        )}
        {root.controllers.length > 1 && (
          <select
            className="can-controller"
            aria-label="Контроллер CAN"
            value={key}
            disabled={busy}
            onChange={(e) => switchController(e.target.value)}
          >
            {root.controllers.map((c) => (
              <option key={c.key} value={c.key}>
                {c.graph.issues.length ? '⚠ ' : ''}
                {c.label}
              </option>
            ))}
          </select>
        )}
        <button disabled={locked} onClick={() => setPanel('input')}>
          <MousePointerClick />
          Вход +
        </button>
        <button disabled={locked} onClick={() => setPanel('relay')}>
          <Lightbulb />
          Канал +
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
              {nodeLabel(v, board)}
            </option>
          ))}
        </select>
        {code && (
          <button
            disabled={locked}
            onClick={() =>
              changeFull({
                text: applyEdits(
                  current.text,
                  format(current.text, undefined, { insertSpaces: true, tabSize: 2 }),
                ),
              })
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
              key={key}
              graph={graph}
              board={board}
              layout={layout}
              locked={locked}
              selected={selected}
              focus={focus}
              select={choose}
              move={(id, p) => change({ layout: { ...layout, [id]: p } })}
              link={link}
              drop={drop}
            />
          )}
          {code && (
            <CodeMirror
              className="logic-code"
              ref={editor}
              value={current.text}
              height="100%"
              extensions={extensions}
              basicSetup={{ history: false, historyKeymap: false }}
              editable={!busy}
              onChange={(s) => changeFull({ text: s })}
            />
          )}
        </div>
        <aside>
          {active && (
            <p className="can-note">
              {active.label} · Схема подчинённой платы. JSON, версии и отправка — для всего мастера.
            </p>
          )}
          <Inspector key={key} pins={pins} disabled={locked && panel !== 'versions'}>
            {panel === 'input' || panel === 'relay' ? (
              <>
                <form key={panel} onSubmit={add}>
                  <h3>{panel === 'input' ? 'Добавить вход' : 'Добавить канал'}</h3>
                  {panel === 'relay' && (
                    <>
                      <label>
                        Имя item
                        <input
                          name="key"
                          pattern="[A-Za-z0-9_]+"
                          maxLength={40}
                          required
                          placeholder="door"
                        />
                      </label>
                      <DriverFields can={isObject(graph.doc.can)} />
                    </>
                  )}
                  {panel === 'input' && (
                    <>
                      <InputFields adding />
                    </>
                  )}
                  <button>Добавить</button>
                </form>
                {panel === 'input' && (
                  <details>
                    <summary>Датчик 1-Wire</summary>
                    <form onSubmit={add}>
                      <label>
                        ROM · 16 шестнадцатеричных цифр
                        <input name="rom" required pattern="[0-9a-fA-F]{16}" maxLength={16} />
                      </label>
                      <label>
                        Публикация emit
                        <input name="emit" placeholder="Необязательно" />
                      </label>
                      <button>Добавить датчик</button>
                    </form>
                  </details>
                )}
              </>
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
                {board?.evidence === 'published' && (
                  <>
                    <p>Перетащите контакт на схему или нажмите на него. Занятые контакты откроют узел.</p>
                    <label>
                      Универсальные контакты
                      <select
                        value={contactMode}
                        onChange={(e) => setContactMode(e.target.value as ContactMode)}
                      >
                        <option value="auto">По назначению платы</option>
                        <option value="input">Вход</option>
                        <option value="relay">Выход · реле</option>
                        <option value="pwm">Выход · PWM или реле</option>
                      </select>
                    </label>
                  </>
                )}
                {board?.pins.map(([name, pin, type, x, contact, returns, alias], index) => {
                  const v = pin != null ? graph.occupied.get(pin) : undefined
                  const available =
                    !v &&
                    board.evidence === 'published' &&
                    pin != null &&
                    !['ref', 'bus'].includes(type) &&
                    !board.reserved.includes(pin) &&
                    hw.cs !== pin
                  return (
                    <button
                      key={name + x + contact}
                      className={'pin-row' + (v ? ' used' : '')}
                      type="button"
                      disabled={!v && !available}
                      draggable={available}
                      onDragStart={(e) => {
                        e.dataTransfer.effectAllowed = 'copy'
                        e.dataTransfer.setData('application/lighthub-pin', String(index))
                      }}
                      onClick={() => (v ? choose(v.id, true) : drop(index))}
                    >
                      <strong>
                        {name}
                        {pin != null ? ` (${pin})` : ''} · {x}
                        {contact != null ? ':' + contact : ''}
                        {alias && ` / ${alias}`}
                      </strong>
                      <small>
                        {available &&
                          { relay: '→ Реле · ', pwm: '→ PWM · ', input: '→ Вход · ' }[
                            contactRole(type, contactMode)
                          ]}
                        {boards.types[type]}
                        {returns.length ? ` · пара ${returns.join(', ')}` : ''}
                        {pin != null && hw.protected?.includes(pin) && ' · требуется подпись'}
                        {v && ` · ${heading(v)}`}
                      </small>
                    </button>
                  )
                })}
              </>
            ) : panel === 'versions' ? (
              <>
                <h3>Версии проекта</h3>
                <details>
                  <summary>Экспорт .lhbak</summary>
                  <form onSubmit={backup}>
                    <p>
                      Все сохранённые версии, включая пароли внутри JSON. Укажите отдельный пароль архива
                      (от 12 символов).
                    </p>
                    <label>
                      Пароль архива
                      <input
                        type="password"
                        name="password"
                        required
                        minLength={12}
                        maxLength={256}
                        autoComplete="new-password"
                      />
                    </label>
                    <label>
                      Ещё раз
                      <input
                        type="password"
                        name="repeat"
                        required
                        minLength={12}
                        maxLength={256}
                        autoComplete="new-password"
                      />
                    </label>
                    <button className="secondary" disabled={busy || dirty}>
                      {dirty ? 'Сначала сохраните проект' : 'Скачать .lhbak'}
                    </button>
                  </form>
                </details>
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
                <h3>{heading(vertex)}</h3>
                <p>
                  {vertex.description}
                  {vertex.kind !== 'input' && vertex.pin != null && ` · ${pinName(board, vertex.pin)}`}
                </p>
                {!!vertex.signedPins?.length && (
                  <p className="warn">
                    MPU {vertex.signedPins.join(', ')}: защищён. Для управления нужна подпись команды.
                  </p>
                )}
                {vertex.kind !== 'missing' && (
                  <label>
                    Аннотация узла
                    <input
                      value={annotations[vertex.id] ?? ''}
                      maxLength={120}
                      placeholder="Выкл. Гостиная"
                      onChange={(e) => {
                        const notes = { ...annotations }
                        if (e.target.value) notes[vertex.id] = e.target.value
                        else delete notes[vertex.id]
                        change({ annotations: notes })
                      }}
                    />
                    <small>Только в проекте Studio</small>
                  </label>
                )}
                {vertex.kind === 'input' &&
                  isObject(spec) &&
                  spec.act === undefined &&
                  !spec.map &&
                  [0, 2, 64, 66].includes(Number(spec.T ?? 0)) &&
                  !spec.item &&
                  !spec.emit &&
                  !spec.can &&
                  !vertex.events.some((event) => event in spec) && (
                    <button
                      className="secondary"
                      onClick={() =>
                        operate(() => {
                          const button = patch(text, [...vertex.path, 'T'], 2)
                          return patch(
                            button,
                            [...vertex.path, 'act'],
                            [{ map: [128, 640] }, { map: [641, 1024] }],
                          )
                        })
                      }
                    >
                      Effapel · 2 клавиши на ADC (T=2)
                    </button>
                  )}
                {keys.length > 0 && (
                  <div className="key-map">
                    {keys.map((key) => {
                      const range = at(graph.doc, [...key.path, 'map'])
                      if (!Array.isArray(range) || range.length !== 2 || !range.every(Number.isFinite))
                        return null
                      const [lo, hi] = range
                      return (
                        <button key={key.id} className="pin-row" onClick={() => choose(key.id, true)}>
                          {lo}…{hi} {key.annotation}
                          <span>
                            <i
                              style={{
                                left: `${Math.max(0, lo / 10.24)}%`,
                                width: `${Math.max(0, (hi - lo + 1) / 10.24)}%`,
                              }}
                            />
                          </span>
                        </button>
                      )
                    })}
                  </div>
                )}
                {vertex.kind === 'input' && isObject(spec) && (
                  <form
                    key={vertex.id + JSON.stringify([spec.T, spec.emit, spec['#']])}
                    onSubmit={(e) => {
                      e.preventDefault()
                      const data = new FormData(e.currentTarget)
                      operate(() => {
                        const emit = String(data.get('emit') || '')
                        let updated = patch(text, [...vertex.path, 'T'], Number(data.get('type')))
                        if (data.has('a')) {
                          const pins = encoder(data, vertex.pin!)
                          checkPins(pins, vertex)
                          if (Array.isArray(spec['#'])) {
                            for (const i of [1, 2])
                              updated = patch(updated, [...vertex.path, '#', i], pins[i])
                          } else updated = patch(updated, [...vertex.path, '#'], pins)
                        } else if (vertex.pin != null && !virtualInput(Number(data.get('type'))))
                          checkPins([vertex.pin], vertex)
                        if (emit || typeof spec.emit === 'string')
                          updated = patch(updated, [...vertex.path, 'emit'], emit || undefined)
                        return updated
                      })
                    }}
                  >
                    <InputFields
                      pins={vertex.pins}
                      initial={Number(spec.T ?? 0)}
                      emit={typeof spec.emit === 'string' ? spec.emit : ''}
                    />
                    <button>Применить тип</button>
                  </form>
                )}
                {vertex.kind === 'input' && vertex.pin != null && (
                  <form
                    key={vertex.id + ':pin'}
                    onSubmit={(e) => {
                      e.preventDefault()
                      const pin = Number(new FormData(e.currentTarget).get('pin'))
                      if (pin === vertex.pin) return
                      if (
                        vertex.pins?.length !== 0 &&
                        (graph.occupied.has(pin) || board?.reserved.includes(pin) || hw.cs === pin)
                      ) {
                        setError(`MPU ${pin} занят или зарезервирован`)
                        return
                      }
                      try {
                        const next = changeInputPin(text, vertex, pin)
                        const nextId = projectGraph(next).vertices.find(
                          (v) =>
                            v.kind === 'input' &&
                            v.pin === pin &&
                            (typeof vertex.path[1] === 'number' || (isObject(spec) && '#' in spec)
                              ? v.path[1] === vertex.path[1]
                              : v.path[1] === String(pin)),
                        )?.id
                        if (!nextId) throw Error('Не удалось изменить пин')
                        change({
                          text: next,
                          layout: remapNode(layout, vertex.id, nextId),
                          annotations: remapNode(annotations, vertex.id, nextId),
                        })
                        setSelected(nextId)
                      } catch (e) {
                        setError((e as Error).message)
                      }
                    }}
                  >
                    <PinField
                      name="pin"
                      initial={vertex.pin}
                      label={vertex.pins?.length === 0 ? 'Номер входа' : 'Пин MPU'}
                      virtual={vertex.pins?.length === 0}
                    />
                    <button className="secondary">Изменить пин</button>
                  </form>
                )}
                {(interval || canSplit) && isObject(spec) && (
                  <form
                    key={vertex.id + JSON.stringify(interval)}
                    onSubmit={(e) => {
                      e.preventDefault()
                      const form = e.currentTarget
                      const values = new FormData(form)
                      const path = interval
                        ? vertex.path
                        : [...vertex.path, 'act', Array.isArray(spec.act) ? spec.act.length : 0]
                      operate(() => {
                        const updated = setIntervalMap(
                          text,
                          path,
                          Number(values.get('lo')),
                          Number(values.get('hi')),
                        )
                        if (!interval) form.reset()
                        return updated
                      })
                    }}
                  >
                    <label>
                      {interval ? 'Диапазон клавиши' : 'Клавиша на аналоговом пине · Effapel'}
                      <span className="fields">
                        <input
                          name="lo"
                          type="number"
                          aria-label="От"
                          required
                          placeholder="128"
                          defaultValue={interval?.[0]}
                        />
                        <input
                          name="hi"
                          type="number"
                          aria-label="До"
                          required
                          placeholder="640"
                          defaultValue={interval?.[1]}
                        />
                      </span>
                    </label>
                    <small>Границы включительно. Например: 128…640 и 641…1024.</small>
                    <button className="secondary">
                      {interval ? 'Изменить диапазон' : 'Добавить клавишу'}
                    </button>
                  </form>
                )}
                {vertex.events.length > 0 && (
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
                            {nodeLabel(t, board)}
                          </option>
                        ))}
                      </select>
                    </label>
                    {vertex.events.some((event) => !vertex.outputs?.[event]) && <Command />}
                    <button disabled={!targets.length}>Связать</button>
                  </form>
                )}
                {vertex.path[0] === 'items' && Array.isArray(spec) && spec.length > 1 && parsed.graph && (
                  <form
                    key={vertex.id + ':' + raw(text, vertex.path)}
                    onSubmit={(e) => {
                      e.preventDefault()
                      const d = new FormData(e.currentTarget)
                      operate(() => {
                        const arg = String(d.get('arg'))
                        const type = Number(d.get('driver'))
                        checkPins(itemPins(type, JSON.parse(arg), hw.mpu), vertex)
                        const updated = replaceRaw(text, [...vertex.path, 1], arg)
                        const changed =
                          type === driver(spec)
                            ? updated
                            : patch(
                                updated,
                                [...vertex.path, 0, ...(Array.isArray(spec[0]) ? [0] : [])],
                                type,
                              )
                        return applyDefaults(changed, vertex.path, d)
                      })
                    }}
                  >
                    <DriverFields
                      initial={driver(spec)}
                      argument={raw(text, [...vertex.path, 1])}
                      preset={spec[2] == null ? '' : raw(text, [...vertex.path, 2])}
                      word={spec[3]}
                      can={isObject(graph.doc.can)}
                      header={spec[0]}
                    />
                    <button>Применить параметры</button>
                  </form>
                )}
                {!!vertex.can?.length && <p>CAN · {vertex.can.join(', ')}</p>}
                {vertex.emits?.map(({ path, value }) => {
                  const route = emitRoute(graph.doc, value)
                  return (
                    <form
                      key={JSON.stringify([path, value])}
                      onSubmit={(e) => {
                        e.preventDefault()
                        const emit = String(new FormData(e.currentTarget).get('emit') || '')
                        operate(() => {
                          if (new TextEncoder().encode(emitRoute(graph.doc, emit).topic).length >= 64)
                            throw Error('Топик слишком длинный для прошивки.')
                          return patch(text, path, emit)
                        })
                      }}
                    >
                      <label>
                        emit · {path.slice(vertex.path.length, -1).join(' / ') || vertex.title}
                        <input name="emit" required defaultValue={value} pattern="[^+#]+" />
                      </label>
                      <small>
                        MQTT · {route.absolute ? 'абсолютный путь' : 'через out'}: {route.topic}
                      </small>
                      <button className="secondary">Изменить emit</button>
                      {route.suggested && new TextEncoder().encode(route.suggested).length < 64 && (
                        <button
                          type="button"
                          className="secondary"
                          onClick={() => operate(() => patch(text, path, route.suggested))}
                        >
                          Подставить {route.suggested}
                        </button>
                      )}
                    </form>
                  )
                })}
                {graph.wires
                  .filter((w) => w.source === vertex.id || w.target === vertex.id)
                  .map((w) => (
                    <button key={w.id} className="pin-row" onClick={() => choose(w.id)}>
                      {w.target === vertex.id ? `${titleOf(w.source)} → ` : ''}
                      {w.event}
                      {w.source === vertex.id ? ` → ${titleOf(w.target)}` : ''}
                      {w.suffix}
                      {w.command !== w.event && w.role !== 'branch' ? ` · ${w.command}` : ''}
                    </button>
                  ))}
                {vertex.kind === 'missing' ? (
                  <button className="remove" onClick={deleteNode}>
                    Удалить узел и все связи
                  </button>
                ) : (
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
                <p>
                  Протяните линию от события, датчика, группы или PID к каналу. Нажмите на связь для
                  настройки.
                </p>
                <p>Выберите узел → «Только связи узла», чтобы рассмотреть его входы и выходы.</p>
                <p className="legend">
                  <span>Команды и выходы</span>
                  <span>Измерения</span>
                  <span>Группы</span>
                  <span>Обратная связь</span>
                </p>
                <p>Все разделы JSON доступны. Для замены пароля впишите значение вместо ⟪secret:…⟫.</p>
                {Object.keys(graph.doc).map((key) => (
                  <button key={key} className="pin-row" onClick={() => show([key])}>
                    {key} → JSON
                  </button>
                ))}
              </>
            )}
          </Inspector>
          {[...graph.issues, ...graph.warnings].map((v, i) => (
            <p className="warn" key={i}>
              {v}
            </p>
          ))}
          {root.controllers
            .filter((c) => c.key !== key && c.graph.issues.length)
            .map((c) => (
              <button
                type="button"
                className="pin-row warn"
                key={c.key}
                onClick={() => switchController(c.key)}
              >
                {c.label} · {c.graph.issues[0]} →
              </button>
            ))}
        </aside>
      </div>
      <div role="status" className={'editor-status' + (parsed.problem || error ? ' failed' : '')}>
        {parsed.problem ||
          error ||
          message ||
          `${graph.vertices.length} узлов · ${graph.wires.length} связей · ${graph.issues.length + graph.warnings.length} замечаний`}
        <span>{busy ? 'Сохранение…' : dirty ? 'Есть изменения' : 'Сохранено в Studio'}</span>
      </div>
      {can && candidate && (
        <AttachDialog
          can={can}
          node={candidate}
          devices={controllers}
          projects={[project]}
          close={() => setAdding(undefined)}
          add={addCan}
        />
      )}
      <dialog
        aria-label="Отправить в контроллер"
        ref={deployment}
        onCancel={(e) => {
          if (busy) e.preventDefault()
        }}
        onClose={() => {
          setDevices([])
          setDestination('')
          setChecking(false)
        }}
      >
        {delivery ? (
          <div>
            <h2>{delivery.ok ? 'Результат отправки' : 'Ошибка отправки'}</h2>
            <p role="status" className={delivery.ok ? 'note' : 'error'}>
              {delivery.text}
            </p>
            <div className="actions">
              <button onClick={() => deployment.current?.close()}>Закрыть</button>
            </div>
          </div>
        ) : (
          <form onSubmit={deploy}>
            <h2>Отправить в контроллер</h2>
            {pending && (
              <>
                <p className="note">
                  Назначить CAN ID {pending.id} · {pending.mac}. Будут выполнены снимок Flash, Push всего
                  проекта и load. Ответ узла проверяется отдельно.
                </p>
                <pre className="can-diff">{raw(current.text, ['can', 'conf', pending.mac])}</pre>
              </>
            )}
            {active && (
              <p className="warn">Отправляется весь проект мастера, включая все конфигурации CAN.</p>
            )}
            <p>
              {project.name} ·{' '}
              {dirty ? 'изменения будут сохранены новой версией' : `версия ${project.revision}`}. Эталон
              останется прежним.
            </p>
            {!devices.length ? (
              <p>Подключите контроллер на главной странице Studio.</p>
            ) : (
              <label>
                Контроллер
                <select
                  required
                  value={destination}
                  disabled={busy || !!project.device}
                  onChange={(e) => setDestination(e.target.value)}
                >
                  <option value="">Выберите плату</option>
                  {devices.map((d) => (
                    <option key={d.id} value={d.id}>
                      {d.name} · {address(d)}
                    </option>
                  ))}
                </select>
              </label>
            )}
            {targetDevice && (
              <>
                <p>
                  {mac(targetDevice)} · {targetDevice.snapshot.mpu} · {targetDevice.snapshot.fw}
                </p>
                {checking ? (
                  <p>Проверяем доступ…</p>
                ) : (
                  <>
                    <Health device={targetDevice} />
                    <Credentials key={targetDevice.id} device={targetDevice} />
                    {!pending && <OperationOptions action="deploy" backups={backups} />}
                  </>
                )}
                <div className="note">
                  Studio заменит Flash и отключит автозагрузку с портала. При применении конфигурации
                  состояние выходов может измениться.
                </div>
              </>
            )}
            <div className="actions">
              <button
                type="button"
                className="secondary"
                disabled={busy}
                onClick={() => deployment.current?.close()}
              >
                Отмена
              </button>
              <button disabled={!targetDevice || locked || checking}>
                {busy ? 'Проверка и отправка…' : dirty ? 'Сохранить и отправить' : 'Отправить'}
              </button>
            </div>
          </form>
        )}
      </dialog>
    </div>
  )
}
