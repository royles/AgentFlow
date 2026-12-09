import { useState } from "react"
import { ApprovalResult } from "../approvals"
import { Doing, Icon, ModelTurns, Picture, JudgementDetail, Status, Text, Tokens, Verdict, duration, lasting, liveWork, count, runTokens, stepTokens, useNow } from "../components"

const KIND_LABEL = { collaborator: "consulted", subflow: "sub-flow", checkpoint: "approval check" }

// Everything a run did: the run's verdict, then each agent step with its tool calls,
// route, judge verdict and gate retries. Consulted agents sit under the agent that asked.
export default function Trace({ run, onClose }) {
  if (!run) return null
  const steps = run.steps || []
  const children = {}
  for (const step of steps) (children[step.parent_id || ""] ||= []).push(step)
  const top = children[""] || []
  const live = ["queued", "running", "waiting"].includes(run.status)
  const now = useNow(live)
  const busy = liveWork(run)
  return (
    <aside className="trace">
      <header>
        <div>
          <p className="lead">Trace</p>
          <h2>{run.flow_name}</h2>
          <p className="muted">
            <Status status={run.status} outcome={run.outcome} /> · {steps.length} step{steps.length === 1 ? "" : "s"} · {duration(run.elapsed_ms)}
            {" "}· v{run.flow_version}
          </p>
          <RunTokens run={run} />
        </div>
        <div className="row">
          {onClose ? (
            <a className="button ghost small" href={`#/runs/${run.id}`} title="Open this run on its own page">
              Open
            </a>
          ) : null}
          {onClose ? (
            <button type="button" className="ghost icon" onClick={onClose} aria-label="Close trace">
              <Icon name="close" />
            </button>
          ) : null}
        </div>
      </header>
      <div className="trace-body">
        <RunVerdict run={run} />
        {live ? (
          <section className="right-now" aria-live="polite">
            <p className="lead">Right now</p>
            {busy.length ? (
              busy.map(({ step }) => (
                <p key={step.id}>
                  <b>{step.name}</b> <Doing step={step} now={now} />
                </p>
              ))
            ) : (
              <p className="muted">{run.status === "waiting" ? "Waiting for you." : run.status === "queued" ? "Queued, waiting for a free slot." : "Between steps."}</p>
            )}
            <p className="tiny muted">Running for {lasting(now - (run.started_at || run.created_at || now))}</p>
          </section>
        ) : null}
        <ol className="steps-tree">
          {top.map((step) => (
            <StepCard key={step.id} step={step} childrenOf={children} now={now} />
          ))}
          {live ? (
            <li className="step pending">
              <div className="thinking">
                <span />
                <span />
                <span />
              </div>
            </li>
          ) : null}
        </ol>
        {run.error ? <p className="banner">{run.error}</p> : null}
      </div>
    </aside>
  )
}

function RunTokens({ run }) {
  const { agents, judge } = runTokens(run)
  if (!agents[0] && !agents[1] && !judge[0]) return null
  return (
    <p className="tiny muted run-tokens">
      <Tokens sent={agents[0]} received={agents[1]} label="Agents" />
      {judge[0] || judge[1] ? (
        <>
          {" · "}
          <Tokens sent={judge[0]} received={judge[1]} label="Judge" />
        </>
      ) : null}
    </p>
  )
}

function RunVerdict({ run }) {
  const judgement = run.judgement
  if (!judgement) return null
  return (
    <section className="run-verdict">
      <div className="row">
        <strong>Final answer vs the original request</strong>
        <Verdict judgement={judgement} compact />
      </div>
      {judgement.scores ? <JudgementDetail judgement={judgement} /> : null}
    </section>
  )
}

