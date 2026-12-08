import { useCallback, useEffect, useState } from "react"
import { api } from "../api"
import { ApprovalList, QuestionList } from "../approvals"
import { Icon, Pictures, Status, Text, Verdict, ago, duration, grade, lasting, pct, useNow, when } from "../components"
import { Rating } from "./Chat"
import Trace from "./Trace"

const PAGE = 50

// Polls one after another, never overlapping, so a slow reply cannot pile requests up.
function usePoll(active, load, every) {
  useEffect(() => {
    if (!active) return
    let stop = false
    ;(async () => {
      while (!stop) {
        await new Promise((resolve) => setTimeout(resolve, every))
        if (!stop) await load()
      }
    })()
    return () => {
      stop = true
    }
  }, [active, load, every])
}

export default function Runs({ id, flows, params }) {
  return id ? <RunDetail id={id} /> : <RunList flows={flows} params={params} />
}

function RunList({ flows, params }) {
  const [filters, setFilters] = useState({ flow_id: params.flow || "", status: "", verdict: "", source: "" })
  const [reply, setReply] = useState({ runs: [], total: 0 })
  const [offset, setOffset] = useState(0)
  const [error, setError] = useState("")

  const load = useCallback(
    () =>
      api
        .listRuns({ ...filters, limit: PAGE, offset })
        .then(setReply)
        .catch((err) => setError(err.message)),
    [filters, offset],
  )

  useEffect(() => {
    load()
  }, [load])

  const live = reply.runs.some((run) => ["queued", "running", "waiting"].includes(run.status))
  usePoll(live, load, 2000)

  const set = (key) => (event) => {
    setOffset(0)
    setFilters({ ...filters, [key]: event.target.value })
  }

  return (
    <main className="workspace">
      <div className="section-head">
        <h1>Runs</h1>
        <p>Every run of every flow you can see, from chat, the API, MCP and schedules, with the judge's verdict on the final answer.</p>
      </div>
      <div className="toolbar">
        <select value={filters.flow_id} onChange={set("flow_id")} aria-label="Flow">
          <option value="">All flows</option>
          {flows.map((flow) => (
            <option key={flow.id} value={flow.id}>
              {flow.name}
            </option>
          ))}
        </select>
        <select value={filters.status} onChange={set("status")} aria-label="Status">
          <option value="">Any status</option>
          {["queued", "running", "waiting", "done", "failed", "cancelled"].map((value) => (
            <option key={value}>{value}</option>
          ))}
        </select>
        <select value={filters.verdict} onChange={set("verdict")} aria-label="Verdict">
          <option value="">Any verdict</option>
          {["pass", "warn", "fail"].map((value) => (
            <option key={value}>{value}</option>
          ))}
        </select>
        <select value={filters.source} onChange={set("source")} aria-label="Source">
          <option value="">Any source</option>
          {["ui", "api", "mcp", "schedule", "test"].map((value) => (
            <option key={value}>{value}</option>
          ))}
        </select>
        <span className="spacer" />
        {reply.runs.some((run) => ["queued", "running", "waiting"].includes(run.status)) ? (
          <button
            type="button"
            className="ghost danger"
            onClick={() => {
              if (window.confirm("Stop every run of yours that is still going?")) api.cancelRuns({ flow_id: filters.flow_id || undefined }).then(load).catch((err) => setError(err.message))
            }}
          >
            <Icon name="stop" size={13} /> Stop all running
          </button>
        ) : null}
        <button type="button" className="ghost" onClick={load}>
          <Icon name="refresh" size={14} /> Refresh
        </button>
      </div>
      {error ? <p className="banner">{error}</p> : null}
      <LiveRuns onChange={load} />
      <div className="panel flush">
        <table className="grid runs">
          <thead>
            <tr>
              <th>When</th>
              <th>Flow</th>
              <th>Request</th>
              <th>From</th>
              <th>Status</th>
              <th>Answer</th>
              <th title="Average judge score across the agents' steps">Agents</th>
              <th />
              <th>Took</th>
            </tr>
          </thead>
          <tbody>
            {reply.runs.map((run) => (
              <tr key={run.id} className="clickable" onClick={() => (window.location.hash = `#/runs/${run.id}`)}>
                <td className="nowrap" title={when(run.created_at)}>
                  {ago(run.created_at)}
                </td>
                <td className="nowrap">{run.flow_name}</td>
                <td className="clip">{run.input}</td>
                <td>
                  {run.source}
                  {run.username ? <small className="muted"> · {run.username}</small> : null}
                </td>
                <td>
                  <Status status={run.status} outcome={run.outcome} />
                </td>
                <td onClick={(event) => event.stopPropagation()}>
                  <Verdict judgement={run.judgement} compact />
                </td>
                <td>
                  {run.step_score !== null ? <span className={`score ${grade(run.step_score)}`}>{pct(run.step_score)}</span> : <span className="muted">–</span>}
                  {run.step_fails ? <small className="bad-count"> {run.step_fails} fail</small> : null}
                </td>
                <td className={`center rating ${run.rating}`}>
                  {run.rating ? <Icon name={run.rating === "up" ? "thumbUp" : "thumbDown"} size={13} /> : null}
                </td>
                <td className="nowrap">{duration(run.elapsed_ms)}</td>
              </tr>
            ))}
            {reply.runs.length === 0 ? (
              <tr>
                <td colSpan={9} className="muted empty-note">
                  No runs yet. Chat with a flow, call the API, or schedule one.
                </td>
              </tr>
            ) : null}
          </tbody>
        </table>
      </div>
      {reply.total > PAGE ? (
        <div className="row">
          <button type="button" className="secondary small" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>
            Newer
          </button>
          <span className="muted tiny">
            {offset + 1}–{Math.min(offset + PAGE, reply.total)} of {reply.total}
          </span>
          <button type="button" className="secondary small" disabled={offset + PAGE >= reply.total} onClick={() => setOffset(offset + PAGE)}>
            Older
          </button>
        </div>
      ) : null}
    </main>
  )
}

