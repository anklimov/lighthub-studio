import test from 'node:test'
import assert from 'node:assert/strict'
import {
  changeInputPin,
  boardOf,
  heading,
  nodeLabel,
  remapNode,
  connect,
  connectPort,
  editWire,
  moveAction,
  patch,
  projectGraph,
  removeWire,
  removeMissing,
  emitRoute,
  setIntervalMap,
} from '../src/logic.ts'
import { readFileSync } from 'node:fs'

test('board pin labels, signed pins and node annotations stay separate from command addressing', () => {
  const board = boardOf(
    JSON.parse(readFileSync(new URL('../../lighthub_core/boards.json', import.meta.url))),
    'lh22',
  )
  const raw =
    '{"in":[{"#":55,"T":2,"act":[{"click":{"item":"AC","icmd":"ON"}}]},{"#":54,"T":128}],"items":{"AC":[6,-24]}}'
  const notes = { 'in:55:0': 'Выкл. Гостиная', 'in:55:0:act:0': 'Левая', 'item:AC': 'Зал' }
  const g = projectGraph(raw, board, { protected: [24, 55] }, notes)
  assert.deepEqual(g.issues, [])
  assert.equal(heading(g.vertices[0]), 'A1 (55) Выкл. Гостиная')
  assert.equal(g.vertices[2].title, 'Вход 54')
  assert.match(nodeLabel(g.vertices[3], board), /AC Зал · POUT2 \(-24\).*подпись/)
  assert.equal(g.wires.at(-1).target, 'item:AC')
  assert.equal(remapNode(notes, 'in:55:0', 'in:56:0')['in:56:0:act:0'], 'Левая')
  assert.deepEqual(
    remapNode({ 'in:55:0:act:0': 'Левая', 'in:55:0:act:1': 'Правая' }, 'in:55:0:act:0', undefined, true),
    { 'in:55:0:act:0': 'Правая' },
  )
  assert.ok(projectGraph(raw.replace('-24', '53'), board).issues.length)
  assert.ok(projectGraph(raw.replace('-24', '-55'), board).issues.length)
})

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

test('delete missing target once or everywhere, preserving inherited outputs, nested fields and ordered arrays', () => {
  const raw = `{"can":{"addr":14},"items":{"ok":[[6,91],22],"g":[7,["bad","ok","bad"]]},
    "in":[{"#":54,"item":"bad","emit":"leak","scmd":"OFF","rcmd":"ON"},
    {"#":55,"act":[{"click":{"item":"bad/cmd","icmd":"ON","can":[11,12,"cmd"],"map":[1.2300,3]},
    "dclick":[{"item":"ok","icmd":"OFF"},{"item":"bad/cmd","icmd":"OFF"},{"item":"bad/cmd","icmd":"FREEZE 60000"}]}]}],
    "ow":{"probe":{"item":"bad/val","emit":"temperature"}}}`
  const g = projectGraph(raw)
  assert.deepEqual(g.issues, [])
  assert.equal(g.warnings.length, 1)
  assert.equal(g.wires.filter((w) => w.target === 'item:bad').length, 8)
  assert.deepEqual(g.vertices.find((v) => v.title === 'ok').can, ['14:91'])
  assert.deepEqual(g.vertices.find((v) => v.kind === 'branch').can, ['→ 11:12:cmd'])
  for (const w of g.wires.filter((w) => w.target === 'item:bad')) {
    const changed = projectGraph(removeWire(raw, w))
    assert.equal(changed.wires.filter((w) => w.target === 'item:bad').length, 7)
  }
  const result = removeMissing(raw, 'item:bad')
  assert.ok(result.includes('1.2300'))
  const updated = projectGraph(result)
  assert.deepEqual(updated.warnings, [])
  assert.deepEqual(updated.doc.items.g[1], ['ok'])
  assert.deepEqual(updated.doc.ow.probe, { emit: 'temperature' })
  assert.deepEqual(updated.doc.in[1].act[0].dclick, [{ item: 'ok', icmd: 'OFF' }])
  assert.equal(updated.doc.in[0].emit, 'leak')
  assert.equal(updated.doc.in[0].item, undefined)
  assert.deepEqual(updated.doc.in[1].act[0].click.can, [11, 12, 'cmd'])
  assert.throws(() => removeMissing(raw, 'item:ok'))
})

test('emit with slash bypasses out, aliases expand and a bare name uses the configured prefix', () => {
  const doc = { topics: { root: 'lab', out: 'out', room: 'other/device/' } }
  assert.equal(emitRoute(doc, 'temp2').topic, 'lab/out/temp2')
  assert.equal(emitRoute(doc, 'th/2temp').topic, 'th/2temp')
  assert.equal(emitRoute(doc, 'th/2temp').suggested, 'lab/out/th/2temp')
  assert.equal(emitRoute(doc, 'lab/out/th/2temp').suggested, undefined)
  assert.equal(emitRoute(doc, '${room}t').topic, 'other/device/t')
})

