import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import {
  Background,
  Controls,
  Handle,
  MarkerType,
  MiniMap,
  Panel,
  Position,
  ReactFlow,
  ReactFlowProvider,
  addEdge,
  useEdgesState,
  useNodesState,
  useReactFlow,
} from "@xyflow/react"
import "@xyflow/react/dist/style.css"
import { CHANNELS } from "../channels"
import { api } from "../api"
import { Field, Icon, Sharing, ago, pct } from "../components"

const ARROW = { type: MarkerType.ArrowClosed, width: 18, height: 18 }
const AGENT_DEFAULTS = {
  name: "Agent",
  role: "",
  instructions: "",
  tools: [],
  collaborators: [],
  model: "",
  temperature: 0.2,
  max_steps: 6,
  router: false,
  gate: { enabled: false, threshold: 0.7, max_retries: 1 },
  approval: { tools: [] },
}

function AgentNode({ data, selected }) {
  const tools = data.tools || []
  return (
    <div className={`fnode agent${selected ? " selected" : ""}${data.router ? " router" : ""}`}>
      <Handle id="in" type="target" position={Position.Left} />
      <Handle id="consulted" type="target" position={Position.Top} className="consult-handle" title="Consulted by another agent" />
      <div className="fnode-head">
        <Icon name={data.router ? "route" : "agent"} size={14} />
        <strong>{data.name}</strong>
      </div>
      {data.role ? <p className="fnode-role">{data.role}</p> : null}
      <div className="fnode-tags">
        {data.router ? <span className="tag route">router</span> : null}
        {data.approval?.tools?.length ? <span className="tag ask" title="Asks you first">asks first</span> : null}
        {data.gate?.enabled ? <span className="tag gate">gate {Math.round(data.gate.threshold * 100)}</span> : null}
        {tools.slice(0, 3).map((ref) => (
          <span key={ref} className="tag">
            {toolLabel(ref)}
          </span>
        ))}
        {tools.length > 3 ? <span className="tag">+{tools.length - 3}</span> : null}
        {data.collaborators?.length ? <span className="tag collab">{data.collaborators.length} collaborator{data.collaborators.length === 1 ? "" : "s"}</span> : null}
      </div>
      <Handle id="out" type="source" position={Position.Right} />
      <Handle id="consult" type="source" position={Position.Bottom} className="consult-handle" title="Drag to another agent to consult it as a tool" />
    </div>
  )
}

function CheckNode({ data, selected }) {
  return (
    <div className={`fnode check-node${selected ? " selected" : ""}`}>
      <Handle id="in" type="target" position={Position.Left} />
      <div className="fnode-head">
        <Icon name="shield" size={14} />
        <strong>{data.name || "Approval check"}</strong>
      </div>
      <p className="fnode-role">{data.prompt || "Pauses here for a person to accept, edit, send back or reject the work."}</p>
      <div className="fnode-tags">
        <span className="tag ask">waits for you</span>
      </div>
      <Handle id="out" type="source" position={Position.Right} />
    </div>
  )
}

function ToolNode({ data, selected }) {
  const arguments_ = Object.entries(data.arguments || {})
  return (
    <div className={`fnode tool-node${selected ? " selected" : ""}`}>
      <Handle id="in" type="target" position={Position.Left} />
      <div className="fnode-head">
        <Icon name="wrench" size={14} />
        <strong>{data.name || "Tool"}</strong>
      </div>
      <p className="fnode-role">{data.tool ? toolLabel(data.tool) : "Choose a tool"}</p>
      <div className="fnode-tags">
        <span className="tag">no model</span>
        {data.ask_first ? <span className="tag ask">asks first</span> : null}
        {arguments_.length ? <span className="tag">{arguments_.length} argument{arguments_.length === 1 ? "" : "s"}</span> : null}
      </div>
      <Handle id="out" type="source" position={Position.Right} />
    </div>
  )
}

function InputNode({ data, selected }) {
  const channels = data.channels || CHANNELS.map((item) => item.id)
  return (
    <div className={`fnode io${selected ? " selected" : ""}`}>
      <div className="fnode-head">
        <Icon name="send" size={14} />
        <strong>{data.label || "Request"}</strong>
      </div>
      <div className="fnode-tags">
        {CHANNELS.map((item) => (
          <span key={item.id} className={`tag${channels.includes(item.id) ? "" : " off"}`} title={channels.includes(item.id) ? `Takes requests from ${item.label}` : `Refuses requests from ${item.label}`}>
            {item.label}
          </span>
        ))}
      </div>
      <Handle id="out" type="source" position={Position.Right} />
    </div>
  )
}

function OutputNode({ data, selected }) {
  return (
    <div className={`fnode io out${selected ? " selected" : ""}`}>
      <Handle id="in" type="target" position={Position.Left} />
      <div className="fnode-head">
        <Icon name="check" size={14} />
        <strong>{data.label || "Answer"}</strong>
      </div>
      <p className="fnode-role">Judged against the request</p>
    </div>
  )
}

// React Flow styles its own "input" and "output" node types, so the canvas uses its own names.
const NODE_TYPES = { agent: AgentNode, tool: ToolNode, approval: CheckNode, start: InputNode, finish: OutputNode }
const TO_VIEW = { agent: "agent", tool: "tool", approval: "approval", input: "start", output: "finish" }
const TO_SPEC = { agent: "agent", tool: "tool", approval: "approval", start: "input", finish: "output" }

function toolLabel(ref) {
  if (ref.startsWith("mcp:")) return ref.slice(4)
  if (ref.startsWith("flow:")) return "flow"
  if (ref.startsWith("custom:")) return "custom tool"
  return ref.replace(/_/g, " ")
}

function toView(spec, editable) {
  const nodes = spec.nodes.map((node) => ({
    id: node.id,
    type: TO_VIEW[node.type],
    position: node.position,
    data: node.type === "agent" ? { ...AGENT_DEFAULTS, ...node.data } : node.data,
    deletable: editable && ["agent", "tool", "approval"].includes(node.type),
  }))
  const edges = spec.edges.map((edge) => flowEdge(edge))
  return { nodes, edges }
}

function flowEdge(edge) {
  return {
    id: edge.id || `${edge.source}->${edge.target}`,
    source: edge.source,
    target: edge.target,
    sourceHandle: "out",
    targetHandle: "in",
    label: edge.label || undefined,
    data: { label: edge.label || "" },
    markerEnd: ARROW,
  }
}

function collabEdges(nodes) {
  const ids = new Set(nodes.map((node) => node.id))
  return nodes.flatMap((node) =>
    node.type !== "agent"
      ? []
      : (node.data.collaborators || [])
          .filter((other) => ids.has(other))
          .map((other) => ({
            id: `collab:${node.id}:${other}`,
            source: node.id,
            target: other,
            sourceHandle: "consult",
            targetHandle: "consulted",
            className: "collab-edge",
            label: "consults",
            selectable: false,
            deletable: false,
            markerEnd: ARROW,
          })),
  )
}

function toSpec(nodes, edges, goal, policy) {
  return {
    goal,
    ...(policy ? { approval_policy: policy } : {}),
    nodes: nodes.map((node) => ({ id: node.id, type: TO_SPEC[node.type], position: { x: Math.round(node.position.x), y: Math.round(node.position.y) }, data: node.data })),
    edges: edges.map((edge) => ({ id: edge.id, source: edge.source, target: edge.target, label: edge.data?.label || "" })),
  }
}

