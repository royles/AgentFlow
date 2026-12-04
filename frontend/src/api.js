let csrf = ""
export const setCsrf = (value) => {
  csrf = value || ""
}

async function request(path, options = {}) {
  const headers = { ...(options.headers || {}), "Content-Type": "application/json" }
  if (csrf && options.method && options.method !== "GET") headers["X-CSRF-Token"] = csrf
  const response = await fetch(path, { ...options, headers, credentials: "same-origin" })
  if (response.status === 401 && !path.startsWith("/api/auth/")) window.dispatchEvent(new Event("agentflow:signed-out"))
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

const json = (method, payload) => ({ method, body: JSON.stringify(payload) })
const query = (params) => {
  const clean = Object.fromEntries(Object.entries(params || {}).filter(([, value]) => value !== "" && value !== undefined && value !== null))
  const text = new URLSearchParams(clean).toString()
  return text ? `?${text}` : ""
}

export const api = {
  health: () => request("/api/health"),
  templates: () => request("/api/templates"),
  tools: () => request("/api/tools"),
  connect: () => request("/api/connect"),

  getModels: () => request("/api/models"),
  saveModels: (payload) => request("/api/models", json("PUT", payload)),
  testModel: (role, settings) => request("/api/models/test", json("POST", { role, settings })),

  listFlows: () => request("/api/flows"),
  getFlow: (id) => request(`/api/flows/${encodeURIComponent(id)}`),
  createFlow: (payload) => request("/api/flows", json("POST", payload)),
  updateFlow: (id, payload) => request(`/api/flows/${encodeURIComponent(id)}`, json("PUT", payload)),
  patchFlow: (id, payload) => request(`/api/flows/${encodeURIComponent(id)}`, json("PATCH", payload)),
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
  cancelRun: (id) => request(`/api/runs/${id}/cancel`, { method: "POST" }),
  rateRun: (id, rating, comment) => request(`/api/runs/${id}/feedback`, json("POST", { rating, comment })),
  judgeRun: (id) => request(`/api/runs/${id}/judge`, { method: "POST" }),

  listConversations: (flowId) => request(`/api/flows/${encodeURIComponent(flowId)}/conversations`),
  getConversation: (id) => request(`/api/conversations/${id}`),
  deleteConversation: (id) => request(`/api/conversations/${id}`, { method: "DELETE" }),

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
  logout: () => request("/api/auth/logout", { method: "POST" }),
  changePassword: (current, next) => request("/api/auth/password", json("POST", { current, new: next })),
  users: () => request("/api/auth/users"),
  createUser: (payload) => request("/api/auth/users", json("POST", payload)),
  updateUser: (name, payload) => request(`/api/auth/users/${encodeURIComponent(name)}`, json("PATCH", payload)),
  deleteUser: (name) => request(`/api/auth/users/${encodeURIComponent(name)}`, { method: "DELETE" }),
  tokens: (all = false) => request(`/api/auth/tokens${all ? "?all=true" : ""}`),
  createToken: (payload) => request("/api/auth/tokens", json("POST", payload)),
  revokeToken: (id) => request(`/api/auth/tokens/${id}`, { method: "DELETE" }),
}
