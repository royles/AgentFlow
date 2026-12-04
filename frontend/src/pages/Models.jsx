import { useEffect, useState } from "react"
import { api } from "../api"
import { Field } from "../components"

const ROLES = [
  {
    id: "llm",
    title: "Agent model",
    blurb: "The default model every agent uses, unless an agent names its own. It must support tool calling.",
    providers: [
      ["none", "None"],
      ["bedrock", "AWS Bedrock"],
      ["openai", "OpenAI client API"],
    ],
  },
  {
    id: "judge",
    title: "Judge model",
    blurb:
      "Scores each agent's work and every final answer against the flow's goal and the original request. A different model gives a more independent check. With None, work is judged only by judge gates and when you ask, using the agent model.",
    providers: [
      ["same", "Same as the agent model"],
      ["none", "None"],
      ["bedrock", "AWS Bedrock"],
      ["openai", "OpenAI client API"],
    ],
  },
]

const SUGGESTIONS = {
  bedrock: [
    ["us.anthropic.claude-sonnet-4-5-20250929-v1:0", "Claude Sonnet 4.5"],
    ["us.anthropic.claude-haiku-4-5-20251001-v1:0", "Claude Haiku 4.5"],
    ["us.amazon.nova-pro-v1:0", "Amazon Nova Pro"],
    ["us.meta.llama4-maverick-17b-instruct-v1:0", "Llama 4 Maverick"],
  ],
  openai: [
    ["gpt-5.1", "GPT-5.1"],
    ["gpt-5-mini", "GPT-5 mini"],
    ["gpt-4.1", "GPT-4.1"],
  ],
}

const EMPTY_SECRETS = { access_key_id: "", secret_access_key: "", session_token: "", api_key: "" }