// Left to right by depth, helpers below the agent that consults them. The server does the same.
function layout(nodes, edges) {
  const depth = Object.fromEntries(nodes.map((node) => [node.id, 0]))
  for (let pass = 0; pass < nodes.length; pass += 1) {
    for (const edge of edges) depth[edge.target] = Math.max(depth[edge.target], depth[edge.source] + 1)
  }
  const wired = new Set(edges.flatMap((edge) => [edge.source, edge.target]))
  const columns = {}
  for (const node of nodes) if (wired.has(node.id)) (columns[depth[node.id]] ||= []).push(node.id)
  const positions = {}
  for (const [column, members] of Object.entries(columns)) {
    const top = -(members.length - 1) * 80
    members.forEach((id, index) => (positions[id] = { x: Number(column) * 300, y: top + index * 160 }))
  }
  const below = {}
  for (const node of nodes) {
    if (wired.has(node.id)) continue
    const owner = nodes.find((other) => other.type === "agent" && (other.data.collaborators || []).includes(node.id) && positions[other.id])
    const key = owner?.id || ""
    const count = below[key] || 0
    below[key] = count + 1
    const base = owner ? positions[owner.id] : { x: 0, y: 0 }
    positions[node.id] = { x: base.x + count * 240 - 120, y: base.y + 220 + Math.floor(count / 3) * 160 }
  }
  return nodes.map((node) => ({ ...node, position: positions[node.id] || node.position }))
}

// The parts of the canvas that undo and redo track: not selection, size or dragging state.
function snapshotOf(nodes, edges, meta) {
  return JSON.stringify({
    nodes: nodes.map(({ id, type, position, data, deletable }) => ({ id, type, position, data, deletable })),
    edges: edges.map(({ id, source, target, sourceHandle, targetHandle, label, data, markerEnd }) => ({ id, source, target, sourceHandle, targetHandle, label, data, markerEnd })),
    meta,
  })
}

const slug = (text) => (text || "flow").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "") || "flow"

