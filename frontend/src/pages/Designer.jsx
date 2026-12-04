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
import { api } from "../api"
import { Field, Icon, Sharing } from "../components"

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

function InputNode({ data, selected }) {
  return (
    <div className={`fnode io${selected ? " selected" : ""}`}>
      <div className="fnode-head">
        <Icon name="send" size={14} />
        <strong>{data.label || "Request"}</strong>
      </div>
      <p className="fnode-role">Chat, API, MCP or schedule</p>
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
const NODE_TYPES = { agent: AgentNode, start: InputNode, finish: OutputNode }
const TO_VIEW = { agent: "agent", input: "start", output: "finish" }
const TO_SPEC = { agent: "agent", start: "input", finish: "output" }

function toolLabel(ref) {
  if (ref.startsWith("mcp:")) return ref.slice(4)
  if (ref.startsWith("flow:")) return "flow"
  return ref.replace(/_/g, " ")
}

function toView(spec, editable) {
  const nodes = spec.nodes.map((node) => ({
    id: node.id,
    type: TO_VIEW[node.type],
    position: node.position,
    data: node.type === "agent" ? { ...AGENT_DEFAULTS, ...node.data } : node.data,
    deletable: editable && node.type === "agent",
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

function toSpec(nodes, edges, goal) {
  return {
    goal,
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
  const [catalog, setCatalog] = useState({ builtin: [], mcp_servers: [], flows: [] })
  const [users, setUsers] = useState(null)
  const [check, setCheck] = useState({ ok: true })
  const [saved, setSaved] = useState("")
  const [error, setError] = useState("")
  const [notice, setNotice] = useState("")
  const [saving, setSaving] = useState(false)
  const { screenToFlowPosition, fitView } = useReactFlow()
  const canvas = useRef(null)

  const editable = Boolean(flow?.can_edit)

  const adopt = useCallback(
    (next) => {
      setFlow(next)
      const view = toView(next.spec, next.can_edit)
      setNodes(view.nodes)
      setEdges(view.edges)
      const nextMeta = { name: next.name, description: next.description, goal: next.goal, visibility: next.visibility, owner: next.owner }
      setMeta(nextMeta)
      setSaved(JSON.stringify([nextMeta, toSpec(view.nodes, view.edges, next.goal)]))
    },
    [setNodes, setEdges],
  )

  useEffect(() => {
    api.getFlow(id).then(adopt).catch((err) => setError(err.message))
    api.tools().then(setCatalog).catch(() => {})
    if (admin) api.users().then((reply) => setUsers(reply.users)).catch(() => {})
  }, [id, admin, adopt])

  const spec = useMemo(() => (meta ? toSpec(nodes, edges, meta.goal) : null), [nodes, edges, meta])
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

  const selectedNode = nodes.find((node) => node.selected)
  const selectedEdge = !selectedNode ? edges.find((edge) => edge.selected) : null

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
      const payload = { ...meta, spec }
      if (!admin || meta.owner === flow.owner) delete payload.owner
      const next = await api.updateFlow(flow.id, payload)
      adopt(next)
      onChange()
      setNotice(next.version !== flow.version ? `Saved as version ${next.version}.` : "Saved.")
      if (thenChat) window.location.hash = `#/flow/${flow.id}`
    } catch (err) {
      setError(err.message)
    } finally {
      setSaving(false)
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

  const viewEdges = [...edges, ...collabEdges(nodes)]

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
          {editable ? (
            <>
              <button type="button" className="secondary" onClick={() => save(true)} disabled={saving || !check.ok}>
                <Icon name="play" size={13} /> Save & chat
              </button>
              <button type="button" onClick={() => save(false)} disabled={saving || !dirty}>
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
      <div className="designer-body">
        <div className="canvas" ref={canvas}>
          <ReactFlow
            nodes={nodes}
            edges={viewEdges}
            nodeTypes={NODE_TYPES}
            onNodesChange={onNodesChange}
            onEdgesChange={onEdgesChange}
            onConnect={onConnect}
            onNodesDelete={onNodesDelete}
            isValidConnection={isValidConnection}
            nodesDraggable={editable}
            nodesConnectable={editable}
            edgesFocusable={editable}
            deleteKeyCode={editable ? ["Backspace", "Delete"] : null}
            fitView
            fitViewOptions={{ padding: 0.2 }}
            proOptions={{ hideAttribution: true }}
            colorMode={window.matchMedia?.("(prefers-color-scheme: dark)").matches ? "dark" : "light"}
          >
            <Background gap={20} />
            <Controls showInteractive={false} />
            <MiniMap pannable zoomable nodeColor={(node) => (node.type === "agent" ? "#818cf8" : "#a1a1aa")} />
            {editable ? (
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
                <button type="button" className="ghost small" onClick={tidy} title="Arrange the nodes left to right">
                  <Icon name="layout" size={13} /> Tidy
                </button>
              </Panel>
            ) : null}
            <Panel position="bottom-center" className="canvas-hint">
              Drag from the right handle to pass work on · from the bottom handle to consult an agent as a tool · select and press Delete to remove
            </Panel>
          </ReactFlow>
        </div>
        <aside className="inspector">
          <fieldset disabled={!editable}>
            {selectedNode?.type === "agent" ? (
              <AgentInspector
                node={selectedNode}
                nodes={nodes}
                edges={edges}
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
            {selectedNode && selectedNode.type !== "agent" ? (
              <section>
                <h2>{selectedNode.type === "start" ? "Input" : "Output"}</h2>
                <p className="hint">
                  {selectedNode.type === "start"
                    ? "Where a request enters: a chat message, an API or MCP call, or a schedule. Connect it to the first agents."
                    : "What the caller gets back. With several agents connected, their outputs are joined in order."}
                </p>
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
              <FlowInspector meta={meta} setMeta={setMeta} flow={flow} users={users} onDelete={remove} />
            ) : null}
          </fieldset>
        </aside>
      </div>
    </div>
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
