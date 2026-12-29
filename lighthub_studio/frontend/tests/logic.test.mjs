import test from 'node:test'
import assert from 'node:assert/strict'
import {
  applyDefaults,
  attachCan,
  canControllers,
  contactRole,
  controllerData,
  raw,
  replaceRaw,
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

test('stage CAN addition in the current draft without reserializing the master or siblings', () => {
  const plan = { mac: '02:00:00:00:00:AA', id: 21, name: 'room' }
  for (const s of [
    '{"can":{"addr":1},"edit":2.300e-1}',
    '{"can":{"addr":1,"conf":{"02:00:00:00:00:BB":{"can":{"addr":22}}}},"edit":2.300e-1}',
  ]) {
    const updated = attachCan(s, plan)
    assert.ok(updated.includes('2.300e-1'))
    const d = JSON.parse(updated)
    assert.deepEqual(d.can.conf[plan.mac], { can: { addr: 21, name: 'room' } })
    delete d.can.conf[plan.mac]
    if (!Object.keys(d.can.conf).length) delete d.can.conf
    assert.deepEqual(d, JSON.parse(s))
    assert.throws(() => attachCan(updated, plan))
    assert.throws(() => attachCan(s, { ...plan, id: 1 }))
    assert.throws(() => attachCan(updated, { ...plan, mac: '02:00:00:00:00:CC' }))
  }
})

test('water drivers own signed GPIOs but not times, zone counts or other state', () => {
  const items = {
    mist: [
      ['HUM', 12],
      [[0, -23, 54, 10, 4, 50, 5, 20, -42], { a: { pin: 24, N: 4 }, b: { pin: -25 } }],
    ],
    yard: [
      23,
      {
        '': { vIn: 3, rPump: 8, rDren: 9, wMin: -43, wMax: -44, fbDren: 45, fbPump: 46, wCtr: 47 },
        zone: { pin: -7, set: 5 },
        other: 10,
      },
    ],
    spare: [3, [4, 5, 10, 20, 50]],
  }
  const g = projectGraph(JSON.stringify({ items }), undefined, { cs: 45 })
  for (const pin of [22, 23, 54, 42, 24, 25]) assert.equal(g.occupied.get(pin).id, 'item:mist')
  for (const pin of [3, 8, 9, 43, 44, 45, 46, 47, 7]) assert.equal(g.occupied.get(pin).id, 'item:yard')
  assert.deepEqual(g.issues, ['MPU 45: зарезервирован'])
  const due = projectGraph('{"items":{"mist":[21,[[79,23,54]]],"yard":[23,{"":{"wCtr":79}}]}}', undefined, {
    mpu: 'due',
  })
  assert.equal(due.occupied.get(22).id, 'item:mist')
  assert.ok(!due.occupied.has(79))
  items.yard = ['SPRINKLR', ['yard', { rPump: 9, a: { pin: 22 } }]]
  assert.match(projectGraph(JSON.stringify({ items })).issues[0], /MPU 22/)
})

test('fixed output and opto contacts override manual direction, universal pins follow it', () => {
  assert.equal(contactRole('power', 'input'), 'relay')
  assert.equal(contactRole('power_pwm', 'input'), 'pwm')
  assert.equal(contactRole('opto_pair', 'relay'), 'input')
  assert.equal(contactRole('opto_common', 'pwm'), 'input')
  assert.equal(contactRole('io_pwm', 'input'), 'input')
  assert.equal(contactRole('analog', 'relay'), 'relay')
})

test('DMX type follows firmware address count, not MPU numbering', () => {
  const g = projectGraph(
    '{"items":{"a":[0,32],"b":[1,34],"c":[2,41],"d":[17,45],"e":[["DMX",4],[10,8,9]]}}',
  )
  assert.deepEqual(
    g.vertices.map((v) => v.description),
    [
      'DMX Диммер · старт 32',
      'DMX RGBW · старт 34',
      'DMX RGB · старт 41',
      'DMX RGBWW · старт 45',
      'DMX RGB · старт 10',
    ],
  )
  assert.equal(g.occupied.size, 0)
})

test('CAN view edits preserve parent literals, initial state flags, and sibling annotations', () => {
  const original =
    '{"n":1.230e+4,"can":{"conf":{"xx:yy":{"can":{"addr":7},"items":{"led":[6,22]}},"other":{"items":{"led":[6,22]}}}}}'
  const key = canControllers(JSON.parse(original))[0].key
  const path = ['can', 'conf', key]
  const data = new FormData()
  data.set('initialCommand', '')
  data.set('preset', '')
  const child = raw(original, path)
  const led = ['items', 'led']
  assert.equal(applyDefaults(child, led, data), child)
  data.set('canItem', '11')
  data.set('lock', '3')
  const updated = applyDefaults(child, led, data)
  assert.deepEqual(JSON.parse(updated).items.led, [[6, 11], 22, null, 1538])
  const result = replaceRaw(original, path, updated)
  assert.equal(result, original.replace('[6,22]', '[[6,11],22,null,1538]'))
  const v = projectGraph(updated).vertices[0]
  assert.deepEqual(v.flags, ['FREEZE'])
  assert.deepEqual(v.can, ['7:11'])
  const all = controllerData({ 'item:led': 'master' }, key).merge({ 'item:led': 'local' })
  assert.deepEqual(controllerData(all, '').local, { 'item:led': 'master' })
  assert.deepEqual(controllerData(all, key).local, { 'item:led': 'local' })
  assert.deepEqual(controllerData(all, 'other').local, {})
})

test('changing defaults preserves unrecognized bits, later slots and raw numeric values', () => {
  const s = '{"items":{"x":[["PWM",8],[3,4,5],2.20,4098,{"q":1e-2},123]}}'
  const d = new FormData()
  d.set('initialCommand', '1')
  d.set('lock', '2')
  d.set('disabledFlag', 'on')
  d.set('preset', '[0,1.00,2]')
  const next = applyDefaults(s, ['items', 'x'], d)
  assert.equal(next, s.replace('2.20,4098', '[0,1.00,2],5377'))
  assert.deepEqual(projectGraph(next).vertices[0].flags, ['DISABLE', 'LOCKED_SET'])
  d.delete('disabledFlag')
  d.set('lock', '1')
  d.set('preset', '')
  assert.equal(applyDefaults(next, ['items', 'x'], d), s.replace('2.20,4098', 'null,4609'))
})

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
