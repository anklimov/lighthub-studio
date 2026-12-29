import {
  applyEdits,
  findNodeAtLocation,
  modify,
  parseTree,
  printParseErrorCode,
  type Node as Ast,
  type ParseError,
} from 'jsonc-parser'

export type Path = (string | number)[]
export type Point = { x: number; y: number }
export type Layout = Record<string, Point>
export const drivers =
  'DMX DMXRGBW DMXRGB PWM MBUSDIM THERMO RELAY GROUP VCTEMP MBUSVC ACHAIER SPILED MOTOR PID MBUS UARTBRDG RELAYPWM DMXRGBWW VENTS ELEVATOR COUNTER HUM MERCURY SPRINKLR'.split(
    ' ',
  )
// Indices are the firmware's commands_P codes. Only bits 8..10 are user flags.
export const initialCommands =
  ' ON OFF REST TOGGLE HALT XON XOFF INCREASE DECREASE ENABLE DISABLE UNFREEZE FREEZE AUTO FAN_ONLY HIGH MEDIUM LOW HEAT_COOL HEAT COOL DRY RGB HSV RESET'.split(
    ' ',
  )
export const lockModes = ['Без блокировки', 'Команда · LOCKED_CMD', 'Значение · LOCKED_SET', 'Оба · FREEZE']
export function itemFlags(word: unknown) {
  if (typeof word !== 'number' || !Number.isSafeInteger(word) || word < 0) return []
  return [word & 256 ? 'DISABLE' : '', ['', 'LOCKED_CMD', 'LOCKED_SET', 'FREEZE'][(word >> 9) & 3]].filter(
    Boolean,
  )
}

export function applyDefaults(text: string, path: Path, fields: FormData) {
  const spec = at(JSON.parse(text), path)
  if (!Array.isArray(spec)) throw Error('Канал не найден.')
  const old = spec[3]
  if (fields.has('canItem')) {
    const id = String(fields.get('canItem') ?? '')
    const typePath = [...path, 0]
    if (Array.isArray(spec[0])) {
      if (!id && spec[0].length === 2) text = replaceRaw(text, typePath, raw(text, [...typePath, 0]))
      else if (id && Number(id) !== spec[0][1]) text = patch(text, [...typePath, 1], Number(id))
    } else if (id) text = replaceRaw(text, typePath, `[${raw(text, typePath)},${Number(id)}]`)
  }
  const preset = String(fields.get('preset') ?? '').trim()
  const command = fields.get('initialCommand')
  const flags = Number(fields.get('lock')) * 512 + (fields.has('disabledFlag') ? 256 : 0)
  const extra = typeof old === 'number' && old >= 0 ? old - (old % 2048) : 0
  const word =
    command == null
      ? old
      : command === '' && !flags && !extra
        ? null
        : extra + flags + (command === '' ? 2 : Number(command))
  const valPath = [...path, 2],
    cmdPath = [...path, 3]
  if (fields.has('preset') && preset) {
    const value = JSON.parse(preset)
    if (
      value !== null &&
      typeof value !== 'number' &&
      !Array.isArray(value) &&
      preset !== (spec.length > 2 ? raw(text, valPath) : '')
    )
      throw Error('Начальное значение: число или массив JSON.')
  }
  const value = preset || 'null'
  if (spec.length < 3 && (preset || word != null)) text = patch(text, valPath, null)
  if (fields.has('preset') && (preset || spec.length > 2) && raw(text, valPath) !== value)
    text = replaceRaw(text, valPath, value)
  if (word !== old && (word != null || spec.length > 3)) text = patch(text, cmdPath, word)
  return text
}

export const pinCount = (mpu?: string) => (mpu === 'due' ? 79 : mpu === 'mega2560' ? 70 : 256)
export function itemPins(type: number, arg: unknown, mpu?: string): number[] {
  if ([3, 5, 6, 16].includes(type))
    return (Array.isArray(arg) ? arg.slice(0, type === 3 ? arg.length : 1) : [arg]).filter(
      Number.isInteger,
    ) as number[]
  const pins: unknown[] = []
  const limit = pinCount(mpu)
  const zones = Array.isArray(arg) ? arg[1] : arg
  if (type === 21 && Array.isArray(arg) && Array.isArray(arg[0])) {
    const params = arg[0]
    ;[22, 23, 54].forEach((fallback, i) => {
      if (i < params.length) pins.push(!params[i] || Math.abs(params[i]) >= limit ? fallback : params[i])
    })
    pins.push(params[8])
  } else if (type === 23 && isObject(zones)) {
    const root = zones[''] ?? zones
    if (isObject(root))
      for (const name of ['vIn', 'rDren', 'rPump', 'wMax', 'wMin', 'fbDren', 'fbPump', 'wCtr'])
        pins.push(root[name])
  } else return []
  if (isObject(zones))
    for (const [name, zone] of Object.entries(zones)) if (name && isObject(zone)) pins.push(zone.pin)
  // PINS_COUNT marks an unwired sensor or valve in the firmware.
  return pins.filter(
    (n): n is number => typeof n === 'number' && Number.isInteger(n) && Math.abs(n) < limit,
  )
}