export async function downloadFlow(id, name, history) {
  const doc = await api.exportFlow(id, history)
  const url = URL.createObjectURL(new Blob([JSON.stringify(doc, null, 2)], { type: "application/json" }))
  const link = document.createElement("a")
  link.href = url
  link.download = `${slug(name)}.agentflow.json`
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

const TEXT_INPUT = (target) =>
  target?.isContentEditable || target?.tagName === "TEXTAREA" || (target?.tagName === "INPUT" && !["checkbox", "radio", "range", "button"].includes(target.type))

export default function Designer(props) {
  return (
    <ReactFlowProvider>
      <DesignerInner {...props} />
    </ReactFlowProvider>
  )
}

function DesignerInner({ id, admin, onChange }) {
  const [flow, setFlow] = useState(null)
  const [meta, setMeta] = useState(null)
  const [nodes, setNodes, onNodesChange] = useNodesState([])
  const [edges, setEdges, onEdgesChange] = useEdgesState([])
  const [catalog, setCatalog] = useState({ builtin: [], custom: [], mcp_servers: [], flows: [] })
  const [users, setUsers] = useState(null)
  const [check, setCheck] = useState({ ok: true })
  const [saved, setSaved] = useState("")
  const [error, setError] = useState("")
  const [notice, setNotice] = useState("")
  const [saving, setSaving] = useState(false)
  const [note, setNote] = useState("")
  const [tab, setTab] = useState("inspect")
  const [viewing, setViewing] = useState(null)
  const [oldNodes, setOldNodes, onOldNodesChange] = useNodesState([])
  const [oldEdges, setOldEdges] = useEdgesState([])
  const history = useRef({ past: [], future: [], current: null })
  const [, setTick] = useState(0)
  const { screenToFlowPosition, fitView } = useReactFlow()
  const canvas = useRef(null)

  const editable = Boolean(flow?.can_edit)
  const editing = editable && !viewing

  // Saving keeps the undo history; the saved state becomes the new starting point.
  const adopt = useCallback(
    (next) => {
      history.current.current = null
      setFlow(next)
      const view = toView(next.spec, next.can_edit)
      setNodes(view.nodes)
      setEdges(view.edges)
      const nextMeta = { name: next.name, description: next.description, goal: next.goal, visibility: next.visibility, owner: next.owner, approval_policy: next.spec.approval_policy }
      setMeta(nextMeta)
      setSaved(JSON.stringify([nextMeta, toSpec(view.nodes, view.edges, next.goal, nextMeta.approval_policy)]))
    },
    [setNodes, setEdges],
  )

  useEffect(() => {
    history.current = { past: [], future: [], current: null }
    setViewing(null)
    api.getFlow(id).then(adopt).catch((err) => setError(err.message))
    api.tools().then(setCatalog).catch(() => {})
    if (admin) api.users().then((reply) => setUsers(reply.users)).catch(() => {})
  }, [id, admin, adopt])

  const spec = useMemo(() => (meta ? toSpec(nodes, edges, meta.goal, meta.approval_policy) : null), [nodes, edges, meta])
  const specKey = spec ? JSON.stringify({ ...spec, nodes: spec.nodes.map((node) => ({ ...node, position: null })) }) : ""
  const dirty = Boolean(meta && spec && JSON.stringify([meta, spec]) !== saved)

  useEffect(() => {
    if (!specKey) return
    const timer = setTimeout(() => {
      api.validateFlow(JSON.parse(specKey)).then(setCheck).catch(() => {})
    }, 400)
    return () => clearTimeout(timer)
  }, [specKey])

  useEffect(() => {
    const warn = (event) => {
      if (dirty) event.preventDefault()
    }
    window.addEventListener("beforeunload", warn)
    return () => window.removeEventListener("beforeunload", warn)
  }, [dirty])

  const snapshot = useMemo(() => (meta ? snapshotOf(nodes, edges, meta) : ""), [nodes, edges, meta])

  // Changes are grouped: one undo step per pause of 400 ms, so a drag or a typed word is one step.
  useEffect(() => {
    const h = history.current
    if (!snapshot || snapshot === h.current) return
    if (h.current === null) {
      h.current = snapshot
      return
    }
    const timer = setTimeout(() => {
      h.past = [...h.past, h.current].slice(-100)
      h.future = []
      h.current = snapshot
      setTick((tick) => tick + 1)
    }, 400)
    return () => clearTimeout(timer)
  }, [snapshot])

  const applySnapshot = useCallback(
    (text) => {
      const state = JSON.parse(text)
      setNodes(state.nodes)
      setEdges(state.edges)
      setMeta(state.meta)
    },
    [setNodes, setEdges],
  )

  const pending = Boolean(snapshot && history.current.current !== null && snapshot !== history.current.current)
  const canUndo = pending || history.current.past.length > 0
  const canRedo = !pending && history.current.future.length > 0

  const undo = useCallback(() => {
    const h = history.current
    if (pending) {
      h.past = [...h.past, h.current]
      h.current = snapshot
    }
    if (!h.past.length) return
    h.future = [h.current, ...h.future]
    h.current = h.past[h.past.length - 1]
    h.past = h.past.slice(0, -1)
    applySnapshot(h.current)
    setTick((tick) => tick + 1)
  }, [pending, snapshot, applySnapshot])

  const redo = useCallback(() => {
    const h = history.current
    if (pending || !h.future.length) return
    h.past = [...h.past, h.current]
    h.current = h.future[0]
    h.future = h.future.slice(1)
    applySnapshot(h.current)
    setTick((tick) => tick + 1)
  }, [pending, applySnapshot])

  useEffect(() => {
    if (!editing) return
    const onKey = (event) => {
      if (!(event.metaKey || event.ctrlKey) || TEXT_INPUT(event.target)) return
      const key = event.key.toLowerCase()
      if (key === "z" && !event.shiftKey) {
        event.preventDefault()
        undo()
      } else if ((key === "z" && event.shiftKey) || key === "y") {
        event.preventDefault()
        redo()
      }
    }
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  }, [editing, undo, redo])

  const shownNodes = viewing ? oldNodes : nodes
  const shownEdges = viewing ? oldEdges : edges
  const selectedNode = shownNodes.find((node) => node.selected)
  const selectedEdge = !selectedNode ? shownEdges.find((edge) => edge.selected) : null

  const isValidConnection = useCallback(
    (connection) => {
      const source = nodes.find((node) => node.id === connection.source)
      const target = nodes.find((node) => node.id === connection.target)
      if (!source || !target || source.id === target.id) return false
      if (connection.sourceHandle === "consult") return target.type === "agent"
      return target.type !== "start" && source.type !== "finish"
    },
    [nodes],
  )

  const onConnect = useCallback(
    (connection) => {
      if (connection.sourceHandle === "consult") {
        setNodes((current) =>
          current.map((node) =>
            node.id === connection.source && !node.data.collaborators.includes(connection.target)
              ? { ...node, data: { ...node.data, collaborators: [...node.data.collaborators, connection.target] } }
              : node,
          ),
        )
        return
      }
      setEdges((current) => addEdge(flowEdge({ source: connection.source, target: connection.target }), current))
    },
    [setNodes, setEdges],
  )

  const onNodesDelete = useCallback(
    (deleted) => {
      const gone = new Set(deleted.map((node) => node.id))
      setNodes((current) =>
        current.map((node) =>
          node.type === "agent" && node.data.collaborators.some((other) => gone.has(other))
            ? { ...node, data: { ...node.data, collaborators: node.data.collaborators.filter((other) => !gone.has(other)) } }
            : node,
        ),
      )
    },
    [setNodes],
  )

  function addAgent(extra = {}) {
    const box = canvas.current?.getBoundingClientRect()
    const centre = box ? screenToFlowPosition({ x: box.left + box.width / 2, y: box.top + box.height / 2 }) : { x: 0, y: 0 }
    const taken = new Set(nodes.map((node) => node.id))
    let n = nodes.filter((node) => node.type === "agent").length + 1
    while (taken.has(`agent_${n}`)) n += 1
    const spot = { x: centre.x - 110, y: centre.y - 50 }
    const crowded = () => nodes.some((other) => Math.abs(other.position.x - spot.x) < 240 && Math.abs(other.position.y - spot.y) < 130)
    for (let tries = 0; tries < 20 && crowded(); tries += 1) spot.y += 140
    const node = {
      id: `agent_${n}`,
      type: "agent",
      position: spot,
      data: { ...AGENT_DEFAULTS, name: extra.name || `Agent ${n}`, ...extra },
      deletable: true,
      selected: true,
    }
    setNodes((current) => [...current.map((item) => ({ ...item, selected: false })), node])
    setTimeout(() => fitView({ padding: 0.2, duration: 300 }), 50)
  }

  function addCheck() {
    const box = canvas.current?.getBoundingClientRect()
    const centre = box ? screenToFlowPosition({ x: box.left + box.width / 2, y: box.top + box.height / 2 }) : { x: 0, y: 0 }
    const taken = new Set(nodes.map((node) => node.id))
    let n = nodes.filter((node) => node.type === "approval").length + 1
    while (taken.has(`check_${n}`)) n += 1
    const spot = { x: centre.x - 110, y: centre.y - 40 }
    const crowded = () => nodes.some((other) => Math.abs(other.position.x - spot.x) < 240 && Math.abs(other.position.y - spot.y) < 110)
    for (let tries = 0; tries < 20 && crowded(); tries += 1) spot.y += 130
    const node = { id: `check_${n}`, type: "approval", position: spot, data: { name: n > 1 ? `Approval check ${n}` : "Approval check", prompt: "" }, deletable: true, selected: true }
    setNodes((current) => [...current.map((item) => ({ ...item, selected: false })), node])
    setTimeout(() => fitView({ padding: 0.2, duration: 300 }), 50)
  }

  function addToolStep() {
    const box = canvas.current?.getBoundingClientRect()
    const centre = box ? screenToFlowPosition({ x: box.left + box.width / 2, y: box.top + box.height / 2 }) : { x: 0, y: 0 }
    const taken = new Set(nodes.map((node) => node.id))
    let n = nodes.filter((node) => node.type === "tool").length + 1
    while (taken.has(`tool_${n}`)) n += 1
    const spot = { x: centre.x - 110, y: centre.y - 40 }
    const crowded = () => nodes.some((other) => Math.abs(other.position.x - spot.x) < 240 && Math.abs(other.position.y - spot.y) < 110)
    for (let tries = 0; tries < 20 && crowded(); tries += 1) spot.y += 130
    const node = { id: `tool_${n}`, type: "tool", position: spot, data: { name: n > 1 ? `Tool ${n}` : "Tool", tool: "", arguments: {}, ask_first: false }, deletable: true, selected: true }
    setNodes((current) => [...current.map((item) => ({ ...item, selected: false })), node])
    setTimeout(() => fitView({ padding: 0.2, duration: 300 }), 50)
  }

  function patchNode(nodeId, changes) {
    setNodes((current) => current.map((node) => (node.id === nodeId ? { ...node, data: { ...node.data, ...changes } } : node)))
  }

  function patchEdge(edgeId, label) {
    setEdges((current) => current.map((edge) => (edge.id === edgeId ? { ...edge, label: label || undefined, data: { ...edge.data, label } } : edge)))
  }

  function tidy() {
    setNodes((current) => layout(current, edges))
    setTimeout(() => fitView({ padding: 0.2, duration: 300 }), 50)
  }

  async function save(thenChat = false) {
    setSaving(true)
    setError("")
    setNotice("")
    try {
      const payload = { ...meta, spec, note }
      if (!admin || meta.owner === flow.owner) delete payload.owner
      const next = await api.updateFlow(flow.id, payload)
      adopt(next)
      setNote("")
      onChange()
      setNotice(next.version !== flow.version ? `Saved as version ${next.version}.` : "Saved.")
      if (thenChat) window.location.hash = `#/flow/${flow.id}`
    } catch (err) {
      setError(err.message)
    } finally {
      setSaving(false)
    }
  }

  async function viewVersion(version) {
    if (version === null) {
      setViewing(null)
      setTimeout(() => fitView({ padding: 0.2, duration: 300 }), 50)
      return
    }
    try {
      const full = await api.getVersion(flow.id, version)
      const view = toView(full.spec, false)
      setOldNodes(view.nodes)
      setOldEdges(view.edges)
      setViewing(full)
      setTimeout(() => fitView({ padding: 0.2, duration: 300 }), 50)
    } catch (err) {
      setError(err.message)
    }
  }

  async function restore(version) {
    const ask = dirty ? `Restore version ${version}? Your unsaved changes will be replaced.` : `Restore version ${version}? It becomes a new version, and nothing is lost.`
    if (!window.confirm(ask)) return
    setError("")
    try {
      const next = await api.restoreVersion(flow.id, version)
      setViewing(null)
      adopt(next)
      onChange()
      setNotice(`Restored version ${version} as version ${next.version}.`)
    } catch (err) {
      setError(err.message)
    }
  }

  async function exportFlow(withHistory) {
    setError("")
    try {
      await downloadFlow(flow.id, flow.name, withHistory)
    } catch (err) {
      setError(err.message)
    }
  }

  async function remove() {
    if (!window.confirm(`Delete ${flow.name}, its schedules and chats? Runs stay in the history.`)) return
    try {
      await api.deleteFlow(flow.id)
      onChange()
      window.location.hash = "#/"
    } catch (err) {
      setError(err.message)
    }
  }

  if (!flow || !meta) {
    return <main className="page">{error ? <p className="banner">{error}</p> : <p className="muted">Loading…</p>}</main>
  }

  const viewEdges = [...shownEdges, ...collabEdges(shownNodes)]

  return (
    <div className="designer">
      <header className="designer-head">
        <div>
          <p className="crumb">
            <a href={`#/flow/${flow.id}`}>
              <Icon name="chevronLeft" size={14} /> Chat with {flow.name}
            </a>
          </p>
          <h1>
            {meta.name} <span className="muted version">v{flow.version}</span>
          </h1>
        </div>
        <div className="row">
          <span className={`check-state ${check.ok ? "ok" : "bad"}`} title={check.ok ? "This flow can run." : check.error}>
            <Icon name={check.ok ? "check" : "close"} size={13} /> {check.ok ? "Valid" : "Needs work"}
          </span>
          {editing ? (
            <div className="undo-redo">
              <button type="button" className="ghost icon-only" onClick={undo} disabled={!canUndo} title="Undo (Ctrl+Z)" aria-label="Undo">
                <Icon name="undo" size={15} />
              </button>
              <button type="button" className="ghost icon-only" onClick={redo} disabled={!canRedo} title="Redo (Ctrl+Shift+Z)" aria-label="Redo">
                <Icon name="redo" size={15} />
              </button>
            </div>
          ) : null}
          <button type="button" className="ghost" onClick={() => exportFlow(true)} title="Download the saved flow and its history to import into another AgentFlow">
            <Icon name="download" size={14} /> Export
          </button>
          {editable ? (
            <>
              {dirty && !viewing ? (
                <input className="save-note" value={note} onChange={(event) => setNote(event.target.value)} maxLength={500} placeholder="What changed? (optional)" aria-label="Change note" />
              ) : null}
              <button type="button" className="secondary" onClick={() => save(true)} disabled={saving || !check.ok || Boolean(viewing)}>
                <Icon name="play" size={13} /> Save & chat
              </button>
              <button type="button" onClick={() => save(false)} disabled={saving || !dirty || Boolean(viewing)}>
                <Icon name="save" size={14} /> {saving ? "Saving…" : dirty ? "Save" : "Saved"}
              </button>
            </>
          ) : (
            <span className="badge">Read only: owned by {flow.owner}</span>
          )}
        </div>
      </header>
      {!check.ok ? <p className="banner designer-banner">{check.error}</p> : null}
      {error ? <p className="banner designer-banner">{error}</p> : null}
      {notice && !dirty ? <p className="notice designer-banner">{notice}</p> : null}
      {viewing ? (
        <div className="viewing-bar designer-banner">
          <span>
            <Icon name="eye" size={14} /> Viewing version {viewing.version}
            {viewing.author ? ` by ${viewing.author}` : ""}, {ago(viewing.created_at)}. Read only.
          </span>
          <span className="row">
            {editable && viewing.version !== flow.version ? (
              <button type="button" className="small" onClick={() => restore(viewing.version)}>
                <Icon name="history" size={13} /> Restore this version
              </button>
            ) : null}
            <button type="button" className="secondary small" onClick={() => viewVersion(null)}>
              Back to editing
            </button>
          </span>
        </div>
      ) : null}
      <div className="designer-body">
        <div className="canvas" ref={canvas}>
          <ReactFlow
            nodes={shownNodes}
            edges={viewEdges}
            nodeTypes={NODE_TYPES}
            onNodesChange={viewing ? onOldNodesChange : onNodesChange}
            onEdgesChange={viewing ? undefined : onEdgesChange}
            onConnect={onConnect}
            onNodesDelete={onNodesDelete}
            isValidConnection={isValidConnection}
            nodesDraggable={editing}
            nodesConnectable={editing}
            edgesFocusable={editing}
            deleteKeyCode={editing ? ["Backspace", "Delete"] : null}
            fitView
            fitViewOptions={{ padding: 0.2 }}
            proOptions={{ hideAttribution: true }}
            colorMode={window.matchMedia?.("(prefers-color-scheme: dark)").matches ? "dark" : "light"}
          >
            <Background gap={20} />
            <Controls showInteractive={false} />
            <MiniMap pannable zoomable nodeColor={(node) => (node.type === "agent" ? "#818cf8" : node.type === "approval" ? "#f59e0b" : node.type === "tool" ? "#14b8a6" : "#a1a1aa")} />
            {editing ? (
              <Panel position="top-left" className="palette">
                <button type="button" className="secondary small" onClick={() => addAgent()}>
                  <Icon name="agent" size={13} /> Agent
                </button>
                <button type="button" className="secondary small" onClick={() => addAgent({ name: "Router", router: true, role: "Decides which branch handles the request" })}>
                  <Icon name="route" size={13} /> Router
                </button>
                <button
                  type="button"
                  className="secondary small"
                  onClick={() => addAgent({ name: "Reviewed writer", gate: { enabled: true, threshold: 0.8, max_retries: 2 } })}
                >
                  <Icon name="scale" size={13} /> Gated agent
                </button>
                <button type="button" className="secondary small" onClick={addToolStep} title="Run one tool directly, with no model deciding, and pass its result on">
                  <Icon name="wrench" size={13} /> Tool
                </button>
                <button
                  type="button"
                  className="secondary small"
                  onClick={addCheck}
                  title="A stage where the flow pauses and a person checks the work before it moves on"
                >
                  <Icon name="shield" size={13} /> Approval check
                </button>
                <button type="button" className="ghost small" onClick={tidy} title="Arrange the nodes left to right">
                  <Icon name="layout" size={13} /> Tidy
                </button>
              </Panel>
            ) : null}
            {editing ? (
              <Panel position="bottom-center" className="canvas-hint">
                Drag from the right handle to pass work on · from the bottom handle to consult an agent as a tool · select and press Delete to remove
              </Panel>
            ) : null}
          </ReactFlow>
        </div>
        <aside className="inspector">
          <div className="inspector-tabs" role="tablist">
            <button type="button" role="tab" aria-selected={tab === "inspect"} className={tab === "inspect" ? "active" : ""} onClick={() => setTab("inspect")}>
              Inspect
            </button>
            <button type="button" role="tab" aria-selected={tab === "history"} className={tab === "history" ? "active" : ""} onClick={() => setTab("history")}>
              <Icon name="history" size={13} /> History
            </button>
          </div>
          {tab === "history" ? (
            <VersionHistory flow={flow} viewing={viewing?.version ?? null} onView={viewVersion} onRestore={restore} onExport={exportFlow} />
          ) : null}
          <fieldset disabled={!editing} hidden={tab !== "inspect"}>
            {selectedNode?.type === "agent" ? (
              <AgentInspector
                node={selectedNode}
                nodes={shownNodes}
                edges={shownEdges}
                catalog={catalog}
                flowId={flow.id}
                onChange={(changes) => patchNode(selectedNode.id, changes)}
                onDelete={() => {
                  onNodesDelete([selectedNode])
                  setNodes((current) => current.filter((node) => node.id !== selectedNode.id))
                  setEdges((current) => current.filter((edge) => edge.source !== selectedNode.id && edge.target !== selectedNode.id))
                }}
              />
            ) : null}
            {selectedNode?.type === "tool" ? (
              <ToolStepInspector
                node={selectedNode}
                catalog={catalog}
                flowId={flow.id}
                onChange={(changes) => patchNode(selectedNode.id, changes)}
                onDelete={() => {
                  setNodes((current) => current.filter((node) => node.id !== selectedNode.id))
                  setEdges((current) => current.filter((edge) => edge.source !== selectedNode.id && edge.target !== selectedNode.id))
                }}
              />
            ) : null}
            {selectedNode?.type === "approval" ? (
              <section>
                <h2>Approval check</h2>
                <p className="hint">
                  The flow pauses here and shows the work from the step before. The person running it can accept it, edit it and accept, send it back with a comment, or reject it.
                  If it is rejected or no one answers, this branch stops and the run says what is left to do. Use it sparingly, where a mistake would be costly.
                </p>
                <Field label="Name">
                  <input value={selectedNode.data.name || ""} onChange={(event) => patchNode(selectedNode.id, { name: event.target.value })} maxLength={60} />
                </Field>
                <Field label="What should they check?" hint="Shown with the request, for example: Is the tone right for a customer?">
                  <textarea rows={3} value={selectedNode.data.prompt || ""} onChange={(event) => patchNode(selectedNode.id, { prompt: event.target.value })} maxLength={500} />
                </Field>
                <p className="hint">How they are told (browser, email, Slack, text) is set on the Notifications page. Limits on how often a run asks are in the flow's Approvals settings.</p>
                <button
                  type="button"
                  className="secondary danger"
                  onClick={() => {
                    setNodes((current) => current.filter((node) => node.id !== selectedNode.id))
                    setEdges((current) => current.filter((edge) => edge.source !== selectedNode.id && edge.target !== selectedNode.id))
                  }}
                >
                  Remove this check
                </button>
              </section>
            ) : null}
            {selectedNode?.type === "start" ? (
              <section>
                <h2>Request</h2>
                <p className="hint">Where a request enters. Tick the ways that may send it; requests from any other way are refused.</p>
                <fieldset className="channel-picks">
                  <legend>Requests can come from</legend>
                  {CHANNELS.map((item) => {
                    const chosen = selectedNode.data.channels || CHANNELS.map((other) => other.id)
                    const last = chosen.length === 1 && chosen.includes(item.id)
                    return (
                      <label key={item.id} className="check" title={last ? "At least one way must stay on" : item.hint}>
                        <input
                          type="checkbox"
                          checked={chosen.includes(item.id)}
                          disabled={last}
                          onChange={() => {
                            const next = chosen.includes(item.id) ? chosen.filter((id) => id !== item.id) : [...chosen, item.id]
                            patchNode(selectedNode.id, { channels: CHANNELS.map((other) => other.id).filter((id) => next.includes(id)) })
                          }}
                        />
                        <span>
                          {item.label}
                          <small>{item.hint}</small>
                        </span>
                      </label>
                    )
                  })}
                </fieldset>
                <Field label="Label">
                  <input value={selectedNode.data.label || ""} onChange={(event) => patchNode(selectedNode.id, { label: event.target.value })} maxLength={60} />
                </Field>
              </section>
            ) : null}
            {selectedNode?.type === "finish" ? (
              <section>
                <h2>Output</h2>
                <p className="hint">What the caller gets back. With several agents connected, their outputs are joined in order.</p>
                <Field label="Label">
                  <input value={selectedNode.data.label || ""} onChange={(event) => patchNode(selectedNode.id, { label: event.target.value })} maxLength={60} />
                </Field>
              </section>
            ) : null}
            {selectedEdge ? (
              <EdgeInspector
                edge={selectedEdge}
                source={nodes.find((node) => node.id === selectedEdge.source)}
                onLabel={(label) => patchEdge(selectedEdge.id, label)}
                onDelete={() => setEdges((current) => current.filter((edge) => edge.id !== selectedEdge.id))}
              />
            ) : null}
            {!selectedNode && !selectedEdge ? (
              <FlowInspector meta={viewing ? { ...meta, name: viewing.name, description: viewing.description, goal: viewing.goal } : meta} setMeta={setMeta} flow={flow} users={users} onDelete={remove} />
            ) : null}
          </fieldset>
        </aside>
      </div>
    </div>
  )
}

function VersionHistory({ flow, viewing, onView, onRestore, onExport }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState("")
  const [open, setOpen] = useState({})
  const [diffs, setDiffs] = useState({})
  const [withHistory, setWithHistory] = useState(true)

  useEffect(() => {
    api
      .listVersions(flow.id)
      .then(setData)
      .catch((err) => setError(err.message))
    setDiffs({})
  }, [flow.id, flow.version])

  async function compare(version) {
    if (diffs[version]) {
      setDiffs({ ...diffs, [version]: null })
      return
    }
    try {
      const reply = await api.compareVersions(flow.id, version, flow.version)
      setDiffs({ ...diffs, [version]: reply.changes })
    } catch (err) {
      setError(err.message)
    }
  }

  return (
    <section className="history-panel">
      <h2>Versions</h2>
      <p className="hint">Changes to agents, tools, connections or the goal make a new version. Moving nodes, the name and the description do not. Runs record the version they used.</p>
      {error ? <p className="banner">{error}</p> : null}
      {!data ? <p className="muted">Loading…</p> : null}
      <ol className="versions">
        {(data?.versions || []).map((item) => {
          const stats = item.stats
          const long = item.changes.length > 4 && !open[item.version]
          return (
            <li key={item.version} className={`version-item${item.current ? " current" : ""}${viewing === item.version ? " viewing" : ""}`}>
              <div className="version-head">
                <strong>v{item.version}</strong>
                {item.current ? <span className="tag gate">current</span> : null}
                {item.restored_from ? <span className="tag">restored v{item.restored_from}</span> : null}
                <span className="muted tiny">
                  {item.author || "unknown"} · {ago(item.created_at)}
                </span>
              </div>
              {item.note ? <p className="version-note">{item.note}</p> : null}
              <ul className="changes">
                {(long ? item.changes.slice(0, 3) : item.changes).map((change, index) => (
                  <li key={index}>{change}</li>
                ))}
              </ul>
              {long ? (
                <button type="button" className="link tiny" onClick={() => setOpen({ ...open, [item.version]: true })}>
                  {item.changes.length - 3} more changes
                </button>
              ) : null}
              <p className="version-stats tiny muted">
                {stats.runs ? (
                  <>
                    {stats.runs} run{stats.runs === 1 ? "" : "s"}
                    {stats.failed ? `, ${stats.failed} failed` : ""}
                    {stats.score !== null ? ` · score ${pct(stats.score)}` : ""}
                    {stats.judged ? ` · ${Math.round((stats.pass / stats.judged) * 100)}% passed` : ""}
                    {stats.up || stats.down ? (
                      <>
                        {" · "}
                        <Icon name="thumbUp" size={11} /> {stats.up} <Icon name="thumbDown" size={11} /> {stats.down}
                      </>
                    ) : null}
                  </>
                ) : (
                  "No runs yet"
                )}
              </p>
              <div className="row version-actions">
                {viewing === item.version ? (
                  <button type="button" className="secondary small" onClick={() => onView(null)}>
                    Stop viewing
                  </button>
                ) : (
                  <button type="button" className="ghost small" onClick={() => onView(item.version)}>
                    <Icon name="eye" size={13} /> View
                  </button>
                )}
                {!item.current ? (
                  <>
                    <button type="button" className="ghost small" onClick={() => compare(item.version)}>
                      Compare with current
                    </button>
                    {flow.can_edit ? (
                      <button type="button" className="ghost small" onClick={() => onRestore(item.version)}>
                        <Icon name="history" size={13} /> Restore
                      </button>
                    ) : null}
                  </>
                ) : null}
              </div>
              {diffs[item.version] ? (
                <div className="version-diff">
                  <p className="label-small">
                    From v{item.version} to v{flow.version}
                  </p>
                  <ul className="changes">
                    {diffs[item.version].map((change, index) => (
                      <li key={index}>{change}</li>
                    ))}
                  </ul>
                </div>
              ) : null}
            </li>
          )
        })}
      </ol>

      <h3>Move to another AgentFlow</h3>
      <p className="hint">
        Exports the saved flow as an <code>.agentflow.json</code> file, with the flows it uses as tools. MCP servers go by name and address; their header values,
        such as API keys, are never exported. Import it from <b>New flow</b>.
      </p>
      <label className="check">
        <input type="checkbox" checked={withHistory} onChange={(event) => setWithHistory(event.target.checked)} />
        Include the version history
      </label>
      <button type="button" className="secondary small" onClick={() => onExport(withHistory)}>
        <Icon name="download" size={13} /> Download
      </button>
    </section>
  )
}

function FlowInspector({ meta, setMeta, flow, users, onDelete }) {
  return (
    <section>
      <h2>Flow</h2>
      <Field label="Name">
        <input value={meta.name} onChange={(event) => setMeta({ ...meta, name: event.target.value })} maxLength={80} />
      </Field>
      <Field label="Description" hint="Shown to people and to MCP clients choosing a flow.">
        <textarea rows={2} value={meta.description} onChange={(event) => setMeta({ ...meta, description: event.target.value })} maxLength={1000} />
      </Field>
      <Field label="Goal" hint="What every run must achieve. The judge scores each agent and the final answer against this and the original request.">
        <textarea rows={4} value={meta.goal} onChange={(event) => setMeta({ ...meta, goal: event.target.value })} maxLength={4000} />
      </Field>
      <h3>Approvals</h3>
      <p className="hint">
        Agents only ask when you tick "Ask first" on one of their tools. These limits stop a run from being held up by questions.
      </p>
      <div className="split">
        <Field label="Most requests per run" hint="After this many, agents stop asking and say what is left.">
          <input
            type="number"
            min={1}
            max={20}
            value={meta.approval_policy?.max_requests ?? 3}
            onChange={(event) => setMeta({ ...meta, approval_policy: { ...meta.approval_policy, max_requests: Number(event.target.value) } })}
          />
        </Field>
        <Field label="Wait for an answer (minutes)" hint="No answer counts as no, never as yes.">
          <input
            type="number"
            min={1}
            max={1440}
            value={meta.approval_policy?.timeout_minutes ?? 15}
            onChange={(event) => setMeta({ ...meta, approval_policy: { ...meta.approval_policy, timeout_minutes: Number(event.target.value) } })}
          />
        </Field>
      </div>
      <Sharing
        value={meta.visibility}
        onChange={(visibility) => setMeta({ ...meta, visibility })}
        noun="flow"
        owner={meta.owner}
        users={users}
        onOwner={(owner) => setMeta({ ...meta, owner })}
      />
      <p className="hint">Select an agent or a connection to edit it. Changes to agents, connections or the goal make a new version.</p>
      {flow.can_edit ? (
        <button type="button" className="danger small" onClick={onDelete}>
          <Icon name="trash" size={13} /> Delete flow
        </button>
      ) : null}
    </section>
  )
}

function EdgeInspector({ edge, source, onLabel, onDelete }) {
  const router = source?.type === "agent" && source.data.router
  return (
    <section>
      <h2>Connection</h2>
      <p className="hint">
        {router
          ? `${source.data.name} is a router: it picks one outgoing connection by its label, and the other branches are skipped.`
          : "Passes the output on. A node with several incoming connections waits for all of them."}
      </p>
      <Field label={router ? "Route label" : "Label (optional)"} hint={router ? "Such as billing or technical. Each route needs a different label." : ""}>
        <input value={edge.data?.label || ""} onChange={(event) => onLabel(event.target.value)} maxLength={60} />
      </Field>
      <button type="button" className="danger small" onClick={onDelete}>
        <Icon name="trash" size={13} /> Remove connection
      </button>
    </section>
  )
}

function AgentInspector({ node, nodes, edges, catalog, flowId, onChange, onDelete }) {
  const data = node.data
  const others = nodes.filter((item) => item.type === "agent" && item.id !== node.id)
  const outgoing = edges.filter((edge) => edge.source === node.id)
  const toggle = (list, value) => (list.includes(value) ? list.filter((item) => item !== value) : [...list, value])
  const flowTools = catalog.flows.filter((item) => item.ref !== `flow:${flowId}`)

  return (
    <section>
      <div className="sub-head">
        <h2>Agent</h2>
        <button type="button" className="ghost small" onClick={onDelete}>
          <Icon name="trash" size={13} /> Remove
        </button>
      </div>
      <Field label="Name">
        <input value={data.name} onChange={(event) => onChange({ name: event.target.value })} maxLength={60} />
      </Field>
      <Field label="Role" hint="One line: what this agent is responsible for. The judge checks it stays in this role.">
        <input value={data.role} onChange={(event) => onChange({ role: event.target.value })} maxLength={300} placeholder="Researches the facts the answer needs" />
      </Field>
      <Field label="Instructions">
        <textarea rows={7} value={data.instructions} onChange={(event) => onChange({ instructions: event.target.value })} placeholder="How to do the job, what to produce, and what to avoid." />
      </Field>

      <h3>Tools</h3>
      <div className="tool-picks">
        {catalog.builtin.map((tool) => (
          <label key={tool.ref} className="check" title={tool.description}>
            <input type="checkbox" checked={data.tools.includes(tool.ref)} onChange={() => onChange({ tools: toggle(data.tools, tool.ref) })} />
            {tool.title || tool.name}
          </label>
        ))}
      </div>
      <p className="label-small">Custom tools</p>
      {catalog.custom.length ? (
        <div className="tool-picks">
          {catalog.custom.map((tool) => (
            <label key={tool.ref} className="check" title={tool.description}>
              <input type="checkbox" checked={data.tools.includes(tool.ref)} onChange={() => onChange({ tools: toggle(data.tools, tool.ref) })} />
              {tool.name}
            </label>
          ))}
        </div>
      ) : (
        <p className="hint">
          Make your own on the <a href="#/tools">Tools</a> page: call a web service, ask the model, calculate or fill in text.
        </p>
      )}
      {catalog.mcp_servers.length ? (
        <>
          <p className="label-small">MCP servers</p>
          {catalog.mcp_servers.map((server) => (
            <McpPick key={server.id} server={server} tools={data.tools} onChange={(tools) => onChange({ tools })} />
          ))}
        </>
      ) : (
        <p className="hint">
          Add MCP servers on the <a href="#/tools">Tools</a> page to give agents more tools.
        </p>
      )}
      {flowTools.length ? (
        <>
          <p className="label-small">Other flows as tools</p>
          <div className="tool-picks">
            {flowTools.map((item) => (
              <label key={item.ref} className="check" title={item.description}>
                <input type="checkbox" checked={data.tools.includes(item.ref)} onChange={() => onChange({ tools: toggle(data.tools, item.ref) })} />
                {item.name}
              </label>
            ))}
          </div>
        </>
      ) : null}

      <AskFirst data={data} others={others} catalog={catalog} flowTools={flowTools} onChange={onChange} />

      <h3>Collaborators</h3>
      <p className="hint">Agents this one can consult while it works, as tools. A collaborator with no connections is a helper only reached this way.</p>
      <div className="tool-picks">
        {others.map((item) => (
          <label key={item.id} className="check">
            <input type="checkbox" checked={data.collaborators.includes(item.id)} onChange={() => onChange({ collaborators: toggle(data.collaborators, item.id) })} />
            {item.data.name}
          </label>
        ))}
        {others.length === 0 ? <span className="muted tiny">Add another agent first.</span> : null}
      </div>

      <h3>Routing</h3>
      <label className="check">
        <input type="checkbox" checked={data.router} onChange={(event) => onChange({ router: event.target.checked })} />
        Router: choose one outgoing connection instead of all of them
      </label>
      {data.router ? (
        <p className="hint">
          Routes: {outgoing.map((edge) => edge.data?.label || "(no label)").join(", ") || "none yet"}. Select a connection to label it.
        </p>
      ) : null}

      <h3>Judge gate</h3>
      <label className="check">
        <input type="checkbox" checked={data.gate.enabled} onChange={(event) => onChange({ gate: { ...data.gate, enabled: event.target.checked } })} />
        Judge this agent's work before passing it on, and retry with feedback when it falls short
      </label>
      {data.gate.enabled ? (
        <div className="split">
          <Field label={`Pass mark: ${Math.round(data.gate.threshold * 100)}`}>
            <input
              type="range"
              min={0.3}
              max={1}
              step={0.05}
              value={data.gate.threshold}
              onChange={(event) => onChange({ gate: { ...data.gate, threshold: Number(event.target.value) } })}
            />
          </Field>
          <Field label="Retries">
            <select value={data.gate.max_retries} onChange={(event) => onChange({ gate: { ...data.gate, max_retries: Number(event.target.value) } })}>
              {[0, 1, 2, 3].map((value) => (
                <option key={value} value={value}>
                  {value}
                </option>
              ))}
            </select>
          </Field>
        </div>
      ) : null}

      <details className="advanced">
        <summary>Model and limits</summary>
        <Field label="Model id" hint="Blank uses the default LLM on the Models page.">
          <input value={data.model} onChange={(event) => onChange({ model: event.target.value })} placeholder="Default" />
        </Field>
        <div className="split">
          <Field label={`Temperature: ${data.temperature}`}>
            <input type="range" min={0} max={1} step={0.05} value={data.temperature} onChange={(event) => onChange({ temperature: Number(event.target.value) })} />
          </Field>
          <Field label="Max tool rounds">
            <input type="number" min={1} max={20} value={data.max_steps} onChange={(event) => onChange({ max_steps: Number(event.target.value) })} />
          </Field>
        </div>
        <p className="tiny muted">Node id {node.id}</p>
      </details>
    </section>
  )
}

// Choosing which of an agent's tools need a person's answer first. Nothing asks by default,
// and read-only tools are rarely worth asking about.
function AskFirst({ data, others, catalog, flowTools, onChange }) {
  const asked = data.approval?.tools || []
  const rows = []
  const note = (annotations = {}) =>
    annotations.destructiveHint ? "Hard to undo" : annotations.readOnlyHint ? (annotations.openWorldHint ? "Reads from outside" : "Read only") : annotations.openWorldHint ? "Reaches outside" : "Changes something"
  for (const ref of data.tools) {
    const builtin = catalog.builtin.find((item) => item.ref === ref)
    if (builtin) rows.push({ ref, label: builtin.title || builtin.name, hint: note(builtin.annotations), quiet: Boolean(builtin.annotations?.readOnlyHint) })
    else if (ref.startsWith("mcp:")) rows.push({ ref, label: ref.slice(4).replace("/", " / "), hint: ref.includes("/") ? "Tool on an MCP server" : "Every tool on this MCP server" })
    else if (ref.startsWith("flow:")) rows.push({ ref, label: flowTools.find((item) => item.ref === ref)?.name || "Another flow", hint: "Runs another flow" })
    else if (ref.startsWith("custom:")) {
      const custom = (catalog.custom || []).find((item) => item.ref === ref)
      rows.push({ ref, label: custom?.name || "Custom tool", hint: custom?.annotations ? note(custom.annotations) : "Custom tool", quiet: Boolean(custom?.annotations?.readOnlyHint && !custom?.annotations?.openWorldHint) })
    }
  }
  for (const id of data.collaborators) {
    const other = others.find((item) => item.id === id)
    if (other) rows.push({ ref: `agent:${id}`, label: `Ask ${other.data.name}`, hint: "Hands work to another agent" })
  }
  if (rows.length === 0) {
    return (
      <>
        <h3>Ask first</h3>
        <p className="hint">
          Add tools or collaborators above, then choose which of them ask a person before they run. To check this agent's finished work instead, add an Approval check after it from the canvas toolbar.
        </p>
      </>
    )
  }
  const flip = (ref) => onChange({ approval: { tools: asked.includes(ref) ? asked.filter((item) => item !== ref) : [...asked, ref] } })
  return (
    <>
      <h3>Ask first</h3>
      <p className="hint">
        Before one of these runs, you are asked to accept, review or reject it. Use it sparingly, for actions that matter. To check this agent's finished work instead, add an Approval check after it.
      </p>
      <div className="ask-rows">
        {rows.map((row) => (
          <label key={row.ref} className={`check ask-row${row.quiet ? " quiet" : ""}`}>
            <input type="checkbox" checked={asked.includes(row.ref)} onChange={() => flip(row.ref)} />
            <span>
              {row.label}
              <small>{row.hint}</small>
            </span>
          </label>
        ))}
      </div>
    </>
  )
}

const toolRows = (schema) => {
  const required = new Set(schema?.required || [])
  return Object.entries(schema?.properties || {}).map(([name, spec]) => ({ name, description: spec?.description || "", type: spec?.type || "string", required: required.has(name) }))
}

// A step that runs one tool directly. The arguments are text: {{input}} is the previous step's output,
// {{request}} the original request, and {{input.field}} one field when the output is JSON.
function ToolStepInspector({ node, catalog, flowId, onChange, onDelete }) {
  const data = node.data
  const [list, setList] = useState(null)
  const [error, setError] = useState("")
  const serverId = data.tool.startsWith("mcp:") ? data.tool.slice(4).split("/")[0] : ""
  useEffect(() => {
    setList(null)
    setError("")
    if (serverId) api.mcpServerTools(serverId).then((reply) => setList(reply.tools)).catch((err) => setError(err.message))
  }, [serverId])

  const chosen = useMemo(() => {
    if (!data.tool) return null
    if (serverId) {
      const found = (list || []).find((item) => `mcp:${serverId}/${item.name}` === data.tool)
      return found ? { title: found.title || found.name, description: found.description, parameters: found.parameters } : null
    }
    const found = [...catalog.builtin, ...(catalog.custom || [])].find((item) => item.ref === data.tool)
    if (found) return { title: found.title || found.name, description: found.description, parameters: found.parameters }
    const flowTool = catalog.flows.find((item) => item.ref === data.tool)
    return flowTool ? { title: flowTool.name, description: flowTool.description, parameters: { type: "object", properties: { input: { type: "string" } }, required: ["input"] } } : null
  }, [data.tool, serverId, list, catalog])

  const rows = toolRows(chosen?.parameters)
  const single = rows.length === 1 && rows[0].required
  const pick = (ref) => {
    const found = [...catalog.builtin, ...(catalog.custom || [])].find((item) => item.ref === ref) || catalog.flows.find((item) => item.ref === ref)
    const title = found?.title || found?.name
    onChange({ tool: ref, arguments: {}, ...(title && /^Tool( \d+)?$/.test(data.name) ? { name: title } : {}) })
  }
  const setArgument = (name, value) => onChange({ arguments: { ...data.arguments, [name]: value } })

  return (
    <section>
      <div className="sub-head">
        <h2>Tool step</h2>
        <button type="button" className="ghost small" onClick={onDelete}>
          <Icon name="trash" size={13} /> Remove
        </button>
      </div>
      <p className="hint">
        Runs one tool directly, with no model deciding anything, and passes the result on. Use it for steps that should always happen the same way. If it fails, the run stops
        and says why.
      </p>
      <Field label="Name">
        <input value={data.name} onChange={(event) => onChange({ name: event.target.value })} maxLength={60} />
      </Field>
      <Field label="Tool">
        <select value={serverId ? `mcp:${serverId}` : data.tool} onChange={(event) => (event.target.value.startsWith("mcp:") ? onChange({ tool: event.target.value, arguments: {} }) : pick(event.target.value))}>
          <option value="">Choose a tool…</option>
          <optgroup label="Built in">
            {catalog.builtin.map((tool) => (
              <option key={tool.ref} value={tool.ref}>
                {tool.title || tool.name}
              </option>
            ))}
          </optgroup>
          {catalog.custom?.length ? (
            <optgroup label="Custom">
              {catalog.custom.map((tool) => (
                <option key={tool.ref} value={tool.ref}>
                  {tool.name}
                </option>
              ))}
            </optgroup>
          ) : null}
          {catalog.mcp_servers.length ? (
            <optgroup label="MCP servers">
              {catalog.mcp_servers.map((server) => (
                <option key={server.id} value={`mcp:${server.id}`}>
                  {server.name}…
                </option>
              ))}
            </optgroup>
          ) : null}
          {catalog.flows.filter((item) => item.ref !== `flow:${flowId}`).length ? (
            <optgroup label="Flows">
              {catalog.flows
                .filter((item) => item.ref !== `flow:${flowId}`)
                .map((item) => (
                  <option key={item.ref} value={item.ref}>
                    {item.name}
                  </option>
                ))}
            </optgroup>
          ) : null}
        </select>
      </Field>
      {serverId ? (
        <Field label="Tool on the server">
          <select value={data.tool.includes("/") ? data.tool : ""} onChange={(event) => onChange({ tool: event.target.value || `mcp:${serverId}`, arguments: {} })}>
            <option value="">{list === null && !error ? "Loading…" : "Choose…"}</option>
            {(list || []).map((item) => (
              <option key={item.name} value={`mcp:${serverId}/${item.name}`}>
                {item.title || item.name}
              </option>
            ))}
          </select>
        </Field>
      ) : null}
      {error ? <p className="tiny why-note">{error}</p> : null}
      {chosen ? <p className="hint">{chosen.description}</p> : null}
      {data.tool ? (
        <p className="tiny">
          <a href={`#/tools?ref=${encodeURIComponent(data.tool.startsWith("mcp:") && !data.tool.includes("/") ? data.tool : data.tool)}`}>See how this tool works</a>
        </p>
      ) : null}

      {rows.length ? (
        <>
          <h3>Arguments</h3>
          <p className="hint">
            {single && !data.arguments?.[rows[0].name]
              ? `${rows[0].name} gets the previous step's output unless you set it here. `
              : ""}
            Use <code>{"{{input}}"}</code> for the previous step's output, <code>{"{{request}}"}</code> for the original request, and <code>{"{{input.field}}"}</code> for one field when that
            output is JSON.
          </p>
          {rows.map((row) => (
            <Field key={row.name} label={`${row.name}${row.required ? "" : " (optional)"}`} hint={row.description}>
              <input value={data.arguments?.[row.name] ?? ""} onChange={(event) => setArgument(row.name, event.target.value)} placeholder={single ? "{{input}}" : ""} />
            </Field>
          ))}
        </>
      ) : null}

      <h3>Ask first</h3>
      <label className="check">
        <input type="checkbox" checked={Boolean(data.ask_first)} onChange={(event) => onChange({ ask_first: event.target.checked })} />
        Ask a person to accept, review or reject before this runs. Use it for actions that matter.
      </label>
      <p className="tiny muted">Node id {node.id}</p>
    </section>
  )
}

function McpPick({ server, tools, onChange }) {
  const whole = `mcp:${server.id}`
  const [list, setList] = useState(null)
  const [error, setError] = useState("")
  const chosen = tools.filter((ref) => ref.startsWith(`${whole}/`))

  function load() {
    api
      .mcpServerTools(server.id)
      .then((reply) => setList(reply.tools))
      .catch((err) => setError(err.message))
  }

  const flip = (ref) => onChange(tools.includes(ref) ? tools.filter((item) => item !== ref) : [...tools.filter((item) => item !== whole), ref])

  return (
    <div className="mcp-pick">
      <label className="check">
        <input
          type="checkbox"
          checked={tools.includes(whole)}
          onChange={() => onChange(tools.includes(whole) ? tools.filter((item) => item !== whole) : [...tools.filter((ref) => !ref.startsWith(`${whole}/`)), whole])}
        />
        All tools from <b>{server.name}</b>
        {chosen.length ? <span className="muted"> ({chosen.length} picked)</span> : null}
      </label>
      {list === null ? (
        <button type="button" className="link tiny" onClick={load}>
          Pick tools…
        </button>
      ) : (
        <div className="tool-picks nested">
          {list.map((tool) => (
            <label key={tool.name} className="check" title={tool.description}>
              <input type="checkbox" checked={tools.includes(`${whole}/${tool.name}`)} onChange={() => flip(`${whole}/${tool.name}`)} />
              {tool.title || tool.name}
            </label>
          ))}
        </div>
      )}
      {error ? <p className="tiny why-note">{error}</p> : null}
    </div>
  )
}
