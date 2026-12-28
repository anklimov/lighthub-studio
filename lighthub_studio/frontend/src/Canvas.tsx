import { useEffect, useMemo, useState, useRef } from 'react'
import {
  Background,
  BaseEdge,
  Controls,
  Handle,
  MarkerType,
  Panel,
  Position,
  ReactFlow,
  getBezierPath,
  useInternalNode,
  useNodesState,
  useUpdateNodeInternals,
  type Node,
  type EdgeProps,
  type NodeProps,
  type ReactFlowInstance,
} from '@xyflow/react'
import { Box, CircleAlert, Lightbulb, MousePointerClick, Thermometer, GitFork } from 'lucide-react'
import {
  heading,
  nodeHeight,
  pinName,
  type Board,
  type Graph,
  type Layout,
  type Point,
  type Vertex,
} from './logic'
import '@xyflow/react/dist/style.css'

type BlockNode = Node<{ v: Vertex; caption: string; outlet: boolean }, 'logic'>
const tones = {
  command: '#386bb9',
  measure: '#008672',
  group: '#7952ba',
  feedback: '#b66b08',
  branch: '#0185aa',
  output: '#2458bd',
  reference: '#607088',
}

function Block({ data: { v, caption, outlet } }: NodeProps<BlockNode>) {
  const update = useUpdateNodeInternals()
  useEffect(() => update(v.id), [v, update, outlet])
  const Icon =
    v.kind === 'sensor'
      ? Thermometer
      : v.kind === 'branch'
        ? GitFork
        : v.kind === 'input'
          ? MousePointerClick
          : v.kind === 'relay'
            ? Lightbulb
            : v.kind === 'missing'
              ? CircleAlert
              : Box
  return (
    <div className={`block ${v.kind}`}>
      <div className="block-heading">
        <span>
          <Icon />
        </span>
        <div>
          <strong title={heading(v)}>{heading(v)}</strong>
          {!!v.signedPins?.length && <small className="signed-pin">Требуется подпись</small>}
          <small>{caption}</small>
        </div>
      </div>
      {!!v.flags?.length && <small className="item-flags">{v.flags.join(' · ')}</small>}
      {!!v.can?.length && (
        <small className="emits" title={v.can.join('\n')}>
          CAN · {v.can.join(', ')}
        </small>
      )}
      {v.emits?.length ? (
        <small className="emits" title={v.emits.map((e) => e.value).join('\n')}>
          MQTT · {v.emits[0].value}
          {v.emits.length > 1 ? ` +${v.emits.length - 1}` : ''}
        </small>
      ) : null}
      {v.kind !== 'input' && v.kind !== 'sensor' && (
        <Handle
          type="target"
          position={Position.Left}
          isConnectable={v.kind === 'item' || v.kind === 'relay'}
        />
      )}
      {outlet && (
        <Handle
          type="source"
          id="__wire"
          style={{ top: 30 }}
          position={Position.Right}
          isConnectable={false}
        />
      )}
      {v.events.map((event) => (
        <div className="port" key={event}>
          {event}
          <Handle type="source" position={Position.Right} id={event} />
        </div>
      ))}
    </div>
  )
}
const nodeTypes = { logic: Block }

// Route return paths below both nodes, so a cascade does not obscure the panel or PID.
function ReturnPath(props: EdgeProps) {
  const a = useInternalNode(props.source),
    b = useInternalNode(props.target)
  const bottom = (n: typeof a) => (n ? n.internals.positionAbsolute.y + (n.measured.height || 0) : 0)
  const { sourceX: x, sourceY: y, targetX: u, targetY: v } = props
  const floor = Math.max(bottom(a), bottom(b), y, v) + 32
  const [path, labelX, labelY] =
    u > x
      ? getBezierPath(props)
      : [
          `M${x},${y} h14 q14,0 14,14 V${floor - 14} q0,14 -14,14 H${u - 14} q-14,0 -14,-14 V${v + 14} q0,-14 14,-14 H${u}`,
          (x + u) / 2,
          floor,
        ]
  return (
    <BaseEdge
      id={props.id}
      path={path}
      labelX={labelX}
      labelY={labelY}
      markerEnd={props.markerEnd}
      style={props.style}
      label={props.label}
      labelStyle={props.labelStyle}
      labelBgStyle={props.labelBgStyle}
      labelBgBorderRadius={6}
    />
  )
}
const edgeTypes = { feedback: ReturnPath }

