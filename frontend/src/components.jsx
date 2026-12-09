import { useEffect, useState } from "react"

export function Field({ label, hint, children }) {
  return (
    <label className="field">
      <span>{label}</span>
      {children}
      {hint ? <small>{hint}</small> : null}
    </label>
  )
}

const ICONS = {
  send: "M12 19V5M5 12l7-7 7 7",
  plus: "M12 5v14M5 12h14",
  gear: "M12 15a3 3 0 100-6 3 3 0 000 6zM19.4 15a1.7 1.7 0 00.3 1.8l.1.1a2 2 0 11-2.8 2.8l-.1-.1a1.7 1.7 0 00-1.8-.3 1.7 1.7 0 00-1 1.5V21a2 2 0 11-4 0v-.1a1.7 1.7 0 00-1.1-1.5 1.7 1.7 0 00-1.8.3l-.1.1a2 2 0 11-2.8-2.8l.1-.1a1.7 1.7 0 00.3-1.8 1.7 1.7 0 00-1.5-1H3a2 2 0 110-4h.1a1.7 1.7 0 001.5-1.1 1.7 1.7 0 00-.3-1.8l-.1-.1a2 2 0 112.8-2.8l.1.1a1.7 1.7 0 001.8.3H9a1.7 1.7 0 001-1.5V3a2 2 0 114 0v.1a1.7 1.7 0 001 1.5 1.7 1.7 0 001.8-.3l.1-.1a2 2 0 112.8 2.8l-.1.1a1.7 1.7 0 00-.3 1.8V9a1.7 1.7 0 001.5 1H21a2 2 0 110 4h-.1a1.7 1.7 0 00-1.5 1z",
  close: "M18 6L6 18M6 6l12 12",
  chevronLeft: "M15 18l-6-6 6-6",
  chevronRight: "M9 18l6-6-6-6",
  chevronDown: "M6 9l6 6 6-6",
  cpu: "M9 3v2M15 3v2M9 19v2M15 19v2M3 9h2M3 15h2M19 9h2M19 15h2M7 5h10a2 2 0 012 2v10a2 2 0 01-2 2H7a2 2 0 01-2-2V7a2 2 0 012-2zM9 9h6v6H9z",
  plug: "M9 2v6M15 2v6M6 8h12v4a6 6 0 01-12 0V8zM12 18v4",
  thumbUp: "M7 22H4a2 2 0 01-2-2v-7a2 2 0 012-2h3M7 22V11l4-9a3 3 0 013 3v4h5.6a2 2 0 012 2.3l-1.4 9a2 2 0 01-2 1.7H7z",
  thumbDown: "M17 2h3a2 2 0 012 2v7a2 2 0 01-2 2h-3M17 2v11l-4 9a3 3 0 01-3-3v-4H4.4a2 2 0 01-2-2.3l1.4-9A2 2 0 015.8 2H17z",
  gauge: "M3 3v18h18M7 15l4-4 3 3 5-6",
  history: "M3 12a9 9 0 109-9 9.7 9.7 0 00-6.7 2.8L3 8M3 3v5h5M12 7v5l3 2",
  trash: "M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14",
  lock: "M5 11h14v10H5zM8 11V7a4 4 0 018 0v4",
  globe: "M12 21a9 9 0 100-18 9 9 0 000 18zM3 12h18M12 3a14 14 0 010 18M12 3a14 14 0 000 18",
  flow: "M5 4h4v4H5zM15 16h4v4h-4zM15 4h4v4h-4zM9 6h6M17 8v8M7 8v6a2 2 0 002 2h6",
  play: "M6 4l14 8-14 8V4z",
  stop: "M6 6h12v12H6z",
  calendar: "M4 6h16v14H4zM4 10h16M8 3v4M16 3v4",
  list: "M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01",
  wrench: "M14.7 6.3a4 4 0 00-5.4 5.4L3 18l3 3 6.3-6.3a4 4 0 005.4-5.4l-2.6 2.6-2.4-.6-.6-2.4 2.6-2.6z",
  sparkle: "M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9L12 3zM19 15l.8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8L19 15z",
  check: "M20 6L9 17l-5-5",
  scale: "M12 3v18M7 21h10M5 7h14M5 7l-3 7a3 3 0 006 0L5 7zM19 7l-3 7a3 3 0 006 0l-3-7z",
  agent: "M12 12a4 4 0 100-8 4 4 0 000 8zM4 21a8 8 0 0116 0",
  route: "M6 3v6a3 3 0 003 3h6a3 3 0 013 3v6M18 3l3 3-3 3M6 21l-3-3 3-3",
  users: "M9 11a4 4 0 100-8 4 4 0 000 8zM1 21a8 8 0 0116 0M17 3.1a4 4 0 010 7.8M23 21a8 8 0 00-5-7.4",
  save: "M5 3h11l3 3v15H5zM8 3v6h8V3M8 21v-7h8v7",
  code: "M16 18l6-6-6-6M8 6l-6 6 6 6",
  edit: "M4 20h4L19 9l-4-4L4 16v4zM14 6l4 4",
  refresh: "M21 12a9 9 0 11-3-6.7L21 8M21 3v5h-5",
  layout: "M3 3h7v7H3zM14 3h7v4h-7zM14 10h7v11h-7zM3 13h7v8H3z",
  undo: "M9 14L4 9l5-5M4 9h11a5 5 0 010 10h-3",
  redo: "M15 14l5-5-5-5M20 9H9a5 5 0 000 10h3",
  download: "M12 3v12M7 10l5 5 5-5M5 21h14",
  upload: "M12 15V3M7 8l5-5 5 5M5 21h14",
  shield: "M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6l8-3zM9 12l2 2 4-4",
  bell: "M18 8a6 6 0 10-12 0c0 7-3 9-3 9h18s-3-2-3-9M13.7 21a2 2 0 01-3.4 0",
  eye: "M1 12s4-7 11-7 11 7 11 7-4 7-11 7S1 12 1 12zM12 15a3 3 0 100-6 3 3 0 000 6z",
}