export function dmxDescription(type: number, arg: unknown) {
  if (![0, 1, 2, 17].includes(type)) return
  const addresses = Array.isArray(arg) ? arg : [arg]
  const kind =
    ({ 3: 'RGB', 4: 'RGBW', 5: 'RGBWW' } as Record<number, string>)[addresses.length] ??
    ({ 0: 'Диммер', 1: 'RGBW', 2: 'RGB', 17: 'RGBWW' } as Record<number, string>)[type]
  return `DMX ${kind} · старт ${Number.isInteger(addresses[0]) ? Math.abs(addresses[0]) : '—'}`
}
export const inputTypes: Record<number, string> = {
  0: 'Кнопка · низкий',
  1: 'Триггер · низкий',
  2: 'Кнопка · высокий',
  3: 'Триггер · высокий',
  4: 'DHT22',
  5: 'CCS811',
  6: 'HDC1080',
  7: 'Ультразвук',
  8: 'Счётчик IRQ',
  16: 'Uptime',
  32: 'Энкодер',
  64: 'Аналог · pull-up',
  66: 'Аналог',
  128: 'MCP · кнопка',
  129: 'MCP · триггер',
  130: 'MCP · высокий',
  131: 'MCP · триггер высокий',
}
export const virtualInput = (t: number) => [5, 6, 16, 128, 129, 130, 131].includes(t)
export function driver(item: unknown): number {
  if (!Array.isArray(item)) return -1
  const t = Array.isArray(item[0]) ? item[0][0] : item[0]
  return typeof t === 'number' ? t : drivers.indexOf(String(t).toUpperCase())
}
type Obj = Record<string, unknown>
export type Vertex = {
  id: string
  path: Path
  title: string
  annotation?: string
  signedPins?: number[]
  flags?: string[]
  kind: 'input' | 'relay' | 'item' | 'missing' | 'sensor' | 'branch'
  pin?: number
  pins?: number[]
  description: string
  events: string[]
  outputs?: Record<string, Path>
  emits?: { value: string; path: Path }[]
  can?: string[]
  position: Point
}
export type Wire = {
  role: 'command' | 'measure' | 'group' | 'feedback' | 'branch' | 'output' | 'reference'
  ref?: Path
  reverse?: string
  id: string
  source: string
  target: string
  event: string
  path: Path
  command: string
  suffix: string
  stringAction: boolean
  inherited: boolean
  order?: number
  defaults?: Path
}
export type Hardware = { mpu?: string; protected?: number[]; cs?: number }
type Pin = [string, number | null, string, string, number | null, number[], string | null]
type Profile = {
  mpu: string[]
  revision: string
  evidence: string
  groups: string[]
  reserved: number[]
  based_on?: string
  add_groups?: string[]
  note?: string
}
export type Boards = {
  profiles: Record<string, Profile>
  types: Record<string, string>
  groups: Record<string, Pin[]>
}
export type Board = Profile & { pins: Pin[] }
export function boardOf(boards: Boards, id: string | null): Board | undefined {
  if (!id) return
  const p = boards.profiles[id]
  const base = p.based_on ? boards.profiles[p.based_on] : p
  return { ...base, ...p, pins: [...base.groups, ...(p.add_groups || [])].flatMap((g) => boards.groups[g]) }
}
export type ContactMode = 'auto' | 'input' | 'relay' | 'pwm'
export function contactRole(type: string, mode: ContactMode = 'auto') {
  if (type === 'power') return 'relay'
  if (type === 'power_pwm') return 'pwm'
  if (type.startsWith('opto')) return 'input'
  if (mode === 'auto') return type === 'io_pwm' ? 'pwm' : 'input'
  return mode === 'pwm' && type !== 'io_pwm' ? 'relay' : mode
}
export function pinName(board: Board | undefined, pin: number, fallback = 'MPU') {
  const p = board?.pins.find((row) => row[1] === Math.abs(pin) && !['ref', 'bus'].includes(row[2]))
  return p ? `${p[0]} (${pin})` : `${fallback} ${pin}`
}
export function heading(v: Vertex) {
  return v.annotation ? `${v.title} ${v.annotation}` : v.title
}
export function nodeLabel(v: Vertex, board?: Board) {
  const pins = v.kind === 'input' ? v.pins?.slice(1) : v.pins
  return [
    heading(v),
    pins?.map((n) => pinName(board, n)).join(', '),
    v.description,
    v.flags?.join(' · '),
    v.can?.length ? 'CAN ' + v.can.join(', ') : '',
    v.emits?.[0]?.value,
    v.signedPins?.length ? 'подпись' : null,
  ]
    .filter(Boolean)
    .join(' · ')
}
export function remapNode<T>(values: Record<string, T>, id: string, next?: string, shiftArray = false) {
  const result: Record<string, T> = {}
  const prefix = id.slice(0, id.lastIndexOf(':') + 1)
  const index = Number(id.slice(prefix.length))
  for (const [key, value] of Object.entries(values)) {
    if (key === id || (id.startsWith('in:') && !id.includes(':act:') && key.startsWith(id + ':act:'))) {
      if (next) result[next + key.slice(id.length)] = value
    } else if (shiftArray && key.startsWith(prefix) && Number(key.slice(prefix.length)) > index) {
      result[prefix + (Number(key.slice(prefix.length)) - 1)] = value
    } else result[key] = value
  }
  return result
}
export const isObject = (v: unknown): v is Obj => v !== null && typeof v === 'object' && !Array.isArray(v)
export const at = (doc: unknown, path: Path): unknown =>
  path.reduce<unknown>((a, k) => (a != null ? (a as Obj)[k] : undefined), doc)

