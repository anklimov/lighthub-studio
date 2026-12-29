export type Candidate = { mac: string; name: string; ip: string; port: number }
export type Relay = { key: string; pin: number; command: string; state: string; availability: string }
export type Snapshot = {
  id: string
  created: string
  fw: string
  mpu: string
  stored: string
  active: number
  etag: string | null
  saved_etag: string | null
  items: number
  inputs: number
  different: number | null
  flash_crc32?: string
  ram_crc32?: string
  before?: string
  target?: string
  flash_size: number
  ram_size: number
  source?: 'ram' | 'flash' | null
  relays: Relay[]
}
export type Channel = Omit<Relay, 'pin'> & {
  pin: number | null
  type: number
  template: string
  emits: string[]
  item?: string
  can_item_id?: number
  node?: { mac: string; name: string; addr: number }
}
export type Device = Candidate & {
  id: string
  snapshot: Snapshot
  remembered: number
  channels: Channel[]
  pending: boolean
  types: Record<string, number>
  log?: { serial: number; udp: number; ready?: number; paused?: number }
  network?: { ip: string; gw: string; mask: string; dns: string; dhcp_fallback: number }
  syslog_port?: number
  health?: { state: 'online' | 'factory' | 'offline' | 'error'; detail: string; site?: boolean }
  telemetry?: {
    state:
      | 'mismatch'
      | 'offline'
      | 'online'
      | 'retained'
      | 'stale'
      | 'busy'
      | 'waiting'
      | 'broker_offline'
      | 'ambiguous'
    changed?: boolean
    uptime?: number
    freeheap?: number
  }
  portal: { server: string; uri: string; get: number; save: number }
}
export type Publication = {
  id: string
  settings?: {
    template: string
    subpath: string
    state_topic: string
    node?: { mac: string; name: string; addr: number }
  }
  state_topic?: string
  entity?: string
  device: string
  key: string
  action: string
  topic: string
  value: string | null
  availability: string | null
  name: string
}
export type Context = {
  can: CanView
  site_configured: boolean
  backups: Record<string, boolean>
  portal: string
  templates: Record<string, string>
  dev: boolean
  interfaces: string[]
  mqtt: 'missing' | 'online' | 'offline'
  publications: Publication[]
  sync_failed: boolean
}
export type CanMaster = {
  name: string
  addr: number | null
  bus: string
  events: boolean
  node: boolean
  ota: boolean
  command: boolean
  etag: string | null
  used: number[]
  problems: string[]
}
export type CanNode = {
  mac: string
  bus: string
  name: string
  id: number | null
  scheme: string | null
  owner: string | null
  candidate: boolean
  active: boolean
  job?: CanJob
  choices: string[]
  sources: { device: string; age: number; known: boolean | null }[]
  problems: string[]
  state: 'unknown' | 'fresh' | 'stale'
  age: number | null
  uptime: number | null
  freeheap: number | null
  waiting: boolean
  confirmed: boolean
  profile: { target?: number; mode?: 'app' | 'boot' | 'recovery'; ota_capable?: boolean; age?: number }
}
export type CanKeyStatus = { present: boolean; valid: boolean; fingerprint: string | null }
export type CanKeysInfo = {
  ready: boolean
  firmware: CanKeyStatus
  operator: CanKeyStatus
  error: string | null
}
export type CanImage = { fw: string; length: number; image_id: string }
export type CanJob = CanImage & {
  job: string
  running: boolean
  cancelling: boolean
  stage: string
  verified_bytes: number
  fresh: boolean
  message: string
}
export type CanInfo = {
  mode: 'app' | 'boot' | 'recovery'
  reason: string | null
  fw: string | null
  image_id: string | null
  confirmed: boolean
  boot: number
  layout: number
  max: number
}
export type CanView = { masters: Record<string, CanMaster>; nodes: CanNode[] }
export type CanPlan = {
  mac: string
  device: string
  id: number
  name: string
  bus: string
  etag: string
  revision: number
  project: string
}
export const checkDevice = (id: string) => api<Device>(`devices/${id}/check`, {})

export async function api<T>(path: string, data?: object, method = data ? 'POST' : 'GET'): Promise<T> {
  const res = await fetch(`./api/v1/${path}`, {
    method,
    headers: { 'X-LightHub-Studio': '1', 'Content-Type': 'application/json' },
    body: data ? JSON.stringify(data) : undefined,
  })
  if (!res.headers.get('content-type')?.includes('application/json'))
    throw new Error('Сеанс прерван. Откройте Studio заново.')
  const value = await res.json()
  // Only the pre-write validation response permits a confirmed resubmission.
  if (res.status === 428 && Array.isArray(value.missing) && data && !('confirmed' in data)) {
    if (
      !window.confirm(
        `${value.detail}\n\n${'approve' in data ? 'Утвердить эталон' : 'Записать в контроллер'} с отсутствующими каналами?`,
      )
    )
      throw Error('Операция отменена.')
    return api<T>(path, { ...data, confirmed: value.missing }, method)
  }
  if (!res.ok) throw new Error(value.detail || 'Не удалось выполнить операцию.')
  return value
}

export const address = (c: Candidate) => c.ip + (c.port === 80 ? '' : `:${c.port}`)
export const mac = (c: Candidate) => c.mac.match(/../g)?.join(':')
export const date = (s: string) =>
  new Date(s).toLocaleString('ru-RU', { dateStyle: 'short', timeStyle: 'medium' })

export async function encodeFile(file: File) {
  const bytes = new Uint8Array(await file.arrayBuffer())
  let raw = ''
  for (let i = 0; i < bytes.length; i += 8192) raw += String.fromCharCode(...bytes.subarray(i, i + 8192))
  return btoa(raw)
}