function StepCard({ step, childrenOf, now }) {
  const [open, setOpen] = useState(step.status === "failed" || step.status === "running")
  const nested = childrenOf[step.id] || []
  const calls = step.tool_calls || []
  return (
    <li className={`step ${step.status}`}>
      <div className="step-head">
        <button type="button" className="step-toggle" onClick={() => setOpen(!open)} aria-expanded={open}>
          <Icon name={open ? "chevronDown" : "chevronRight"} size={14} />
          <span className="step-name">{step.name}</span>
          {KIND_LABEL[step.kind] ? <span className="badge">{KIND_LABEL[step.kind]}</span> : null}
          {step.attempt > 1 ? <span className="badge restart">retry {step.attempt - 1}</span> : null}
          {step.route ? (
            <span className="badge route">
              <Icon name="route" size={11} /> {step.route}
            </span>
          ) : null}
          {calls.length ? <span className="badge">{calls.length} tool call{calls.length === 1 ? "" : "s"}</span> : null}
        </button>
        <span className="step-meta">
          {step.status === "running" ? <span className="status running">working</span> : null}
          {step.status === "failed" || step.status === "cancelled" ? <Status status={step.status} /> : null}
          {stepTokens(step)[0] || stepTokens(step)[1] ? (
            <small className="tokens" title={`${stepTokens(step)[0].toLocaleString()} tokens sent, ${stepTokens(step)[1].toLocaleString()} received`}>
              {count(stepTokens(step)[0])} / {count(stepTokens(step)[1])}
            </small>
          ) : null}
          {step.finished_at ? <small>{duration(step.finished_at - step.started_at)}</small> : null}
          <Verdict judgement={step.judgement} compact />
        </span>
      </div>
      {open ? (
        <div className="step-body">
          {step.thoughts?.guard?.links_removed?.length ? (
            <p className="why-note">
              Removed {step.thoughts.guard.links_removed.length} link{step.thoughts.guard.links_removed.length === 1 ? "" : "s"} the agent wrote that no one gave it (
              {[...new Set(step.thoughts.guard.links_removed)].join(", ")}). Links that carry data to outside services are never kept.
            </p>
          ) : null}
          {step.status === "running" ? (
            <p className="step-now">
              <Doing step={step} now={now} />
            </p>
          ) : null}
          <ModelTurns timing={step.thoughts?.timing} judgement={step.judgement} />
          {calls.length ? (
            <div className="calls">
              {calls.map((call, index) => (
                <ToolCall key={call.id || index} call={call} now={now} />
              ))}
            </div>
          ) : null}
          {step.output ? (
            <div className="step-output">
              <Text text={step.output} />
            </div>
          ) : null}
          {step.error ? <p className="why-note">{step.error}</p> : null}
          {step.judgement && step.judgement.scores ? <JudgementDetail judgement={step.judgement} /> : null}
          <details className="prompt">
            <summary>What the agent was given</summary>
            <pre>{step.input}</pre>
          </details>
          {step.model ? <p className="tiny muted">Model {step.model}</p> : null}
        </div>
      ) : null}
      {nested.length ? (
        <ol className="steps-tree nested">
          {nested.map((child) => (
            <StepCard key={child.id} step={child} childrenOf={childrenOf} now={now} />
          ))}
        </ol>
      ) : null}
    </li>
  )
}

function ToolCall({ call, now }) {
  const [open, setOpen] = useState(false)
  const args = JSON.stringify(call.arguments || {})
  return (
    <div className={`call${call.running ? " running" : ""}${call.error ? " error" : ""}${call.rejected ? " rejected" : ""}`}>
      <button type="button" className="call-head" onClick={() => setOpen(!open)} aria-expanded={open}>
        <Icon name={call.source === "agent" ? "users" : call.source === "route" ? "route" : "wrench"} size={12} />
        <code>{call.name}</code>
        <ApprovalResult call={call} />
        {call.reused ? <span className="approval-chip" title="An identical read-only call earlier in this run already had this result">Reused</span> : null}
        <span className="call-args">{args.length > 80 ? `${args.slice(0, 80)}…` : args}</span>
        {call.running ? <small className="call-live">running {lasting(now - call.started_at)}</small> : call.duration_ms !== undefined ? <small>{duration(call.duration_ms)}</small> : null}
      </button>
      {call.media?.length ? (
        <div className="pictures">
          {call.media.map((item) => (
            <Picture key={item.id} id={item.id} />
          ))}
        </div>
      ) : null}
      {open ? (
        <div className="call-body">
          <pre>{JSON.stringify(call.arguments || {}, null, 2)}</pre>
          {call.running ? <p className="tiny muted">Waiting for the result.</p> : <pre className={call.error ? "error" : ""}>{call.result}</pre>}
        </div>
      ) : null}
    </div>
  )
}