export function Icon({ name, size = 16 }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={ICONS[name]} />
    </svg>
  )
}

// Private items are seen by their owner and admins. Public items are seen and used by
// everyone, and changed only by their owner or an admin. The server enforces this.
export function Sharing({ value, onChange, noun, owner, users, onOwner }) {
  return (
    <fieldset className="sharing">
      <legend>Who can use this {noun}</legend>
      <label>
        <input type="radio" name="visibility" value="private" checked={value === "private"} onChange={() => onChange("private")} />
        <Icon name="lock" size={14} />
        <span>
          <strong>Private</strong> Only you and admins can see it.
        </span>
      </label>
      <label>
        <input type="radio" name="visibility" value="public" checked={value === "public"} onChange={() => onChange("public")} />
        <Icon name="globe" size={14} />
        <span>
          <strong>Public</strong> Everyone can see, chat with and run it. Only the owner and admins can change it.
        </span>
      </label>
      {users ? (
        <Field label="Owner" hint="As an admin you can hand it to another user.">
          <select value={owner} onChange={(event) => onOwner(event.target.value)}>
            {users.some((item) => item.username === owner) ? null : <option value={owner}>{owner}</option>}
            {users.map((item) => (
              <option key={item.username} value={item.username}>
                {item.username}
              </option>
            ))}
          </select>
        </Field>
      ) : null}
    </fieldset>
  )
}

export function SharingBadge({ item, me }) {
  const mine = !me || item.owner === me
  return (
    <span className={`badge ${item.visibility}`} title={mine ? undefined : `Owned by ${item.owner}`}>
      <Icon name={item.visibility === "public" ? "globe" : "lock"} size={11} />
      {item.visibility === "public" ? "Public" : "Private"}
      {mine ? "" : ` · ${item.owner}`}
    </span>
  )
}

export const grade = (score) => (score === null || score === undefined ? "" : score >= 0.75 ? "good" : score >= 0.5 ? "fair" : "poor")
export const pct = (score) => (score === null || score === undefined ? "–" : `${Math.round(score * 100)}`)

const VERDICT_CLASS = { pass: "good", warn: "fair", fail: "poor" }

// The judge's verdict on a step or a run: a chip that opens the reasons.
export function Verdict({ judgement, compact = false }) {
  const [open, setOpen] = useState(false)
  if (!judgement) return null
  if (judgement.pending) return <span className="score scoring">judging…</span>
  if (judgement.error) return <span className="score" title={judgement.error}>not judged</span>
  const label = `${judgement.verdict} · ${pct(judgement.score)}`
  return (
    <span className="verdict">
      <button type="button" className={`score ${VERDICT_CLASS[judgement.verdict] || ""}`} onClick={() => setOpen(!open)} aria-expanded={open} title="Judge's verdict">
        <Icon name="scale" size={11} /> {label}
        {judgement.gate ? ` · try ${judgement.gate.attempt}/${judgement.gate.of}` : ""}
      </button>
      {open && !compact ? <JudgementDetail judgement={judgement} /> : null}
      {open && compact ? (
        <span className="verdict-pop">
          <JudgementDetail judgement={judgement} />
        </span>
      ) : null}
    </span>
  )
}

