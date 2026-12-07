import { useCallback, useEffect, useRef, useState } from "react"
import { api, paths, peek } from "../api"
import { ApprovalList, QuestionList } from "../approvals"
import { acceptedChannels, joinNames, CHANNEL_LABEL } from "../channels"
import { Doing, Icon, Pictures, Status, Text, Verdict, ago, duration, liveWork, useNow } from "../components"
import Trace from "./Trace"

const busy = (run) => run.status === "queued" || run.status === "running" || run.status === "waiting"
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
// Stop watching a judge that has not answered in this long; the run's page can judge it again.
const JUDGE_PATIENCE_MS = 5 * 60 * 1000
const judging = (run) =>
  run.status === "done" &&
  ((run.judgement && run.judgement.pending) || (run.steps || []).some((step) => step.judgement && step.judgement.pending))

export default function Chat({ id, summary, canEdit, params }) {
  const [flow, setFlow] = useState(() => peek(paths.flow(id)) || null)
  const [error, setError] = useState("")
  const [turns, setTurns] = useState(() => (params.chat && peek(paths.conversation(params.chat))?.runs) || [])
  const [conversation, setConversation] = useState(params.chat || "")
  const [history, setHistory] = useState(() => peek(paths.conversations(id))?.conversations || [])
  const [showHistory, setShowHistory] = useState(false)
  const [text, setText] = useState("")
  const [selected, setSelected] = useState("")
  const [sending, setSending] = useState(false)
  const [stopping, setStopping] = useState(false)
  const thread = useRef(null)
  const input = useRef(null)
  const live = turns.filter((run) => !run.sending && busy(run))

  useEffect(() => {
    localStorage.setItem("agentflow:last-flow", id)
    api
      .getFlow(id)
      .then(setFlow)
      .catch((err) => setError(err.message))
  }, [id])

  const loadHistory = useCallback(() => api.listConversations(id).then((reply) => setHistory(reply.conversations)).catch(() => {}), [id])
  useEffect(() => {
    loadHistory()
  }, [loadHistory])

  useEffect(() => {
    if (!params.chat) return
    api
      .getConversation(params.chat)
      .then((reply) => {
        setConversation(reply.id)
        setTurns(reply.runs)
        setSelected(reply.runs.at(-1)?.id || "")
      })
      .catch((err) => setError(err.message))
  }, [params.chat])

  // One request at a time for every unfinished turn, so watching never crowds out other requests.
  const pending = turns
    .filter((run) => !run.sending && (busy(run) || judging(run)))
    .map((run) => run.id)
    .join(",")
  useEffect(() => {
    if (!pending) return
    const controller = new AbortController()
    const started = Date.now()
    let delay = 400
    ;(async () => {
      while (!controller.signal.aborted) {
        await sleep(delay)
        if (controller.signal.aborted) return
        try {
          const reply = await api.getRuns(pending.split(","), controller.signal)
          const byId = Object.fromEntries(reply.runs.map((run) => [run.id, run]))
          setTurns((current) => current.map((item) => byId[item.id] || item))
          const running = reply.runs.some(busy)
          if (!running && Date.now() - started > JUDGE_PATIENCE_MS) return
          delay = reply.runs.some((run) => run.status === "waiting") ? 1500 : running ? 700 : 2000
        } catch {
          delay = Math.min(delay * 2, 10000)
        }
      }
    })()
    return () => controller.abort()
  }, [pending])

  useEffect(() => {
    thread.current?.scrollTo({ top: thread.current.scrollHeight, behavior: "smooth" })
  }, [turns.length])

  const accepted = acceptedChannels(flow?.spec)
  const acceptsUx = accepted.includes("ux")

  async function send(event) {
    event?.preventDefault()
    const message = text.trim()
    if (!message || sending || !acceptsUx) return
    setSending(true)
    setError("")
    const placeholder = { id: `sending-${Date.now()}`, input: message, status: "queued", steps: [], sending: true }
    setText("")
    setTurns((current) => [...current, placeholder])
    try {
      const run = await api.startRun(id, { input: message, conversation_id: conversation || undefined })
      setTurns((current) => current.map((item) => (item.id === placeholder.id ? run : item)))
      setSelected(run.id)
      if (!conversation) {
        setConversation(run.conversation_id)
        loadHistory()
      }
    } catch (err) {
      setTurns((current) => current.filter((item) => item.id !== placeholder.id))
      setText((current) => current || message)
      setError(err.message)
    } finally {
      setSending(false)
      input.current?.focus()
    }
  }

  async function stop() {
    if (!live.length || stopping) return
    setStopping(true)
    try {
      await Promise.all(live.map((run) => api.cancelRun(run.id)))
      const reply = await api.getRuns(live.map((run) => run.id))
      const byId = Object.fromEntries(reply.runs.map((run) => [run.id, run]))
      setTurns((current) => current.map((item) => byId[item.id] || item))
    } catch (err) {
      setError(err.message)
    } finally {
      setStopping(false)
      input.current?.focus()
    }
  }

  const stopRef = useRef(stop)
  stopRef.current = stop
  const anyLive = live.length > 0
  useEffect(() => {
    if (!anyLive) return
    const onKey = (event) => {
      if (event.key === "Escape" && !event.defaultPrevented && !document.querySelector("dialog[open], [role=dialog]")) stopRef.current()
    }
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  }, [anyLive])

  function newChat() {
    setTurns([])
    setConversation("")
    setSelected("")
    if (params.chat) window.location.hash = `#/flow/${id}`
    input.current?.focus()
  }

  function openChat(conversationId) {
    setShowHistory(false)
    window.location.hash = `#/flow/${id}?chat=${conversationId}`
  }

  async function removeChat(conversationId) {
    await api.deleteConversation(conversationId).catch(() => {})
    if (conversationId === conversation) newChat()
    loadHistory()
  }

  function update(run) {
    setTurns((current) => current.map((item) => (item.id === run.id ? run : item)))
  }

  const current = turns.find((run) => run.id === selected && !run.sending)
  const shown = flow || (summary ? { ...summary, spec: null } : null)

  if (!shown) {
    return <main className="page">{error ? <p className="banner">{error}</p> : <p className="muted">Loading…</p>}</main>
  }

  return (
    <div className={`chat${current ? " with-panel" : ""}`}>
      <section className="chat-main">
        <header className="chat-head">
          <div>
            <h1>{shown.name}</h1>
            <p>{shown.description || shown.goal}</p>
          </div>
          <div className="row">
            <div className="history-wrap">
              <button type="button" className="ghost" onClick={() => setShowHistory(!showHistory)} aria-expanded={showHistory}>
                <Icon name="history" /> Chats
              </button>
              {showHistory ? (
                <>
                  <div className="history-backdrop" onClick={() => setShowHistory(false)} />
                  <ul className="history">
                    {history.length === 0 ? <li className="muted small-note">No saved chats yet.</li> : null}
                    {history.map((item) => (
                      <li key={item.id} className={item.id === conversation ? "current" : ""}>
                        <button type="button" className="open" onClick={() => openChat(item.id)}>
                          <span className="title">{item.title}</span>
                          <small>
                            {item.turns} turn{item.turns === 1 ? "" : "s"} · {ago(item.updated_at)}
                          </small>
                        </button>
                        <button type="button" className="ghost icon" onClick={() => removeChat(item.id)} aria-label="Delete chat">
                          <Icon name="trash" size={14} />
                        </button>
                      </li>
                    ))}
                  </ul>
                </>
              ) : null}
            </div>
            <button type="button" className="ghost" onClick={newChat}>
              <Icon name="plus" /> New chat
            </button>
            <a className="button ghost" href={`#/schedules?flow=${shown.id}`}>
              <Icon name="calendar" /> Schedule
            </a>
            <a className="button secondary" href={`#/flow/${shown.id}/design`}>
              <Icon name="edit" /> {canEdit ? "Design" : "View design"}
            </a>
          </div>
        </header>
        <div className="thread" ref={thread}>
          <div className="thread-inner">
            {turns.length === 0 ? <Welcome flow={shown} /> : null}
            {turns.map((run) => (
              <Turn key={run.id} run={run} active={run.id === selected} onTrace={() => setSelected(run.id === selected ? "" : run.id)} onUpdate={update} />
            ))}
          </div>
        </div>
        <div className="composer-wrap">
          {error ? <p className="banner composer-error">{error}</p> : null}
          {flow && !acceptsUx ? (
            <p className="banner composer-error">
              This flow does not take requests from chat. Its requests can come from {joinNames(accepted.map((id) => CHANNEL_LABEL[id]))}.
            </p>
          ) : null}
          <form className="composer" onSubmit={send}>
            <textarea
              ref={input}
              rows={1}
              value={text}
              placeholder={acceptsUx ? `Ask ${shown.name}…` : "Chat is off for this flow"}
              disabled={!acceptsUx}
              onChange={(event) => setText(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey) send(event)
              }}
              autoFocus
            />
            {anyLive && !text.trim() ? (
              <button type="button" className="send stop" onClick={stop} disabled={stopping} aria-label="Stop" title="Stop (Esc)">
                <Icon name="stop" size={14} />
              </button>
            ) : (
              <button type="submit" className="send" disabled={!text.trim() || sending || !acceptsUx} aria-label="Send">
                <Icon name="send" />
              </button>
            )}
          </form>
          <p className="keys">
            <kbd>Enter</kbd> to send · <kbd>Shift</kbd>+<kbd>Enter</kbd> for a new line{anyLive ? <> · <kbd>Esc</kbd> to stop</> : " · every agent is judged against your request"}
          </p>
        </div>
      </section>
      {current ? <Trace run={current} onClose={() => setSelected("")} /> : null}
    </div>
  )
}