export function canControllers(doc: unknown) {
  const configs = at(doc, ['can', 'conf'])
  if (!isObject(configs)) return []
  return Object.entries(configs).flatMap(([key, child]) => {
    if (!key || !isObject(child)) return []
    const addr = at(child, ['can', 'addr'])
    const name = at(child, ['can', 'name'])
    return [
      {
        key,
        label: `CAN ${Number.isInteger(addr) ? addr : '—'} · ${typeof name === 'string' && name ? name + ' · ' : ''}${key}`,
      },
    ]
  })
}

export function attachCan(text: string, plan: { mac: string; id: number; name: string }) {
  const doc = parseProject(text)
  const can = at(doc, ['can'])
  if (!isObject(can) || !Number.isInteger(can.addr) || (can.conf !== undefined && !isObject(can.conf)))
    throw Error('Проверьте can.addr и can.conf в проекте мастера.')
  const conf = isObject(can.conf) ? can.conf : {}
  const normalize = (key: string) => key.replace(/[:-]/g, '').toUpperCase()
  if (Object.keys(conf).some((key) => normalize(key) === normalize(plan.mac)))
    throw Error('Этот MAC уже есть в проекте.')
  if (
    !Number.isInteger(plan.id) ||
    plan.id < 1 ||
    plan.id > 255 ||
    can.addr === plan.id ||
    Object.values(conf).some((child) => at(child, ['can', 'addr']) === plan.id)
  )
    throw Error('CAN ID занят или вне диапазона 1–255.')
  return patch(text, ['can', 'conf', plan.mac], { can: { addr: plan.id, name: plan.name } })
}
// All views share a single project revision. Master node IDs predate CAN support.
export function controllerData<T>(values: Record<string, T>, key: string) {
  const prefix = key ? `can:${encodeURIComponent(key)}:` : ''
  const local: Record<string, T> = {}
  const other: Record<string, T> = {}
  for (const [id, value] of Object.entries(values)) {
    if (prefix ? id.startsWith(prefix) : !id.startsWith('can:')) local[id.slice(prefix.length)] = value
    else other[id] = value
  }
  return {
    local,
    merge(updated: Record<string, T>) {
      return {
        ...other,
        ...Object.fromEntries(Object.entries(updated).map(([id, value]) => [prefix + id, value])),
      }
    },
  }
}
export function range(text: string, path: Path) {
  const tree = parseTree(text)
  const n = tree && findNodeAtLocation(tree, path)
  if (!n) throw Error('Фрагмент не найден')
  return { anchor: n.offset, head: n.offset + n.length }
}
export function raw(text: string, path: Path) {
  const { anchor, head } = range(text, path)
  return text.slice(anchor, head)
}
export function replaceRaw(text: string, path: Path, s: string) {
  const { anchor, head } = range(text, path)
  return text.slice(0, anchor) + s + text.slice(head)
}
export function patch(text: string, path: Path, value: unknown) {
  const tree = parseTree(text)
  // jsonc-parser 3.x leaves the final character of a compact array's last
  // element behind. Cut from the previous element's end, including the comma.
  const index = path.at(-1)
  if (tree && value === undefined && typeof index === 'number' && index > 0) {
    const siblings = findNodeAtLocation(tree, path.slice(0, -1))?.children
    if (siblings?.length === index + 1) {
      const prev = siblings[index - 1],
        last = siblings[index]
      return text.slice(0, prev.offset + prev.length) + text.slice(last.offset + last.length)
    }
  }
  if (tree && findNodeAtLocation(tree, path) && value !== undefined)
    return replaceRaw(text, path, JSON.stringify(value))
  return applyEdits(text, modify(text, path, value, {}))
}
export function changeInputPin(text: string, v: Vertex, pin: number) {
  const explicit = at(JSON.parse(text), [...v.path, '#'])
  if (typeof v.path[1] === 'number' || explicit !== undefined)
    return patch(text, [...v.path, '#', ...(Array.isArray(explicit) ? [0] : [])], pin)
  const tree = parseTree(text)!
  const prop = findNodeAtLocation(tree, v.path)?.parent?.children?.[0]
  if (!prop) throw Error('Не удалось определить ключ входа')
  return text.slice(0, prop.offset) + JSON.stringify(String(pin)) + text.slice(prop.offset + prop.length)
}
export function moveAction(text: string, path: Path, dir: number) {
  const neighbor = [...path.slice(0, -1), Number(path.at(-1)) + dir]
  return replaceRaw(replaceRaw(text, path, raw(text, neighbor)), neighbor, raw(text, path))
}
export function connect(text: string, path: Path, target: string, command: string) {
  const prev = at(JSON.parse(text), path)
  const next = { item: target, icmd: command }
  if (prev === undefined || prev === '') return patch(text, path, next)
  if (!Array.isArray(prev) && typeof prev !== 'string' && !isObject(prev))
    throw Error('Неизвестный формат действия. Используйте JSON.')
  if (Array.isArray(prev)) return patch(text, [...path, prev.length], next)
  return replaceRaw(text, path, `[${raw(text, path)}, ${JSON.stringify(next)}]`)
}
export function editWire(text: string, wire: Wire, target: string, command: string) {
  if (wire.role === 'branch') throw Error('Выберите клавишу для изменения диапазона.')
  if (wire.ref) return patch(text, wire.ref, target)
  const { path } = wire
  const was = wire.target.slice(5) + wire.suffix
  if (wire.stringAction) {
    return patch(text, path, target === was ? command : { item: target, icmd: command })
  }
  const changed = target === was ? text : patch(text, [...path, 'item'], target)
  return patch(changed, [...path, 'icmd'], command)
}
export function removeWire(text: string, wire: Wire) {
  const { path, defaults } = wire
  if (wire.role === 'branch') throw Error('Выберите клавишу.')
  const doc = JSON.parse(text)
  const action = at(doc, path)
  const base = defaults && at(doc, defaults)
  if (wire.ref && !isObject(action)) {
    // Driver arguments are positional. Only group members can be spliced.
    return patch(
      text,
      wire.ref,
      wire.role === 'reference' && typeof path.at(-1) === 'number' ? null : undefined,
    )
  }
  // An absent item falls back to the input's default, even on a different
  // command. An explicit JSON null suppresses that fallback in executeCommand.
  const fallback = isObject(base) && typeof base.item === 'string'
  const shared = isObject(base) && (base.can != null || (wire.stringAction && base.emit != null))
  if (wire.inherited && defaults) {
    const siblings = projectGraph(text).wires.filter((w) => w.source === wire.source && w.inherited)
    if (siblings.length === 1) return patch(text, [...defaults, 'item'], undefined)
  }
  if (
    wire.role === 'group' &&
    isObject(action) &&
    Object.keys(action).length === 1 &&
    typeof path.at(-1) === 'number'
  )
    return patch(text, path, undefined)
  if (wire.stringAction && shared) return patch(text, path, { item: null, icmd: action, ecmd: action })
  if (
    isObject(action) &&
    (fallback ||
      shared ||
      wire.role !== 'command' ||
      Object.keys(action).some((k) => !['item', 'icmd', 'irev'].includes(k)))
  )
    return patch(text, [...path, 'item'], fallback ? null : undefined)
  if (typeof path.at(-1) === 'number') {
    const parent = path.slice(0, -1)
    if ((at(doc, parent) as unknown[]).length === 1 && typeof parent.at(-1) === 'string')
      return patch(text, parent, fallback ? '' : undefined)
  }
  // An empty string explicitly suppresses the default item action.
  return patch(text, path, wire.inherited && wire.order === undefined ? '' : undefined)
}

