let csrf = ""
export const setCsrf = (value) => {
  csrf = value || ""
}

async function request(path, options = {}) {
  const headers = { ...(options.headers || {}), "Content-Type": "application/json" }
  if (csrf && options.method && options.method !== "GET") headers["X-CSRF-Token"] = csrf
  const response = await fetch(path, { ...options, headers, credentials: "same-origin" })
  if (response.status === 401 && !path.startsWith("/api/auth/")) {
    forget()
    window.dispatchEvent(new Event("agentflow:signed-out"))
  }
  if (response.status === 204) return null
  const text = await response.text()
  let body = null
  try {
    body = text ? JSON.parse(text) : null
  } catch {
    body = { detail: text.slice(0, 300) }
  }
  if (!response.ok) throw new Error(errorMessage(body, response.statusText))
  return body
}

function errorMessage(body, fallback) {
  if (!body) return fallback
  if (typeof body.detail === "string") return body.detail
  if (Array.isArray(body.detail)) return body.detail.map((item) => item.msg || String(item)).join(" ")
  return fallback
}

// Pages ask for the same data at once (the shell, the page and prefetches), so a GET already on
// its way is shared. The last reply to each GET is kept so a page can show it while it refreshes.
const inflight = new Map()
const recent = new Map()

function get(path) {
  if (inflight.has(path)) return inflight.get(path)
  const promise = request(path)
    .then((body) => {
      recent.set(path, body)
      return body
    })
    .finally(() => inflight.delete(path))
  inflight.set(path, promise)
  return promise
}

export const peek = (path) => recent.get(path)
export const forget = () => recent.clear()
const remember = (path) => (body) => {
  recent.set(path, body)
  return body
}

const enc = encodeURIComponent
export const paths = {
  flows: "/api/flows",
  flow: (id) => `/api/flows/${enc(id)}`,
  conversations: (flowId) => `/api/flows/${enc(flowId)}/conversations`,
  conversation: (id) => `/api/conversations/${id}`,
  tools: "/api/tools",
}

const json = (method, payload) => ({ method, body: JSON.stringify(payload) })
const query = (params) => {
  const clean = Object.fromEntries(Object.entries(params || {}).filter(([, value]) => value !== "" && value !== undefined && value !== null))
  const text = new URLSearchParams(clean).toString()
  return text ? `?${text}` : ""
}