function Welcome({ flow }) {
  const agents = flow.spec
    ? flow.spec.nodes.filter((node) => node.type === "agent")
    : (flow.agents || []).map((name) => ({ id: name, data: { name, role: "" } }))
  return (
    <div className="empty-state">
      <h2>{flow.name}</h2>
      {flow.goal ? (
        <p className="goal">
          <b>Goal:</b> {flow.goal}
        </p>
      ) : null}
      <div className="agent-chips">
        {agents.map((node) => (
          <span key={node.id} className="agent-chip" title={node.data.role}>
            <Icon name="agent" size={12} /> {node.data.name}
          </span>
        ))}
      </div>
      <p className="muted">Send a request. Each agent's work and the judge's verdicts appear in the trace.</p>
    </div>
  )
}

function Turn({ run, active, onTrace, onUpdate }) {
  const [stopping, setStopping] = useState(false)
  const running = busy(run)
  const waiting = run.status === "waiting"
  const working = liveWork(run)
  const now = useNow(running)
  return (
    <div className="turn">
      <div className="question">{run.input}</div>
      <div className="reply">
        {running ? (
          <div className="working">
            <div className="thinking">
              <span />
              <span />
              <span />
            </div>
            <span className="muted">
              {run.sending ? "Sending…" : waiting ? "Waiting for your answer…" : working.length ? null : run.status === "queued" ? "Queued…" : "Starting…"}
              {!waiting && !run.sending
                ? working.map(({ step }) => (
                    <span key={step.id} className="doing-line">
                      <b>{step.name}</b> <Doing step={step} now={now} />
                    </span>
                  ))
                : null}
            </span>
            {run.sending ? null : (
              <button
                type="button"
                className="ghost small"
                disabled={stopping}
                onClick={() => {
                  setStopping(true)
                  api
                    .cancelRun(run.id)
                    .then(() => api.getRun(run.id))
                    .then(onUpdate)
                    .catch(() => {})
                    .finally(() => setStopping(false))
                }}
              >
                <Icon name="stop" size={12} /> {stopping ? "Stopping…" : "Stop"}
              </button>
            )}
          </div>
        ) : null}
        {waiting && (run.pending_questions || []).length ? (
          <QuestionList questions={run.pending_questions} onAnswered={() => api.getRun(run.id).then(onUpdate).catch(() => {})} />
        ) : null}
        {waiting ? <ApprovalList approvals={run.pending_approvals || []} onDecided={() => api.getRun(run.id).then(onUpdate).catch(() => {})} /> : null}
        {run.status === "done" ? (
          <div className="answer">
            {run.outcome === "partial" ? <p className="partial-note"><Status status="done" outcome="partial" /> Not everything was done, because an action was rejected or not answered.</p> : null}
            <Text text={run.output} />
            <Pictures run={run} />
          </div>
        ) : null}
        {run.status === "cancelled" ? (
          <p className="stopped-note">
            <Icon name="stop" size={11} /> Stopped
            {(run.steps || []).filter((step) => step.status === "done").length
              ? `. ${(run.steps || []).filter((step) => step.status === "done").length} step(s) finished first; see the trace.`
              : "."}
          </p>
        ) : null}
        {run.status === "failed" ? <p className="banner">{run.error || run.status}</p> : null}
        <div className="turn-meta" hidden={run.sending}>
          <Verdict judgement={run.judgement} compact />
          <button type="button" className={`ghost small${active ? " on" : ""}`} onClick={onTrace}>
            <Icon name="flow" size={13} /> Trace · {(run.steps || []).length} step{(run.steps || []).length === 1 ? "" : "s"}
          </button>
          {!running ? <small className="muted">{duration(run.elapsed_ms)}</small> : null}
          <span className="spacer" />
          {run.status === "done" ? <Rating run={run} onUpdate={onUpdate} /> : null}
        </div>
      </div>
    </div>
  )
}