export function removeMissing(text: string, id: string) {
  const graph = projectGraph(text)
  if (!graph.vertices.some((v) => v.id === id && v.kind === 'missing'))
    throw Error('Выберите отсутствующий канал.')
  // Reverse document order keeps array indices valid. Inherited commands
  // share one actual item field; remove it only once, keeping CAN and emit.
  const defaults = new Set<string>()
  for (const w of graph.wires.reverse()) {
    if (w.target !== id) continue
    if (w.inherited && w.defaults) defaults.add(JSON.stringify(w.defaults))
    else text = removeWire(text, w)
  }
  for (const path of defaults) text = patch(text, [...JSON.parse(path), 'item'], undefined)
  return text
}

export function connectPort(text: string, source: Vertex, event: string, target: string, command: string) {
  if (!source.events.includes(event)) throw Error('Выберите выход узла.')
  const path = source.outputs?.[event]
  if (!path) return connect(text, [...source.path, event], target, command)
  const prev = at(JSON.parse(text), path)
  if (event === 'Группа') {
    if (!Array.isArray(prev)) throw Error('Проверьте состав группы.')
    if (prev.includes(target)) throw Error('Канал уже в группе.')
    return patch(text, [...path, prev.length], target)
  }
  const next = { item: event === 'Выход PID' ? target + '/set' : target }
  if (prev === undefined || prev === null) return patch(text, path, next)
  if (Array.isArray(prev)) return patch(text, [...path, prev.length], next)
  if (!isObject(prev)) throw Error('Проверьте формат действия в JSON.')
  if (!('item' in prev || 'act' in prev)) return patch(text, [...path, 'item'], next.item)
  return replaceRaw(text, path, `[${raw(text, path)}, ${JSON.stringify(next)}]`)
}

