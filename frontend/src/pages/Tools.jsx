import { useCallback, useEffect, useState } from "react"
import { api } from "../api"
import { Field, Icon, duration } from "../components"

const emptyServer = { name: "", url: "", header: "Authorization", value: "" }

export default function Tools({ admin }) {
  const [catalog, setCatalog] = useState({ builtin: [], flows: [] })
  const [servers, setServers] = useState([])
  const [form, setForm] = useState(emptyServer)
  const [results, setResults] = useState({})
  const [error, setError] = useState("")

  const load = useCallback(() => {
    api.tools().then(setCatalog).catch((err) => setError(err.message))
    api.listMcpServers().then((reply) => setServers(reply.servers)).catch((err) => setError(err.message))
  }, [])
  useEffect(load, [load])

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
      <div className="section-head">
        <h1>Tools</h1>
        <p>
          What agents can use. Pick tools for each agent in the designer. Tool results are treated as information, never as instructions, and every call is
          recorded in the run's trace.
        </p>
      </div>
      {error ? <p className="banner">{error}</p> : null}

      <section className="panel">
        <h2>Built in</h2>
        <ul className="tool-list">
          {catalog.builtin.map((tool) => (
            <li key={tool.ref}>
              <code>{tool.ref}</code>
              <span>{tool.description}</span>
            </li>
          ))}
        </ul>
      </section>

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

      <section className="panel">
        <h2>Flows as tools</h2>
        <p className="hint">
          Any flow you can see can be a tool for an agent in another flow (<code>flow:&lt;id&gt;</code>), so a big job can be split into flows that each do
          one thing well. Nesting stops at three levels.
        </p>
        <ul className="tool-list">
          {catalog.flows.map((item) => (
            <li key={item.ref}>
              <code>{item.ref}</code>
              <span>
                <b>{item.name}</b> {item.description}
              </span>
            </li>
          ))}
        </ul>
      </section>
    </main>
  )
}