function doing(run, slots) {
  if (run.status === "queued") return slots && slots.in_use >= slots.total ? `Waiting for a run slot (all ${slots.total} in use), #${run.position} in line` : `In the queue, #${run.position}`
  if (run.status === "waiting") {
    const parts = []
    if (run.approvals) parts.push(`${run.approvals} approval${run.approvals === 1 ? "" : "s"}`)
    if (run.questions) parts.push(`${run.questions} question${run.questions === 1 ? "" : "s"}`)
    return parts.length ? `Waiting for ${parts.join(" and ")}` : "Waiting for a person"
  }
  return run.steps.length ? run.steps.map((step) => step.name || step.kind).join(", ") : "Starting"
}

// Polls whether or not anything is live, so a run started elsewhere (API, MCP, a schedule) shows up here too.
function LiveRuns({ onChange }) {
  const [reply, setReply] = useState(null)
  const [error, setError] = useState("")
  const [offset, setOffset] = useState(0)
  const ids = (reply?.runs || []).map((run) => `${run.id}:${run.status}`).join(",")

  const load = useCallback(
    () =>
      api
        .liveRuns()
        .then((next) => {
          setReply(next)
          setOffset(next.now - Date.now())
          setError("")
        })
        .catch((err) => setError(err.message)),
    [],
  )
  useEffect(() => {
    load()
  }, [load])
  usePoll(true, load, reply?.total ? 1500 : 4000)

  const [seen, setSeen] = useState(ids)
  useEffect(() => {
    if (ids !== seen) {
      setSeen(ids)
      onChange()
    }
  }, [ids, seen, onChange])

  const now = useNow(Boolean(reply?.total)) + offset
  if (!reply) return null
  const { counts } = reply

  return (
    <section className="panel flush live-runs">
      <div className="live-head">
        <p className="lead">
          {reply.total ? <span className="live-dot" aria-hidden="true" /> : null}
          Running now
        </p>
        <span className="muted tiny">
          {reply.total
            ? ["running", "waiting", "queued"]
                .filter((key) => counts[key])
                .map((key) => `${counts[key]} ${key}`)
                .join(" · ")
            : "Nothing is running."}
        </span>
        <span className="spacer" />
        {reply.slots ? (
          <span className="muted tiny" title="Runs that execute at once (AGENTFLOW_RUN_WORKERS). A run waiting for a person gives its slot up.">
            Run slots: {reply.slots.in_use} of {reply.slots.total} in use
          </span>
        ) : null}
      </div>
      {error ? <p className="banner">{error}</p> : null}
      {reply.runs.length ? (
        <table className="grid runs">
          <thead>
            <tr>
              <th>Flow</th>
              <th>Request</th>
              <th>From</th>
              <th>Status</th>
              <th>Doing</th>
              <th>For</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {reply.runs.map((run) => (
              <tr key={run.id} className="clickable" onClick={() => (window.location.hash = `#/runs/${run.id}`)}>
                <td className="nowrap">{run.flow_name}</td>
                <td className="clip">{run.input}</td>
                <td>
                  {run.source}
                  {run.username ? <small className="muted"> · {run.username}</small> : null}
                </td>
                <td>
                  <Status status={run.status} />
                </td>
                <td className="clip">{doing(run, reply.slots)}</td>
                <td className="nowrap" title={run.started_at ? `Started ${when(run.started_at)}` : `Queued ${when(run.created_at)}`}>
                  {lasting(now - (run.started_at || run.created_at))}
                </td>
                <td className="row-actions" onClick={(event) => event.stopPropagation()}>
                  <button type="button" className="ghost small danger" title="Stop this run" onClick={() => api.cancelRun(run.id).then(load).catch((err) => setError(err.message))}>
                    <Icon name="stop" size={12} /> Stop
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
      {reply.total > reply.runs.length ? <p className="muted tiny live-more">Showing the oldest {reply.runs.length} of {reply.total}.</p> : null}
    </section>
  )
}

function RunDetail({ id }) {
  const [run, setRun] = useState(null)
  const [error, setError] = useState("")
  const [judging, setJudging] = useState(false)

  const load = useCallback(() => api.getRun(id).then(setRun).catch((err) => setError(err.message)), [id])
  useEffect(() => {
    load()
  }, [load])

  const pending =
    run &&
    (run.status === "queued" ||
      run.status === "running" ||
      run.status === "waiting" ||
      run.judgement?.pending ||
      (run.steps || []).some((step) => step.judgement?.pending))
  usePoll(Boolean(pending), load, 1000)

  async function rejudge() {
    setJudging(true)
    setError("")
    try {
      setRun(await api.judgeRun(id))
    } catch (err) {
      setError(err.message)
    } finally {
      setJudging(false)
    }
  }

  if (!run) return <main className="workspace">{error ? <p className="banner">{error}</p> : <p className="muted">Loading…</p>}</main>

  return (
    <main className="workspace run-detail">
      <p className="crumb">
        <a href="#/runs">
          <Icon name="chevronLeft" size={14} /> Runs
        </a>
      </p>
      <div className="section-head row">
        <div>
          <h1>{run.flow_name}</h1>
          <p>
            {when(run.created_at)} · from {run.source}
            {run.username ? ` by ${run.username}` : ""} · <Status status={run.status} outcome={run.outcome} />
          </p>
        </div>
        <span className="spacer" />
        {run.status === "queued" || run.status === "running" || run.status === "waiting" ? (
          <button type="button" className="secondary" onClick={() => api.cancelRun(run.id).then(load)}>
            <Icon name="stop" size={13} /> Stop
          </button>
        ) : null}
        {run.status === "done" ? (
          <button type="button" className="secondary" onClick={rejudge} disabled={judging}>
            <Icon name="scale" size={14} /> {judging ? "Judging…" : "Judge again"}
          </button>
        ) : null}
        <a className="button secondary" href={`#/flow/${run.flow_id}${run.conversation_id ? `?chat=${run.conversation_id}` : ""}`}>
          Open chat
        </a>
      </div>
      {error ? <p className="banner">{error}</p> : null}
      {run.status === "waiting" && (run.pending_questions || []).length ? <QuestionList questions={run.pending_questions} onAnswered={load} /> : null}
      {run.status === "waiting" ? <ApprovalList approvals={run.pending_approvals || []} onDecided={load} /> : null}
      {run.outcome === "partial" ? <p className="notice">Some of this was not done: an action was rejected or not answered. The answer says what is left.</p> : null}
      <div className="columns run-columns">
        <div className="run-main">
          <section className="panel">
            <p className="lead">Request</p>
            <p className="pre">{run.input}</p>
          </section>
          <section className="panel">
            <div className="sub-head">
              <p className="lead">Answer</p>
              {run.status === "done" ? <Rating run={run} onUpdate={setRun} /> : null}
            </div>
            {run.status === "done" ? (
              <div className="answer">
                <Text text={run.output} />
                <Pictures run={run} />
              </div>
            ) : (
              <p className="muted">{run.error || "Not finished."}</p>
            )}
            {run.rating_comment ? <p className="why-note">Feedback: {run.rating_comment}</p> : null}
          </section>
        </div>
        <div className="trace-inline">
          <Trace run={run} />
        </div>
      </div>
    </main>
  )
}
