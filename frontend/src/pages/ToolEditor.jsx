import { useEffect, useMemo, useRef, useState } from "react"
import { api } from "../api"
import { Field, Icon, Sharing } from "../components"

export const KINDS = [
  { id: "http", name: "Call a web service", blurb: "Send a request to an API and return its reply, or one value from it." },
  { id: "prompt", name: "Ask the model", blurb: "Give the model a fixed task with the inputs filled in, such as classify or summarise." },
  { id: "formula", name: "Calculate", blurb: "Work out a formula from number inputs, exactly and with no code." },
  { id: "template", name: "Fill in text", blurb: "Build a message, query or document from the inputs." },
]

const METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]
const slug = (text) => text.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 40)

const BLANK = {
  name: "",
  tool_name: "",
  description: "",
  kind: "http",
  visibility: "private",
  params: [],
  http: { method: "GET", url: "", query: "", body: "", extract: "", read_only: true, max_chars: 8000, timeout: 20 },
  prompt: { instructions: "", system: "", model: "", temperature: 0.2 },
  formula: { expression: "" },
  template: { text: "" },
  headers: [],
}

function fromTool(tool) {
  const config = tool.config || {}
  const draft = { ...BLANK, id: tool.id, name: tool.name, tool_name: tool.tool_name, description: tool.description, kind: tool.kind, visibility: tool.visibility, params: tool.params }
  if (tool.kind === "http") {
    draft.http = { ...BLANK.http, ...config, query: Object.entries(config.query || {}).map(([key, value]) => `${key}=${value}`).join("\n") }
    draft.headers = (tool.header_names || []).map((name) => ({ name, value: "", stored: true }))
  } else draft[tool.kind] = { ...BLANK[tool.kind], ...config }
  return draft
}

function toPayload(draft) {
  const payload = {
    name: draft.name,
    tool_name: draft.tool_name,
    description: draft.description,
    kind: draft.kind,
    visibility: draft.visibility,
    params: draft.params,
  }
  if (draft.id) payload.id = draft.id
  if (draft.kind === "http") {
    const query = {}
    for (const line of draft.http.query.split("\n")) {
      const at = line.indexOf("=")
      if (at > 0) query[line.slice(0, at).trim()] = line.slice(at + 1).trim()
    }
    payload.config = { ...draft.http, query }
    payload.headers = Object.fromEntries(draft.headers.filter((item) => item.name.trim()).map((item) => [item.name.trim(), item.value]))
  } else payload.config = draft[draft.kind]
  return payload
}

