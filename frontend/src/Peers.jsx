import { useEffect, useState } from "react"
import { api } from "./api"

// The other Flow services a registry such as IntelligentFlow told this app about. Hidden when there are none.
export default function Peers() {
  const [data, setData] = useState(null)

  useEffect(() => {
    api
      .peers()
      .then(setData)
      .catch(() => {})
  }, [])

  const peers = data?.peers || []
  if (peers.length === 0) return null
  const registry = data.registry
  return (
    <section className="panel peers" id="peers">
      <h2>Other Flow services</h2>
      <p className="hint">
        Applications in this workspace that work with this one. Their MCP URLs can be given to agents and MCP clients.
        {registry?.url ? (
          <>
            {" "}
            Kept up to date by{" "}
            <a href={registry.url} target="_blank" rel="noreferrer">
              {registry.name || "the registry"}
            </a>
            .
          </>
        ) : null}
      </p>
      <ul className="peer-list">
        {peers.map((peer) => (
          <li key={peer.url}>
            <div className="peer-head">
              <a href={peer.url} target="_blank" rel="noreferrer">
                <strong>{peer.name}</strong>
              </a>
              {peer.status ? <span className={`peer-status ${peer.status}`}>{peer.status}</span> : null}
              <a className="peer-open" href={peer.url} target="_blank" rel="noreferrer">
                Open ↗
              </a>
            </div>
            {peer.description ? <span className="peer-text">{peer.description}</span> : null}
            {peer.provides?.length ? <span className="peer-text">Offers: {peer.provides.join(", ")}</span> : null}
            {peer.mcp_url ? <code>{peer.mcp_url}</code> : null}
          </li>
        ))}
      </ul>
    </section>
  )
}