export function setIntervalMap(text: string, path: Path, lo: number, hi: number) {
  if (!Number.isInteger(lo) || !Number.isInteger(hi) || lo > hi) throw Error('Проверьте границы диапазона.')
  const entries = at(JSON.parse(text), path.slice(0, -1))
  const index = path.at(-1)!
  if (entries !== undefined && !Array.isArray(entries) && !isObject(entries)) throw Error('Проверьте act.')
  for (const [key, entry] of Object.entries(entries || {})) {
    if (
      key !== String(index) &&
      isObject(entry) &&
      Array.isArray(entry.map) &&
      lo <= entry.map[1] &&
      hi >= entry.map[0]
    )
      throw Error('Диапазоны клавиш пересекаются.')
  }
  if (entries === undefined) return patch(text, path.slice(0, -1), [{ map: [lo, hi] }])
  if (at(entries, [index]) === undefined) return patch(text, path, { map: [lo, hi] })
  return patch(text, [...path, 'map'], [lo, hi])
}

function children(value: unknown): [string | number, unknown][] {
  if (Array.isArray(value)) return value.map((v, i) => [i, v])
  return isObject(value) ? Object.entries(value) : []
}

export function emitRoute(doc: Obj, value: string) {
  const topics = isObject(doc.topics) ? doc.topics : {}
  const root = typeof topics.root === 'string' ? topics.root : 'myhome'
  const out = typeof topics.out === 'string' ? topics.out : 's_out'
  const prefix = `${root}/${out}/`
  const expanded = value.replace(/\$\{([^}]+)\}/g, (token, key) =>
    typeof topics[key] === 'string' ? topics[key] : token,
  )
  const absolute = expanded.includes('/')
  const topic = absolute ? expanded : prefix + value
  const tail = value.replace(/^\/+/, '')
  const suggested =
    absolute && !topic.startsWith(prefix) && !value.includes('${') && !tail.startsWith(root + '/')
      ? prefix + (tail.startsWith(out + '/') ? tail.slice(out.length + 1) : tail)
      : undefined
  return { topic, absolute, suggested }
}

