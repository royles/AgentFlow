import { useEffect, useRef, useState } from "react"
import { api } from "./api"
import { Icon, reveal } from "./components"

export const IMPACT = {
  read: { label: "Reads data", tone: "" },
  write: { label: "Changes something", tone: "warn" },
  external: { label: "Reaches outside", tone: "warn" },
  destructive: { label: "Hard to undo", tone: "danger" },
  flow: { label: "Runs another flow", tone: "warn" },
  agent: { label: "Asks another agent", tone: "" },
  checkpoint: { label: "Checks the work", tone: "" },
}

const SCOPES = {
  exact: ["This exact action", "Only this action with these values, in this flow."],
  tool: ["This kind of action, in this flow", "Allowed again only when the request and purpose are the same kind of thing."],
  anywhere: ["This kind of action, in any flow", "As above, in every flow you run."],
}

export function timeLeft(ms, now = Date.now()) {
  const seconds = Math.round((ms - now) / 1000)
  if (seconds <= 0) return "Expired"
  if (seconds < 90) return `Expires in ${seconds} s`
  if (seconds < 5400) return `Expires in ${Math.round(seconds / 60)} min`
  return `Expires in ${Math.round(seconds / 3600)} h`
}

function useNow(period = 15000) {
  const [now, setNow] = useState(Date.now())
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), period)
    return () => clearInterval(timer)
  }, [period])
  return now
}

const show = (value) => (typeof value === "string" ? value : JSON.stringify(value, null, 2))

export function ImpactChip({ impact }) {
  const info = IMPACT[impact] || IMPACT.write
  return <span className={`impact ${info.tone}`}>{info.label}</span>
}

