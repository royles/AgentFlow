import { useCallback, useEffect, useState } from "react"
import { api } from "../api"
import { Field, Icon, Status, when } from "../components"

const PRESETS = [
  ["0 9 * * 1-5", "Weekdays at 09:00"],
  ["0 8 * * 1", "Mondays at 08:00"],
  ["0 * * * *", "Every hour"],
  ["*/15 * * * *", "Every 15 minutes"],
  ["0 18 * * *", "Every day at 18:00"],
  ["0 9 1 * *", "First of the month at 09:00"],
]

const localZone = () => Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC"
const empty = (flowId) => ({ id: "", flow_id: flowId || "", name: "", cron: "0 9 * * 1-5", timezone: localZone(), input: "", enabled: true })

export default function Schedules({ flows, params }) {
  const [items, setItems] = useState([])
  const [form, setForm] = useState(() => empty(params.flow))
  const [preview, setPreview] = useState(null)
  const [error, setError] = useState("")
  const [notice, setNotice] = useState("")

  const load = useCallback(() => api.listSchedules().then((reply) => setItems(reply.schedules)).catch((err) => setError(err.message)), [])
  useEffect(() => {
    load()
  }, [load])

  useEffect(() => {
    if (!form.flow_id && flows.length) setForm((current) => ({ ...current, flow_id: flows[0].id }))
  }, [flows, form.flow_id])

  useEffect(() => {
    const timer = setTimeout(() => {
      api
        .previewSchedule(form.cron, form.timezone)
        .then((reply) => setPreview({ next: reply.next }))
        .catch((err) => setPreview({ error: err.message }))
    }, 300)
    return () => clearTimeout(timer)
  }, [form.cron, form.timezone])

  async function run(action, message) {
    setError("")
    setNotice("")
    try {
      await action()
      if (message) setNotice(message)
      load()
    } catch (err) {
      setError(err.message)
    }
  }

  function submit(event) {
    event.preventDefault()
    const { id, ...payload } = form
    run(async () => {
      if (id) await api.updateSchedule(id, payload)
      else await api.createSchedule(payload)
      setForm(empty(form.flow_id))
    }, id ? "Schedule saved." : "Schedule created.")
  }

  const set = (key) => (event) => setForm({ ...form, [key]: event.target.type === "checkbox" ? event.target.checked : event.target.value })

  return (
    <main className="workspace">
      <div className="section-head">
        <h1>Schedules</h1>
        <p>Run a flow on a timetable with a fixed request, such as a weekday morning briefing. Runs happen as the schedule's owner and are judged like any other.</p>
      </div>
      {error ? <p className="banner">{error}</p> : null}
      {notice ? <p className="notice">{notice}</p> : null}

      <div className="columns schedule-columns">
        <form className="panel" onSubmit={submit}>
          <h2>{form.id ? "Edit schedule" : "New schedule"}</h2>
          <Field label="Flow">
            <select value={form.flow_id} onChange={set("flow_id")} required>
              {flows.map((flow) => (
                <option key={flow.id} value={flow.id}>
                  {flow.name}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Name">
            <input value={form.name} onChange={set("name")} placeholder="Morning briefing" maxLength={80} />
          </Field>
          <Field label="Request" hint="Sent to the flow each time, as if typed in the chat.">
            <textarea rows={3} value={form.input} onChange={set("input")} required placeholder="Summarise what changed in our market since yesterday." />
          </Field>
          <div className="split">
            <Field label="When (cron)" hint="minute hour day month weekday">
              <input value={form.cron} onChange={set("cron")} required className="mono" />
            </Field>
            <Field label="Time zone">
              <input value={form.timezone} onChange={set("timezone")} placeholder="Europe/London" />
            </Field>
          </div>
          <div className="chips">
            {PRESETS.map(([expression, label]) => (
              <button key={expression} type="button" className={`chip${form.cron === expression ? " on" : ""}`} onClick={() => setForm({ ...form, cron: expression })}>
                {label}
              </button>
            ))}
          </div>
          <div className="preview-times">
            {preview?.error ? <p className="why-note">{preview.error}</p> : null}
            {preview?.next ? (
              <p className="hint">
                Next: {preview.next.slice(0, 3).map((value) => value.replace("T", " ").slice(0, 16)).join(" · ")}
              </p>
            ) : null}
          </div>
          <label className="check">
            <input type="checkbox" checked={form.enabled} onChange={set("enabled")} /> Enabled
          </label>
          <div className="row form-actions">
            <button type="submit" disabled={!flows.length}>
              <Icon name={form.id ? "save" : "plus"} size={14} /> {form.id ? "Save" : "Create schedule"}
            </button>
            {form.id ? (
              <button type="button" className="ghost" onClick={() => setForm(empty(form.flow_id))}>
                Cancel
              </button>
            ) : null}
          </div>
        </form>

        <section className="panel flush">
          <table className="grid">
            <thead>
              <tr>
                <th>Schedule</th>
                <th>When</th>
                <th>Next run</th>
                <th>Last run</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {items.map((item) => (
                <tr key={item.id} className={item.enabled ? "" : "muted"}>
                  <td>
                    <strong>{item.name}</strong>
                    <br />
                    <small className="muted">
                      {item.flow_name || "(flow deleted)"} · {item.owner}
                    </small>
                  </td>
                  <td>
                    <code>{item.cron}</code>
                    <br />
                    <small className="muted">{item.timezone}</small>
                  </td>
                  <td className="nowrap">{item.enabled ? (item.next_run || "").replace("T", " ").slice(0, 16) : "paused"}</td>
                  <td className="nowrap">
                    {item.last_run_id ? (
                      <a href={`#/runs/${item.last_run_id}`}>
                        <Status status={item.last_status} /> <small>{when(item.last_run_at)}</small>
                      </a>
                    ) : (
                      <span className="muted">never</span>
                    )}
                  </td>
                  <td className="row-actions">
                    {item.can_edit ? (
                      <>
                        <button type="button" className="secondary small" onClick={() => run(() => api.runSchedule(item.id), `Started ${item.name}.`)} title="Run now">
                          <Icon name="play" size={12} />
                        </button>
                        <button type="button" className="secondary small" onClick={() => run(() => api.updateSchedule(item.id, { enabled: !item.enabled }))}>
                          {item.enabled ? "Pause" : "Resume"}
                        </button>
                        <button
                          type="button"
                          className="secondary small"
                          onClick={() => setForm({ id: item.id, flow_id: item.flow_id, name: item.name, cron: item.cron, timezone: item.timezone, input: item.input, enabled: item.enabled })}
                        >
                          Edit
                        </button>
                        <button
                          type="button"
                          className="secondary small"
                          onClick={() => window.confirm(`Delete ${item.name}?`) && run(() => api.deleteSchedule(item.id))}
                          aria-label="Delete"
                        >
                          <Icon name="trash" size={12} />
                        </button>
                      </>
                    ) : null}
                  </td>
                </tr>
              ))}
              {items.length === 0 ? (
                <tr>
                  <td colSpan={5} className="muted empty-note">
                    No schedules yet.
                  </td>
                </tr>
              ) : null}
            </tbody>
          </table>
        </section>
      </div>
    </main>
  )
}