function dependencies(doc: Obj, vertices: Vertex[], wires: Wire[]) {
  for (const v of vertices) {
    const data = at(doc, v.path)
    function can(value: unknown) {
      if (Array.isArray(value) && value.length >= 2 && value.slice(0, 2).every(Number.isInteger)) {
        const label = '→ ' + value.join(':')
        if (!v.can?.includes(label)) (v.can ??= []).push(label)
      }
    }
    function reference(
      path: Path,
      item: unknown,
      event: string,
      role: Wire['role'],
      action?: unknown,
      inherited = false,
    ) {
      if (typeof item !== 'string' || !item.split('/')[0]) return
      const key = item.split('/')[0]
      const obj = isObject(action) ? action : {}
      const cmd = typeof action === 'string' ? action : obj.icmd
      const reverse = typeof obj.irev === 'string' ? obj.irev : undefined
      if (cmd === '' && !reverse) return
      const command = role === 'command' && typeof cmd === 'string' && !!cmd
      const arrayIndex = typeof path.at(-1) === 'number' ? Number(path.at(-1)) : undefined
      wires.push({
        id: `wire:${JSON.stringify(path)}`,
        source: v.id,
        target: `item:${key}`,
        event,
        path,
        role,
        command: command ? cmd : event,
        reverse,
        ref: command ? undefined : isObject(action) ? [...path, 'item'] : path,
        suffix: item.slice(key.length),
        stringAction: typeof action === 'string',
        inherited,
        order: command ? arrayIndex : undefined,
        defaults:
          (v.kind === 'input' || v.kind === 'branch') &&
          path.length > v.path.length &&
          path[v.path.length] !== 'act' &&
          !path.slice(v.path.length + 1).includes('act')
            ? v.path
            : undefined,
      })
    }
    function visit(value: unknown, path: Path, event: string, role: Wire['role'], fallback?: unknown) {
      if (Array.isArray(value)) {
        value.forEach((entry, i) => visit(entry, [...path, i], event, role, fallback))
      } else if (isObject(value)) {
        can(value.can)
        if (typeof value.emit === 'string')
          (v.emits ??= []).push({ value: value.emit, path: [...path, 'emit'] })
        if ('act' in value) {
          visit(value.act, [...path, 'act'], event, role)
          return
        }
        if ('item' in value || (fallback && (value.icmd || value.irev)))
          reference(path, 'item' in value ? value.item : fallback, event, role, value, !('item' in value))
        for (const [key, nested] of Object.entries(value)) {
          if (key === 'item' || key.startsWith('@')) continue
          if (isObject(nested) || Array.isArray(nested)) visit(nested, [...path, key], key || event, role)
        }
      } else if (typeof value === 'string' && fallback) reference(path, fallback, event, role, value, true)
    }
    if (v.kind === 'sensor') {
      v.outputs = { Температура: v.path }
      visit(data, v.path, 'Температура', 'measure')
    } else if ((v.kind === 'branch' || v.kind === 'input') && isObject(data)) {
      can(data.can)
      if (typeof data.emit === 'string') v.emits = [{ value: data.emit, path: [...v.path, 'emit'] }]
      const start = wires.length
      for (const event of v.events) {
        const measure = ['temp', 'hum'].includes(event)
        if (measure) (v.outputs ??= {})[event] = [...v.path, event]
        visit(data[event], [...v.path, event], event, measure ? 'measure' : 'command', data.item)
      }
      if (
        v.kind === 'input' &&
        [64, 66].includes(Number(data.T)) &&
        !children(data.act).some(
          ([, child]) => isObject(child) && Array.isArray(child.map) && child.map.length === 2,
        )
      ) {
        v.outputs = { Значение: [...v.path, 'act'] }
        visit(data.act, [...v.path, 'act'], 'Значение', 'measure')
      }
      if (data.item && !wires.slice(start).some((w) => w.inherited)) {
        const measure = [4, 5, 6, 7, 8, 16, 64, 66].includes(Number(data.T))
        reference(
          [...v.path, 'item'],
          data.item,
          measure ? 'Значение' : 'По умолчанию',
          measure ? 'measure' : 'reference',
        )
      }
    } else if (Array.isArray(data)) {
      const verb = data[0]
      const number = Array.isArray(verb) ? verb[1] : isObject(verb) ? verb.can : undefined
      const address = isObject(doc.can) ? doc.can.addr : undefined
      if (Number.isInteger(number))
        v.can = [Number.isInteger(address) ? `${address}:${number}` : String(number)]
      const type = driver(data),
        arg = data[1],
        path = [...v.path, 1]
      if (type === 7 && Array.isArray(arg)) {
        v.outputs = { Группа: path }
        arg.forEach((entry, i) =>
          typeof entry === 'string'
            ? reference([...path, i], entry, 'Группа', 'group')
            : visit(entry, [...path, i], 'Группа', 'group'),
        )
      } else if (type === 13 && Array.isArray(arg) && Array.isArray(arg[0])) {
        v.outputs = { 'Выход PID': [...path, 1] }
        if (arg.length > 1) v.outputs['Каскад'] = [...path, 2]
        visit(arg[1], [...path, 1], 'Выход PID', 'output')
        visit(arg[2], [...path, 2], 'Каскад', 'feedback')
      } else if (type === 8 && typeof arg === 'string') reference(path, arg, 'Привод', 'reference')
      else {
        if (type === 9 && Array.isArray(arg)) reference([...path, 1], arg[1], 'Привод', 'reference')
        visit(
          arg,
          path,
          drivers[type] || 'item',
          type === 14 ? 'measure' : type === 10 ? 'feedback' : 'reference',
        )
      }
    }
    for (const event of Object.keys(v.outputs || {})) if (!v.events.includes(event)) v.events.push(event)
  }
}

export const nodeHeight = (v: Vertex) =>
  (v.flags?.length ? 24 : 0) +
  (v.can?.length ? 24 : 0) +
  126 +
  v.events.length * 29 +
  (v.emits?.length ? 24 : 0) +
  (heading(v).length > 14 ? 44 : 0) +
  (v.signedPins?.length ? 20 : 0)