const DIMENSIONS = {
  goal_alignment: "Goal alignment",
  intent_fidelity: "Intent fidelity",
  role_adherence: "Role adherence",
  quality: "Quality",
  fulfilment: "Fulfils the request",
}

export function JudgementDetail({ judgement }) {
  return (
    <span className="score-details">
      <span className="bars">
        {Object.entries(judgement.scores || {}).map(([key, value]) => (
          <span key={key} className="bar-row">
            <span>{DIMENSIONS[key] || key}</span>
            <span className="meter">
              <span className={grade(value)} style={{ width: `${Math.round(value * 100)}%` }} />
            </span>
            <b>{pct(value)}</b>
          </span>
        ))}
      </span>
      {judgement.reason ? <span className="reason">{judgement.reason}</span> : null}
      {judgement.concerns?.length ? (
        <span className="concerns">
          {judgement.concerns.map((item, index) => (
            <span key={index}>• {item}</span>
          ))}
        </span>
      ) : null}
      {judgement.feedback ? (
        <span className="reason">
          <b>Feedback:</b> {judgement.feedback}
        </span>
      ) : null}
      {judgement.gate ? (
        <span className="tiny muted">
          Gate: needs {pct(judgement.gate.threshold)} · {judgement.gate.passed ? "passed" : "sent back"}
        </span>
      ) : null}
      {judgement.judge_model ? <span className="tiny muted">Judged by {judgement.judge_model}</span> : null}
    </span>
  )
}

export async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch {
    return false
  }
}

export function CopyButton({ text, label = "Copy" }) {
  const [state, setState] = useState("")
  async function onCopy() {
    setState((await copyText(text)) ? "Copied" : "Select and copy")
    setTimeout(() => setState(""), 2000)
  }
  return (
    <button type="button" className="ghost small" onClick={onCopy}>
      {state || label}
    </button>
  )
}

export const when = (ms) => (ms ? new Date(ms).toLocaleString() : "–")
export const duration = (ms) => (ms === null || ms === undefined ? "–" : ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`)

export function ago(ms) {
  if (!ms) return ""
  const seconds = Math.round((Date.now() - ms) / 1000)
  if (seconds < 60) return "just now"
  if (seconds < 3600) return `${Math.round(seconds / 60)} min ago`
  if (seconds < 86400) return `${Math.round(seconds / 3600)} h ago`
  return new Date(ms).toLocaleDateString()
}

const INLINE = /(!\[[^\]]*\]\(media:[\w-]+\)|\*\*[^*]+\*\*|`[^`]+`)/g
const LIST_ITEM = /^\s*(?:[-*•]|\d+[.)])\s+/
const HEADING = /^#{1,4}\s+/

function inline(text) {
  return text.split(INLINE).map((part, index) => {
    const image = part.match(/^!\[([^\]]*)\]\(media:([\w-]+)\)$/)
    if (image) return <Picture key={index} id={image[2]} alt={image[1]} />
    if (part.length > 4 && part.startsWith("**") && part.endsWith("**")) return <strong key={index}>{part.slice(2, -2)}</strong>
    if (part.length > 2 && part.startsWith("`") && part.endsWith("`")) return <code key={index}>{part.slice(1, -1)}</code>
    return part
  })
}

// A small renderer for what chat models usually write: paragraphs, headings, lists, bold and code.
export function Text({ text }) {
  return String(text || "")
    .trim()
    .split(/\n{2,}/)
    .map((block, index) => {
      const lines = block.split("\n")
      if (block.startsWith("```")) return <pre key={index} className="snippet-code">{block.replace(/^```\w*\n?|```$/g, "")}</pre>
      if (lines.length === 1 && HEADING.test(lines[0])) return <h4 key={index}>{inline(lines[0].replace(HEADING, ""))}</h4>
      if (lines.every((line) => LIST_ITEM.test(line))) {
        const ordered = /^\s*\d/.test(lines[0])
        const items = lines.map((line, i) => <li key={i}>{inline(line.replace(LIST_ITEM, ""))}</li>)
        return ordered ? <ol key={index}>{items}</ol> : <ul key={index}>{items}</ul>
      }
      return (
        <p key={index}>
          {lines.map((line, i) => (
            <span key={i}>
              {i ? <br /> : null}
              {inline(HEADING.test(line) ? line.replace(HEADING, "") : line)}
            </span>
          ))}
        </p>
      )
    })
}

