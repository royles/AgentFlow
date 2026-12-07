import { useCallback, useEffect, useMemo, useState } from "react"
import { api } from "../api"
import { Field, Icon, duration } from "../components"
import ToolEditor, { KINDS } from "./ToolEditor"

const emptyServer = { name: "", url: "", header: "Authorization", value: "" }
const FILTERS = [
  { id: "all", label: "All" },
  { id: "builtin", label: "Built in" },
  { id: "custom", label: "Custom" },
  { id: "mcp", label: "MCP servers" },
  { id: "flow", label: "Flows" },
]
const KIND_NAME = { builtin: "Built in", custom: "Custom", mcp: "MCP server", flow: "Flow" }
const IMPACT = {
  read: ["Reads", ""],
  external: ["Reaches outside", "warn"],
  write: ["Changes something", "warn"],
  destructive: ["Hard to undo", "danger"],
  flow: ["Runs a flow", ""],
}

function inputsOf(schema) {
  const required = new Set(schema?.required || [])
  return Object.entries(schema?.properties || {}).map(([name, spec]) => ({ name, type: spec.type || "string", description: spec.description || "", required: required.has(name) }))
}

function Badges({ tool }) {
  const [impact, tone] = IMPACT[tool.impact] || ["", ""]
  return (
    <span className="badges">
      <span className={`kind-badge ${tool.kind}`}>{tool.subtype_name || KIND_NAME[tool.kind]}</span>
      {impact ? <span className={`impact ${tone}`}>{impact}</span> : null}
      {tool.visibility === "public" ? <span className="impact">Shared</span> : null}
    </span>
  )
}

