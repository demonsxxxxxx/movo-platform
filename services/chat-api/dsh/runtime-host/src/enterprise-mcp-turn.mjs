import { AsyncLocalStorage } from 'node:async_hooks'
import { matchesOrganizationPlugin, redeemEnterpriseMcpToken } from './enterprise-mcp-login.mjs'

export const MCP_TURN_PREFIX = 'mcp-turn:'

function credentialUrl(value) {
  const url = typeof value === 'string' ? URL.parse(value) : null
  if (!url || !['http:', 'https:'].includes(url.protocol) || url.username || url.password ||
      url.search || url.hash || url.pathname !== '/internal/dsh/mcp-login-credential') return undefined
  return url
}

function validateTarget(handoff, requestId, profile) {
  const plugin = profile?.plugins?.find(item => matchesOrganizationPlugin(item, handoff))
  if (!/^turn-[0-9a-f-]{36}$/.test(requestId ?? '') || !handoff?.isolationKey?.startsWith(MCP_TURN_PREFIX + requestId + ':') ||
      !profile?.subjectUserId || profile.deferredPlugins?.length || !plugin || !credentialUrl(handoff.url) ||
      typeof handoff.grant !== 'string' || !handoff.grant || handoff.grant.length > 4096 ||
      !Number.isSafeInteger(handoff.expiresAt) || !Array.isArray(handoff.tools) || !handoff.tools.length ||
      !handoff.tools.every(name => plugin.tool_names?.includes(name) && plugin.session_tools?.includes(name) &&
        !plugin.tool_requirements?.[name]?.length)) {
    throw new Error('Invalid plugin turn handoff')
  }
  return plugin
}

export function turnTargets(targets, requestId, profile) {
  if (!Array.isArray(targets) || !targets.length || !profile?.plugins?.every(p => p.source_scope === 'organization')) {
    throw new Error('Untrusted plugin turn')
  }
  const byTool = new Map()
  for (const [index, handoff] of targets.entries()) {
    const plugin = validateTarget(handoff, requestId, profile)
    if (handoff.isolationKey !== MCP_TURN_PREFIX + requestId + ':' + index || handoff.expiresAt !== targets[0].expiresAt) {
      throw new Error('Mismatched plugin turn')
    }
    const target = { plugin, handoff }
    for (const name of handoff.tools) {
      if (byTool.has(name) || profile.plugins.some(p => p !== plugin && p.tool_names?.includes(name))) {
        throw new Error('Ambiguous plugin tool')
      }
      byTool.set(name, target)
    }
  }
  return byTool
}

// Installed only in the dedicated plugin child. Timers, plugin UI and
// unrelated tools have no invocation context and cannot redeem the grant.
export function createMcpTurnAuth(handoff, { isolationKey, profile }, fetchImpl = fetch) {
  if (profile?.plugins?.length !== 1 || handoff?.isolationKey !== isolationKey || !/^mcp-turn:turn-[0-9a-f-]{36}:\d+$/.test(isolationKey)) {
    throw new Error('Invalid plugin turn Runtime')
  }
  validateTarget(handoff, isolationKey.split(':')[1], profile)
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
      if (!handoff.tools.includes(name)) throw new Error('Tool not authorized for this plugin turn')
      signal.throwIfAborted()
      const invocation = { name, signal, active: true }
      try { return await invocations.run(invocation, fn) }
      finally { invocation.active = false }
    },
  })
}