export function Rating({ run, onUpdate }) {
  const [comment, setComment] = useState(run.rating_comment || "")
  const [asking, setAsking] = useState(false)

  async function rate(value) {
    const next = run.rating === value ? "none" : value
    const updated = await api.rateRun(run.id, next, next === "down" ? comment : "").catch(() => null)
    if (updated) onUpdate(updated)
    setAsking(next === "down")
  }

  async function saveComment(event) {
    event.preventDefault()
    const updated = await api.rateRun(run.id, "down", comment).catch(() => null)
    if (updated) onUpdate(updated)
    setAsking(false)
  }

  return (
    <span className="feedback-inline">
      <span className="thumbs">
        <button type="button" className={`thumb up${run.rating === "up" ? " on" : ""}`} onClick={() => rate("up")} aria-label="Good answer">
          <Icon name="thumbUp" size={15} />
        </button>
        <button type="button" className={`thumb down${run.rating === "down" ? " on" : ""}`} onClick={() => rate("down")} aria-label="Bad answer">
          <Icon name="thumbDown" size={15} />
        </button>
      </span>
      {asking ? (
        <form className="comment" onSubmit={saveComment}>
          <input value={comment} onChange={(event) => setComment(event.target.value)} placeholder="What was wrong?" autoFocus />
          <button type="submit" className="small">
            Save
          </button>
        </form>
      ) : null}
    </span>
  )
}