test('multi-pin encoder, typed PWM and DMX aliases share the full document', () => {
  const raw =
    '{"topics":{"root":"lab"},"items":{"dimmer":["DMX",4],"strip":[[3,123],[9,10]],"slow":["RELAYPWM",[23,60]]},"in":[{"#":[42,4,5,2],"T":32,"+-":{"item":"dimmer","icmd":"%+1","irev":"%-1"}},{"#":9,"T":128}]}'
  const g = projectGraph(raw)
  assert.equal(g.issues.length, 0)
  assert.deepEqual([...g.occupied.keys()], [42, 4, 5, 9, 10, 23])
  assert.equal(g.wires[0].event, '+-')
  const updated = changeInputPin(raw, g.vertices[0], 43)
  assert.equal(updated, raw.replace('[42,', '[43,'))
  assert.equal(projectGraph(patch(updated, ['topics', 'root'], 'new')).doc.topics.root, 'new')
  assert.equal(projectGraph(patch(updated, ['items', 'strip', 1], [4, 10])).issues.length, 1)
})

test('one ADC pin, two independent Effapel keys with inclusive intervals and repeat events', () => {
  let text = '{"items":{"room":[7,["lamp"]],"lamp":[6,22]},"in":[{"#":56,"T":2}]}'
  text = setIntervalMap(text, ['in', 0, 'act', 0], 128, 640)
  assert.throws(() => setIntervalMap(text, ['in', 0, 'act', 1], 640, 1024), /пересекаются/)
  text = setIntervalMap(text, ['in', 0, 'act', 1], 641, 1024)
  let g = projectGraph(text)
  const keys = g.vertices.filter((v) => v.kind === 'branch')
  assert.equal(keys.length, 2)
  assert.deepEqual([...g.occupied.keys()], [56, 22])
  text = connectPort(text, keys[0], 'click', 'room', 'ON')
  text = connectPort(text, keys[1], 'rpcmd3', 'lamp/ON/set', '%-2')
  g = projectGraph(text)
  assert.equal(g.wires.length, 5)
  assert.deepEqual(
    g.wires.filter((w) => w.role === 'branch').map((w) => w.command),
    ['128…640', '641…1024'],
  )
  const w = g.wires.find((w) => w.event === 'rpcmd3')
  assert.equal(w.source, keys[1].id)
  assert.equal(w.suffix, '/ON/set')
  text = editWire(text, w, 'lamp/ON/set', '%-5')
  assert.equal(JSON.parse(text).in[0].act[1].rpcmd3.icmd, '%-5')
  assert.equal(JSON.parse(text).in[0].act[0].click.icmd, 'ON')
})

test('1-Wire fan-out, Modbus setpoint, thermostat pin, PID output and reverse cascade', () => {
  const text = `{"ow":{"28AA":[{"emit":"room","item":"pid"},{"item":"panel/temp"}]},
    "items":{"panel":[14,[1,"therm",{"settemp":[{"item":"pid/set"},{"item":"therm/set"}]}]],
    "pid":[[13,423],[[1.2300,0,20],{"item":"heat/set"},{"item":"panel/settemp"}]],
    "therm":[5,[25,45]],"heat":[16,[-31,1800]]}}`
  const g = projectGraph(text)
  assert.deepEqual([...g.occupied.keys()], [25, 31])
  assert.deepEqual(
    g.wires.map((w) => [w.source, w.target + w.suffix, w.role]),
    [
      ['ow:28AA', 'item:pid', 'measure'],
      ['ow:28AA', 'item:panel/temp', 'measure'],
      ['item:panel', 'item:pid/set', 'measure'],
      ['item:panel', 'item:therm/set', 'measure'],
      ['item:pid', 'item:heat/set', 'output'],
      ['item:pid', 'item:panel/settemp', 'feedback'],
    ],
  )
  assert.equal(
    editWire(text, g.wires[0], 'therm/val', ''),
    text.replace('"item":"pid"', '"item":"therm/val"'),
  )
  const expanded = connectPort(
    text,
    g.vertices.find((v) => v.id === 'item:pid'),
    'Выход PID',
    'therm',
    '',
  )
  assert.ok(expanded.includes('1.2300'))
  assert.deepEqual(JSON.parse(expanded).items.pid[1][1], [{ item: 'heat/set' }, { item: 'therm/set' }])
})

test('analog transformation, nested commands, group membership and emit are distinct', () => {
  const text =
    '{"items":{"g":[[7,90],["x",{"can":[1,2]}]],"x":[6,22]},"in":{"55":{"T":66,"map":[0,1024,0,100],"act":{"item":"x/set","emit":"x"}},"42":{"item":"g"},"43":{"click":{"act":[{"item":"g","icmd":"ON"}]}}}}'
  const g = projectGraph(text)
  assert.equal(g.vertices.length, 5)
  assert.equal(g.wires.length, 4)
  assert.equal(g.wires.find((w) => w.source === 'in:55:0').role, 'measure')
  assert.equal(g.wires.find((w) => w.source === 'in:42:0').target, 'item:g')
  assert.deepEqual(g.wires.find((w) => w.source === 'in:43:0').path, ['in', '43', 'click', 'act', 0])
  const removed = removeWire(
    text,
    g.wires.find((w) => w.role === 'group'),
  )
  assert.deepEqual(JSON.parse(removed).items.g[1], [{ can: [1, 2] }])
})
