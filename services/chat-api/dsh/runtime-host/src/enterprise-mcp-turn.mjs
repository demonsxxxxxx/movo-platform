import { AsyncLocalStorage } from 'node:async_hooks'
import { credentialUrl, matchesOrganizationPlugin, redeemEnterpriseMcpToken } from './enterprise-mcp-login.mjs'
import { usesEnterpriseHost } from './runtime-placement.mjs'
import { deferredToolOwners } from './deferred-plugin-registry.mjs'

export const MCP_TURN_PREFIX = 'mcp-turn:'

// A chat child receives only tool names. Its parent owns the grant until
// the turn finishes, is cancelled, or the signed-in session expires.
export async function forwardConnectorTurn(pool, entry, sessionId, handoff, body, send) {
  const targets = boundTurnTargets(handoff, body.requestId, entry.runtime.runtimeId, sessionId, entry.profile)
  if (entry.credential || entry.turns.has(sessionId)) throw new Error('Invalid Connector chat Runtime')
  const turn = { targets, requestId: body.requestId, stop: new AbortController(), calls: new Map(), tail: Promise.resolve() }
  entry.turns.set(sessionId, turn)
  turn.expiry = setTimeout(() => pool.releaseTurn(entry, sessionId, turn.requestId),
    handoff.targets[0].expiresAt * 1000 - Date.now())
  turn.expiry.unref()
  try {
    return await send({ ...body, mcpTurnRoute: [...targets.keys()] })
  } catch (error) {
    pool.releaseTurn(entry, sessionId, turn.requestId)
    throw error
  }
}

function validateTarget(handoff, requestId, profile) {
  const plugin = profile?.plugins?.find(item => matchesOrganizationPlugin(item, handoff))
  if (!/^turn-[0-9a-f-]{36}$/.test(requestId ?? '') || !handoff?.isolationKey?.startsWith(MCP_TURN_PREFIX + requestId + ':') ||
      !profile?.subjectUserId || profile.deferredPlugins?.length || !plugin || !credentialUrl(handoff.url, handoff.grant) ||
      typeof handoff.grant !== 'string' || !handoff.grant || handoff.grant.length > 4096 ||
      !Number.isSafeInteger(handoff.expiresAt) || !Array.isArray(handoff.tools) || !handoff.tools.length ||
      !handoff.tools.every(name => plugin.tool_names?.includes(name) && plugin.session_tools?.includes(name) &&
        !plugin.tool_requirements?.[name]?.length)) {
    throw new Error('Invalid plugin turn handoff')
  }
  return plugin
}

export function boundTurnTargets(handoff, requestId, runtimeId, sessionId, profile) {
  if (handoff.parentRuntimeId !== runtimeId || handoff.parentSessionId !== sessionId) {
    throw new Error('Connector turn does not match the chat Runtime and Session')
  }
  return turnTargets(handoff.targets, requestId, profile, { runtimeId, sessionId, requestId })
}

export function turnTargets(targets, requestId, profile, parent) {
  const deferred = usesEnterpriseHost(profile)
  const plugins = deferred ? profile.deferredPlugins : profile?.plugins
  if (!Array.isArray(targets) || !targets.length || !plugins?.length ||
      (!deferred && !plugins.every(p => p.source_scope === 'organization'))) {
    throw new Error('Untrusted plugin turn')
  }
  const owners = deferred && new Map(deferredToolOwners(plugins, profile.toolProfile?.tools?.map(t => t.name))
    .map(({ plugin, tool }) => [tool.name, plugin]))
  const byTool = new Map()
  for (const [index, handoff] of targets.entries()) {
    const plugin = validateTarget(handoff, requestId, deferred ? { plugins, subjectUserId: profile.subjectUserId } : profile)
    if (handoff.isolationKey !== MCP_TURN_PREFIX + requestId + ':' + index || handoff.expiresAt !== targets[0].expiresAt ||
        handoff.expiresAt * 1000 <= Date.now()) {
      throw new Error('Mismatched plugin turn')
    }
    const target = { plugin, handoff, parent }
    for (const name of handoff.tools) {
      if (byTool.has(name) || (deferred && owners.get(name) !== plugin) ||
          plugins.some(p => p !== plugin && p.tool_names?.includes(name))) {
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
  const url = credentialUrl(handoff.url, handoff.grant)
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
