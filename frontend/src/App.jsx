import { Suspense, lazy, useCallback, useEffect, useRef, useState } from "react"
import { api, paths, peek, setCsrf } from "./api"
import { Icon } from "./components"
import Access from "./pages/Access"
import Approvals from "./pages/Approvals"
import Chat from "./pages/Chat"
import Connect from "./pages/Connect"
import Login from "./pages/Login"
import Models from "./pages/Models"
import Notifications from "./pages/Notifications"
import NewFlow from "./pages/NewFlow"
import Quality from "./pages/Quality"
import Runs from "./pages/Runs"
import Schedules from "./pages/Schedules"
import Tools from "./pages/Tools"

const SIGNED_IN = "agentflow:signed-in"
const loadDesigner = () => import("./pages/Designer")
const Designer = lazy(loadDesigner)

// Ask for what the first screen needs alongside the session check, rather than one after another.
function prefetch(route) {
  const quiet = (promise) => promise.catch(() => {})
  quiet(api.listFlows())
  const flowId = route.name === "home" ? localStorage.getItem("agentflow:last-flow") : route.id
  if (flowId && (route.name === "chat" || route.name === "home")) {
    quiet(api.getFlow(flowId))
    quiet(api.listConversations(flowId))
    if (route.params.chat) quiet(api.getConversation(route.params.chat))
  }
  if (route.name === "design") {
    quiet(api.getFlow(route.id))
    quiet(api.tools())
    quiet(loadDesigner())
  }
}

