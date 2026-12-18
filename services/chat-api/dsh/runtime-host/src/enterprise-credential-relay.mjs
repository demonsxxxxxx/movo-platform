import { createHash } from 'node:crypto'
import { createEnterpriseMcpAuth, redeemEnterpriseMcpToken } from './enterprise-mcp-login.mjs'
import { createMcpTurnAuth } from './enterprise-mcp-turn.mjs'
import { relayBase } from './plugin-credential-relay.mjs'

const endpoint = 'http://chat-api:8000/internal/dsh/mcp-login-credential'

// Compare the routing context before giving a lease access. Only Chat API can
// authenticate the grant; it verifies the signature and live access on every use.
export function sandboxCredential({ tenantId, modelProfile: profile, isolationKey, profileVersion, mcpLogin, mcpTurn }, parent) {
  if (mcpLogin === undefined && mcpTurn === undefined) return
  const turn = mcpTurn !== undefined
  const handoff = turn ? mcpTurn : mcpLogin
  const expiresAt = Number(handoff?.expiresAt)
  if (!tenantId || !profileVersion || profile?.profileVersion !== profileVersion || (turn && mcpLogin !== undefined) ||
      handoff?.url !== endpoint || !Number.isSafeInteger(expiresAt) || expiresAt * 1000 <= Date.now()) {
    throw new Error('Invalid sandbox login scope')
  }
  if (turn) createMcpTurnAuth(handoff, { isolationKey, profile })
  else createEnterpriseMcpAuth(handoff, { isolationKey, profile })
  let claims
  try { claims = JSON.parse(Buffer.from(handoff.grant.split('.')[1], 'base64url').toString()) }
  catch { throw new Error('Invalid sandbox login grant') }
  if (claims?.tenant !== tenantId || claims.sub !== profile.subjectUserId || claims.profile !== profileVersion ||
      claims.runtime !== isolationKey || claims.package !== handoff.pluginBinding || claims.exp !== expiresAt ||
      (turn && (!parent || claims.parent !== parent.runtimeId || claims.session !== parent.sessionId ||
        claims.request !== parent.requestId || !claims.conversation || !Array.isArray(claims.tools) ||
        !handoff.tools.every(name => claims.tools.includes(name))))) {
    throw new Error('Mismatched sandbox login grant')
  }
  const stop = new AbortController()
  return {
    expires: expiresAt * 1000, stop,
    // Same key as Chat API conversation_space_key(). DSH 0.3 does not retain
    // custom session header fields when a deferred tool needs its directory.
    conversationKey: turn ? createHash('sha256').update(claims.conversation).digest('hex') : undefined,
    forChild(lease) {
      if (!/^[a-f0-9]{32}$/.test(lease.lease_id) || !lease.token) throw new Error('Invalid sandbox lease')
      return { [turn ? 'mcpTurn' : 'mcpLogin']: {
        url: `${relayBase(lease)}/enterprise-credential`, grant: lease.token,
        expiresAt: handoff.expiresAt, pluginBinding: handoff.pluginBinding,
        ...(turn ? { isolationKey, tools: handoff.tools } : {}),
      } }
    },
    async redeem(scope, invocation) {
      if (scope?.runtime !== isolationKey || stop.signal.aborted || Date.now() >= this.expires ||
          Object.keys(scope).length !== (turn ? 2 : 1) ||
          (turn && (!invocation || scope.tool !== invocation.name || !handoff.tools.includes(scope.tool)))) return
      const signal = turn ? AbortSignal.any([stop.signal, invocation.signal]) : stop.signal
      if (signal.aborted) return
      const token = await redeemEnterpriseMcpToken(endpoint, handoff.grant,
        { runtime: isolationKey, ...(turn ? { tool: invocation.name } : {}) }, fetch, signal)
      if (!signal.aborted && Date.now() < this.expires) return token
    },
  }
}
