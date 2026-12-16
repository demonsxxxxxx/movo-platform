export const ENTERPRISE_MCP_CREDENTIAL = 'MOVO_ENTERPRISE_MCP_JWT'

export function matchesOrganizationPlugin(plugin, handoff) {
  if (plugin?.source_scope !== 'organization' || !plugin.installation_id || !plugin.name || !plugin.version) return false
  const source = plugin.archive_id ? [plugin.archive_id, plugin.archive_digest] : [plugin.spec ?? '', plugin.registry ?? '']
  const binding = JSON.stringify([plugin.installation_id, plugin.name, plugin.version, ...source])
  return binding === handoff?.pluginBinding
}

// Install only in a dedicated single-plugin Runtime for one login.
export function createEnterpriseMcpAuth(handoff, { isolationKey, profile }, fetchImpl = fetch) {
  if (handoff === undefined) return undefined
  const plugin = profile?.plugins?.[0]
  const url = typeof handoff?.url === 'string' ? URL.parse(handoff.url) : null
  if (!isolationKey?.match(/^mcp-login:[0-9a-f]{64}$/) || !profile?.subjectUserId ||
      profile.plugins?.length !== 1 || profile.deferredPlugins?.length || !matchesOrganizationPlugin(plugin, handoff) ||
      typeof handoff?.grant !== 'string' || !handoff.grant ||
      !url || !['http:', 'https:'].includes(url.protocol) || url.username || url.password ||
      url.search || url.hash || url.pathname !== '/internal/dsh/mcp-login-credential') {
    throw new Error('Invalid plugin login handoff')
  }
  const grant = handoff.grant
  return Object.freeze({
    credentialRef: ENTERPRISE_MCP_CREDENTIAL,
    accessToken: () => redeemEnterpriseMcpToken(url, grant, { runtime: isolationKey }, fetchImpl),
  })
}

export async function redeemEnterpriseMcpToken(url, grant, scope, fetchImpl, signal) {
  const timeout = AbortSignal.timeout(1800)
  try {
    const response = await fetchImpl(url, {
      method: 'POST', redirect: 'error', cache: 'no-store', signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
      headers: { authorization: `Bearer ${grant}`, 'content-type': 'application/json' },
      body: JSON.stringify(scope),
    })
    if (!response.ok) {
      await response.body?.cancel()
      return undefined
    }
    const { access_token: token } = await response.json()
    return typeof token === 'string' && token.length <= 8192 ? token : undefined
  } catch {
    return undefined
  }
}
