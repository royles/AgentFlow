import { useEffect, useState } from "react"
import { api } from "../api"
import { Icon } from "../components"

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
          <button type="button" className="template blank" onClick={() => create({ name: "Untitled flow", spec: BLANK }, "blank")} disabled={Boolean(busy)}>
            <span className="badge">Blank</span>
            <strong>Start empty</strong>
            <span className="muted">One agent between the request and the answer. Build up from there.</span>
          </button>
        </div>
      </section>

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