// One request, with the four answers. Accept is the main action; reject is one tap.
// Review sends comments back to the agent, or lets the person fix the values and accept them.
export function ApprovalCard({ approval, onDecided, context }) {
  const [mode, setMode] = useState("")
  const [note, setNote] = useState("")
  const [edits, setEdits] = useState({})
  const [scope, setScope] = useState(approval.grant_scopes?.[0] || "exact")
  const [days, setDays] = useState(30)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const now = useNow()
  const ref = useRef(null)
  const { arguments: args = {} } = approval
  const keys = Object.keys(args)

  useEffect(() => {
    if (mode) ref.current?.querySelector("textarea, input, select")?.focus()
  }, [mode])

  async function answer(decision, extra = {}) {
    setBusy(true)
    setError("")
    try {
      const reply = await api.decideApproval(approval.id, { decision, note: note.trim(), ...extra })
      onDecided?.(reply)
    } catch (err) {
      setError(err.message)
      setBusy(false)
    }
  }

  const changed = Object.fromEntries(Object.entries(edits).filter(([key, value]) => value !== show(args[key])))
  const canAlways = (approval.grant_scopes || []).length > 0
  const left = timeLeft(approval.expires_at, now)

  return (
    <article className={`approval ${approval.impact}`} role="group" aria-label={`Approval needed: ${approval.summary}`} ref={ref}>
      <header>
        <Icon name="shield" size={16} />
        <h3>{approval.summary}</h3>
      </header>
      <div className="approval-meta">
        <ImpactChip impact={approval.impact} />
        {context ? <span className="muted">{approval.flow_name}</span> : null}
        <span className={`muted${left === "Expired" ? " danger-text" : ""}`}>{left}</span>
        {approval.revision ? <span className="muted">Revised {approval.revision} time{approval.revision === 1 ? "" : "s"}</span> : null}
      </div>
      {approval.agent_note ? (
        <p className="approval-note">
          <b>{approval.agent}</b> said: {approval.agent_note}
        </p>
      ) : null}
      {keys.length ? (
        <dl className="approval-args">
          {keys.map((key) => (
            <div key={key}>
              <dt>{key}</dt>
              <dd>
                {mode === "review" && typeof args[key] !== "object" ? (
                  <textarea
                    rows={Math.min(5, Math.max(1, Math.ceil(show(args[key]).length / 60)))}
                    value={edits[key] ?? show(args[key])}
                    onChange={(event) => setEdits({ ...edits, [key]: event.target.value })}
                    aria-label={`Edit ${key}`}
                  />
                ) : (
                  <pre>{show(args[key])}</pre>
                )}
              </dd>
            </div>
          ))}
        </dl>
      ) : null}

      {mode === "review" ? (
        <div className="approval-panel">
          <label>
            <span>What should change?</span>
            <input value={note} onChange={(event) => setNote(event.target.value)} placeholder="Tell the agent how to fix it" maxLength={500} />
          </label>
          <div className="row">
            <button type="button" disabled={busy || !note.trim() || Object.keys(changed).length > 0} onClick={() => answer("review")}>
              Send back to the agent
            </button>
            <button
              type="button"
              className="secondary"
              disabled={busy || Object.keys(changed).length === 0}
              onClick={() => answer("review", { edits: Object.fromEntries(Object.entries(changed).map(([key, value]) => [key, typeof args[key] === "number" && !Number.isNaN(Number(value)) ? Number(value) : value])) })}
            >
              Accept with my edits
            </button>
            <button type="button" className="ghost" onClick={() => setMode("")}>
              Cancel
            </button>
          </div>
        </div>
      ) : null}

      {mode === "always" ? (
        <div className="approval-panel">
          <fieldset>
            <legend>Accept this, and allow it again</legend>
            {approval.grant_scopes.map((key) => (
              <label key={key} className="radio">
                <input type="radio" name={`scope-${approval.id}`} checked={scope === key} onChange={() => setScope(key)} />
                <span>
                  <b>{SCOPES[key][0]}</b>
                  <small>{SCOPES[key][1]}</small>
                </span>
              </label>
            ))}
          </fieldset>
          {approval.impact === "destructive" ? <p className="hint">Hard-to-undo actions can only be allowed one exact time.</p> : null}
          <label>
            <span>For how long</span>
            <select value={days} onChange={(event) => setDays(Number(event.target.value))}>
              <option value={1}>1 day</option>
              <option value={7}>7 days</option>
              <option value={30}>30 days</option>
            </select>
          </label>
          <p className="hint">You can remove permissions at any time on the Approvals page.</p>
          <div className="row">
            <button type="button" disabled={busy} onClick={() => answer("always_accept", { scope, expires_days: days })}>
              Accept and allow
            </button>
            <button type="button" className="ghost" onClick={() => setMode("")}>
              Cancel
            </button>
          </div>
        </div>
      ) : null}

      {mode === "" ? (
        <div className="approval-actions">
          <button type="button" disabled={busy} onClick={() => answer("accept")}>
            <Icon name="check" size={14} /> Accept
          </button>
          {approval.can_review ? (
            <button type="button" className="secondary" disabled={busy} onClick={() => setMode("review")}>
              Review…
            </button>
          ) : null}
          {canAlways ? (
            <button type="button" className="secondary" disabled={busy} onClick={() => setMode("always")}>
              Always accept…
            </button>
          ) : null}
          <button type="button" className="reject" disabled={busy} onClick={() => answer("reject")}>
            Reject
          </button>
        </div>
      ) : null}
      {error ? (
        <p className="banner" role="alert">
          {error}
        </p>
      ) : null}
    </article>
  )
}

// Scroll the list into view when a prompt appears, so a waiting run is never waiting on something off screen.
function useReveal(ids) {
  const ref = useRef(null)
  const seen = useRef("")
  const key = ids.join(",")
  useEffect(() => {
    if (!key || key === seen.current) return
    seen.current = key
    const timer = setTimeout(() => reveal(ref.current), 60)
    return () => clearTimeout(timer)
  }, [key])
  return ref
}

// Several actions asked for in one turn are one request, shown together.
export function ApprovalList({ approvals, onDecided, context }) {
  const ref = useReveal(approvals.map((item) => item.id))
  const groups = []
  for (const item of approvals) {
    const last = groups.at(-1)
    if (last && last[0].group_id === item.group_id) last.push(item)
    else groups.push([item])
  }
  return (
    <div className="approval-list" aria-live="polite" ref={ref} data-prompt={approvals.length ? "" : undefined}>
      {groups.map((group) => (
        <div key={group[0].group_id} className="approval-group">
          {group.length > 1 ? <p className="approval-count">{group.length} actions need your answer</p> : null}
          {group.map((item) => (
            <ApprovalCard key={item.id} approval={item} onDecided={onDecided} context={context} />
          ))}
        </div>
      ))}
    </div>
  )
}

const WORDS = { accepted: "Accepted", auto: "Allowed by a permission", rejected: "Rejected", revised: "Sent back for changes", expired: "No answer", declined: "Not asked (limit reached)", cancelled: "Stopped", pending: "Waiting" }

