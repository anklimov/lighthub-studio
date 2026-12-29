import test from 'node:test'
import assert from 'node:assert/strict'
import { panelPackage } from '../src/esphome.ts'

const node = {
  id: 30, name: 'esp-s3', mac: '14:C1:9F:CF:A5:B4', owner: 'ac',
  active: true, confirmed: true, problems: [], profile: { mode: 'app' }, state: 'fresh',
}
const channels = [2, 20, 6, 14].map((type, i) => ({
  node: { mac: node.mac, addr: node.id, name: node.name }, type, can_item_id: i + 1,
}))

test('panel bindings have stable IDs, explicit wire addresses and no HA duplicates', () => {
  const yaml = panelPackage(node, 'ac', channels)
  assert.equal(panelPackage(node, 'ac', channels.toReversed()), yaml)
  assert.match(yaml, /light:\n  - platform: lighthub\n    id: lh_30_1/)
  assert.match(yaml, /sensor:\n  - platform: lighthub\n    id: lh_30_2/)
  assert.match(yaml, /switch:\n  - platform: lighthub\n    id: lh_30_3/)
  assert.equal(yaml.match(/internal: true/g).length, 3)
  assert.equal(yaml.match(/require_fresh_status: true/g).length, 2)
  assert.doesNotMatch(yaml, /lh_30_4|pin:|api:|wifi:|password:/)
})

test('panel export rejects unresolved owners, stale state, maintenance and conflicting descriptors', () => {
  for (const edit of [
    { owner: 'other' }, { state: 'stale' }, { active: false }, { id: 13 }, { waiting: true },
    { problems: ['conflict'] }, { profile: { mode: 'boot' } }, { confirmed: false },
  ]) assert.equal(panelPackage({ ...node, ...edit }, 'ac', channels), '')
  assert.equal(panelPackage(node, 'ac', [...channels, channels[0]]), '')
  assert.equal(panelPackage(node, 'ac', [{ ...channels[0], can_item_id: null }]), '')
})
