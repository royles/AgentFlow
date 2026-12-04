import { useCallback, useEffect, useRef, useState } from "react"
import { api } from "../api"
import { Icon, Text, Verdict, ago, duration } from "../components"
import Trace from "./Trace"

const busy = (run) => run.status === "queued" || run.status === "running"
const judging = (run) =>
  run.status === "done" &&
  ((run.judgement && run.judgement.pending) || (run.steps || []).some((step) => step.judgement && step.judgement.pending))

export default function Chat({ id, canEdit, params }) {
  const [flow, setFlow] = useState(null)
  const [error, setError] = useState("")
  const [turns, setTurns] = useState([])
  const [conversation, setConversation] = useState(params.chat || "")
  const [history, setHistory] = useState([])
  const [showHistory, setShowHistory] = useState(false)
  const [text, setText] = useState("")
  const [selected, setSelected] = useState("")
  const [sending, setSending] = useState(false)
  const thread = useRef(null)
  const input = useRef(null)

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

  const pending = turns.filter((run) => busy(run) || judging(run)).map((run) => run.id).join(",")
  useEffect(() => {
    if (!pending) return
    const timer = setInterval(() => {
      for (const runId of pending.split(",")) {
        api
          .getRun(runId)
          .then((run) => setTurns((current) => current.map((item) => (item.id === run.id ? run : item))))
          .catch(() => {})
      }
    }, 1000)
    return () => clearInterval(timer)
  }, [pending])

  useEffect(() => {
    thread.current?.scrollTo({ top: thread.current.scrollHeight, behavior: "smooth" })
  }, [turns.length])

  async function send(event) {
    event?.preventDefault()
    const message = text.trim()
    if (!message || sending) return
    setSending(true)
    setError("")
    try {
      const run = await api.startRun(id, { input: message, conversation_id: conversation || undefined })
      setText("")
      setTurns((current) => [...current, run])
      setSelected(run.id)
      if (!conversation) {
        setConversation(run.conversation_id)
        loadHistory()
      }
    } catch (err) {
      setError(err.message)
    } finally {
      setSending(false)
      input.current?.focus()
    }
  }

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

  const current = turns.find((run) => run.id === selected)

  if (!flow) {
    return <main className="page">{error ? <p className="banner">{error}</p> : <p className="muted">Loading…</p>}</main>
  }

  return (
    <div className={`chat${current ? " with-panel" : ""}`}>
      <section className="chat-main">
        <header className="chat-head">
          <div>
            <h1>{flow.name}</h1>
            <p>{flow.description || flow.goal}</p>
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
            <a className="button ghost" href={`#/schedules?flow=${flow.id}`}>
              <Icon name="calendar" /> Schedule
            </a>
            <a className="button secondary" href={`#/flow/${flow.id}/design`}>
              <Icon name="edit" /> {canEdit ? "Design" : "View design"}
            </a>
          </div>
        </header>
        <div className="thread" ref={thread}>
          <div className="thread-inner">
            {turns.length === 0 ? <Welcome flow={flow} onPick={(value) => setText(value)} /> : null}
            {turns.map((run) => (
              <Turn key={run.id} run={run} active={run.id === selected} onTrace={() => setSelected(run.id === selected ? "" : run.id)} onUpdate={update} />
            ))}
          </div>
        </div>
        <div className="composer-wrap">
          {error ? <p className="banner composer-error">{error}</p> : null}
          <form className="composer" onSubmit={send}>
            <textarea
              ref={input}
              rows={1}
              value={text}
              placeholder={`Ask ${flow.name}…`}
              onChange={(event) => setText(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey) send(event)
              }}
              autoFocus
            />
            <button type="submit" className="send" disabled={!text.trim() || sending} aria-label="Send">
              <Icon name="send" />
            </button>
          </form>
          <p className="keys">
            <kbd>Enter</kbd> to send · <kbd>Shift</kbd>+<kbd>Enter</kbd> for a new line · every agent is judged against your request
          </p>
        </div>
      </section>
      {current ? <Trace run={current} onClose={() => setSelected("")} /> : null}
    </div>
  )
}

function Welcome({ flow }) {
  const agents = (flow.spec?.nodes || []).filter((node) => node.type === "agent")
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
  const running = busy(run)
  const working = (run.steps || []).filter((step) => step.status === "running").map((step) => step.name)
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
            <span className="muted">{working.length ? `${working.join(", ")} working…` : run.status === "queued" ? "Queued…" : "Starting…"}</span>
            <button type="button" className="ghost small" onClick={() => api.cancelRun(run.id).catch(() => {})}>
              <Icon name="stop" size={12} /> Stop
            </button>
          </div>
        ) : null}
        {run.status === "done" ? (
          <div className="answer">
            <Text text={run.output} />
          </div>
        ) : null}
        {run.status === "failed" || run.status === "cancelled" ? <p className="banner">{run.error || run.status}</p> : null}
        <div className="turn-meta">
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