export function ApprovalResult({ call }) {
  const info = call.approval
  if (!info) return null
  const who = info.by && info.via !== "permission" && info.via !== "system" && info.via !== "limit" ? ` by ${info.by}` : ""
  return (
    <span className={`approval-chip ${info.status}`} title={info.note || undefined}>
      {WORDS[info.status] || info.status}
      {who}
    </span>
  )
}

export function QuestionList({ questions, onAnswered }) {
  const ref = useReveal(questions.map((item) => item.id))
  return (
    <div className="approval-list question-list" aria-live="polite" ref={ref} data-prompt={questions.length ? "" : undefined}>
      {questions.map((item) => (
        <QuestionCard key={item.id} item={item} onAnswered={onAnswered} />
      ))}
    </div>
  )
}

const RESPONSES = [
  ["confirm", "Correct"],
  ["correct", "Not quite"],
  ["unknown", "Don't know"],
]

function QuestionCard({ item, onAnswered }) {
  const [picked, setPicked] = useState([])
  const [text, setText] = useState("")
  const [replies, setReplies] = useState({})
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const assumptions = item.assumptions || []

  function toggle(choice) {
    setPicked((current) => (item.multiple ? (current.includes(choice) ? current.filter((c) => c !== choice) : [...current, choice]) : [choice]))
  }
  const ready = assumptions.length ? assumptions.every((a) => replies[a.id]?.response) : picked.length > 0 || text.trim().length > 0
  const missing = assumptions.filter((a) => replies[a.id]?.response === "correct" && !replies[a.id].text?.trim())

  async function send() {
    if (missing.length) {
      setError("Say what is right instead for each item marked Not quite.")
      return
    }
    setBusy(true)
    setError("")
    try {
      const payload = assumptions.length
        ? { items: assumptions.map((a) => ({ id: a.id, response: replies[a.id].response, text: replies[a.id].text || "" })) }
        : { choices: picked, text }
      await api.answerQuestion(item.id, payload)
      onAnswered?.()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="approval-card question-card">
      <p className="lead">{item.agent ? `${item.agent} asks` : "An agent asks"}</p>
      <p className="question-text">{item.question}</p>
      {assumptions.length ? (
        <ul className="assumptions">
          {assumptions.map((a) => {
            const reply = replies[a.id] || {}
            return (
              <li key={a.id}>
                <p>
                  <b>{a.assumption}</b>
                </p>
                {a.evidence ? <p className="tiny muted">{a.evidence}</p> : null}
                {a.question ? <p className="tiny">{a.question}</p> : null}
                <div className="row">
                  {RESPONSES.map(([value, label]) => (
                    <button
                      key={value}
                      type="button"
                      className={`ghost small answer-option${reply.response === value ? " on" : ""}`}
                      aria-pressed={reply.response === value}
                      onClick={() => {
                        setError("")
                        setReplies({ ...replies, [a.id]: { ...reply, response: value } })
                      }}
                    >
                      {label}
                    </button>
                  ))}
                </div>
                {reply.response === "correct" ? (
                  <input
                    type="text"
                    placeholder="What is right instead?"
                    value={reply.text || ""}
                    aria-invalid={Boolean(error) && !reply.text?.trim()}
                    onChange={(event) => {
                      setError("")
                      setReplies({ ...replies, [a.id]: { ...reply, text: event.target.value } })
                    }}
                  />
                ) : null}
              </li>
            )
          })}
        </ul>
      ) : (
        <>
          {item.choices?.length ? (
            <div className="choices">
              {item.choices.map((choice) => (
                <label key={choice} className={`choice${picked.includes(choice) ? " on" : ""}`}>
                  <input type={item.multiple ? "checkbox" : "radio"} name={item.id} checked={picked.includes(choice)} onChange={() => toggle(choice)} /> {choice}
                </label>
              ))}
            </div>
          ) : null}
          {!item.choices?.length || item.allow_other ? (
            <textarea rows={2} placeholder={item.choices?.length ? "Or say something else" : "Your answer"} value={text} onChange={(event) => setText(event.target.value)} />
          ) : null}
        </>
      )}
      {error ? <p className="why-note">{error}</p> : null}
      <div className="row">
        <button type="button" disabled={!ready || busy} onClick={send}>
          {busy ? "Sending…" : "Send answer"}
        </button>
        {item.expires_at ? <small className="muted">{timeLeft(item.expires_at)}</small> : null}
      </div>
    </section>
  )
}
