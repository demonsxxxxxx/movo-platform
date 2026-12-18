export const ENTERPRISE_MCP_CREDENTIAL = 'MOVO_ENTERPRISE_MCP_JWT'

export function sandboxRelayUrl(kind) {
  const admission = process.env.MOVO_EXECUTION_ADMISSION_URL
  if (process.env.MOVO_DSH_PLUGIN_CHILD !== '1' || !process.env.MOVO_EXECUTION_ADMISSION_TOKEN ||
      !/^http:\/\/sandbox-gateway:8101\/v1\/sandbox-relay\/[a-f0-9]{32}\/admission$/.test(admission)) return
  return new URL(kind, admission).href
}

// A child may contact only its own lease relay. The original grant never leaves the parent.
export function credentialUrl(value, grant) {
  const url = typeof value === 'string' ? URL.parse(value) : null
  if (!url || !['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) return
  const admission = process.env.MOVO_EXECUTION_ADMISSION_URL
  if (process.env.MOVO_DSH_PLUGIN_CHILD === '1' && admission) {
    if (grant !== process.env.MOVO_EXECUTION_ADMISSION_TOKEN || url.href !== sandboxRelayUrl('enterprise-credential')) return
  } else if (url.pathname !== '/internal/dsh/mcp-login-credential') return
  return url
}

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
  const url = credentialUrl(handoff?.url, handoff?.grant)
  if (!isolationKey?.match(/^mcp-login:[0-9a-f]{64}$/) || !profile?.subjectUserId ||
      profile.plugins?.length !== 1 || profile.deferredPlugins?.length || !matchesOrganizationPlugin(plugin, handoff) ||
      typeof handoff?.grant !== 'string' || !handoff.grant || !url) {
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
