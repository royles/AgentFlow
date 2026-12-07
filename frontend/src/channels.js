export const CHANNELS = [
  { id: "ux", label: "UX", hint: "The web app chat, and schedules set up in it" },
  { id: "api", label: "API", hint: "REST calls with an API token" },
  { id: "mcp", label: "MCP", hint: "MCP clients such as coding agents" },
  { id: "schedule", label: "Schedule", hint: "Runs set up on the Schedules page" },
]

export const CHANNEL_LABEL = Object.fromEntries(CHANNELS.map((item) => [item.id, item.label]))

export function inputNode(spec) {
  return (spec?.nodes || []).find((node) => node.type === "input")
}

export function acceptedChannels(spec) {
  const channels = inputNode(spec)?.data?.channels
  return CHANNELS.map((item) => item.id).filter((id) => !channels || channels.includes(id))
}

export function joinNames(names) {
  return names.length <= 1 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`
}
