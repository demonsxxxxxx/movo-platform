// Run with the unpacked Connector under the Runtime Host's dependency tree.
// MOVO_CONNECTOR_PACKAGE points at its package directory (not the .tgz).
import assert from 'node:assert/strict'
import { resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import test from 'node:test'

const packageDir = process.env.MOVO_CONNECTOR_PACKAGE
const loadConnector = name => import(pathToFileURL(resolve(packageDir, 'lib', name)))

async function startConnector({ enterpriseAuth, connections = new Map() }) {
  const { apply, Config } = await loadConnector('index.js')
  const disposers = []
  const tools = new Map()
  const ctx = {
    get: key => key === 'enterpriseAuth' ? enterpriseAuth : undefined,
    logger: () => ({ info() {}, warn() {}, error() {}, debug() {} }),
    storageDomain: { async open() {
      const tables = new Map(['grants', 'catalog', 'snapshots', 'governance', 'connection_scopes', 'tool_catalog']
        .map(name => [name, new Map()]))
      tables.set('connections', connections)
      return { tables, async close() {} }
    } },
    tools: { register(tool) { tools.set(tool.name, tool); return () => tools.delete(tool.name) } },
    effect(fn) { disposers.push(fn()) },
  }
  const dispose = () => { for (const fn of disposers.reverse()) fn?.() }
  try {
    await apply(ctx, Config({ catalogUrl: '', persistSecrets: false, logsEnabled: false }))
  } catch (error) {
    dispose()
    throw error
  }
  return { tools, dispose }
}

test('Connector only checks a turn-scoped enterprise identity from a tool call', { skip: !packageDir }, async t => {
  t.mock.timers.enable({ apis: ['setInterval', 'setTimeout'] })
  for (const invocationScoped of [true, false]) {
    let checks = 0
    const enterpriseAuth = { invocationScoped, async accessToken() { checks++ } }
    const { tools, dispose } = await startConnector({ enterpriseAuth })
    try {
      const startup = checks
      t.mock.timers.tick(15_000)
      await new Promise(setImmediate)
      assert.equal(startup, invocationScoped ? 0 : 1, 'startup must respect invocation scope')
      assert.equal(checks, invocationScoped ? 0 : 2, 'polling must respect invocation scope')
      await tools.get('mcp_connector_server_list').execute({})
      assert.equal(checks, invocationScoped ? 1 : 3, 'explicit tools still consult the provider')
    } finally {
      dispose()
    }
  }
})

test('generic status cannot report an unchecked enterprise inventory as empty', { skip: !packageDir }, async () => {
  const { buildEnterpriseGatewayRecord } = await loadConnector('enterprise-gateway.js')
  const gateway = buildEnterpriseGatewayRecord({ gatewayUrl: 'https://gateway.example.test/', serverCode: 'enabled' })
  const { tools, dispose } = await startConnector({ connections: new Map([[gateway.key, gateway]]) })
  try {
    const status = tools.get('mcp_connector_status')
    const result = await status.execute({})
    assert.match(result.message, /普通 MCP/)
    assert.match(result.message, /尚未核对智享/)
    assert.match(result.message, /mcp_connector_server_list/)
    assert.doesNotMatch(status.output.render({}, result)[0].text, /共 0 条连接/)
  } finally { dispose() }
})

test('live enterprise directory distinguishes enabled, disabled, and uninstalled services', { skip: !packageDir }, async t => {
  const { buildEnterpriseGatewayRecord, ENTERPRISE_GATEWAY_TOOLS } = await loadConnector('enterprise-gateway.js')
  const gateway = buildEnterpriseGatewayRecord({ gatewayUrl: 'https://gateway.example.test/', serverCode: 'enabled' })
  gateway.enterpriseServers.disabled = false
  gateway.enterpriseServers.notAuthorized = true
  let available = true
  t.mock.method(globalThis, 'fetch', async (url, request) => {
    assert.equal(String(url), gateway.url)
    const payload = JSON.parse(request.body)
    if (!available) return new Response(null, { status: 503 })
    if (payload.method === 'notifications/initialized') return new Response(null, { status: 202 })
    const tools = ENTERPRISE_GATEWAY_TOOLS.map(name => ({ name }))
    const servers = ['enabled', 'disabled', 'notInstalled'].map(name => ({ name, toolCount: 1 }))
    const result = {
      initialize: { protocolVersion: payload.params.protocolVersion },
      'tools/list': { tools },
      'tools/call': { structuredContent: { servers, page: 1, hasMore: false } },
    }[payload.method]
    assert.ok(result)
    return Response.json({ jsonrpc: '2.0', id: payload.id, result })
  })
  const jwtPayload = Buffer.from(JSON.stringify({ exp: Math.floor(Date.now() / 1000) + 60 })).toString('base64url')
  const { tools, dispose } = await startConnector({
    enterpriseAuth: { invocationScoped: true, accessToken: async () => `fixture.${jwtPayload}.fixture` },
    connections: new Map([[gateway.key, gateway]]),
  })
  try {
    const list = tools.get('mcp_connector_server_list')
    const result = await list.execute({})
    assert.equal(result.ok, true)
    assert.deepEqual(result.detail.items.map(({ serverCode, localInstalled, localEnabled }) =>
      [serverCode, localInstalled, localEnabled]), [
      ['enabled', true, true], ['disabled', true, false], ['notInstalled', false, false],
    ])
    assert.match(list.output.render({}, result)[0].text, /已安装 2 个，其中已启用 1 个/)
    available = false
    const failed = await list.execute({})
    assert.equal(failed.ok, false)
    assert.doesNotMatch(list.output.render({}, failed)[0].text, /已安装 0 个/)
  } finally { dispose() }
})