function arrange(vertices: Vertex[], wires: Wire[]) {
  const depth = new Map<string, number>()
  const outgoing = new Map<string, string[]>()
  for (const w of wires) {
    if (w.role === 'feedback') continue
    const row = outgoing.get(w.source) || []
    row.push(w.target)
    outgoing.set(w.source, row)
  }
  function rank(id: string, limit = 8): number {
    if (!limit) return 0
    const known = depth.get(id)
    if (known !== undefined) return known
    depth.set(id, 0) // Break cycles through a panel or a nested group.
    const result = Math.min(8, Math.max(0, ...(outgoing.get(id) || []).map((k) => rank(k, limit - 1) + 1)))
    depth.set(id, result)
    return result
  }
  const max = Math.max(0, ...vertices.map((v) => rank(v.id)))
  const positions = new Map<string, number>()
  const columnOf = (v: Vertex) =>
    v.kind === 'input' || v.kind === 'sensor' ? 0 : v.kind === 'branch' ? 1 : max - rank(v.id)
  const preferred = (v: Vertex) => positions.get(v.id) ?? Infinity
  for (let column = 0; column <= max; column++) {
    let y = 30
    const list = vertices.filter((v) => columnOf(v) === column).sort((a, b) => preferred(a) - preferred(b))
    for (const v of list) {
      y = Math.max(y, positions.get(v.id) || 0)
      v.position = { x: 36 + column * 363, y }
      for (const to of outgoing.get(v.id) || [])
        positions.set(to, Math.min(y, positions.get(to) ?? Infinity))
      y += nodeHeight(v)
    }
  }
}

function checkTree(node: Ast) {
  const seen = new Set<string>()
  for (const child of node.children || []) {
    if (child.type === 'property') {
      const key = child.children![0].value
      if (seen.has(key)) throw Error(`Повторяется ключ «${key}»`)
      if (['__proto__', 'constructor', 'prototype'].includes(key)) throw Error(`Недопустимый ключ «${key}»`)
      seen.add(key)
    }
    checkTree(child)
  }
}
export function projectGraph(
  text: string,
  board?: Board,
  hardware: Hardware = {},
  annotations: Record<string, string> = {},
) {
  return controllerGraph(parseProject(text), board, hardware, annotations)
}

export function parseProject(text: string): unknown {
  const errors: ParseError[] = []
  const tree = parseTree(text, errors, { disallowComments: true, allowTrailingComma: false })
  if (!tree || errors.length) {
    const err = errors[0]
    const parts = text.slice(0, err?.offset || 0).split('\n')
    const messages: Record<string, string> = {
      ValueExpected: 'ожидается значение',
      PropertyNameExpected: 'ожидается имя поля',
      CommaExpected: 'пропущена запятая',
      ColonExpected: 'пропущено двоеточие',
      CloseBraceExpected: 'ожидается }',
      CloseBracketExpected: 'ожидается ]',
      UnexpectedEndOfString: 'строка не закрыта',
    }
    const reason = err ? messages[printParseErrorCode(err.error)] || 'некорректный JSON' : 'пустой документ'
    throw Error(`JSON · строка ${parts.length}, столбец ${parts.at(-1)!.length + 1}: ${reason}`)
  }
  checkTree(tree)
  return JSON.parse(text)
}

