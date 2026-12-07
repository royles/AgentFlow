import { useCallback, useEffect, useState } from "react"
import { api } from "../api"
import { Field, Icon } from "../components"

const CHANNELS = {
  browser: { title: "Browser or desktop", blurb: "A system notification while AgentFlow is open in a tab." },
  email: { title: "Email", blurb: "A message with the request. Reply to it with accept, review, always or reject.", placeholder: "you@example.com", label: "Email address" },
  slack: { title: "Slack", blurb: "A direct message with buttons. You can also write back.", placeholder: "U01ABCDEF2", label: "Slack member ID", hint: "In Slack, open your profile, choose the three dots, then Copy member ID." },
  sms: { title: "SMS or WhatsApp", blurb: "A short text. Reply ACCEPT, REVIEW, ALWAYS or REJECT.", placeholder: "+447700900123", label: "Phone number", hint: "With the country code." },
}

export default function Notifications({ admin, onChange }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState("")
  const load = useCallback(() => api.notifyPrefs().then(setData).catch((err) => setError(err.message)), [])
  useEffect(() => {
    load()
  }, [load])
  const changed = () => {
    load()
    onChange?.()
  }
  if (!data) return <main className="workspace">{error ? <p className="banner">{error}</p> : <p className="muted">Loading…</p>}</main>
  return (
    <main className="workspace">
      <div className="section-head">
        <h1>Notifications</h1>
        <p>
          Get told when an agent needs your answer. Only runs you start in the app, or your schedules, notify you. Runs started by the API or MCP show the request to the caller instead.
        </p>
      </div>
      {error ? <p className="banner">{error}</p> : null}
      <div className="channel-grid">
        {Object.keys(CHANNELS).map((key) => (
          <Channel key={key} id={key} state={data.channels[key]} onChange={changed} />
        ))}
      </div>
      <Timing settings={data.settings} onChange={changed} />
      {admin ? <Delivery /> : null}
    </main>
  )
}

function StatusChip({ state }) {
  if (state.enabled) return <span className="approval-chip accepted">On</span>
  if (state.address && !state.verified) return <span className="approval-chip revised">Needs verifying</span>
  return <span className="approval-chip">Off</span>
}