function neighborhood(graph: Graph, id: string) {
  const incoming = new Set<string>(),
    outgoing = new Set<string>()
  for (const w of graph.wires) {
    if (w.target === id) incoming.add(w.source)
    if (w.source === id) outgoing.add(w.target)
  }
  const layout: Layout = {}
  for (const col of [-1, 0, 1]) {
    const list = graph.vertices.filter(
      (v) => (v.id === id ? 0 : incoming.has(v.id) ? -1 : outgoing.has(v.id) ? 1 : 2) === col,
    )
    let y = -list.reduce((sum, v) => sum + nodeHeight(v), 0) / 2
    for (const v of list) {
      layout[v.id] = { x: col * 380, y }
      y += nodeHeight(v)
    }
  }
  return layout
}

export default function Canvas({
  graph,
  layout,
  board,
  selected,
  focus,
  select,
  move,
  link,
  drop,
  locked,
}: {
  graph: Graph
  layout: Layout
  board?: Board
  selected?: string
  focus?: { id: string }
  select: (id?: string) => void
  move: (id: string, p: Point) => void
  link: (id: string, event: string, target: string) => void
  drop: (index: number, point: Point) => void
  locked: boolean
}) {
  const [flow, setFlow] = useState<ReactFlowInstance<BlockNode>>()
  const box = useRef<HTMLDivElement>(null)
  const [nodes, setNodes, onNodesChange] = useNodesState<BlockNode>([])
  const [local, setLocal] = useState(false)
  const byId = useMemo(() => new Map(graph.vertices.map((v) => [v.id, v])), [graph])
  const center = graph.wires.find((w) => w.id === selected)?.source || selected
  const compact = useMemo(
    () =>
      local && center && graph.vertices.some((v) => v.id === center) ? neighborhood(graph, center) : null,
    [graph, local, center],
  )
  const outlets = useMemo(
    () =>
      new Set(
        graph.wires.filter((w) => !byId.get(w.source)?.events.includes(w.event)).map((w) => w.source),
      ),
    [graph, byId],
  )
  useEffect(() => {
    setNodes(
      graph.vertices
        .filter((v) => !compact || compact[v.id])
        .map((v) => ({
          id: v.id,
          type: 'logic',
          position: compact?.[v.id] || layout[v.id] || v.position,
          selected: selected === v.id,
          data: {
            v,
            outlet: outlets.has(v.id),
            caption:
              v.kind === 'input' || v.pin === undefined || v.pins?.length === 0
                ? v.description
                : `${v.description} · ${pinName(board, v.pin)}`,
          },
        })),
    )
  }, [graph, layout, board, selected, setNodes, compact, outlets])
  useEffect(() => {
    if (!flow || !box.current) return
    const observer = new ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect
      if (!width || !height) return
      if (!compact) {
        flow.setViewport({ x: 0, y: 18, zoom: Math.min(1, width / 680) })
        return
      }
      // New neighbors may not be measured yet. Columns are centered vertically on y=0.
      const points = Object.values(compact)
      const left = Math.min(...points.map((p) => p.x))
      const right = Math.max(...points.map((p) => p.x)) + 205
      const top = Math.min(...points.map((p) => p.y))
      const zoom = Math.min(1, width / (right - left + 110), height / (80 - 2 * top))
      flow.setViewport({ x: (width - (left + right) * zoom) / 2, y: height / 2, zoom })
    })
    observer.observe(box.current)
    return () => observer.disconnect()
  }, [flow, compact])
  useEffect(() => {
    if (flow && focus && !compact) {
      const p = layout[focus.id] || graph.vertices.find((v) => v.id === focus.id)?.position
      if (p) flow.setCenter(p.x + 100, p.y + 70, { zoom: 1, duration: 260 })
    }
  }, [focus, flow])
  const edges = useMemo(
    () =>
      graph.wires
        .filter((w) => !compact || w.source === center || w.target === center)
        .map((w) => {
          const active = selected === w.id
          const near = active || w.source === selected || w.target === selected
          const broken = byId.get(w.target)?.kind === 'missing'
          const color = broken ? '#c83232' : tones[w.role]
          const source = byId.get(w.source)!
          return {
            id: w.id,
            type: w.role === 'feedback' ? 'feedback' : 'default',
            source: w.source,
            target: w.target,
            sourceHandle: source.events.includes(w.event) ? w.event : '__wire',
            label:
              !compact && !near && graph.wires.length > 40
                ? undefined
                : `${w.order !== undefined ? w.order + 1 + ' · ' : ''}${w.command}${w.reverse ? ' ↔ ' + w.reverse : ''}${w.suffix ? ' ' + w.suffix : ''}`,
            markerEnd: { type: MarkerType.ArrowClosed, color },
            style: {
              stroke: color,
              strokeWidth: near ? 3 : 1.7,
              opacity: !near && selected && !compact ? 0.12 : 1,
              strokeDasharray: w.role === 'feedback' ? '6 4' : undefined,
            },
            labelStyle: { fill: active ? 'white' : color, fontSize: 12, fontWeight: 700 },
            labelBgStyle: { fill: active ? color : 'white', stroke: color },
            labelBgBorderRadius: 6,
            interactionWidth: 24,
            zIndex: active ? 5 : near ? 3 : 0,
          }
        }),
    [graph, selected, compact, center, byId],
  )
  return (
    <div ref={box} className={'logic-flow' + (locked ? ' frozen' : '')}>
      <ReactFlow<BlockNode>
        onDragOver={(e) => {
          if (!locked && !compact && e.dataTransfer.types.includes('application/lighthub-pin')) {
            e.preventDefault()
            e.dataTransfer.dropEffect = 'copy'
          }
        }}
        onDrop={(e) => {
          e.preventDefault()
          const index = e.dataTransfer.getData('application/lighthub-pin')
          if (!locked && !compact && flow && index)
            drop(Number(index), flow.screenToFlowPosition({ x: e.clientX, y: e.clientY }))
        }}
        nodes={nodes}
        edges={edges}
        onNodesChange={onNodesChange}
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        elevateEdgesOnSelect={false}
        onInit={setFlow}
        onNodeDragStop={(_, n) => move(n.id, n.position)}
        onNodeClick={(_, n) => select(n.id)}
        onEdgeClick={(_, e) => select(e.id)}
        onPaneClick={() => {
          setLocal(false)
          select()
        }}
        onConnect={(c) => {
          if (c.sourceHandle) link(c.source, c.sourceHandle, c.target)
        }}
        deleteKeyCode={null}
        multiSelectionKeyCode={null}
        minZoom={0.1}
        maxZoom={2.2}
        defaultViewport={{ x: 0, y: 20, zoom: 0.87 }}
        nodesDraggable={!locked && !compact}
        nodesConnectable={!locked}
        edgesReconnectable={false}
        snapToGrid
        snapGrid={[10, 10]}
      >
        <Background gap={18} size={1.2} color="#c5d3e4" />
        <Controls showInteractive={false} />
        {(center || local) && (
          <Panel position="top-right">
            <button className="secondary" onClick={() => setLocal(!local)}>
              {compact ? 'Вся схема' : 'Только связи узла'}
            </button>
          </Panel>
        )}
      </ReactFlow>
      {!graph.vertices.length && (
        <div className="canvas-help">Добавьте вход и канал или перетащите контакты из панели «Плата».</div>
      )}
    </div>
  )
}