export default function Models() {
  const [saved, setSaved] = useState(null)
  const [draft, setDraft] = useState(null)
  const [secrets, setSecrets] = useState(EMPTY_SECRETS)
  const [clear, setClear] = useState([])
  const [results, setResults] = useState({})
  const [testing, setTesting] = useState("")
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const [notice, setNotice] = useState("")

  function adopt(next) {
    setSaved(next)
    setDraft({ region: next.bedrock.region, base_url: next.openai.base_url, llm: { ...next.llm }, judge: { ...next.judge } })
    setSecrets(EMPTY_SECRETS)
    setClear([])
  }

  useEffect(() => {
    api.getModels().then(adopt).catch((err) => setError(err.message))
  }, [])

  function payload() {
    const bedrock = { region: draft.region }
    for (const key of ["access_key_id", "secret_access_key", "session_token"]) bedrock[key] = secrets[key]
    const strip = ({ effective_base_url, effective_region, ...rest }) => rest
    return { bedrock, openai: { base_url: draft.base_url, api_key: secrets.api_key }, llm: strip(draft.llm), judge: strip(draft.judge), clear }
  }

  const setCredential = (event) => setSecrets({ ...secrets, [event.target.name]: event.target.value })
  const toggleClear = (name) => setClear((current) => (current.includes(name) ? current.filter((item) => item !== name) : [...current, name]))

  function setRole(role, changes) {
    setDraft((current) => ({ ...current, [role]: { ...current[role], ...changes } }))
    setResults((current) => ({ ...current, [role]: undefined }))
  }

  function changeProvider(role, provider) {
    const first = SUGGESTIONS[provider]?.[0]
    setRole(role, { provider, model: first ? first[0] : "" })
  }

  async function testRole(role) {
    setTesting(role)
    try {
      const result = await api.testModel(role, payload())
      setResults((current) => ({ ...current, [role]: result }))
    } catch (err) {
      setResults((current) => ({ ...current, [role]: { ok: false, detail: err.message } }))
    } finally {
      setTesting("")
    }
  }

  async function onSave(event) {
    event.preventDefault()
    setBusy(true)
    setError("")
    setNotice("")
    try {
      adopt(await api.saveModels(payload()))
      setNotice("Saved. New runs use these models.")
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  if (!saved || !draft) return <main className="workspace">{error ? <p className="banner">{error}</p> : <p>Loading…</p>}</main>

  return (
    <form className="workspace models" onSubmit={onSave}>
      <div className="section-head">
        <h1>Models</h1>
        <p>Credentials and the models AgentFlow uses. Secrets are stored on the server and never shown again.</p>
      </div>
      {error ? <p className="banner">{error}</p> : null}
      {notice ? <p className="notice">{notice}</p> : null}

      <div className="columns even">
        <section className="panel">
          <h2>AWS Bedrock</h2>
          <Field label="Default region" hint={`Blank uses ${saved.bedrock.effective_region} from the environment or the default.`}>
            <input value={draft.region} onChange={(event) => setDraft({ ...draft, region: event.target.value })} placeholder={saved.bedrock.effective_region} />
          </Field>
          {[
            ["Access key id", "access_key_id"],
            ["Secret access key", "secret_access_key"],
            ["Session token", "session_token"],
          ].map(([label, name]) => (
            <Secret
              key={name}
              label={label}
              name={name}
              isSet={saved.bedrock[`${name}_set`]}
              value={secrets[name]}
              onChange={setCredential}
              cleared={clear.includes(`bedrock.${name}`)}
              onClear={() => toggleClear(`bedrock.${name}`)}
            />
          ))}
          <p className="hint">
            {saved.bedrock.credential_source === "saved" ? "Using the saved keys." : "No keys saved: the Cloudera AI runtime role or AWS environment credentials are used."}
          </p>
        </section>

        <section className="panel">
          <h2>OpenAI client API</h2>
          <Field
            label="Default base URL"
            hint={
              saved.openai.effective_base_url && !draft.base_url
                ? `Blank uses ${saved.openai.effective_base_url} from the environment.`
                : "Any OpenAI-compatible server with tool calling, such as Cloudera AI Inference, vLLM or OpenAI. Blank means https://api.openai.com/v1."
            }
          >
            <input value={draft.base_url} onChange={(event) => setDraft({ ...draft, base_url: event.target.value })} placeholder="https://api.openai.com/v1" />
          </Field>
          <Secret
            label="API key"
            name="api_key"
            isSet={saved.openai.api_key_set}
            value={secrets.api_key}
            onChange={setCredential}
            cleared={clear.includes("openai.api_key")}
            onClear={() => toggleClear("openai.api_key")}
          />
          <p className="hint">
            {saved.openai.api_key_source === "saved" && "Using the saved key."}
            {saved.openai.api_key_source === "environment" && "No key saved: OPENAI_API_KEY from the environment is used."}
            {saved.openai.api_key_source === "none" && "No key yet. A server that needs none can be used with just a base URL."}
          </p>
        </section>
      </div>

      <div className="roles">
        {ROLES.map((role) => (
          <RoleCard
            key={role.id}
            role={role}
            value={draft[role.id]}
            fallbackRegion={draft.region || saved.bedrock.effective_region}
            fallbackUrl={draft.base_url || saved.openai.effective_base_url || "https://api.openai.com/v1"}
            result={results[role.id]}
            testing={testing === role.id}
            onChange={(changes) => setRole(role.id, changes)}
            onProvider={(provider) => changeProvider(role.id, provider)}
            onTest={() => testRole(role.id)}
          />
        ))}
      </div>

      <section className="panel">
        <div className="row">
          <button type="submit" disabled={busy}>
            {busy ? "Saving…" : "Save settings"}
          </button>
        </div>
        <p className="hint">Tests send one small real request using what is on this page, saved or not. The agent test checks tool calling with the calculator.</p>
      </section>
    </form>
  )
}

function Secret({ label, name, isSet, value, onChange, cleared, onClear }) {
  return (
    <Field label={label}>
      <input type="password" name={name} value={value} onChange={onChange} autoComplete="off" placeholder={isSet ? "Saved. Type to replace." : "Not set"} disabled={cleared} />
      {isSet ? (
        <span className="inline">
          <input type="checkbox" checked={cleared} onChange={onClear} /> Remove the saved value on save
        </span>
      ) : null}
    </Field>
  )
}

function RoleCard({ role, value, fallbackRegion, fallbackUrl, result, testing, onChange, onProvider, onTest }) {
  const fixed = value.provider === "none" || value.provider === "same"
  const listId = `models-${role.id}`
  return (
    <section className="panel role">
      <h2>{role.title}</h2>
      <p className="hint">{role.blurb}</p>
      <div className="split">
        <Field label="Provider">
          <select value={value.provider} onChange={(event) => onProvider(event.target.value)}>
            {role.providers.map(([id, label]) => (
              <option key={id} value={id}>
                {label}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Model id" hint={fixed ? "Nothing to set." : "Pick a suggestion or type any model id."}>
          <input value={value.model} onChange={(event) => onChange({ model: event.target.value })} list={listId} disabled={fixed} placeholder={fixed ? "" : "Model id"} />
          <datalist id={listId}>
            {(SUGGESTIONS[value.provider] || []).map(([model, label]) => (
              <option key={model} value={model}>
                {label}
              </option>
            ))}
          </datalist>
        </Field>
      </div>
      {value.provider === "bedrock" ? (
        <Field label="AWS region" hint={value.region ? "This model is called in this region." : `Blank uses ${fallbackRegion}.`}>
          <input value={value.region || ""} onChange={(event) => onChange({ region: event.target.value })} placeholder={fallbackRegion} />
        </Field>
      ) : null}
      {value.provider === "openai" ? (
        <Field label="Base URL" hint={value.base_url ? "This model is called at this address." : `Blank uses ${fallbackUrl}`}>
          <input value={value.base_url || ""} onChange={(event) => onChange({ base_url: event.target.value })} placeholder={fallbackUrl} />
        </Field>
      ) : null}
      <div className="row">
        <button type="button" className="secondary" onClick={onTest} disabled={testing || value.provider === "none"}>
          {testing ? "Testing…" : "Test"}
        </button>
        {result ? (
          <p className={`result ${result.skipped ? "skip" : result.ok ? "ok" : "fail"}`} role="status">
            <strong>{result.skipped ? "Nothing to test" : result.ok ? "Works" : "Failed"}</strong>
            {result.latency_ms ? ` · ${result.latency_ms} ms` : ""} · {result.detail}
          </p>
        ) : null}
      </div>
    </section>
  )
}
