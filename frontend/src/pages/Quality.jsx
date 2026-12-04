import { useEffect, useState } from "react"
import { api } from "../api"
import { Verdict, duration, grade, pct } from "../components"

const DIMENSIONS = [
  ["goal_alignment", "Goal"],
  ["intent_fidelity", "Intent"],
  ["role_adherence", "Role"],
  ["quality", "Quality"],
]

function Bar({ value }) {
  if (value === null || value === undefined) return <span className="muted">–</span>
  return (
    <span className="mini-bar" title={pct(value)}>
      <span className={grade(value)} style={{ width: `${Math.round(value * 100)}%` }} />
      <b>{pct(value)}</b>
    </span>
  )
}

export default function Quality({ flows, params }) {
  const [flowId, setFlowId] = useState(params.flow || "")
  const [days, setDays] = useState(30)
  const [data, setData] = useState(null)
  const [error, setError] = useState("")

  useEffect(() => {
    api
      .quality({ flow_id: flowId, days })
      .then(setData)
      .catch((err) => setError(err.message))
  }, [flowId, days])

  const totals = data?.totals || {}
  const judged = (totals.pass || 0) + (totals.warn || 0) + (totals.fail || 0)

  return (
    <main className="workspace quality">
      <div className="section-head">
        <h1>Quality</h1>
        <p>
          How well the agents serve the request. The judge scores every step for goal alignment, fidelity to what the person actually asked, staying in role,
          and quality, and scores each final answer against the original request.
        </p>
      </div>
      <div className="toolbar">
        <select value={flowId} onChange={(event) => setFlowId(event.target.value)} aria-label="Flow">
          <option value="">All flows</option>
          {flows.map((flow) => (
            <option key={flow.id} value={flow.id}>
              {flow.name}
            </option>
          ))}
        </select>
        <select value={days} onChange={(event) => setDays(Number(event.target.value))} aria-label="Period">
          {[1, 7, 30, 90, 365].map((value) => (
            <option key={value} value={value}>
              Last {value} day{value === 1 ? "" : "s"}
            </option>
          ))}
        </select>
      </div>
      {error ? <p className="banner">{error}</p> : null}
      {data ? (
        <>
          <div className="stats">
            <div className="stat">
              <span>Runs</span>
              <strong>{totals.runs}</strong>
              <small>
                {totals.done} done · {totals.failed} failed
              </small>
            </div>
            <div className="stat">
              <span>Answer score</span>
              <strong className={grade(totals.run_score)}>{pct(totals.run_score)}</strong>
              <small>{judged} judged</small>
            </div>
            <div className="stat">
              <span>Verdicts</span>
              <strong>{judged ? `${Math.round(((totals.pass || 0) / judged) * 100)}%` : "–"}</strong>
              <small>
                {totals.pass} pass · {totals.warn} warn · {totals.fail} fail
              </small>
            </div>
            <div className="stat">
              <span>People's ratings</span>
              <strong>
                {totals.up} / {totals.down}
              </strong>
              <small>thumbs up / down</small>
            </div>
            <div className="stat">
              <span>Average run</span>
              <strong>{duration(totals.avg_ms ? Math.round(totals.avg_ms) : null)}</strong>
              <small>{(totals.tokens_in || 0) + (totals.tokens_out || 0)} tokens in all</small>
            </div>
          </div>

          <section className="panel flush">
            <h2 className="panel-title">Agents, weakest first</h2>
            <table className="grid">
              <thead>
                <tr>
                  <th>Agent</th>
                  <th>Flow</th>
                  <th>Steps</th>
                  <th>Score</th>
                  {DIMENSIONS.map(([, label]) => (
                    <th key={label}>{label}</th>
                  ))}
                  <th title="Gate retries">Retries</th>
                  <th>Warn / fail</th>
                </tr>
              </thead>
              <tbody>
                {data.agents.map((item) => (
                  <tr key={`${item.flow_id}:${item.node_id}`}>
                    <td>
                      <strong>{item.name}</strong>
                    </td>
                    <td>
                      <a href={`#/flow/${item.flow_id}/design`}>{item.flow_name}</a>
                    </td>
                    <td>{item.steps}</td>
                    <td>
                      <Bar value={item.score} />
                    </td>
                    {DIMENSIONS.map(([key]) => (
                      <td key={key}>
                        <Bar value={item[key]} />
                      </td>
                    ))}
                    <td>{item.retries || 0}</td>
                    <td>
                      {item.warn || 0} / {item.fail || 0}
                    </td>
                  </tr>
                ))}
                {data.agents.length === 0 ? (
                  <tr>
                    <td colSpan={10} className="muted empty-note">
                      No judged steps in this period.
                    </td>
                  </tr>
                ) : null}
              </tbody>
            </table>
          </section>

          <section className="panel">
            <h2>Recent concerns</h2>
            {data.concerns.length === 0 ? <p className="muted">The judge raised no warnings or failures in this period.</p> : null}
            <ul className="concern-list">
              {data.concerns.map((item) => (
                <li key={item.step_id}>
                  <div className="row">
                    <strong>{item.name}</strong>
                    <span className="muted tiny">{item.flow_name}</span>
                    <Verdict judgement={item.judgement} compact />
                    <span className="spacer" />
                    <a href={`#/runs/${item.run_id}`} className="tiny">
                      Open run
                    </a>
                  </div>
                  <p className="tiny">{item.judgement.reason}</p>
                </li>
              ))}
            </ul>
          </section>
        </>
      ) : null}
    </main>
  )
}
