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
  kind: 'input' | 'relay' | 'item' | 'missing'
  pin?: number
  pins?: number[]
  description: string
  events: string[]
  position: Point
}
export type Wire = {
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
  extra: boolean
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
export function pinName(board: Board | undefined, pin: number) {
  const p = board?.pins.find((row) => row[1] === Math.abs(pin))
  return p ? `${p[0]} · ${p[3]}${p[4] != null ? ':' + p[4] : ''} · ${pin}` : `MPU ${pin}`
}
export const isObject = (v: unknown): v is Obj => v !== null && typeof v === 'object' && !Array.isArray(v)
export const at = (doc: unknown, path: Path): unknown =>
  path.reduce<unknown>((a, k) => (a != null ? (a as Obj)[k] : undefined), doc)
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
  const { path } = wire
  const was = wire.target.slice(5) + wire.suffix
  if (wire.stringAction) {
    return patch(text, path, target === was ? command : { item: target, icmd: command })
  }
  const changed = target === was ? text : patch(text, [...path, 'item'], target)
  return patch(changed, [...path, 'icmd'], command)
}
export function removeWire(text: string, wire: Wire) {
  const { path } = wire
  if (wire.extra) throw Error('Действие содержит дополнительные поля. Измените его в JSON.')
  if (typeof path.at(-1) === 'number') {
    const parent = path.slice(0, -1)
    if ((at(JSON.parse(text), parent) as unknown[]).length === 1)
      return patch(text, parent, wire.inherited ? '' : undefined)
  }
  // An empty string explicitly suppresses the default item action.
  return patch(text, path, wire.inherited && wire.order === undefined ? '' : undefined)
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
export function projectGraph(text: string, board?: Board, hardware: Hardware = {}) {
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
  const doc = JSON.parse(text)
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
  const targetRows = new Map<string, number>()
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
    '+-',
    'temp',
    'hum',
  ]
  const duplicates = new Map<string, number>()
  let y = 30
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
    const events = isObject(input)
      ? eventKeys.filter(
          (e, i) =>
            i < 4 ||
            e in data ||
            (type === 32 && e === '+-') ||
            ([4, 6].includes(type) && ['temp', 'hum'].includes(e)),
        )
      : []
    const title = pin == null ? `Вход ${key}` : `Вход ${pin}`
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
      description: `${inputTypes[type] || 'Вход'} · T=${type}${data.emit ? ' · emit' : ''}`,
      events,
      position: { x: 36, y },
    })
    for (const event of events) {
      const value = data[event]
      const actions = Array.isArray(value) ? value : [value]
      actions.forEach((action, i) => {
        const obj = isObject(action) ? action : {}
        const item = obj.item ?? data.item
        const cmd = typeof action === 'string' ? action : obj.icmd
        if (typeof item !== 'string' || typeof cmd !== 'string' || !cmd) return
        const key = item.split('/')[0]
        const target = 'item:' + key
        if (!targetRows.has(target)) targetRows.set(target, y + 20)
        const actionPath = [...path, event, ...(Array.isArray(value) ? [i] : [])]
        wires.push({
          id: `wire:${id}:${event}:${i}`,
          source: id,
          target,
          event,
          path: actionPath,
          command: cmd,
          suffix: item.slice(key.length),
          stringAction: typeof action === 'string',
          inherited: !('item' in obj),
          order: Array.isArray(value) ? i : undefined,
          extra: Object.keys(obj).some((k) => !['item', 'icmd'].includes(k)),
        })
      })
    }
    y += 116 + events.length * 29
  }
  const names = [...new Set([...targetRows.keys(), ...Object.keys(items).map((k) => 'item:' + k)])]
  let previous = -110,
    free = 0
  for (const id of names) {
    const key = id.slice(5),
      item = items[key]
    const type = driver(item)
    const relay = type === 6
    const missing = !Object.hasOwn(items, key)
    const arg = Array.isArray(item) ? item[1] : undefined
    const pins = [3, 6, 16].includes(type)
      ? (Array.isArray(arg) ? arg.slice(0, type === 3 ? arg.length : 1) : [arg]).filter(Number.isInteger)
      : []
    const pin = pins[0]
    const row = targetRows.get(id)
    if (row != null) previous = Math.max(row, previous + 130)
    const position =
      row != null
        ? { x: 430, y: previous }
        : {
            x:
              (targetRows.size ? 685 : vertices.some((v) => v.kind === 'input') ? 410 : 36) +
              (free % 3) * 250,
            y: 30 + Math.floor(free++ / 3) * 130,
          }
    vertices.push({
      id,
      title: key,
      path: ['items', key],
      kind: missing ? 'missing' : relay ? 'relay' : 'item',
      pin,
      pins,
      description: missing
        ? 'Нет такого item'
        : relay
          ? 'Реле · тип 6'
          : `${drivers[type] || 'Драйвер'} · ${type < 0 ? 'JSON' : type}`,
      events: [],
      position,
    })
    if (missing) issues.push(`Не найден канал «${key}»`)
    if (relay && (pin == null || pin === 0)) issues.push(`У реле ${key} нет корректного пина`)
  }
  const occupied = new Map<number, string>()
  for (const v of vertices) {
    for (const pin of v.pins ?? (v.pin == null ? [] : [v.pin])) {
      const n = Math.abs(pin)
      if (occupied.has(n)) issues.push(`MPU ${n}: ${occupied.get(n)} и ${v.title}`)
      if (board?.reserved.includes(n) || hardware.protected?.includes(n) || n === hardware.cs)
        issues.push(`MPU ${n}: зарезервирован`)
      occupied.set(n, v.title)
    }
  }
  return { doc, vertices, wires, issues, occupied }
}
export type Graph = ReturnType<typeof projectGraph>