export function controllerGraph(
  doc: unknown,
  board?: Board,
  hardware: Hardware = {},
  annotations: Record<string, string> = {},
) {
  if (
    !isObject(doc) ||
    ('items' in doc && !isObject(doc.items)) ||
    ('in' in doc && !isObject(doc.in) && !Array.isArray(doc.in))
  )
    throw Error('Нужны объект items и массив или объект in.')
  const items = (doc.items || {}) as Obj
  const inputs = doc.in || {}
  const vertices: Vertex[] = []
  const wires: Wire[] = []
  const issues: string[] = []
  const eventKeys = [
    'click',
    'dclick',
    'scmd',
    'rcmd',
    'tclick',
    'lcmd',
    'scmd2',
    'scmd3',
    'lcmd2',
    'lcmd3',
    'rpcmd',
    'rpcmd2',
    'rpcmd3',
    '+-',
    'temp',
    'hum',
  ]
  const duplicates = new Map<string, number>()
  for (const [key, input] of Object.entries(inputs)) {
    const data = isObject(input) ? input : {}
    const pins = data['#'] ?? (Array.isArray(inputs) ? undefined : Number(key))
    const number = Array.isArray(pins) ? pins[0] : pins
    const type = Number(data.T ?? 0)
    const pin = typeof number === 'number' && Number.isInteger(number) ? number : undefined
    const path: Path = ['in', Array.isArray(inputs) ? Number(key) : key]
    const anchor = `in:${pin ?? key}`
    const index = duplicates.get(anchor) || 0
    duplicates.set(anchor, index + 1)
    const id = anchor + ':' + index
    const eventsOf = (data: Obj) =>
      isObject(input)
        ? eventKeys.filter(
            (e, i) =>
              i < 4 ||
              e in data ||
              (type === 32 && e === '+-') ||
              ([4, 6].includes(type) && ['temp', 'hum'].includes(e)),
          )
        : []
    const title = pin == null || virtualInput(type) ? `Вход ${pin ?? key}` : pinName(board, pin, 'Вход')
    const analog = [64, 66].includes(type)
    const branches = children(data.act).filter(
      ([, entry]) => !analog || (isObject(entry) && Array.isArray(entry.map) && entry.map.length === 2),
    )
    const events = eventsOf(data).filter((e) => (!branches.length && !analog) || e in data)
    vertices.push({
      id,
      path,
      title,
      kind: 'input',
      pin,
      pins: virtualInput(type)
        ? []
        : Array.isArray(pins)
          ? pins.slice(0, type === 32 ? 3 : 1).filter(Number.isInteger)
          : undefined,
      description: `${branches.length ? 'Разветвитель' : inputTypes[type] || 'Вход'} · T=${type}`,
      events,
      position: { x: 36, y: 30 },
    })
    for (const [k, branch] of branches) {
      if (!isObject(branch)) continue
      const target = `${id}:act:${k}`,
        p = [...path, 'act', k]
      const map = Array.isArray(branch.map) && branch.map.length === 2 ? branch.map : null
      const label = map ? `${map[0]}…${map[1]}` : `act · ${k}`
      const branchEvents = eventsOf(branch)
      if (map)
        for (const e of ['tclick', 'lcmd', 'rpcmd', 'rpcmd2', 'rpcmd3'])
          if (!branchEvents.includes(e)) branchEvents.push(e)
      vertices.push({
        id: target,
        path: p,
        title: `${title} · ${label}`,
        kind: 'branch',
        description: map ? 'Клавиша · диапазон ADC' : 'Действие входа',
        events: branchEvents,
        position: { x: 0, y: 0 },
      })
      wires.push({
        id: `branch:${target}`,
        source: id,
        target,
        role: 'branch',
        event: map ? 'map' : 'act',
        path: map ? [...p, 'map'] : p,
        command: label,
        suffix: '',
        inherited: false,
        stringAction: false,
      })
    }
  }
  for (const [k, value] of children(doc.ow)) {
    const first = Array.isArray(value) ? value[0] : value
    const label = isObject(first) && typeof first.emit === 'string' ? first.emit : k
    vertices.push({
      id: `ow:${k}`,
      path: ['ow', k],
      kind: 'sensor',
      title: `1-Wire · ${label}`,
      description: String(k),
      events: [],
      position: { x: 0, y: 0 },
    })
  }
  for (const [key, item] of Object.entries(items)) {
    const id = 'item:' + key
    const type = driver(item)
    const relay = type === 6
    const arg = Array.isArray(item) ? item[1] : undefined
    const pins = itemPins(type, arg, hardware.mpu)
    const pin = pins[0]
    vertices.push({
      id,
      title: key,
      path: ['items', key],
      kind: relay ? 'relay' : 'item',
      pin,
      pins,
      description:
        dmxDescription(type, arg) ??
        (relay ? 'Реле · тип 6' : `${drivers[type] || 'Драйвер'} · ${type < 0 ? 'JSON' : type}`),
      flags: Array.isArray(item) ? itemFlags(item[3]) : [],
      events: [],
      position: { x: 0, y: 0 },
    })
    if (relay && (pin == null || pin === 0)) issues.push(`У реле ${key} нет корректного пина`)
  }
  dependencies(doc, vertices, wires)
  const ids = new Set(vertices.map((v) => v.id))
  const warnings: string[] = []
  for (const { target } of wires) {
    if (ids.has(target)) continue
    const key = target.slice(5)
    vertices.push({
      id: target,
      title: key,
      path: ['items', key],
      kind: 'missing',
      description: 'Нет такого item',
      events: [],
      position: { x: 0, y: 0 },
    })
    warnings.push(`Не найден канал «${key}»`)
    ids.add(target)
  }
  const occupied = new Map<number, Vertex>()
  for (const v of vertices) {
    v.annotation = annotations[v.id]?.trim()
    for (const pin of v.pins ?? (v.pin == null ? [] : [v.pin])) {
      const n = Math.abs(pin)
      const owner = occupied.get(n)
      if (owner) issues.push(`MPU ${n}: ${heading(owner)} и ${heading(v)}`)
      if (board?.reserved.includes(n) || n === hardware.cs) issues.push(`MPU ${n}: зарезервирован`)
      if (hardware.protected?.includes(n)) (v.signedPins ??= []).push(n)
      occupied.set(n, v)
    }
  }
  arrange(vertices, wires)
  return { doc, vertices, wires, issues, warnings, occupied }
}
export type Graph = ReturnType<typeof projectGraph>