// One tool, explained: what it takes, its logic in plain steps, its code or definition, a way to try it, and where it is used.
function ToolDetail({ reference, onPick, onEdit, onDeleted }) {
  const [tool, setTool] = useState(null)
  const [error, setError] = useState("")
  const [inputs, setInputs] = useState({})
  const [test, setTest] = useState(null)

  useEffect(() => {
    setTool(null)
    setError("")
    setInputs({})
    setTest(null)
    api
      .toolDetail(reference)
      .then(setTool)
      .catch((err) => setError(err.message))
  }, [reference])

  if (error) return <section className="panel"><p className="banner">{error}</p></section>
  if (!tool) return <section className="panel"><p className="muted">Loading…</p></section>

  const params = inputsOf(tool.parameters)

  async function run() {
    setTest({ busy: true })
    const args = Object.fromEntries(Object.entries(inputs).filter(([, value]) => value !== ""))
    try {
      setTest(tool.kind === "custom" ? await api.tryCustomTool({ id: tool.id, arguments: args }) : await api.tryBuiltinTool(tool.ref, args))
    } catch (err) {
      setTest({ ok: false, result: err.message })
    }
  }

  async function remove() {
    if (!window.confirm(`Delete ${tool.title}? This cannot be undone.`)) return
    try {
      await api.deleteCustomTool(tool.id)
      onDeleted()
    } catch (err) {
      setError(err.message)
    }
  }

  return (
    <section className="panel tool-detail" aria-label={`${tool.title} in detail`}>
      <div className="sub-head">
        <div>
          <h2>{tool.title}</h2>
          <Badges tool={tool} />
        </div>
        {tool.kind === "custom" && tool.can_edit ? (
          <div className="row">
            <button type="button" className="secondary small" onClick={() => onEdit(tool.definition)}>
              <Icon name="edit" size={13} /> Edit
            </button>
            <button type="button" className="ghost small" onClick={remove} aria-label="Delete tool">
              <Icon name="trash" size={13} />
            </button>
          </div>
        ) : null}
      </div>
      <p>{tool.description}</p>
      <p className="tiny muted">
        {tool.kind === "mcp" || tool.kind === "flow" ? "Used as " : "Agents see it as "}
        <code>{tool.kind === "custom" || tool.kind === "builtin" ? tool.name : tool.ref}</code>
        {tool.kind === "custom" ? (
          <>
            {" "}
            · reference <code>{tool.ref}</code> · owned by {tool.owner}
          </>
        ) : null}
      </p>

      <h3>What it takes</h3>
      {params.length ? (
        <table className="grid">
          <thead>
            <tr>
              <th>Input</th>
              <th>Type</th>
              <th>Needed</th>
              <th>What it is</th>
            </tr>
          </thead>
          <tbody>
            {params.map((item) => (
              <tr key={item.name}>
                <td>
                  <code>{item.name}</code>
                </td>
                <td>{item.type === "boolean" ? "yes / no" : item.type === "string" ? "text" : item.type}</td>
                <td>{item.required ? "yes" : "no"}</td>
                <td>{item.description}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <p className="muted tiny">{tool.kind === "mcp" && !tool.tools?.length ? "Nothing listed." : tool.ref.includes("/") || tool.kind !== "mcp" ? "No inputs." : "Each tool below has its own inputs."}</p>
      )}

      <h3>How it works</h3>
      <ol className="logic">
        {tool.steps.map((step, index) => (
          <li key={index}>{step}</li>
        ))}
      </ol>

      {tool.kind === "mcp" && !tool.ref.includes("/") ? (
        <>
          <h3>Tools on this server</h3>
          <ul className="tool-list">
            {tool.tools.map((item) => (
              <li key={item.ref}>
                <button type="button" className="link" onClick={() => onPick(item.ref)}>
                  {item.title || item.name}
                </button>
                <span>{item.description}</span>
              </li>
            ))}
            {tool.tools.length === 0 ? <li className="muted">The server lists no tools.</li> : null}
          </ul>
        </>
      ) : null}

      {tool.code ? (
        <details className="advanced">
          <summary>
            <Icon name="code" size={13} /> Show the code
          </summary>
          <pre className="code">{tool.code}</pre>
        </details>
      ) : null}

      {tool.can_try ? (
        <>
          <h3>Try it</h3>
          <div className="form-grid">
            {params.map((item) => (
              <Field key={item.name} label={`${item.name}${item.required ? "" : " (optional)"}`} hint={item.description}>
                <input value={inputs[item.name] ?? ""} onChange={(event) => setInputs({ ...inputs, [item.name]: event.target.value })} />
              </Field>
            ))}
          </div>
          <div className="row">
            <button type="button" className="secondary" onClick={run} disabled={test?.busy}>
              <Icon name="play" size={13} /> {test?.busy ? "Running…" : "Run it"}
            </button>
          </div>
          {test && !test.busy ? (
            <div className={`try-result ${test.ok ? "ok" : "fail"}`}>
              <strong>{test.ok ? "Worked" : "Failed"}</strong>
              <pre>{test.result}</pre>
            </div>
          ) : null}
        </>
      ) : null}

      <h3>Used in</h3>
      {tool.used_by.length ? (
        <ul className="tool-list">
          {tool.used_by.map((flow) => (
            <li key={flow.id}>
              <a href={`#/flow/${flow.id}/design`}>{flow.name}</a>
            </li>
          ))}
        </ul>
      ) : (
        <p className="muted tiny">No flow uses it yet. Add it to an agent's tools, or drop a Tool step on the canvas in the designer.</p>
      )}
    </section>
  )
}

export default function Tools({ admin, params = {} }) {
  const [tools, setTools] = useState([])
  const [servers, setServers] = useState([])
  const [form, setForm] = useState(emptyServer)
  const [results, setResults] = useState({})
  const [error, setError] = useState("")
  const [filter, setFilter] = useState("all")
  const [search, setSearch] = useState("")
  const [selected, setSelected] = useState(params.ref || "")
  const [editing, setEditing] = useState(null)

  const load = useCallback(() => {
    api.toolCatalog().then((reply) => setTools(reply.tools)).catch((err) => setError(err.message))
    api.listMcpServers().then((reply) => setServers(reply.servers)).catch((err) => setError(err.message))
  }, [])
  useEffect(load, [load])
  useEffect(() => {
    if (params.ref) setSelected(params.ref)
  }, [params.ref])

  const shown = useMemo(() => {
    const words = search.toLowerCase().split(/\s+/).filter(Boolean)
    return tools.filter(
      (tool) => (filter === "all" || tool.kind === filter) && words.every((word) => `${tool.title} ${tool.name} ${tool.description} ${tool.subtype_name || ""}`.toLowerCase().includes(word)),
    )
  }, [tools, filter, search])
  const counts = useMemo(() => Object.fromEntries(FILTERS.map((item) => [item.id, item.id === "all" ? tools.length : tools.filter((tool) => tool.kind === item.id).length])), [tools])

  async function run(action) {
    setError("")
    try {
      await action()
      load()
    } catch (err) {
      setError(err.message)
    }
  }

  async function test(server) {
    setResults((current) => ({ ...current, [server.id]: { busy: true } }))
    try {
      const result = await api.testMcpServer(server.id)
      setResults((current) => ({ ...current, [server.id]: result }))
    } catch (err) {
      setResults((current) => ({ ...current, [server.id]: { ok: false, detail: err.message } }))
    }
  }

  function add(event) {
    event.preventDefault()
    const headers = form.header && form.value ? { [form.header]: form.value } : {}
    run(async () => {
      const server = await api.createMcpServer({ name: form.name, url: form.url, headers })
      setForm(emptyServer)
      test(server)
    })
  }

  return (
    <main className="workspace">
      <div className="section-head sub-head">
        <div>
          <h1>Tools</h1>
          <p>
            Everything agents and flows can use, in one catalog: built in, your own, MCP servers and other flows. Open any tool to see how it works. Tool results are treated as
            information, never as instructions, and every call is recorded in the run's trace.
          </p>
        </div>
        <button type="button" onClick={() => setEditing({ tool: null })}>
          <Icon name="plus" /> New tool
        </button>
      </div>
      {error ? <p className="banner">{error}</p> : null}

      {editing ? (
        <ToolEditor
          key={editing.tool?.id || "new"}
          tool={editing.tool}
          onCancel={() => setEditing(null)}
          onSaved={(saved) => {
            setEditing(null)
            setSelected(saved.ref)
            load()
          }}
        />
      ) : null}

      <div className="catalog">
        <section className="panel catalog-list">
          <div className="catalog-tools">
            <input type="search" value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search tools" aria-label="Search tools" />
            <div className="chips" role="group" aria-label="Kind of tool">
              {FILTERS.map((item) => (
                <button key={item.id} type="button" className={`chip${filter === item.id ? " on" : ""}`} aria-pressed={filter === item.id} onClick={() => setFilter(item.id)}>
                  {item.label} <small>{counts[item.id]}</small>
                </button>
              ))}
            </div>
          </div>
          <ul className="tool-cards">
            {shown.map((tool) => (
              <li key={tool.ref}>
                <button type="button" className={`tool-card${selected === tool.ref ? " on" : ""}`} onClick={() => setSelected(tool.ref)} aria-pressed={selected === tool.ref}>
                  <span className="tool-card-head">
                    <strong>{tool.title}</strong>
                    <Badges tool={tool} />
                  </span>
                  <span className="tool-card-text">{tool.description}</span>
                  <small className="muted">{tool.used_by ? `Used in ${tool.used_by} flow${tool.used_by === 1 ? "" : "s"}` : "Not used yet"}</small>
                </button>
              </li>
            ))}
            {shown.length === 0 ? (
              <li className="muted">
                {tools.length === 0 ? "Loading…" : "No tool matches."}{" "}
                {filter === "custom" || search ? (
                  <button type="button" className="link" onClick={() => setEditing({ tool: null })}>
                    Make one
                  </button>
                ) : null}
              </li>
            ) : null}
          </ul>
        </section>
        <div className="catalog-detail">
          {selected ? (
            <ToolDetail
              reference={selected}
              onPick={setSelected}
              onEdit={(tool) => setEditing({ tool })}
              onDeleted={() => {
                setSelected("")
                load()
              }}
            />
          ) : (
            <section className="panel">
              <h2>Pick a tool</h2>
              <p className="hint">Choose one on the left to see what it takes, how it works step by step, and to try it. Or make your own:</p>
              <div className="kind-picker">
                {KINDS.map((kind) => (
                  <button key={kind.id} type="button" className="kind-card" onClick={() => setEditing({ tool: null })}>
                    <strong>{kind.name}</strong>
                    <small>{kind.blurb}</small>
                  </button>
                ))}
              </div>
            </section>
          )}
        </div>
      </div>

      <section className="panel">
        <h2>MCP servers</h2>
        <p className="hint">
          Any MCP server that speaks Streamable HTTP. Its tools become available to agents as <code>mcp:&lt;server&gt;</code> (all of them) or{" "}
          <code>mcp:&lt;server&gt;/&lt;tool&gt;</code>. Header values are stored on the server and never shown again.
          {admin ? "" : " Only admins can add or change servers."}
        </p>
        <table className="grid">
          <thead>
            <tr>
              <th>Name</th>
              <th>Address</th>
              <th>Headers</th>
              <th>Check</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {servers.map((server) => {
              const result = results[server.id]
              return (
                <tr key={server.id} className={server.enabled ? "" : "muted"}>
                  <td>
                    <strong>{server.name}</strong>
                    <br />
                    <small className="muted">
                      <code>mcp:{server.id}</code>
                    </small>
                  </td>
                  <td className="clip">{server.url}</td>
                  <td>{server.header_names.join(", ") || <span className="muted">none</span>}</td>
                  <td>
                    {result?.busy ? <span className="muted">Checking…</span> : null}
                    {result && !result.busy ? (
                      <span className={`result ${result.ok ? "ok" : "fail"}`} title={result.tools?.map((tool) => tool.name).join(", ")}>
                        <strong>{result.ok ? "Works" : "Failed"}</strong> · {result.detail}
                        {result.latency_ms ? ` · ${duration(result.latency_ms)}` : ""}
                      </span>
                    ) : null}
                  </td>
                  <td className="row-actions">
                    <button type="button" className="secondary small" onClick={() => test(server)}>
                      Test
                    </button>
                    {admin ? (
                      <>
                        <button type="button" className="secondary small" onClick={() => run(() => api.updateMcpServer(server.id, { enabled: !server.enabled }))}>
                          {server.enabled ? "Disable" : "Enable"}
                        </button>
                        <button
                          type="button"
                          className="secondary small"
                          onClick={() => window.confirm(`Remove ${server.name}? Agents using it will fail until you change them.`) && run(() => api.deleteMcpServer(server.id))}
                          aria-label="Remove"
                        >
                          <Icon name="trash" size={12} />
                        </button>
                      </>
                    ) : null}
                  </td>
                </tr>
              )
            })}
            {servers.length === 0 ? (
              <tr>
                <td colSpan={5} className="muted">
                  No MCP servers yet.
                </td>
              </tr>
            ) : null}
          </tbody>
        </table>
        {admin ? (
          <form className="sub add-server" onSubmit={add}>
            <h3>Add an MCP server</h3>
            <div className="form-grid">
              <Field label="Name">
                <input value={form.name} onChange={(event) => setForm({ ...form, name: event.target.value })} required placeholder="GitHub" maxLength={60} />
              </Field>
              <Field label="URL">
                <input value={form.url} onChange={(event) => setForm({ ...form, url: event.target.value })} required placeholder="https://example.com/mcp" />
              </Field>
              <Field label="Header (optional)">
                <input value={form.header} onChange={(event) => setForm({ ...form, header: event.target.value })} placeholder="Authorization" />
              </Field>
              <Field label="Header value">
                <input type="password" value={form.value} onChange={(event) => setForm({ ...form, value: event.target.value })} placeholder="Bearer …" autoComplete="off" />
              </Field>
            </div>
            <div className="form-foot">
              <button type="submit">
                <Icon name="plus" /> Add server
              </button>
            </div>
          </form>
        ) : null}
      </section>

    </main>
  )
}