function readRoute() {
  const [hash, search = ""] = (window.location.hash.replace(/^#/, "") || "/").split("?")
  const params = Object.fromEntries(new URLSearchParams(search))
  const design = hash.match(/^\/flow\/([^/]+)\/design$/)
  if (design) return { name: "design", id: decodeURIComponent(design[1]), params }
  const chat = hash.match(/^\/flow\/([^/]+)$/)
  if (chat) return { name: "chat", id: decodeURIComponent(chat[1]), params }
  const run = hash.match(/^\/runs\/([^/]+)$/)
  if (run) return { name: "runs", id: decodeURIComponent(run[1]), params }
  const simple = hash.match(/^\/(new|runs|approvals|notifications|schedules|quality|tools|models|connect|access)$/)
  if (simple) return { name: simple[1], params }
  return { name: "home", params }
}

export default function App() {
  const [session, setSession] = useState(null)

  const adopt = useCallback((reply) => {
    setCsrf(reply?.csrf)
    setSession(reply)
    if (reply?.user || reply?.auth === false) localStorage.setItem(SIGNED_IN, "1")
    else localStorage.removeItem(SIGNED_IN)
  }, [])

  useEffect(() => {
    if (localStorage.getItem(SIGNED_IN)) prefetch(readRoute())
    api
      .session()
      .then(adopt)
      .catch(() => adopt({ auth: true, user: null }))
    const signedOut = () => adopt({ auth: true, user: null })
    window.addEventListener("agentflow:signed-out", signedOut)
    return () => window.removeEventListener("agentflow:signed-out", signedOut)
  }, [adopt])

  if (session === null) return null
  if (session.auth && !session.user) return <Login onSignedIn={adopt} />
  return <Workspace user={session.user} auth={session.auth} onSignOut={() => api.logout().finally(() => adopt({ auth: true, user: null }))} />
}

function Workspace({ user, auth, onSignOut }) {
  const [route, setRoute] = useState(readRoute)
  const [flows, setFlows] = useState(() => peek(paths.flows)?.flows || [])
  const [loaded, setLoaded] = useState(() => Boolean(peek(paths.flows)))
  const [waiting, setWaiting] = useState(0)
  const admin = user.roles.includes("admin")

  const refresh = useCallback(
    () =>
      api
        .listFlows()
        .then((result) => setFlows(result.flows))
        .catch(() => {})
        .finally(() => setLoaded(true)),
    [],
  )

  useEffect(() => {
    refresh()
    const onChange = () => setRoute(readRoute())
    window.addEventListener("hashchange", onChange)
    return () => window.removeEventListener("hashchange", onChange)
  }, [refresh])

  // How many requests wait for this person: one request at a time, paused while the tab is hidden.
  const browserOn = useRef(false)
  const seen = useRef(null)
  const refreshPrefs = useCallback(
    () => api.notifyPrefs().then((reply) => (browserOn.current = reply.channels.browser.enabled)).catch(() => {}),
    [],
  )
  useEffect(() => {
    refreshPrefs()
  }, [refreshPrefs])
  const countWaiting = useCallback(async () => {
    try {
      const reply = await api.approvalCount()
      const asked = await api.questionCount().catch(() => ({ pending: 0 }))
      setWaiting(reply.pending + asked.pending)
      if (!browserOn.current || !("Notification" in window) || Notification.permission !== "granted") return
      const list = reply.pending ? (await api.listApprovals({ status: "pending", limit: 20 })).approvals : []
      const known = seen.current
      seen.current = new Set(list.map((item) => item.group_id))
      const fresh = known ? list.filter((item) => !known.has(item.group_id)) : []
      if (fresh.length && (document.hidden || !document.hasFocus())) {
        const note = new Notification("Approval needed", { body: fresh.length > 1 ? `${fresh.length} actions are waiting for you.` : fresh[0].summary, tag: fresh[0].group_id })
        note.onclick = () => {
          window.focus()
          window.location.hash = "#/approvals"
          note.close()
        }
      }
    } catch {
      // The next poll tries again.
    }
  }, [])
  useEffect(() => {
    let stop = false
    ;(async () => {
      while (!stop) {
        if (!document.hidden) await countWaiting()
        await new Promise((resolve) => setTimeout(resolve, document.hidden ? 5000 : 8000))
      }
    })()
    const visible = () => !document.hidden && countWaiting()
    document.addEventListener("visibilitychange", visible)
    return () => {
      stop = true
      document.removeEventListener("visibilitychange", visible)
    }
  }, [countWaiting])

  useEffect(() => {
    document.title = waiting ? `(${waiting}) Approval needed · AgentFlow` : "AgentFlow"
  }, [waiting])

  useEffect(() => {
    const idle = window.requestIdleCallback || ((work) => setTimeout(work, 1500))
    idle(() => loadDesigner().catch(() => {}))
  }, [])

  useEffect(() => {
    if (route.name !== "home" || !loaded || flows.length === 0) return
    const last = localStorage.getItem("agentflow:last-flow")
    const target = flows.find((item) => item.id === last) || flows[0]
    window.location.replace(`#/flow/${target.id}`)
  }, [route, loaded, flows])

  const activeFlow = route.name === "chat" || route.name === "design" ? route.id : null
  const work = [
    ["runs", "list", "Runs"],
    ["approvals", "shield", "Approvals"],
    ["schedules", "calendar", "Schedules"],
    ["quality", "gauge", "Quality"],
  ]
  const foot = [
    ["notifications", "bell", "Notifications"],
    ["tools", "wrench", "Tools"],
    admin ? ["models", "cpu", "Models"] : null,
    ["connect", "plug", "API & MCP"],
    ["access", "gear", "Access"],
  ].filter(Boolean)
  const flow = flows.find((item) => item.id === activeFlow)

  return (
    <div className="app">
      <aside className="sidebar">
        <a className="brand" href="#/">
          <img className="logo" src="favicon.svg" alt="" />
          AgentFlow
        </a>
        <a className="button new" href="#/new">
          <Icon name="plus" /> New flow
        </a>
        <p className="label">Flows</p>
        <nav className="flow-list" aria-label="Flows">
          {flows.map((item) => (
            <a key={item.id} href={`#/flow/${item.id}`} aria-current={item.id === activeFlow ? "page" : undefined} title={item.description || item.name}>
              <Icon name="flow" size={15} />
              <span>{item.name}</span>
              {item.visibility === "public" ? (
                <span className="shared" title={`Public, owned by ${item.owner}`}>
                  <Icon name="globe" size={12} />
                </span>
              ) : null}
              <small title="Agents">{item.agent_count}</small>
            </a>
          ))}
          {loaded && flows.length === 0 ? <p className="muted small-note">None yet</p> : null}
        </nav>
        <nav aria-label="Work">
          {work.map(([name, icon, label]) => (
            <a key={name} href={`#/${name}`} aria-current={route.name === name ? "page" : undefined}>
              <Icon name={icon} size={15} />
              <span>{label}</span>
              {name === "approvals" && waiting ? <b className="count" aria-label={`${waiting} waiting for you`}>{waiting}</b> : null}
            </a>
          ))}
        </nav>
        <nav className="foot" aria-label="Settings">
          {foot.map(([name, icon, label]) => (
            <a key={name} href={`#/${name}`} aria-current={route.name === name ? "page" : undefined}>
              <Icon name={icon} size={15} />
              <span>{label}</span>
            </a>
          ))}
          {auth ? (
            <button type="button" className="signout" onClick={onSignOut} title="Sign out">
              <span>{user.username}</span>
              <small>Sign out</small>
            </button>
          ) : null}
        </nav>
      </aside>
      <div className="stage">
        {route.name === "chat" ? <Chat key={route.id} id={route.id} summary={flow} canEdit={Boolean(flow?.can_edit)} params={route.params} /> : null}
        {route.name === "design" ? (
          <Suspense fallback={<main className="page muted">Loading the designer…</main>}>
            <Designer key={route.id} id={route.id} admin={admin} onChange={refresh} />
          </Suspense>
        ) : null}
        {route.name === "new" ? <Page><NewFlow onChange={refresh} /></Page> : null}
        {route.name === "runs" ? <Page><Runs key={route.id || "all"} id={route.id} flows={flows} params={route.params} /></Page> : null}
        {route.name === "approvals" ? <Page><Approvals params={route.params} onChange={countWaiting} /></Page> : null}
        {route.name === "notifications" ? <Page><Notifications admin={admin} onChange={refreshPrefs} /></Page> : null}
        {route.name === "schedules" ? <Page><Schedules flows={flows} params={route.params} /></Page> : null}
        {route.name === "quality" ? <Page><Quality flows={flows} params={route.params} /></Page> : null}
        {route.name === "tools" ? <Page><Tools admin={admin} /></Page> : null}
        {route.name === "models" && admin ? <Page><Models /></Page> : null}
        {route.name === "connect" ? <Page><Connect user={user} auth={auth} flows={flows} /></Page> : null}
        {route.name === "access" ? <Page><Access user={user} /></Page> : null}
        {route.name === "home" && loaded && flows.length === 0 ? <Page><NewFlow welcome onChange={refresh} /></Page> : null}
      </div>
    </div>
  )
}

function Page({ children }) {
  return <div className="page">{children}</div>
}
