import type { CanNode, Channel } from './api'

// Generate only remote panel bindings. No pin, credential, action or UI belongs here.
export function panelPackage(node: CanNode, owner: string, channels: Channel[]) {
  if (
    !node.active || !node.confirmed || node.owner !== owner || node.waiting || node.problems.length ||
    node.state !== 'fresh' || node.profile.mode !== 'app' ||
    !node.id || !Number.isInteger(node.id) || node.id < 1 || node.id > 255 ||
    !/^([a-f0-9]{2}:){5}[a-f0-9]{2}$/i.test(node.mac)
  ) return ''
  const groups = new Map<string, string[]>()
  const used = new Set<number>()
  for (const c of [...channels].sort((a, b) => (a.can_item_id ?? 0) - (b.can_item_id ?? 0))) {
    if (c.node?.mac !== node.mac || c.node.addr !== node.id || c.node.name !== node.name) return ''
    const item = c.can_item_id
    if (!item || !Number.isInteger(item) || item < 1 || item > 1023) continue
    if (used.has(item)) return ''
    used.add(item)
    const platform = c.type === 6 ? 'switch' : c.type === 2 ? 'light' : c.type === 20 ? 'sensor' : ''
    if (!platform) continue
    const lines = [
      '  - platform: lighthub',
      `    id: lh_${node.id}_${item}`,
      '    internal: true',
      '    lighthub_id: lh_bus',
      `    controller_id: ${node.id}`,
      `    item_id: ${item}`,
    ]
    if (platform !== 'sensor') lines.push('    require_fresh_status: true')
    if (platform === 'light') lines.push('    restore_mode: ALWAYS_OFF', '    default_transition_length: 0s')
    if (!groups.has(platform)) groups.set(platform, [])
    groups.get(platform)!.push(...lines)
  }
  if (!groups.size) return ''
  const yaml = [
    '# Remote panel, existing lighthub id: lh_bus',
    'lighthub:',
    '  devices:',
    `    - controller_id: ${node.id}`,
    `      mac: "${node.mac}"`,
  ]
  for (const [platform, lines] of groups) yaml.push('', `${platform}:`, ...lines)
  return yaml.join('\n') + '\n'
}
