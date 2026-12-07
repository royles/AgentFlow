import { useCallback, useEffect, useState } from "react"
import { api } from "../api"
import { ApprovalList, ImpactChip, QuestionList } from "../approvals"
import { Icon, ago, when } from "../components"

const TABS = [
  ["waiting", "Waiting for you"],
  ["history", "History"],
  ["permissions", "Permissions"],
]

// Loads, then reloads every few seconds, one request at a time, only while the page is visible.
function useLoaded(load, every) {
  const [data, setData] = useState(null)
  const [error, setError] = useState("")
  const refresh = useCallback(
    () =>
      load()
        .then((reply) => {
          setData(reply)
          setError("")
        })
        .catch((err) => setError(err.message)),
    [load],
  )
  useEffect(() => {
    let stop = false
    ;(async () => {
      await refresh()
      while (!stop && every) {
        await new Promise((resolve) => setTimeout(resolve, every))
        if (!stop && !document.hidden) await refresh()
      }
    })()
    return () => {
      stop = true
    }
  }, [refresh, every])
  return [data, error, refresh]
}

export default function Approvals({ params, onChange }) {
  const tab = TABS.some(([key]) => key === params.tab) ? params.tab : "waiting"
  return (
    <main className="workspace">
      <div className="section-head">
        <h1>Approvals</h1>
        <p>Agents ask before they do the things you chose. Answer here, in the chat, or by the channels you set up under Notifications.</p>
      </div>
      <div className="tabs" role="tablist">
        {TABS.map(([key, label]) => (
          <a key={key} role="tab" aria-selected={tab === key} href={`#/approvals${key === "waiting" ? "" : `?tab=${key}`}`} className={tab === key ? "on" : ""}>
            {label}
          </a>
        ))}
        <span className="spacer" />
        <a className="button ghost small" href="#/notifications">
          <Icon name="bell" size={13} /> Notifications
        </a>
      </div>
      {tab === "waiting" ? <Waiting onChange={onChange} /> : null}
      {tab === "history" ? <History /> : null}
      {tab === "permissions" ? <Permissions /> : null}
    </main>
  )
}

function Waiting({ onChange }) {
  const load = useCallback(() => Promise.all([api.listApprovals({ status: "pending" }), api.listQuestions({ status: "pending" })]).then(([a, q]) => ({ ...a, questions: q.questions })), [])
  const [data, error, refresh] = useLoaded(load, 4000)
  const done = () => {
    refresh()
    onChange?.()
  }
  if (!data) return error ? <p className="banner">{error}</p> : <p className="muted">Loading…</p>
  if (data.approvals.length === 0 && data.questions.length === 0) {
    return (
      <div className="panel empty-panel">
        <Icon name="shield" size={22} />
        <p>Nothing is waiting for you.</p>
        <p className="muted">Turn on "Ask first" for a tool on an agent in the designer, and its requests appear here.</p>
      </div>
    )
  }
  return (
    <>
      {error ? <p className="banner">{error}</p> : null}
      <QuestionList questions={data.questions} onAnswered={done} />
      <ApprovalList approvals={data.approvals} onDecided={done} context />
      <p className="hint">
        Runs started from here or from a schedule wait for you.
        {data.approvals[0] ? <> <a href={`#/runs/${data.approvals[0].root_run_id}`}>Open the oldest run</a>.</> : null}
      </p>
    </>
  )
}

const OUTCOME = {
  accepted: "Accepted",
  auto: "Allowed by permission",
  rejected: "Rejected",
  revised: "Sent back",
  expired: "No answer",
  declined: "Not asked",
  cancelled: "Run stopped",
}

function History() {
  const [offset, setOffset] = useState(0)
  const load = useCallback(() => api.listApprovals({ status: "history", limit: 25, offset }), [offset])
  const [data, error] = useLoaded(load, 0)
  if (!data) return error ? <p className="banner">{error}</p> : <p className="muted">Loading…</p>
  if (data.approvals.length === 0) return <p className="muted">No answered requests yet.</p>
  return (
    <>
      <div className="panel flush">
        <table className="grid">
          <thead>
            <tr>
              <th>What</th>
              <th>Flow</th>
              <th>Answer</th>
              <th>When</th>
            </tr>
          </thead>
          <tbody>
            {data.approvals.map((item) => (
              <tr key={item.id}>
                <td className="clip" title={item.summary}>
                  {item.summary} <ImpactChip impact={item.impact} />
                </td>
                <td>
                  <a href={`#/runs/${item.root_run_id}`}>{item.flow_name}</a>
                </td>
                <td>
                  <span className={`approval-chip ${item.status}`}>{OUTCOME[item.status] || item.status}</span>
                  {item.decided_via && item.decided_via !== "system" && item.decided_via !== "permission" ? <small className="muted"> via {item.decided_via}</small> : null}
                  {item.note ? <small className="muted block">{item.note}</small> : null}
                </td>
                <td title={when(item.decided_at || item.created_at)}>{ago(item.decided_at || item.created_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="row pager">
        <button type="button" className="ghost small" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - 25))}>
          Newer
        </button>
        <button type="button" className="ghost small" disabled={offset + 25 >= data.total} onClick={() => setOffset(offset + 25)}>
          Older
        </button>
      </div>
    </>
  )
}

const SCOPE = { exact: "This exact action", tool: "This kind of action, this flow", anywhere: "This kind of action, any flow" }

function Permissions() {
  const load = useCallback(() => api.listGrants(), [])
  const [data, error, refresh] = useLoaded(load, 0)
  const [failed, setFailed] = useState("")
  async function revoke(id) {
    setFailed("")
    try {
      await api.revokeGrant(id)
      refresh()
    } catch (err) {
      setFailed(err.message)
    }
  }
  if (!data) return error ? <p className="banner">{error}</p> : <p className="muted">Loading…</p>
  const active = data.grants.filter((item) => item.active)
  const past = data.grants.filter((item) => !item.active)
  return (
    <>
      <p className="hint">
        When you choose "Always accept", the agent does that kind of thing without asking, but only when it fits what you allowed, and only until it expires. Remove a permission to be asked again.
      </p>
      {failed ? <p className="banner">{failed}</p> : null}
      {active.length === 0 ? <p className="muted">No active permissions.</p> : null}
      {active.length ? (
        <div className="panel flush">
          <table className="grid">
            <thead>
              <tr>
                <th>Allowed</th>
                <th>Where</th>
                <th>Expires</th>
                <th>Used</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {active.map((item) => (
                <tr key={item.id}>
                  <td className="clip" title={item.summary}>
                    <b>{item.tool_name || item.tool_ref}</b>
                    <small className="muted block">{SCOPE[item.scope] || item.scope}</small>
                  </td>
                  <td>{item.scope === "anywhere" ? "Any flow" : item.flow_name}</td>
                  <td title={when(item.expires_at)}>{new Date(item.expires_at).toLocaleDateString()}</td>
                  <td>{item.uses}×</td>
                  <td>
                    <button type="button" className="ghost small" onClick={() => revoke(item.id)}>
                      <Icon name="trash" size={13} /> Remove
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      {past.length ? (
        <details className="advanced">
          <summary>Expired or removed ({past.length})</summary>
          <ul className="plain">
            {past.map((item) => (
              <li key={item.id} className="muted">
                {item.tool_name || item.tool_ref} · {item.flow_name} · {item.revoked ? "removed" : "expired"} · used {item.uses}×
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </>
  )
}