export const api = {
  peers: () => request("/api/peers"),
  health: () => request("/api/health"),
  templates: () => request("/api/templates"),
  tools: () => get(paths.tools),
  connect: () => request("/api/connect"),
  toolCatalog: () => request("/api/tool-catalog"),
  toolDetail: (ref) => request(`/api/tool-catalog/detail${query({ ref })}`),
  tryBuiltinTool: (ref, args) => request("/api/tool-catalog/try", json("POST", { ref, arguments: args })),
  createCustomTool: (payload) => request("/api/tools/custom", json("POST", payload)).finally(forget),
  updateCustomTool: (id, payload) => request(`/api/tools/custom/${id}`, json("PATCH", payload)).finally(forget),
  deleteCustomTool: (id) => request(`/api/tools/custom/${id}`, { method: "DELETE" }).finally(forget),
  previewCustomTool: (payload) => request("/api/tools/custom/preview", json("POST", payload)),
  tryCustomTool: (payload) => request("/api/tools/custom/try", json("POST", payload)),

  getModels: () => request("/api/models"),
  saveModels: (payload) => request("/api/models", json("PUT", payload)),
  testModel: (role, settings) => request("/api/models/test", json("POST", { role, settings })),

  listFlows: () => get(paths.flows),
  getFlow: (id) => get(paths.flow(id)),
  createFlow: (payload) => request("/api/flows", json("POST", payload)),
  updateFlow: (id, payload) => request(`/api/flows/${encodeURIComponent(id)}`, json("PUT", payload)).then(remember(paths.flow(id))),
  patchFlow: (id, payload) => request(`/api/flows/${encodeURIComponent(id)}`, json("PATCH", payload)).then(remember(paths.flow(id))),
  deleteFlow: (id) => request(`/api/flows/${encodeURIComponent(id)}`, { method: "DELETE" }),
  validateFlow: (spec) => request("/api/flows/validate", json("POST", { spec })),
  draftFlow: (description) => request("/api/flows/draft", json("POST", { description })),
  listVersions: (id) => request(`/api/flows/${encodeURIComponent(id)}/versions`),
  getVersion: (id, version) => request(`/api/flows/${encodeURIComponent(id)}/versions/${version}`),
  compareVersions: (id, older, newer) => request(`/api/flows/${encodeURIComponent(id)}/versions/compare${query({ older, newer })}`),
  restoreVersion: (id, version, note) => request(`/api/flows/${encodeURIComponent(id)}/versions/${version}/restore`, json("POST", { note })),
  exportFlow: (id, history) => request(`/api/flows/${encodeURIComponent(id)}/export${query({ history: history ? "true" : "false" })}`),
  previewImport: (payload) => request("/api/flows/import/preview", json("POST", payload)),
  importFlow: (payload) => request("/api/flows/import", json("POST", payload)),

  startRun: (flowId, payload) => request(`/api/flows/${encodeURIComponent(flowId)}/runs`, json("POST", { source: "ui", ...payload })),
  listRuns: (params) => request(`/api/runs${query(params)}`),
  getRun: (id) => request(`/api/runs/${id}`),
  getRuns: (ids, signal) => request(`/api/runs/batch${query({ ids: ids.join(",") })}`, { signal }),
  cancelRun: (id) => request(`/api/runs/${id}/cancel`, { method: "POST" }),
  cancelRuns: (body = {}) => request("/api/runs/cancel", json("POST", body)),
  cancelConversation: (id) => request(`/api/conversations/${id}/cancel`, { method: "POST" }),
  rateRun: (id, rating, comment) => request(`/api/runs/${id}/feedback`, json("POST", { rating, comment })),
  judgeRun: (id) => request(`/api/runs/${id}/judge`, { method: "POST" }),

  listConversations: (flowId) => get(paths.conversations(flowId)),
  getConversation: (id) => get(paths.conversation(id)),
  deleteConversation: (id) => request(`/api/conversations/${id}`, { method: "DELETE" }),

  listApprovals: (params) => request(`/api/approvals${query(params)}`),
  approvalCount: () => request("/api/approvals/count"),
  decideApproval: (id, payload) => request(`/api/approvals/${id}/decision`, json("POST", { source: "ui", ...payload })),
  listGrants: () => request("/api/approval-grants"),
  revokeGrant: (id) => request(`/api/approval-grants/${id}`, { method: "DELETE" }),

  notifyPrefs: () => request("/api/notify/prefs"),
  saveChannel: (channel, payload) => request(`/api/notify/prefs/${channel}`, json("PUT", payload)),
  verifyChannel: (channel) => request(`/api/notify/prefs/${channel}/verify`, { method: "POST" }),
  confirmChannel: (channel, code) => request(`/api/notify/prefs/${channel}/confirm`, json("POST", { code })),
  testChannel: (channel) => request(`/api/notify/prefs/${channel}/test`, { method: "POST" }),
  saveNotifySettings: (payload) => request("/api/notify/settings", json("PUT", payload)),
  getDelivery: () => request("/api/notify/delivery"),
  saveDelivery: (payload) => request("/api/notify/delivery", json("PUT", payload)),

  quality: (params) => request(`/api/quality${query(params)}`),

  listSchedules: (flowId) => request(`/api/schedules${query({ flow_id: flowId })}`),
  previewSchedule: (cron, timezone) => request(`/api/schedules/preview${query({ cron, timezone })}`),
  createSchedule: (payload) => request("/api/schedules", json("POST", payload)),
  updateSchedule: (id, payload) => request(`/api/schedules/${id}`, json("PATCH", payload)),
  deleteSchedule: (id) => request(`/api/schedules/${id}`, { method: "DELETE" }),
  runSchedule: (id) => request(`/api/schedules/${id}/run`, { method: "POST" }),

  listMcpServers: () => request("/api/mcp-servers"),
  createMcpServer: (payload) => request("/api/mcp-servers", json("POST", payload)),
  updateMcpServer: (id, payload) => request(`/api/mcp-servers/${id}`, json("PATCH", payload)),
  deleteMcpServer: (id) => request(`/api/mcp-servers/${id}`, { method: "DELETE" }),
  testMcpServer: (id) => request(`/api/mcp-servers/${id}/test`, { method: "POST" }),
  mcpServerTools: (id) => request(`/api/mcp-servers/${id}/tools`),

  session: () => request("/api/auth/session"),
  login: (username, password) => request("/api/auth/login", json("POST", { username, password })),
  logout: () => request("/api/auth/logout", { method: "POST" }).finally(forget),
  changePassword: (current, next) => request("/api/auth/password", json("POST", { current, new: next })),
  users: () => request("/api/auth/users"),
  createUser: (payload) => request("/api/auth/users", json("POST", payload)),
  updateUser: (name, payload) => request(`/api/auth/users/${encodeURIComponent(name)}`, json("PATCH", payload)),
  deleteUser: (name) => request(`/api/auth/users/${encodeURIComponent(name)}`, { method: "DELETE" }),
  tokens: (all = false) => request(`/api/auth/tokens${all ? "?all=true" : ""}`),
  createToken: (payload) => request("/api/auth/tokens", json("POST", payload)),
  revokeToken: (id) => request(`/api/auth/tokens/${id}`, { method: "DELETE" }),
}
