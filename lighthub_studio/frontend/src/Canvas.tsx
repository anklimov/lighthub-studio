import { useEffect, useMemo, useState, useRef } from 'react'
import {
  Background,
  Controls,
  Handle,
  MarkerType,
  Position,
  ReactFlow,
  useNodesState,
  type Node,
  type NodeProps,
  type ReactFlowInstance,
} from '@xyflow/react'
import { Box, CircleAlert, Lightbulb, MousePointerClick } from 'lucide-react'
import { pinName, type Board, type Graph, type Layout, type Point, type Vertex } from './logic'
import '@xyflow/react/dist/style.css'

type BlockNode = Node<{ v: Vertex; caption: string }, 'logic'>

function Block({ data: { v, caption } }: NodeProps<BlockNode>) {
  const Icon =
    v.kind === 'input'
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
          <strong>{v.title}</strong>
          <small>{caption}</small>
        </div>
      </div>
      {v.kind !== 'input' && (
        <Handle type="target" position={Position.Left} isConnectable={v.kind !== 'missing'} />
      )}
      {v.kind === 'input' &&
        v.events.map((event) => (
          <div className="port" key={event}>
            {event}
            <Handle type="source" position={Position.Right} id={event} />
          </div>
        ))}
    </div>
  )
}
const nodeTypes = { logic: Block }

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
  useEffect(() => {
    setNodes(
      graph.vertices.map((v) => ({
        id: v.id,
        type: 'logic',
        position: layout[v.id] || v.position,
        selected: selected === v.id,
        data: {
          v,
          caption:
            v.pin === undefined || v.pins?.length === 0
              ? v.description
              : `${v.description} · ${pinName(board, v.pin)}`,
        },
      })),
    )
  }, [graph, layout, board, selected, setNodes])
  useEffect(() => {
    if (!flow || !box.current) return
    const observer = new ResizeObserver(([entry]) => {
      const { width } = entry.contentRect
      if (width > 0) flow.setViewport({ x: 0, y: 18, zoom: Math.min(1, width / 680) })
    })
    observer.observe(box.current)
    return () => observer.disconnect()
  }, [flow])
  useEffect(() => {
    if (flow && focus) {
      const p = layout[focus.id] || graph.vertices.find((v) => v.id === focus.id)?.position
      if (p) flow.setCenter(p.x + 100, p.y + 70, { zoom: 1, duration: 260 })
    }
  }, [focus, flow])
  const edges = useMemo(
    () =>
      graph.wires.map((w) => {
        const active = selected === w.id
        const broken = graph.vertices.some((v) => v.id === w.target && v.kind === 'missing')
        const color = broken ? '#c83232' : active ? '#155ddc' : '#6289be'
        return {
          id: w.id,
          source: w.source,
          target: w.target,
          sourceHandle: w.event,
          label: `${w.order !== undefined ? w.order + 1 + ' · ' : ''}${w.command}${w.suffix ? ' ' + w.suffix : ''}`,
          markerEnd: { type: MarkerType.ArrowClosed, color },
          style: { stroke: color, strokeWidth: active ? 3 : 2 },
          labelStyle: { fill: active ? 'white' : color, fontSize: 12, fontWeight: 700 },
          labelBgStyle: { fill: active ? color : 'white', stroke: color },
          labelBgBorderRadius: 6,
          interactionWidth: 24,
          zIndex: active ? 5 : 1,
        }
      }),
    [graph, selected],
  )
  return (
    <div ref={box} className={'logic-flow' + (locked ? ' frozen' : '')}>
      <ReactFlow<BlockNode>
        onDragOver={(e) => {
          if (!locked && e.dataTransfer.types.includes('application/lighthub-pin')) {
            e.preventDefault()
            e.dataTransfer.dropEffect = 'copy'
          }
        }}
        onDrop={(e) => {
          e.preventDefault()
          const index = e.dataTransfer.getData('application/lighthub-pin')
          if (!locked && flow && index)
            drop(Number(index), flow.screenToFlowPosition({ x: e.clientX, y: e.clientY }))
        }}
        nodes={nodes}
        edges={edges}
        onNodesChange={onNodesChange}
        nodeTypes={nodeTypes}
        onInit={setFlow}
        onNodeDragStop={(_, n) => move(n.id, n.position)}
        onNodeClick={(_, n) => select(n.id)}
        onEdgeClick={(_, e) => select(e.id)}
        onPaneClick={() => select()}
        onConnect={(c) => {
          if (c.sourceHandle) link(c.source, c.sourceHandle, c.target)
        }}
        deleteKeyCode={null}
        multiSelectionKeyCode={null}
        minZoom={0.1}
        maxZoom={2.2}
        defaultViewport={{ x: 0, y: 20, zoom: 0.87 }}
        nodesDraggable={!locked}
        nodesConnectable={!locked}
        edgesReconnectable={false}
        snapToGrid
        snapGrid={[10, 10]}
      >
        <Background gap={18} size={1.2} color="#c5d3e4" />
        <Controls showInteractive={false} />
      </ReactFlow>
      {!graph.vertices.length && (
        <div className="canvas-help">Добавьте вход и канал или перетащите контакты из панели «Плата».</div>
      )}
    </div>
  )
}
