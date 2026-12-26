import test from 'node:test'
import assert from 'node:assert/strict'
import {
  changeInputPin,
  connect,
  editWire,
  moveAction,
  patch,
  projectGraph,
  removeWire,
} from '../src/logic.ts'

test('one click, two commands; preserve emit, extra values, order and unknown formatting', () => {
  const raw = '{"items":{"door":[6,25],"future":[99, 1.2300e-5]},"in":{"42":{"T":2,"emit":"x"}}}'
  const path = ['in', '42', 'click']
  let doc = connect(raw, path, 'door', 'TOGGLE')
  doc = connect(doc, path, 'future/set', 'ON')
  let graph = projectGraph(doc)
  assert.equal(graph.wires.length, 2)
  assert.equal(graph.wires[1].suffix, '/set')
  doc = moveAction(doc, graph.wires[1].path, -1)
  graph = projectGraph(doc)
  assert.equal(graph.wires[0].target, 'item:future')
  doc = removeWire(doc, graph.wires[0])
  doc = editWire(doc, projectGraph(doc).wires[0], 'door', 'OFF')
  doc = changeInputPin(doc, projectGraph(doc).vertices[0], 43)
  assert.deepEqual(JSON.parse(doc).in['43'], { T: 2, emit: 'x', click: [{ item: 'door', icmd: 'OFF' }] })
  assert.ok(doc.includes('[99, 1.2300e-5]'))
})

test('array inputs are addressed by position; a shared destination is not overwritten', () => {
  const raw =
    '{"items":{"meter":[0],"lamp":[6,25]},"in":[{"#":41,"item":"meter/set","scmd":"%0.01","rcmd":""},{"#":48,"emit":"x"}]}'
  const graph = projectGraph(raw)
  assert.equal(graph.wires.length, 1)
  assert.deepEqual(graph.wires[0].path, ['in', 0, 'scmd'])
  let doc = editWire(raw, graph.wires[0], 'meter/set', '%0.1')
  assert.equal(doc, raw.replace('%0.01', '%0.1'))
  doc = changeInputPin(doc, graph.vertices[0], 42)
  doc = editWire(doc, projectGraph(doc).wires[0], 'lamp', 'ON')
  assert.deepEqual(JSON.parse(doc).in, [
    { '#': 42, item: 'meter/set', scmd: { item: 'lamp', icmd: 'ON' }, rcmd: '' },
    { '#': 48, emit: 'x' },
  ])
  assert.equal(projectGraph(patch(doc, ['items', 'lamp', 1], -42)).issues.length, 1)
})

test('syntax errors, duplicate keys and broken references', () => {
  assert.throws(() => projectGraph('{\n"items":}'), /строка 2/)
  assert.throws(() => projectGraph('{"in":{},"in":[]}'), /Повторяется/)
  const doc = connect('{"in":{"42":{}}}', ['in', '42', 'click'], 'door', 'ON')
  assert.equal(projectGraph(doc).vertices.at(-1).kind, 'missing')
  assert.equal(projectGraph(patch(doc, ['items', 'door'], [6, 25])).issues.length, 0)
})