// Make a tool, or change one: what it is, what it takes, its logic, and a test bench with a live "how it works".
export default function ToolEditor({ tool, onSaved, onCancel }) {
  const [draft, setDraft] = useState(() => (tool ? fromTool(tool) : BLANK))
  const [named, setNamed] = useState(Boolean(tool))
  const [steps, setSteps] = useState([])
  const [problem, setProblem] = useState("")
  const [error, setError] = useState("")
  const [saving, setSaving] = useState(false)
  const [inputs, setInputs] = useState({})
  const [test, setTest] = useState(null)
  const payload = useMemo(() => toPayload(draft), [draft])
  const timer = useRef(null)

  useEffect(() => {
    clearTimeout(timer.current)
    timer.current = setTimeout(() => {
      api
        .previewCustomTool(payload)
        .then((reply) => {
          setSteps(reply.steps)
          setProblem("")
        })
        .catch((err) => {
          setSteps([])
          setProblem(err.message)
        })
    }, 400)
    return () => clearTimeout(timer.current)
  }, [payload])

  const set = (changes) => setDraft((current) => ({ ...current, ...changes }))
  const setConfig = (changes) => setDraft((current) => ({ ...current, [current.kind]: { ...current[current.kind], ...changes } }))
  const setParam = (index, changes) => set({ params: draft.params.map((item, at) => (at === index ? { ...item, ...changes } : item)) })
  const setHeader = (index, changes) => set({ headers: draft.headers.map((item, at) => (at === index ? { ...item, ...changes } : item)) })

  function rename(name) {
    set({ name, ...(named ? {} : { tool_name: slug(name) }) })
  }

  async function save(event) {
    event.preventDefault()
    setSaving(true)
    setError("")
    try {
      const saved = draft.id ? await api.updateCustomTool(draft.id, payload) : await api.createCustomTool(payload)
      onSaved(saved)
    } catch (err) {
      setError(err.message)
    } finally {
      setSaving(false)
    }
  }

  async function run() {
    setTest({ busy: true })
    const arguments_ = {}
    for (const item of draft.params) if (inputs[item.name] !== undefined && inputs[item.name] !== "") arguments_[item.name] = inputs[item.name]
    try {
      setTest(await api.tryCustomTool({ definition: payload, arguments: arguments_ }))
    } catch (err) {
      setTest({ ok: false, result: err.message })
    }
  }

  return (
    <form className="panel tool-editor" onSubmit={save}>
      <div className="sub-head">
        <h2>{draft.id ? `Change ${tool.name}` : "New tool"}</h2>
        <button type="button" className="ghost small" onClick={onCancel}>
          <Icon name="close" size={13} /> Close
        </button>
      </div>
      <p className="hint">
        A tool is a definition, not code: it takes some inputs, does one thing, and returns text. Agents can use it, or a flow can run it as a step. Use{" "}
        <code>{"{input_name}"}</code> anywhere below to place an input.
      </p>
      {error ? <p className="banner">{error}</p> : null}

      <div className="kind-picker" role="radiogroup" aria-label="What the tool does">
        {KINDS.map((kind) => (
          <label key={kind.id} className={`kind-card${draft.kind === kind.id ? " on" : ""}`}>
            <input type="radio" name="kind" checked={draft.kind === kind.id} onChange={() => set({ kind: kind.id })} />
            <strong>{kind.name}</strong>
            <small>{kind.blurb}</small>
          </label>
        ))}
      </div>

      <div className="form-grid">
        <Field label="Name">
          <input value={draft.name} onChange={(event) => rename(event.target.value)} required maxLength={60} placeholder="Weather for a city" />
        </Field>
        <Field label="Function name" hint="What the model calls it: lower case letters, digits and underscores.">
          <input
            value={draft.tool_name}
            onChange={(event) => {
              setNamed(true)
              set({ tool_name: event.target.value })
            }}
            maxLength={40}
            placeholder="weather_for_city"
          />
        </Field>
      </div>
      <Field label="What it does and when to use it" hint="The model reads this to decide whether to use the tool, so be specific.">
        <textarea rows={2} value={draft.description} onChange={(event) => set({ description: event.target.value })} required maxLength={1000} />
      </Field>

      <h3>Inputs</h3>
      {draft.params.length ? (
        <table className="grid params">
          <thead>
            <tr>
              <th>Name</th>
              <th>Type</th>
              <th>What it is</th>
              <th>Needed</th>
              <th>If left out</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {draft.params.map((item, index) => (
              <tr key={index}>
                <td>
                  <input value={item.name} onChange={(event) => setParam(index, { name: event.target.value })} placeholder="city" maxLength={30} aria-label="Input name" />
                </td>
                <td>
                  <select value={item.type} onChange={(event) => setParam(index, { type: event.target.value })} aria-label="Input type">
                    <option value="string">Text</option>
                    <option value="number">Number</option>
                    <option value="boolean">Yes / no</option>
                  </select>
                </td>
                <td>
                  <input value={item.description} onChange={(event) => setParam(index, { description: event.target.value })} maxLength={300} aria-label="Input description" />
                </td>
                <td className="center">
                  <input type="checkbox" checked={item.required !== false} onChange={(event) => setParam(index, { required: event.target.checked })} aria-label="Needed" />
                </td>
                <td>
                  <input
                    value={item.default || ""}
                    disabled={item.required !== false}
                    onChange={(event) => setParam(index, { default: event.target.value })}
                    placeholder={item.required !== false ? "" : "Use…"}
                    aria-label="Default"
                  />
                </td>
                <td>
                  <button type="button" className="ghost small" onClick={() => set({ params: draft.params.filter((_, at) => at !== index) })} aria-label="Remove input">
                    <Icon name="trash" size={12} />
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <p className="muted tiny">No inputs yet. A tool with none always does the same thing.</p>
      )}
      <button type="button" className="secondary small" onClick={() => set({ params: [...draft.params, { name: "", type: "string", description: "", required: true }] })}>
        <Icon name="plus" size={12} /> Add input
      </button>

      <h3>Logic</h3>
      {draft.kind === "http" ? (
        <>
          <div className="form-grid">
            <Field label="Method">
              <select value={draft.http.method} onChange={(event) => setConfig({ method: event.target.value, read_only: event.target.value === "GET" })}>
                {METHODS.map((method) => (
                  <option key={method}>{method}</option>
                ))}
              </select>
            </Field>
            <Field label="Address" hint="Inputs can fill the path and query, not the host name. Private network addresses are refused.">
              <input value={draft.http.url} onChange={(event) => setConfig({ url: event.target.value })} placeholder="https://api.example.com/weather/{city}" required />
            </Field>
          </div>
          <Field label="Query (one per line, name=value)">
            <textarea rows={2} value={draft.http.query} onChange={(event) => setConfig({ query: event.target.value })} placeholder="units={units}" />
          </Field>
          {draft.http.method !== "GET" ? (
            <Field label="JSON body" hint='Put inputs inside text values, such as {"note": "{text}"}. A value that is only an input keeps its type.'>
              <textarea rows={4} value={draft.http.body} onChange={(event) => setConfig({ body: event.target.value })} className="mono" />
            </Field>
          ) : null}
          <div className="form-grid">
            <Field label="Return only this part of the reply (optional)" hint="A path into JSON, such as results.0.title.">
              <input value={draft.http.extract} onChange={(event) => setConfig({ extract: event.target.value })} placeholder="whole reply" />
            </Field>
            <Field label="Longest reply (characters)">
              <input type="number" min={200} max={20000} value={draft.http.max_chars} onChange={(event) => setConfig({ max_chars: Number(event.target.value) })} />
            </Field>
          </div>
          <label className="check">
            <input type="checkbox" checked={draft.http.read_only} onChange={(event) => setConfig({ read_only: event.target.checked })} disabled={draft.http.method === "DELETE"} />
            This only reads data. Untick it if it changes something on the other service, so it can be set to ask first.
          </label>
          <h4>Headers</h4>
          <p className="hint">For keys and tokens, such as Authorization. Values are kept on the server and never shown again.</p>
          {draft.headers.map((item, index) => (
            <div key={index} className="header-row">
              <input value={item.name} onChange={(event) => setHeader(index, { name: event.target.value })} placeholder="Authorization" aria-label="Header name" disabled={item.stored} />
              <input
                type="password"
                value={item.value}
                onChange={(event) => setHeader(index, { value: event.target.value })}
                placeholder={item.stored ? "Stored. Type to replace." : "Bearer …"}
                autoComplete="off"
                aria-label="Header value"
              />
              <button type="button" className="ghost small" onClick={() => set({ headers: draft.headers.filter((_, at) => at !== index) })} aria-label="Remove header">
                <Icon name="trash" size={12} />
              </button>
            </div>
          ))}
          <button type="button" className="secondary small" onClick={() => set({ headers: [...draft.headers, { name: "", value: "", stored: false }] })}>
            <Icon name="plus" size={12} /> Add header
          </button>
        </>
      ) : null}
      {draft.kind === "prompt" ? (
        <>
          <Field label="Instructions" hint="What the model does each time. Inputs are filled in before it sees them.">
            <textarea rows={6} value={draft.prompt.instructions} onChange={(event) => setConfig({ instructions: event.target.value })} placeholder="Classify this support message as billing, technical or other: {message}" required />
          </Field>
          <details className="advanced">
            <summary>Standing guidance, model and temperature</summary>
            <Field label="Standing guidance (optional)">
              <textarea rows={2} value={draft.prompt.system} onChange={(event) => setConfig({ system: event.target.value })} />
            </Field>
            <div className="split">
              <Field label="Model id" hint="Blank uses the default on the Models page.">
                <input value={draft.prompt.model} onChange={(event) => setConfig({ model: event.target.value })} />
              </Field>
              <Field label={`Temperature: ${draft.prompt.temperature}`}>
                <input type="range" min={0} max={1} step={0.05} value={draft.prompt.temperature} onChange={(event) => setConfig({ temperature: Number(event.target.value) })} />
              </Field>
            </div>
          </details>
        </>
      ) : null}
      {draft.kind === "formula" ? (
        <Field label="Formula" hint="Numbers, + - * / // % **, brackets, pi, e and sqrt, round, min, max, floor, ceil and similar. Inputs must be numbers.">
          <input value={draft.formula.expression} onChange={(event) => setConfig({ expression: event.target.value })} placeholder="{price} * {quantity} * 1.2" required />
        </Field>
      ) : null}
      {draft.kind === "template" ? (
        <Field label="Text" hint="Returned as written, with the inputs filled in.">
          <textarea rows={5} value={draft.template.text} onChange={(event) => setConfig({ text: event.target.value })} placeholder="Dear {name}, your order {order} has shipped." required />
        </Field>
      ) : null}

      <h3>How it works</h3>
      {problem ? <p className="why-note">Not ready yet: {problem}</p> : null}
      {steps.length ? (
        <ol className="logic">
          {steps.map((step, index) => (
            <li key={index}>{step}</li>
          ))}
        </ol>
      ) : null}

      <h3>Try it</h3>
      <p className="hint">Runs the tool as written above, before you save it. A web service tool really calls the service.</p>
      <div className="form-grid">
        {draft.params.filter((item) => item.name).map((item) => (
          <Field key={item.name} label={`${item.name}${item.required === false ? " (optional)" : ""}`} hint={item.description}>
            {item.type === "boolean" ? (
              <select value={inputs[item.name] ?? ""} onChange={(event) => setInputs({ ...inputs, [item.name]: event.target.value })}>
                <option value="">Not set</option>
                <option value="true">Yes</option>
                <option value="false">No</option>
              </select>
            ) : (
              <input value={inputs[item.name] ?? ""} onChange={(event) => setInputs({ ...inputs, [item.name]: event.target.value })} />
            )}
          </Field>
        ))}
      </div>
      <div className="row">
        <button type="button" className="secondary" onClick={run} disabled={test?.busy || Boolean(problem)}>
          <Icon name="play" size={13} /> {test?.busy ? "Running…" : "Run a test"}
        </button>
      </div>
      {test && !test.busy ? (
        <div className={`try-result ${test.ok ? "ok" : "fail"}`}>
          <strong>{test.ok ? "Worked" : "Failed"}</strong>
          <pre>{test.result}</pre>
        </div>
      ) : null}

      <Sharing value={draft.visibility} onChange={(visibility) => set({ visibility })} noun="tool" />
      <div className="form-foot">
        <button type="button" className="secondary" onClick={onCancel}>
          Cancel
        </button>
        <button type="submit" disabled={saving || Boolean(problem)}>
          <Icon name="save" /> {saving ? "Saving…" : draft.id ? "Save changes" : "Make this tool"}
        </button>
      </div>
    </form>
  )
}
