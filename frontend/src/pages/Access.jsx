import { useCallback, useEffect, useState } from "react"
import { api } from "../api"
import { Field, Icon } from "../components"

const ROLE_HELP = {
  ux: "Web app",
  api: "REST API",
  mcp: "MCP (agents)",
  admin: "Admin",
}

const when = (seconds) => (seconds ? new Date(seconds * 1000).toLocaleString() : "never")
const count = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`

function Fold({ id, title, meta, defaultOpen = false, children }) {
  const key = `access-fold:${id}`
  const [open] = useState(() => {
    const saved = window.localStorage.getItem(key)
    return saved === null ? defaultOpen : saved === "open"
  })
  return (
    <details className="panel fold" open={open} onToggle={(e) => window.localStorage.setItem(key, e.currentTarget.open ? "open" : "closed")}>
      <summary>
        <Icon name="chevronRight" />
        <h2>{title}</h2>
        {meta ? <span className="fold-meta">{meta}</span> : null}
      </summary>
      <div className="fold-body">{children}</div>
    </details>
  )
}

function Checks({ legend, options, checked, onToggle }) {
  return (
    <div className="checks" role="group" aria-label={legend}>
      <span className="checks-label">{legend}</span>
      {options.map((item) => (
        <label key={item} className="check">
          <input type="checkbox" checked={checked.includes(item)} onChange={() => onToggle(item)} />
          {ROLE_HELP[item] || item}
        </label>
      ))}
    </div>
  )
}

export default function Access({ user }) {
  const auth = Boolean(user?.username)
  return (
    <main className="workspace access">
      <div className="section-head">
        <h1>Access</h1>
        <p>
          People sign in to the web app with a user name and password. Automation and agents use tokens: each token is for the
          REST API or MCP, acts as the user who made it, and can be revoked at any time. Runs started with a token are
          recorded under that user.
        </p>
      </div>
      {auth ? (
        <>
          <Tokens user={user} />
          {user.roles.includes("admin") ? <Users me={user.username} /> : null}
          {user.roles.includes("admin") ? <WebSearch /> : null}
          <Password />
        </>
      ) : (
        <>
          <p className="banner">Sign-in is turned off (AGENTFLOW_AUTH=off), so there are no users or tokens.</p>
          <WebSearch />
        </>
      )}
    </main>
  )
}

function Tokens({ user }) {
  const admin = user.roles.includes("admin")
  const [owner, setOwner] = useState("")
  const allowed = owner && admin ? ["mcp", "api"] : ["mcp", "api"].filter((item) => user.roles.includes(item))
  const [tokens, setTokens] = useState([])
  const [all, setAll] = useState(false)
  const [name, setName] = useState("")
  const [audience, setAudience] = useState(allowed.slice(0, 1))
  const [days, setDays] = useState(90)
  const [made, setMade] = useState(null)
  const [error, setError] = useState("")

  const load = useCallback(() => {
    api.tokens(all).then((reply) => setTokens(reply.tokens)).catch((err) => setError(err.message))
  }, [all])
  useEffect(load, [load])

  async function create(event) {
    event.preventDefault()
    setError("")
    try {
      setMade(await api.createToken({ name, audience, days: Number(days), username: owner || undefined }))
      setName("")
      load()
    } catch (err) {
      setError(err.message)
    }
  }

  async function revoke(id) {
    try {
      await api.revokeToken(id)
      load()
    } catch (err) {
      setError(err.message)
    }
  }

  const toggle = (item) => setAudience((current) => (current.includes(item) ? current.filter((x) => x !== item) : [...current, item]))
  const origin = window.location.origin

  return (
    <Fold id="tokens" title="Tokens" meta={count(tokens.length, "token")} defaultOpen>
      <p className="hint">
        MCP clients that support sign-in (OAuth) need no token: point them at <code>{origin}/mcp</code> and they open a sign-in
        page. For other clients and for automation, make a token here.
      </p>
      {allowed.length === 0 ? (
        <p className="hint">Your account has neither the api nor the mcp role, so it cannot have tokens.</p>
      ) : (
        <form className="sub" onSubmit={create}>
          <h3>Make a token</h3>
          <div className="form-grid">
            <Field label="Name">
              <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Claude Desktop" maxLength={80} />
            </Field>
            <Field label="Expires after (days)">
              <input type="number" min={1} max={365} value={days} onChange={(e) => setDays(e.target.value)} />
            </Field>
            {admin ? (
              <Field label="For user" hint="Blank makes it for you. Admins can make tokens for service accounts.">
                <input value={owner} onChange={(e) => setOwner(e.target.value.trim())} placeholder={user.username} />
              </Field>
            ) : null}
          </div>
          <div className="form-foot">
            <Checks legend="Use with" options={allowed} checked={audience} onToggle={toggle} />
            <button type="submit" disabled={audience.length === 0}>
              <Icon name="plus" /> Make token
            </button>
          </div>
        </form>
      )}
      {made ? <NewToken token={made} origin={origin} onClose={() => setMade(null)} /> : null}
      {error ? <p className="banner">{error}</p> : null}
      <div className="sub">
        <div className="sub-head">
          <h3>{all ? "Everyone’s tokens" : "Your tokens"}</h3>
          {admin ? (
            <label className="check">
              <input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} /> Show everyone’s tokens
            </label>
          ) : null}
        </div>
        <table className="grid">
          <thead>
            <tr>
              <th>Name</th>
              {all ? <th>User</th> : null}
              <th>For</th>
              <th>Expires</th>
              <th>Last used</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {tokens.map((token) => (
              <tr key={token.id}>
                <td>{token.kind === "access" ? `${token.client_name || "MCP client"} (signed in)` : token.name}</td>
                {all ? <td>{token.username}</td> : null}
                <td>{token.audience.join(", ")}</td>
                <td className="nowrap">{when(token.expires_at)}</td>
                <td className="nowrap">{when(token.last_used_at)}</td>
                <td className="row-actions">
                  <button type="button" className="secondary small" onClick={() => revoke(token.id)}>
                    Revoke
                  </button>
                </td>
              </tr>
            ))}
            {tokens.length === 0 ? (
              <tr>
                <td colSpan={all ? 6 : 5} className="muted">
                  No tokens.
                </td>
              </tr>
            ) : null}
          </tbody>
        </table>
      </div>
    </Fold>
  )
}

function NewToken({ token, origin, onClose }) {
  const mcp = token.audience.includes("mcp")
  return (
    <div className="new-token" role="status">
      <p>
        <strong>Copy this token now.</strong> It is not shown again.
      </p>
      <pre className="snippet-code">{token.token}</pre>
      {mcp ? (
        <>
          <p className="hint">MCP client configuration:</p>
          <pre className="snippet-code">{`{
  "mcpServers": {
    "agentflow": {
      "url": "${origin}/mcp",
      "headers": { "Authorization": "Bearer ${token.token}" }
    }
  }
}`}</pre>
          <pre className="snippet-code">{`claude mcp add --transport http agentflow ${origin}/mcp --header "Authorization: Bearer ${token.token}"`}</pre>
        </>
      ) : null}
      {token.audience.includes("api") ? (
        <pre className="snippet-code">{`curl -H "Authorization: Bearer ${token.token}" ${origin}/api/flows`}</pre>
      ) : null}
      <div>
        <button type="button" className="secondary" onClick={onClose}>
          Done
        </button>
      </div>
    </div>
  )
}

function Users({ me }) {
  const [users, setUsers] = useState([])
  const [roles, setRoles] = useState([])
  const [form, setForm] = useState({ username: "", password: "", roles: ["ux"] })
  const [error, setError] = useState("")

  const load = useCallback(() => {
    api
      .users()
      .then((reply) => {
        setUsers(reply.users)
        setRoles(reply.roles)
      })
      .catch((err) => setError(err.message))
  }, [])
  useEffect(load, [load])

  async function run(action) {
    setError("")
    try {
      await action()
      load()
    } catch (err) {
      setError(err.message)
    }
  }

  const flip = (list, item) => (list.includes(item) ? list.filter((x) => x !== item) : [...list, item])

  return (
    <Fold id="users" title="Users" meta={count(users.length, "user")}>
      <p className="hint">Roles say where a user may connect: the web app, the REST API, MCP, and whether they are an admin.</p>
      {error ? <p className="banner">{error}</p> : null}
      <table className="grid">
        <thead>
          <tr>
            <th>User</th>
            {roles.map((role) => (
              <th key={role} className="center">
                {ROLE_HELP[role] || role}
              </th>
            ))}
            <th>Last sign-in</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {users.map((user) => (
            <tr key={user.username} className={user.disabled ? "muted" : ""}>
              <td>
                {user.username}
                {user.disabled ? " (disabled)" : ""}
              </td>
              {roles.map((role) => (
                <td key={role} className="center">
                  <input
                    type="checkbox"
                    aria-label={`${user.username}: ${role}`}
                    checked={user.roles.includes(role)}
                    onChange={() => run(() => api.updateUser(user.username, { roles: flip(user.roles, role) }))}
                  />
                </td>
              ))}
              <td className="nowrap">{when(user.last_login_at)}</td>
              <td className="row-actions">
                <button
                  type="button"
                  className="secondary small"
                  onClick={() => {
                    const password = window.prompt(`New password for ${user.username} (at least 10 characters)`)
                    if (password) run(() => api.updateUser(user.username, { password }))
                  }}
                >
                  Set password
                </button>
                {user.username !== me ? (
                  <>
                    <button type="button" className="secondary small" onClick={() => run(() => api.updateUser(user.username, { disabled: !user.disabled }))}>
                      {user.disabled ? "Enable" : "Disable"}
                    </button>
                    <button
                      type="button"
                      className="secondary small"
                      onClick={() => window.confirm(`Delete ${user.username} and their tokens?`) && run(() => api.deleteUser(user.username))}
                    >
                      Delete
                    </button>
                  </>
                ) : null}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <form
        className="sub"
        onSubmit={(event) => {
          event.preventDefault()
          run(async () => {
            await api.createUser(form)
            setForm({ username: "", password: "", roles: ["ux"] })
          })
        }}
      >
        <h3>Add a user</h3>
        <div className="form-grid">
          <Field label="User name" hint="Such as chris-royles. Runs and chats are recorded under this name.">
            <input value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} required />
          </Field>
          <Field label="Password" hint="At least 10 characters. Leave blank for a service account that only uses tokens an admin makes for it.">
            <input type="password" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} autoComplete="new-password" />
          </Field>
        </div>
        <div className="form-foot">
          <Checks legend="Roles" options={roles} checked={form.roles} onToggle={(role) => setForm({ ...form, roles: flip(form.roles, role) })} />
          <button type="submit">
            <Icon name="plus" /> Add user
          </button>
        </div>
      </form>
    </Fold>
  )
}

const SEARCH_SOURCE = { saved: "A key is saved.", environment: "A key is set by AGENTFLOW_SERPAPI_KEY." }

function WebSearch() {
  const [state, setState] = useState(null)
  const [key, setKey] = useState("")
  const [message, setMessage] = useState("")
  const [error, setError] = useState("")

  useEffect(() => {
    api.getSearchSettings().then(setState).catch((err) => setError(err.message))
  }, [])

  async function save(payload, done) {
    setError("")
    setMessage("")
    try {
      setState(await api.saveSearchSettings(payload))
      setKey("")
      setMessage(done)
    } catch (err) {
      setError(err.message)
    }
  }

  return (
    <Fold id="web-search" title="Web search" meta={state ? (state.api_key_set ? "key set" : "no key") : ""}>
      <p className="hint">
        The web_search tool uses <a href="https://serpapi.com" target="_blank" rel="noreferrer">SerpApi</a>. Agents given the tool can search the web; every search counts against your SerpApi plan.
        The key is stored on the server and is never shown again once saved.
      </p>
      <form
        onSubmit={(event) => {
          event.preventDefault()
          if (key.trim()) save({ api_key: key }, "Key saved.")
        }}
      >
        <div className="form-grid">
          <Field label="SerpApi key" hint={state ? SEARCH_SOURCE[state.source] || "No key is set, so agents that use web_search get an error." : ""}>
            <input
              type="password"
              value={key}
              onChange={(e) => setKey(e.target.value)}
              placeholder={state?.api_key_set ? "Key set. Type a new one to replace it." : "Paste your key"}
              autoComplete="off"
              spellCheck={false}
            />
          </Field>
        </div>
        <div className="form-foot">
          {state?.source === "saved" ? (
            <button type="button" className="secondary" onClick={() => window.confirm("Remove the saved key?") && save({ clear: true }, "Key removed.")}>
              Remove key
            </button>
          ) : null}
          <button type="submit" disabled={!key.trim()}>
            {state?.api_key_set ? "Replace key" : "Save key"}
          </button>
        </div>
        {message ? <p className="hint">{message}</p> : null}
        {error ? <p className="banner">{error}</p> : null}
      </form>
    </Fold>
  )
}

function Password() {
  const [current, setCurrent] = useState("")
  const [next, setNext] = useState("")
  const [message, setMessage] = useState("")

  async function submit(event) {
    event.preventDefault()
    try {
      await api.changePassword(current, next)
      setMessage("Password changed. Sign in again with the new one.")
      setCurrent("")
      setNext("")
      window.dispatchEvent(new Event("agentflow:signed-out"))
    } catch (err) {
      setMessage(err.message)
    }
  }

  return (
    <Fold id="password" title="Change your password">
      <form onSubmit={submit}>
        <div className="form-grid">
          <Field label="Current password">
            <input type="password" value={current} onChange={(e) => setCurrent(e.target.value)} autoComplete="current-password" required />
          </Field>
          <Field label="New password" hint="At least 10 characters.">
            <input type="password" value={next} onChange={(e) => setNext(e.target.value)} autoComplete="new-password" required />
          </Field>
        </div>
        <div className="form-foot">
          <button type="submit">Change password</button>
        </div>
        {message ? <p className="hint">{message}</p> : null}
      </form>
    </Fold>
  )
}