function Channel({ id, state, onChange }) {
  const info = CHANNELS[id]
  const [address, setAddress] = useState(state.address)
  const [kind, setKind] = useState(state.options?.kind || "sms")
  const [code, setCode] = useState("")
  const [asked, setAsked] = useState(false)
  const [message, setMessage] = useState("")
  const [error, setError] = useState("")
  const [busy, setBusy] = useState(false)
  const unavailable = id !== "browser" && !state.available.send

  async function run(work, done = "") {
    setBusy(true)
    setError("")
    setMessage("")
    try {
      await work()
      if (done) setMessage(done)
      onChange()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  const turnOn = (enabled) =>
    run(async () => {
      if (id === "browser" && enabled) {
        if (!("Notification" in window)) throw new Error("This browser does not support notifications.")
        const permission = Notification.permission === "default" ? await Notification.requestPermission() : Notification.permission
        if (permission !== "granted") throw new Error("Your browser blocked notifications. Allow them for this site in its settings, then try again.")
      }
      await api.saveChannel(id, { enabled })
    })
  const sendCode = () =>
    run(async () => {
      await api.saveChannel(id, { address, ...(id === "sms" ? { kind } : {}) })
      await api.verifyChannel(id)
      setAsked(true)
    }, "Code sent. It works for 10 minutes.")
  const confirm = () =>
    run(async () => {
      await api.confirmChannel(id, code)
      setCode("")
      setAsked(false)
    }, "Verified.")
  const test = () =>
    run(async () => {
      if (id === "browser") {
        new Notification("AgentFlow", { body: "This is a test. Approval requests will appear like this." })
      } else {
        await api.testChannel(id)
      }
    }, "Test sent.")

  const dirty = address !== state.address
  return (
    <section className="panel channel">
      <div className="sub-head">
        <h2>{info.title}</h2>
        <StatusChip state={state} />
      </div>
      <p className="hint">{info.blurb}</p>
      {unavailable ? <p className="notice-warn">An admin needs to add the delivery settings for this channel before it can be used.</p> : null}
      {id === "sms" && state.available.send ? (
        <Field label="Send as">
          <select value={kind} onChange={(event) => setKind(event.target.value)}>
            <option value="sms">SMS</option>
            <option value="whatsapp">WhatsApp</option>
          </select>
        </Field>
      ) : null}
      {id !== "browser" ? (
        <Field label={info.label} hint={info.hint}>
          <div className="row">
            <input value={address} onChange={(event) => setAddress(event.target.value)} placeholder={info.placeholder} aria-label={info.label} disabled={unavailable} />
            {dirty || !state.verified ? (
              <button type="button" className="secondary" disabled={busy || !address.trim() || unavailable} onClick={sendCode}>
                Send a code
              </button>
            ) : null}
          </div>
        </Field>
      ) : null}
      {id !== "browser" && asked && !state.verified ? (
        <Field label="Code from the message">
          <div className="row">
            <input value={code} onChange={(event) => setCode(event.target.value)} inputMode="numeric" maxLength={6} placeholder="123456" aria-label="Verification code" />
            <button type="button" disabled={busy || code.trim().length < 6} onClick={confirm}>
              Verify
            </button>
          </div>
        </Field>
      ) : null}
      {id !== "browser" && state.verified && !dirty && !state.available.reply ? <p className="hint">Replying is not set up on this server, so use the link or the buttons in the app.</p> : null}
      <div className="row channel-actions">
        {state.verified && !dirty ? (
          <label className="check">
            <input type="checkbox" checked={state.enabled} disabled={busy} onChange={(event) => turnOn(event.target.checked)} />
            <span>{state.enabled ? "Notify me" : "Off"}</span>
          </label>
        ) : null}
        {id === "browser" && !state.verified ? (
          <button type="button" disabled={busy} onClick={() => turnOn(true)}>
            <Icon name="bell" size={14} /> Turn on
          </button>
        ) : null}
        {state.verified && !dirty ? (
          <button type="button" className="ghost small" disabled={busy || (id === "browser" && !state.enabled)} onClick={test}>
            Send a test
          </button>
        ) : null}
      </div>
      {message ? (
        <p className="notice" role="status">
          {message}
        </p>
      ) : null}
      {error ? (
        <p className="banner" role="alert">
          {error}
        </p>
      ) : null}
    </section>
  )
}

function Timing({ settings, onChange }) {
  const save = (change) => api.saveNotifySettings(change).then(onChange)
  return (
    <section className="panel">
      <h2>When to notify</h2>
      <p className="hint">The browser notification is immediate. For email, Slack and SMS, waiting a moment avoids messaging you when you are already looking at the chat.</p>
      <Field label="Wait before sending messages">
        <select value={settings.delay_seconds} onChange={(event) => save({ delay_seconds: Number(event.target.value) })}>
          <option value={0}>Send right away</option>
          <option value={30}>30 seconds</option>
          <option value={60}>1 minute</option>
          <option value={300}>5 minutes</option>
        </select>
      </Field>
      <label className="check">
        <input type="checkbox" checked={settings.remind} onChange={(event) => save({ remind: event.target.checked })} />
        Send one reminder when half the waiting time has passed
      </label>
      <label className="check">
        <input type="checkbox" checked={settings.notify_api} onChange={(event) => save({ notify_api: event.target.checked })} />
        Also notify me about runs started by the API or MCP
      </label>
    </section>
  )
}

const DELIVERY = [
  ["Email: sending (SMTP)", [["smtp_host", "Server"], ["smtp_port", "Port"], ["smtp_security", "Security", ["starttls", "ssl", "none"]], ["smtp_user", "User"], ["smtp_password", "Password", "secret"], ["smtp_from", "From address"]]],
  ["Email: replies (IMAP)", [["imap_host", "Server"], ["imap_port", "Port"], ["imap_security", "Security", ["ssl", "none"]], ["imap_user", "User"], ["imap_password", "Password", "secret"], ["imap_folder", "Folder"]]],
  ["Slack", [["slack_bot_token", "Bot token (xoxb-…)", "secret"], ["slack_app_token", "App-level token (xapp-…)", "secret"]]],
  ["Twilio: SMS and WhatsApp", [["twilio_account_sid", "Account SID"], ["twilio_auth_token", "Auth token", "secret"], ["twilio_sms_from", "SMS number"], ["twilio_whatsapp_from", "WhatsApp number"]]],
  ["This server", [["public_url", "Public URL", "", "Used in message links and to accept Twilio's signed replies."]]],
]

function Delivery() {
  const [open, setOpen] = useState(false)
  const [current, setCurrent] = useState(null)
  const [form, setForm] = useState({})
  const [message, setMessage] = useState("")
  const [error, setError] = useState("")
  useEffect(() => {
    if (open && !current) api.getDelivery().then(setCurrent).catch((err) => setError(err.message))
  }, [open, current])

  async function save(event) {
    event.preventDefault()
    setError("")
    setMessage("")
    try {
      setCurrent(await api.saveDelivery(form))
      setForm({})
      setMessage("Saved.")
    } catch (err) {
      setError(err.message)
    }
  }

  return (
    <section className="panel">
      <button type="button" className="ghost fold" aria-expanded={open} onClick={() => setOpen(!open)}>
        <Icon name={open ? "chevronDown" : "chevronRight"} size={14} /> Delivery settings (admin)
      </button>
      {open && current ? (
        <form onSubmit={save} className="delivery">
          <p className="hint">Where messages are sent from. These can also be set as environment variables. Secrets are stored on the server and never shown again.</p>
          {DELIVERY.map(([title, fields]) => (
            <fieldset key={title}>
              <legend>{title}</legend>
              {fields.map(([key, label, kind, hint]) =>
                Array.isArray(kind) ? (
                  <Field key={key} label={label}>
                    <select value={form[key] ?? current[key]} onChange={(event) => setForm({ ...form, [key]: event.target.value })}>
                      {kind.map((value) => (
                        <option key={value}>{value}</option>
                      ))}
                    </select>
                  </Field>
                ) : (
                  <Field key={key} label={label} hint={hint}>
                    <input
                      type={kind === "secret" ? "password" : "text"}
                      autoComplete="off"
                      value={form[key] ?? (kind === "secret" ? "" : current[key])}
                      placeholder={kind === "secret" && current.secrets_set[key] ? "Saved. Type to replace." : ""}
                      onChange={(event) => setForm({ ...form, [key]: event.target.value })}
                    />
                  </Field>
                ),
              )}
            </fieldset>
          ))}
          <div className="row">
            <button type="submit" disabled={Object.keys(form).length === 0}>
              Save
            </button>
            {message ? <span className="muted">{message}</span> : null}
          </div>
          {error ? <p className="banner">{error}</p> : null}
        </form>
      ) : null}
    </section>
  )
}
