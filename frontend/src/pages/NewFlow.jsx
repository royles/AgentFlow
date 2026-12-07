import { useEffect, useState } from "react"
import { api } from "../api"
import { Field, Icon } from "../components"

const BLANK = {
  goal: "",
  nodes: [
    { id: "input", type: "input", position: { x: 0, y: 0 }, data: { label: "Request" } },
    { id: "agent_1", type: "agent", position: { x: 300, y: 0 }, data: { name: "Assistant", role: "Answers the request", instructions: "" } },
    { id: "output", type: "output", position: { x: 600, y: 0 }, data: { label: "Answer" } },
  ],
  edges: [
    { source: "input", target: "agent_1" },
    { source: "agent_1", target: "output" },
  ],
}

function Diagram({ spec }) {
  const agents = spec.nodes.filter((node) => node.type === "agent")
  const wired = new Set(spec.edges.flatMap((edge) => [edge.source, edge.target]))
  return (
    <div className="mini-diagram" aria-hidden="true">
      {agents.map((node) => (
        <span key={node.id} className={`mini-node${node.data.router ? " router" : ""}${wired.has(node.id) ? "" : " helper"}`}>
          {node.data.name}
        </span>
      ))}
    </div>
  )
}

function ImportFlow({ onChange }) {
  const [doc, setDoc] = useState(null)
  const [fileName, setFileName] = useState("")
  const [preview, setPreview] = useState(null)
  const [servers, setServers] = useState([])
  const [mapping, setMapping] = useState({})
  const [name, setName] = useState("")
  const [withHistory, setWithHistory] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const [over, setOver] = useState(false)

  async function read(file) {
    if (!file) return
    setError("")
    setPreview(null)
    setFileName(file.name)
    try {
      if (file.size > 5 * 1024 * 1024) throw new Error("That file is over 5 MB.")
      let parsed
      try {
        parsed = JSON.parse(await file.text())
      } catch {
        throw new Error("That file is not JSON. Export a flow from the designer to get an .agentflow.json file.")
      }
      const [reply, list] = await Promise.all([api.previewImport({ document: parsed }), api.listMcpServers().catch(() => ({ servers: [] }))])
      setDoc(parsed)
      setPreview(reply)
      setServers(list.servers)
      setMapping(Object.fromEntries(reply.mcp_servers.map((server) => [String(server.id), server.match || ""])))
      setName(reply.import_name)
    } catch (err) {
      setDoc(null)
      setError(err.message)
    }
  }

  async function run() {
    setBusy(true)
    setError("")
    try {
      const reply = await api.importFlow({ document: doc, mcp_map: mapping, name, history: withHistory })
      onChange()
      window.location.hash = `#/flow/${reply.flow.id}/design`
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  const dropped = preview ? preview.mcp_servers.filter((server) => !mapping[String(server.id)]) : []

  return (
    <section className="panel import-panel">
      <h2>
        <Icon name="upload" /> Import a flow
      </h2>
      <label
        className={`drop-zone${over ? " over" : ""}`}
        onDragOver={(event) => {
          event.preventDefault()
          setOver(true)
        }}
        onDragLeave={() => setOver(false)}
        onDrop={(event) => {
          event.preventDefault()
          setOver(false)
          read(event.dataTransfer.files?.[0])
        }}
      >
        <input type="file" accept=".json,application/json" onChange={(event) => read(event.target.files?.[0])} />
        <span>
          {fileName ? <b>{fileName}</b> : "Drop an .agentflow.json file here, or choose one"} · exported from the designer of this or another AgentFlow
        </span>
      </label>
      {error ? <p className="banner">{error}</p> : null}
      {preview ? (
        <div className="import-preview">
          <div>
            <h3>{preview.name}</h3>
            {preview.description ? <p className="muted">{preview.description}</p> : null}
            <p className="tiny muted">
              {preview.agents.length} agent{preview.agents.length === 1 ? "" : "s"}: {preview.agents.join(", ")}
              {preview.history ? ` · ${preview.history} version${preview.history === 1 ? "" : "s"} of history` : ""}
              {preview.source?.version ? ` · exported at version ${preview.source.version}` : ""}
              {preview.exported_at ? ` · ${new Date(preview.exported_at).toLocaleString()}` : ""}
            </p>
            {preview.subflows.length ? (
              <p className="tiny">
                <b>Flows it uses as tools:</b> {preview.subflows.map((item) => item.name).join(", ")}. An identical flow here is reused; otherwise it is imported too.
              </p>
            ) : null}
          </div>
          {preview.mcp_servers.length ? (
            <div className="import-servers">
              <p className="label-small">MCP servers</p>
              {preview.mcp_servers.map((server) => (
                <div key={server.id} className="import-server">
                  <div>
                    <b>{server.name}</b>
                    <span className="tiny muted"> {server.url}</span>
                    {server.header_names?.length ? <p className="tiny muted">Needs headers here: {server.header_names.join(", ")} (values are never exported)</p> : null}
                  </div>
                  <select value={mapping[String(server.id)] || ""} onChange={(event) => setMapping({ ...mapping, [String(server.id)]: event.target.value })}>
                    <option value="">Leave its tools out</option>
                    {servers.map((item) => (
                      <option key={item.id} value={item.id}>
                        Use {item.name}
                        {item.id === server.match ? " (same address)" : ""}
                      </option>
                    ))}
                  </select>
                </div>
              ))}
              {dropped.length ? (
                <p className="hint">
                  Tools from {dropped.map((server) => server.name).join(", ")} will be left out. Add the server on the <a href="#/tools">Tools</a> page first to
                  keep them.
                </p>
              ) : null}
            </div>
          ) : null}
          {[...preview.warnings, ...preview.problems].map((text, index) => (
            <p key={index} className="tiny why-note">
              {text}
            </p>
          ))}
          <div className="split">
            <Field label="Name here">
              <input value={name} onChange={(event) => setName(event.target.value)} maxLength={80} />
            </Field>
            <label className="check import-history">
              <input type="checkbox" checked={withHistory} onChange={(event) => setWithHistory(event.target.checked)} disabled={!preview.history} />
              Bring the version history
            </label>
          </div>
          <div className="row">
            <button type="button" onClick={run} disabled={busy || preview.problems.length > 0 || !name.trim()}>
              {busy ? "Importing…" : "Import and open designer"}
            </button>
            <button
              type="button"
              className="ghost"
              onClick={() => {
                setPreview(null)
                setDoc(null)
                setFileName("")
              }}
            >
              Cancel
            </button>
          </div>
        </div>
      ) : null}
    </section>
  )
}

export default function NewFlow({ welcome = false, onChange }) {
  const [templates, setTemplates] = useState([])
  const [description, setDescription] = useState("")
  const [draft, setDraft] = useState(null)
  const [busy, setBusy] = useState("")
  const [error, setError] = useState("")

  useEffect(() => {
    api.templates().then((reply) => setTemplates(reply.templates)).catch((err) => setError(err.message))
  }, [])

  async function create(payload, key) {
    setBusy(key)
    setError("")
    try {
      const flow = await api.createFlow(payload)
      onChange()
      window.location.hash = `#/flow/${flow.id}/design`
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy("")
    }
  }

  async function makeDraft(event) {
    event.preventDefault()
    setBusy("draft")
    setError("")
    setDraft(null)
    try {
      setDraft(await api.draftFlow(description))
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy("")
    }
  }

  return (
    <main className="workspace">
      <div className="section-head">
        <h1>{welcome ? "Welcome to AgentFlow" : "New flow"}</h1>
        <p>
          A flow is a team of agents with a goal. Requests come in from chat, the API, MCP or a schedule; agents pass work along, consult each other and
          call tools; a judge checks every step against the goal and the original request.
        </p>
      </div>
      {error ? <p className="banner">{error}</p> : null}

      <section className="scratch-card">
        <div>
          <span className="badge">Start here</span>
          <h2>
            <Icon name="flow" /> Build from scratch
          </h2>
          <p className="muted">
            Begin with an empty flow: one agent between the request and the answer. Add agents, connections, tools and approval checks in the designer.
          </p>
        </div>
        <button type="button" onClick={() => create({ name: "Untitled flow", spec: BLANK }, "blank")} disabled={Boolean(busy)}>
          <Icon name="plus" size={14} /> {busy === "blank" ? "Creating…" : "Start empty"}
        </button>
      </section>

      <section className="panel">
        <h2>
          <Icon name="sparkle" /> Describe it
        </h2>
        <form onSubmit={makeDraft} className="draft-form">
          <textarea
            rows={3}
            value={description}
            onChange={(event) => setDescription(event.target.value)}
            placeholder="Plan a trip: one agent finds options, one checks the budget with the calculator, and one writes a day-by-day plan."
          />
          <div className="row">
            <button type="submit" disabled={busy === "draft" || description.trim().length < 10}>
              {busy === "draft" ? "Designing…" : "Design it for me"}
            </button>
            <span className="hint">The LLM on the Models page drafts the agents and connections. You review it in the designer.</span>
          </div>
        </form>
        {draft ? (
          <div className="draft">
            <div>
              <h3>{draft.name}</h3>
              <p className="muted">{draft.description}</p>
              {draft.goal ? (
                <p className="tiny">
                  <b>Goal:</b> {draft.goal}
                </p>
              ) : null}
              <Diagram spec={draft.spec} />
            </div>
            <div className="row">
              <button type="button" onClick={() => create(draft, "draft-create")} disabled={Boolean(busy)}>
                Create and open designer
              </button>
              <button type="button" className="ghost" onClick={() => setDraft(null)}>
                Discard
              </button>
            </div>
          </div>
        ) : null}
      </section>

      <section>
        <h2>Start from a pattern</h2>
        <div className="templates">
          {templates.map((item) => (
            <button key={item.id} type="button" className="template" onClick={() => create({ template: item.id }, item.id)} disabled={Boolean(busy)}>
              <span className="badge">{item.pattern}</span>
              <strong>{item.name}</strong>
              <span className="muted">{item.summary}</span>
              <Diagram spec={item.spec} />
              {busy === item.id ? <span className="tiny">Creating…</span> : null}
            </button>
          ))}
        </div>
      </section>

      <ImportFlow onChange={onChange} />

      <section className="panel">
        <h2>How flows work</h2>
        <ul className="concepts">
          <li>
            <b>Connections</b> pass an agent's output on. Several outgoing connections run in parallel; a node with several incoming connections waits for all
            of them.
          </li>
          <li>
            <b>Routers</b> pick one labelled connection, such as billing or technical, and skip the others.
          </li>
          <li>
            <b>Collaborators</b> are agents another agent consults as tools, like a supervisor asking specialists.
          </li>
          <li>
            <b>Tools</b> are built in (calculator, time, web page reader, shared notes), come from MCP servers, or are other flows.
          </li>
          <li>
            <b>Judge gates</b> score an agent's work before it is passed on and send it back with feedback when it falls short.
          </li>
        </ul>
      </section>
    </main>
  )
}
