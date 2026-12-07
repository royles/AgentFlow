import { useEffect, useState } from "react"
import { api } from "../api"
import Peers from "../Peers"
import { CopyButton } from "../components"

// How to call flows from scripts (REST) and from agents (MCP).
export default function Connect({ user, auth, flows }) {
  const origin = window.location.origin
  const mcpUrl = `${origin}/mcp`
  const [info, setInfo] = useState(null)
  const [flowId, setFlowId] = useState(flows[0]?.id || "")
  const [made, setMade] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const canMcp = Boolean(!auth || user?.roles?.includes("mcp"))
  const canApi = Boolean(!auth || user?.roles?.includes("api"))

  useEffect(() => {
    api.connect().then(setInfo).catch(() => {})
  }, [])
  useEffect(() => {
    if (!flowId && flows.length) setFlowId(flows[0].id)
  }, [flows, flowId])

  async function makeToken(audience) {
    setBusy(true)
    setError("")
    try {
      setMade(await api.createToken({ name: `${audience.join("+")} token (${new Date().toISOString().slice(0, 10)})`, audience, days: 90 }))
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  const token = made?.token || (auth ? "$AGENTFLOW_TOKEN" : "")
  const authHeader = token ? ` \\\n  -H "Authorization: Bearer ${token}"` : ""
  const flow = flows.find((item) => item.id === flowId)
  const start = `curl -X POST ${origin}/api/flows/${flowId || "<flow id>"}/runs${authHeader} \\
  -H "Content-Type: application/json" \\
  -d '{"input": "Your request", "wait": true, "wait_for_judge": true}'`
  const poll = `curl ${origin}/api/runs/<run id>${authHeader}`
  const chat = `curl -X POST ${origin}/api/flows/${flowId || "<flow id>"}/runs${authHeader} \\
  -H "Content-Type: application/json" \\
  -d '{"input": "And for next week?", "conversation_id": "<from the first reply>", "wait": true}'`
  const config = { url: mcpUrl, ...(made?.audience?.includes("mcp") ? { headers: { Authorization: `Bearer ${made.token}` } } : {}) }
  const snippet = JSON.stringify({ mcpServers: { agentflow: config } }, null, 2)
  const deeplink = `cursor://anysphere.cursor-deeplink/mcp/install?name=agentflow&config=${encodeURIComponent(btoa(JSON.stringify(config)))}`

  return (
    <main className="workspace">
      <div className="section-head">
        <h1>API & MCP</h1>
        <p>Every flow can be called from scripts over REST and from other agents over MCP. Calls run as the user who owns the token, and are traced and judged like chats.</p>
      </div>
      {error ? <p className="banner">{error}</p> : null}

      {auth ? (
        <section className="panel">
          <h2>Token</h2>
          <p className="hint">
            Scripts and most MCP clients need a token. MCP clients that support sign-in (OAuth), such as Cursor and Claude, only need the URL. Manage tokens on
            the <a href="#/access">Access</a> page.
          </p>
          <div className="row">
            {canApi ? (
              <button type="button" className="secondary" disabled={busy} onClick={() => makeToken(["api"])}>
                Make an API token
              </button>
            ) : null}
            {canMcp ? (
              <button type="button" className="secondary" disabled={busy} onClick={() => makeToken(["mcp"])}>
                Make an MCP token
              </button>
            ) : null}
            {!canApi && !canMcp ? <span className="hint">Your account has neither the api nor the mcp role.</span> : null}
          </div>
          {made ? (
            <div className="new-token" role="status">
              <p>
                <strong>Copy this now.</strong> It is not shown again. The snippets below now include it.
              </p>
              <pre className="snippet-code">{made.token}</pre>
              <div className="row">
                <CopyButton text={made.token} />
              </div>
            </div>
          ) : null}
        </section>
      ) : null}

      <section className="panel">
        <div className="sub-head">
          <h2>REST API</h2>
          <a href="/docs" target="_blank" rel="noreferrer">
            Interactive reference
          </a>
        </div>
        <div className="toolbar">
          <label className="hint">Flow</label>
          <select value={flowId} onChange={(event) => setFlowId(event.target.value)}>
            {flows.map((item) => (
              <option key={item.id} value={item.id}>
                {item.name}
              </option>
            ))}
          </select>
          {flow ? <code className="tiny">{flow.id}</code> : null}
        </div>
        <h3>Run and wait for the answer and verdicts</h3>
        <pre className="snippet-code">{start}</pre>
        <div className="row">
          <CopyButton text={start} />
        </div>
        <p className="hint">
          Without <code>wait</code> the call returns at once with status <code>queued</code>; poll the run until it is <code>done</code>:
        </p>
        <pre className="snippet-code">{poll}</pre>
        <h3>Chat: carry on a conversation</h3>
        <pre className="snippet-code">{chat}</pre>
        <p className="hint">
          Send <code>"chat": true</code> on the first call to start a conversation; later calls pass its <code>conversation_id</code>, and the agents see the
          earlier turns.
        </p>
      </section>

      <section className="panel">
        <div className="sub-head">
          <h2>MCP endpoint</h2>
          <span className="row">
            <code>{mcpUrl}</code>
            <CopyButton text={mcpUrl} label="Copy URL" />
          </span>
        </div>
        <p className="hint">Streamable HTTP. Other agents can discover your flows, run them, and read traces and verdicts.</p>
        {info ? (
          <ul className="tool-list">
            {info.tools.map((tool) => (
              <li key={tool.name}>
                <code>{tool.name}</code>
                <span>{tool.description}</span>
              </li>
            ))}
          </ul>
        ) : null}
        <pre className="snippet-code">{snippet}</pre>
        <div className="row">
          <CopyButton text={snippet} label="Copy config" />
          <a className="button secondary" href={deeplink}>
            Add to Cursor
          </a>
        </div>
        {made?.audience?.includes("mcp") ? (
          <pre className="snippet-code">{`claude mcp add --transport http agentflow ${mcpUrl} --header "Authorization: Bearer ${made.token}"`}</pre>
        ) : (
          <pre className="snippet-code">{`claude mcp add --transport http agentflow ${mcpUrl}`}</pre>
        )}
      </section>
      <Peers />
    </main>
  )
}
