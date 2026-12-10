import { AsyncLocalStorage } from 'node:async_hooks'
import { redeemEnterpriseMcpToken } from './enterprise-mcp-login.mjs'

export const MCP_TURN_PREFIX = 'mcp-turn:'
const TOOLS = new Set([
  'mcp_connector_gateway_guidance', 'mcp_connector_server_list', 'mcp_connector_tool_search',
  'mcp_connector_tool_detail', 'mcp_connector_invoke_tool',
])

export function matchesTurnConnector(plugin, handoff) {
  return plugin?.name === 'dsh-mcp-connector' && plugin.source_scope === 'organization' &&
    Boolean(plugin.archive_id) && /^[0-9a-f]{64}$/.test(plugin.archive_digest ?? '') &&
    plugin.installation_id === handoff?.pluginId && plugin.version === handoff?.pluginVersion &&
    plugin.archive_digest === handoff?.pluginDigest
}

function credentialUrl(value) {
  const url = typeof value === 'string' ? URL.parse(value) : null
  if (!url || !['http:', 'https:'].includes(url.protocol) || url.username || url.password ||
      url.search || url.hash || url.pathname !== '/internal/dsh/mcp-login-credential') return undefined
  return url
}

export function validateMcpTurn(handoff, requestId, profile) {
  const plugin = profile?.plugins?.[0]
  if (!/^turn-[0-9a-f-]{36}$/.test(requestId ?? '') || handoff?.isolationKey !== MCP_TURN_PREFIX + requestId ||
      !profile?.subjectUserId || profile.plugins?.length !== 1 || profile.deferredPlugins?.length ||
      !matchesTurnConnector(plugin, handoff) || !credentialUrl(handoff.url) ||
      typeof handoff.grant !== 'string' || !handoff.grant || handoff.grant.length > 4096 ||
      !Number.isSafeInteger(handoff.expiresAt) || !Array.isArray(handoff.tools) || !handoff.tools.length ||
      !handoff.tools.every(name => TOOLS.has(name) && plugin.tool_names?.includes(name))) {
    throw new Error('Invalid Connector turn handoff')
  }
  return plugin
}

// Installed only in the dedicated Connector child. Timers, plugin UI and
// unrelated tools have no invocation context and cannot redeem the grant.
export function createMcpTurnAuth(handoff, { isolationKey, profile }, fetchImpl = fetch) {
  if (!isolationKey.startsWith(MCP_TURN_PREFIX)) throw new Error('Invalid Connector turn Runtime')
  const requestId = isolationKey.slice(MCP_TURN_PREFIX.length)
  validateMcpTurn(handoff, requestId, profile)
  const invocations = new AsyncLocalStorage()
  const url = credentialUrl(handoff.url)
  return Object.freeze({
    invocationScoped: true,
    async accessToken() {
      const invocation = invocations.getStore()
      if (!invocation?.active || invocation.signal.aborted || Date.now() >= handoff.expiresAt * 1000) return
      const token = await redeemEnterpriseMcpToken(url, handoff.grant,
        { runtime: isolationKey, tool: invocation.name }, fetchImpl, invocation.signal)
      if (invocation.active && !invocation.signal.aborted) return token
    },
    async execute(name, signal, fn) {
      if (!handoff.tools.includes(name)) throw new Error('Tool not authorized for this Connector turn')
      signal.throwIfAborted()
      const invocation = { name, signal, active: true }
      try { return await invocations.run(invocation, fn) }
      finally { invocation.active = false }
    },
  })
}