export function Status({ status, outcome }) {
  const shown = status === "done" && outcome === "partial" ? "partial" : status
  const title = shown === "partial" ? "Finished, but something was not done because an action was refused or not answered." : shown === "waiting" ? "Waiting for a person to answer." : undefined
  return (
    <span className={`status ${shown}`} title={title}>
      {shown}
    </span>
  )
}

export function useNow(active) {
  const [now, setNow] = useState(Date.now())
  useEffect(() => {
    if (!active) return undefined
    setNow(Date.now())
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [active])
  return now
}

export const lasting = (ms) => {
  const seconds = Math.max(0, Math.floor(ms / 1000))
  return seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m ${String(seconds % 60).padStart(2, "0")}s`
}

// What one running step is doing this moment: the model it is waiting on, or the tool call in flight.
export function doing(step) {
  if (!step || step.status !== "running") return null
  const activity = step.thoughts?.activity
  const running = (step.tool_calls || []).filter((item) => item.running)
  const call = running.at(-1)
  if (running.length > 1 && (!activity || activity.kind === "tool")) {
    return { text: `Running ${running.length} tools at once`, detail: [...new Set(running.map((item) => item.name))].join(", "), since: call.started_at || activity?.since, kind: "tool" }
  }
  if (call && (!activity || activity.kind === "tool")) {
    const args = JSON.stringify(call.arguments || {})
    const text = call.name === "ask_user" ? "Waiting for your answer" : `Calling ${call.name}`
    return { text, detail: call.name === "ask_user" ? "" : args.length > 90 ? `${args.slice(0, 90)}…` : args, since: call.started_at || activity?.since, kind: "tool" }
  }
  if (!activity) return { text: "Starting", detail: "", since: step.started_at, kind: "model" }
  if (activity.kind === "prepare") return { text: activity.label || "Getting ready", detail: "", since: activity.since, kind: "prepare" }
  if (activity.kind === "approval") return { text: "Waiting for an approval", detail: "", since: activity.since, kind: "approval" }
  if (activity.label === "self-review") return { text: "Checking its own answer", detail: "", since: activity.since, kind: "model" }
  const progress = activity.progress || {}
  const model = activity.label || ""
  const sent = progress.chars ? `${Number(progress.chars).toLocaleString()} characters sent` : ""
  if (progress.queued) return { text: "Waiting for a turn with the model", detail: `${model} · ${progress.limit} calls at once (AGENTFLOW_MODEL_CONCURRENCY)`, since: activity.since, kind: "model" }
  if (progress.retry) return { text: "Model busy, retrying", detail: `${model} · ${progress.reason}, retry ${progress.retry} of ${progress.of}`, since: activity.since, kind: "model" }
  if (progress.phase === "sending") return { text: "Sending the context to the model", detail: [model, sent].filter(Boolean).join(" · "), since: activity.since, kind: "model" }
  if (progress.tokens) {
    const what = progress.thinking ? "Model thinking" : "Response started, model writing"
    return { text: what, detail: `${model} · ~${progress.tokens.toLocaleString()} tokens so far${progress.first_token_s != null ? `, first after ${progress.first_token_s}s` : ""}`, since: activity.since, kind: "model" }
  }
  if (progress.phase === "sent") return { text: "Context sent, waiting for the first token", detail: [model, sent].filter(Boolean).join(" · "), since: activity.since, kind: "model" }
  return { text: "Waiting for the model", detail: model, since: activity.since, kind: "model" }
}

export function liveWork(run) {
  return (run.steps || []).map((step) => ({ step, now: doing(step) })).filter((item) => item.now)
}

export const count = (n) => {
  const value = n || 0
  return value >= 100000 ? `${Math.round(value / 1000)}k` : value >= 10000 ? `${(value / 1000).toFixed(1)}k` : value.toLocaleString()
}

// [sent, received] for one step. A running step has no totals yet, so they are added up from its finished model turns.
export function stepTokens(step) {
  const turns = step.thoughts?.timing?.model_turns || []
  const fromTurns = turns.reduce((sum, turn) => [sum[0] + (turn.tokens_in || 0), sum[1] + (turn.tokens_out || 0)], [0, 0])
  return step.status === "running" || (!step.tokens_in && !step.tokens_out) ? fromTurns : [step.tokens_in || 0, step.tokens_out || 0]
}

const judged = (judgement) => [judgement?.tokens?.input || 0, judgement?.tokens?.output || 0]

// [sent, received] by the agents, and by the judge, for a whole run.
export function runTokens(run) {
  const steps = run.steps || []
  const done = !["queued", "running", "waiting"].includes(run.status) && (run.tokens_in || run.tokens_out)
  const agents = done ? [run.tokens_in || 0, run.tokens_out || 0] : steps.map(stepTokens).reduce((sum, item) => [sum[0] + item[0], sum[1] + item[1]], [0, 0])
  const judge = [run.judgement, ...steps.map((step) => step.judgement)].map(judged).reduce((sum, item) => [sum[0] + item[0], sum[1] + item[1]], [0, 0])
  return { agents, judge }
}

export function Tokens({ sent, received, label = "" }) {
  if (!sent && !received) return null
  return (
    <span className="tokens" title={`${label ? `${label}: ` : ""}${(sent || 0).toLocaleString()} tokens sent to the model, ${(received || 0).toLocaleString()} received`}>
      {label ? `${label} ` : ""}
      {count(sent)} sent · {count(received)} received
    </span>
  )
}

// One row per model turn: how long it took, how long until the first token, and the tokens sent and received.
export function ModelTurns({ timing, judgement }) {
  const turns = timing?.model_turns || []
  const anyCached = turns.some((turn) => turn.tokens_cached)
  const judge = judged(judgement)
  if (!turns.length && !judge[0]) return null
  return (
    <div className="model-turns">
      {turns.length ? (
        <p className="tiny muted">
          Model {duration(timing.model_ms)} over {turns.length} turn{turns.length === 1 ? "" : "s"} · tools {duration(timing.tool_ms)}
        </p>
      ) : null}
      {turns.length ? (
        <table className="grid compact">
          <thead>
            <tr>
              <th>Turn</th>
              <th>Took</th>
              <th title="Time until the model sent its first token: long waits here mean a busy server or a long prompt">First token</th>
              <th>Sent</th>
              {anyCached ? <th title="Tokens sent that the model server read from its prompt cache, so it did not have to process them again">Cached</th> : null}
              <th>Received</th>
              <th>Tool calls</th>
            </tr>
          </thead>
          <tbody>
            {turns.map((turn, index) => (
              <tr key={index}>
                <td>{turn.turn}</td>
                <td>{duration(turn.ms)}</td>
                <td>{turn.first_token_ms != null ? duration(turn.first_token_ms) : "–"}</td>
                <td>{turn.tokens_in != null ? count(turn.tokens_in) : "–"}</td>
                {anyCached ? <td>{turn.tokens_cached ? count(turn.tokens_cached) : "–"}</td> : null}
                <td>{turn.tokens_out != null ? count(turn.tokens_out) : "–"}</td>
                <td>{turn.tool_calls || "–"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
      {timing?.context_saved_chars ? (
        <p className="tiny muted">{count(timing.context_saved_chars)} characters not re-sent to the model: repeated results and spacing. Nothing was cut.</p>
      ) : null}
      {judge[0] || judge[1] ? (
        <p className="tiny muted">
          <Tokens sent={judge[0]} received={judge[1]} label="Judge" />
        </p>
      ) : null}
    </div>
  )
}

// Bring a question or approval into view: the whole card when it fits, otherwise its top.
export function reveal(element) {
  if (!element) return
  const tall = element.getBoundingClientRect().height > window.innerHeight * 0.8
  element.scrollIntoView({ block: tall ? "start" : "nearest", behavior: "smooth" })
}

export const revealPrompt = () => reveal(document.querySelector("[data-prompt]"))

export function Doing({ step, now: tick }) {
  const item = doing(step)
  if (!item) return null
  const asking = item.kind === "approval" || item.text === "Waiting for your answer"
  return (
    <span className={`doing ${item.kind}`}>
      <span className="doing-dot" />
      <strong>{item.text}</strong>
      {item.detail ? <code>{item.detail}</code> : null}
      {item.since ? <small>{lasting(tick - item.since)}</small> : null}
      {asking && document.querySelector("[data-prompt]") ? (
        <button type="button" className="small" onClick={revealPrompt}>
          Show it
        </button>
      ) : null}
    </span>
  )
}

export function Picture({ id, alt = "" }) {
  const src = `/api/media/${id}`
  return (
    <a className="picture" href={src} target="_blank" rel="noreferrer" title="Open full size">
      <img src={src} alt={alt || "Image returned by a tool"} loading="lazy" />
    </a>
  )
}

export const mediaOf = (steps) => (steps || []).flatMap((step) => (step.tool_calls || []).flatMap((call) => call.media || []))

// Images tools returned that the answer does not already show inline.
export function Pictures({ run }) {
  const shown = String(run.output || "")
  const loose = mediaOf(run.steps).filter((item) => !shown.includes(`media:${item.id}`))
  if (!loose.length) return null
  return (
    <div className="pictures">
      {loose.map((item) => (
        <Picture key={item.id} id={item.id} />
      ))}
    </div>
  )
}
