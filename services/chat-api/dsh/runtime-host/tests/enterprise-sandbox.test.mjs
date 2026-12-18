import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import { randomUUID } from 'node:crypto'
import test from 'node:test'
import { ContainerPluginRuntimePool } from '../src/container-plugin-runtime.mjs'
import { sandboxCredential } from '../src/enterprise-credential-relay.mjs'
import { boundTurnTargets } from '../src/enterprise-mcp-turn.mjs'
import { createEnterpriseMcpAuth } from '../src/enterprise-mcp-login.mjs'
import { readJson, sendJson } from '../src/http-utils.mjs'

const name = 'fixture_list'
const requestId = 'turn-' + randomUUID()
const plugin = { installation_id: 'installed', name: 'directory', version: '1.0.0', spec: 'directory@1.0.0',
  source_scope: 'organization', tool_names: [name], session_tools: [name] }
const profile = { subjectUserId: 'speaker', plugins: [plugin], profileVersion: 'version', accessToken: 'private-model' }
const base = { tenantId: 'org', profileVersion: 'version', modelProfile: profile }
const url = 'http://chat-api:8000/internal/dsh/mcp-login-credential'
const isolationKey = 'mcp-login:' + 'a'.repeat(64)
const turnKey = 'mcp-turn:' + requestId + ':0'
const pluginBinding = JSON.stringify(['installed', plugin.name, plugin.version, plugin.spec, ''])

function credential(runtime, parent) {
  const exp = Math.floor(Date.now() / 1000) + 120
  const claims = { tenant: 'org', sub: 'speaker', profile: 'version', runtime, package: pluginBinding, exp, tools: [name],
    parent, session: 'session', request: requestId, conversation: 'conversation' }
  const grant = 'fixture.' + Buffer.from(JSON.stringify(claims)).toString('base64url') + '.private'
  return { url, grant, pluginBinding, ...(runtime === isolationKey ? { expiresAt: String(exp) }
    : { expiresAt: exp, tools: [name], isolationKey: runtime }) }
}

test('sandbox binding rejects wrong user, tenant, package, scope, endpoint and expiry', () => {
  const mcpLogin = credential(isolationKey)
  const body = { ...base, isolationKey, mcpLogin }
  for (const patch of [{ tenantId: 'other' }, { modelProfile: { ...profile, subjectUserId: 'other' } },
    { modelProfile: { ...profile, plugins: [{ ...plugin, source_scope: 'personal' }] } },
    { modelProfile: { ...profile, plugins: [plugin, plugin] } }, { mcpTurn: credential(turnKey) },
    { mcpLogin: { ...mcpLogin, url: url.replace('chat-api', 'elsewhere') } },
    { mcpLogin: { ...mcpLogin, expiresAt: '100' } }, { isolationKey: 'mcp-login:' + 'b'.repeat(64) }]) {
    assert.throws(() => sandboxCredential({ ...body, ...patch }))
  }
  const handoff = { parentRuntimeId: 'parent', parentSessionId: 'session', targets: [credential(turnKey)] }
  const deferred = { ...plugin, deferred_tool_contracts: [{ name }] }
  const personal = { ...plugin, source_scope: 'personal', tool_names: ['other'] }
  const target = (plugins, session = 'session') => boundTurnTargets(handoff, requestId, 'parent', session,
    { subjectUserId: 'speaker', runtimePlacement: 'enterprise-host', deferredPlugins: plugins })
  assert.equal(target([deferred, personal]).get(name).plugin, deferred)
  assert.throws(() => target([deferred], 'unrelated'))
  assert.throws(() => target([plugin]))
  assert.throws(() => target([deferred, { ...personal, tool_names: [name] }]))
  assert.throws(() => sandboxCredential({ ...base, isolationKey: turnKey, mcpTurn: credential(turnKey, 'parent') },
    { runtimeId: 'parent', sessionId: 'different', requestId }), /Mismatched/)
})

test('lease relay isolates UI, chat and active tool credentials and cancels in-flight redemption', async t => {
  const listen = async server => {
    await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
    t.after(() => { server.closeAllConnections(); server.close() })
    return `http://127.0.0.1:${server.address().port}`
  }
  const originalFetch = globalThis.fetch
  const exchanges = []
  let delay
  t.mock.method(globalThis, 'fetch', async (input, options) => {
    if (String(input) !== url) return originalFetch(input, options)
    exchanges.push({ authorization: options.headers.authorization, scope: JSON.parse(options.body) })
    if (delay) await delay()
    return Response.json({ access_token: 'fixture-' + exchanges.length })
  })
  const children = new Map()
  let sent, toolStatus, wrongToolStatus
  const child = createServer(async (req, res) => {
    if (req.url === '/health') return sendJson(res, 200, { ok: true, kernel: 'dsh' })
    const id = req.headers.authorization.slice(7)
    const body = await readJson(req)
    if (req.url === '/v1/runtimes') children.set(id, body)
    if (req.url.endsWith('/send')) sent = body
    if (req.url.endsWith('/connector-tool')) {
      wrongToolStatus = (await redeem(id, { runtime: turnKey, tool: 'other' })).status
      toolStatus = (await redeem(id, { runtime: turnKey, tool: name })).status
      return sendJson(res, 200, { value: { content: [], isError: false } })
    }
    sendJson(res, 200, { runtimeId: id, isolationKey: children.get(id)?.isolationKey, profileVersion: 'version' })
  })
  await listen(child)
  const managerUrl = await listen(createServer((req, res) => {
    const id = randomUUID().replaceAll('-', '')
    sendJson(res, 200, { lease_id: id, host: '127.0.0.1', port: child.address().port, token: id })
  }))
  const pool = new ContainerPluginRuntimePool({ managerUrl, managerToken: 'manager' })
  const host = await listen(createServer((req, res) => req.url.endsWith('/send')
    ? pool.forwardTurn(pool.get(chat), 'session', req, res) : pool.relay(req, res)))
  const post = (path, body, token) => originalFetch(host + path, {
    method: 'POST', headers: { authorization: 'Bearer ' + token }, body: JSON.stringify(body),
  })
  const redeem = (id, scope, token = id) => post(`/v1/sandbox-relay/${id}/enterprise-credential`, scope, token)
  const scope = { runtime: isolationKey }
  let chat
  try {
    const { runtimeId: ui } = await pool.create({ ...base, isolationKey, mcpLogin: credential(isolationKey) })
    chat = (await pool.create({ ...base, isolationKey: 'chat' })).runtimeId
    const uiEntry = pool.get(ui)
    uiEntry.lastUsedAt = 1
    assert.equal((await redeem(ui, scope, chat)).status, 401)
    assert.equal((await redeem(chat, scope)).status, 403)
    assert.equal((await redeem(ui, { ...scope, tool: name })).status, 403)
    assert.equal((await redeem(ui, { runtime: turnKey })).status, 403)
    assert.equal(exchanges.length, 0)
    const first = await redeem(ui, scope)
    assert.equal(first.headers.get('cache-control'), 'no-store')
    assert.equal((await first.json()).access_token, 'fixture-1')
    assert.equal((await (await redeem(ui, scope)).json()).access_token, 'fixture-2')
    assert.equal(uiEntry.lastUsedAt, 1, 'neither denied nor successful credential polls renew the UI lease')
    const mcpTurn = { parentRuntimeId: chat, parentSessionId: 'session', targets: [credential(turnKey, chat)] }
    const sentResult = await post('/send', { requestId, mcpTurn, mcpTurnRoute: ['untrusted'] })
    assert.equal(sentResult.status, 202)
    assert.deepEqual(sent, { requestId, mcpTurnRoute: [name] })
    const dispatch = payload => post(`/v1/sandbox-relay/${chat}/enterprise-turn`,
      { sessionId: 'session', requestId, action: 'call', name, args: {}, ...payload }, chat)
    assert.equal((await dispatch({ name: 'other' })).status, 403)
    assert.equal((await dispatch({ sessionId: 'other' })).status, 403)
    assert.equal((await dispatch({})).status, 200)
    assert.equal(wrongToolStatus, 403)
    assert.equal(toolStatus, 200)
    assert.equal(exchanges[2].authorization, 'Bearer ' + mcpTurn.targets[0].grant)
    const [tool] = [...children.keys()].slice(-1)
    assert.equal((await redeem(tool, { runtime: turnKey, tool: name })).status, 401)
    assert.doesNotMatch(JSON.stringify([...children.values()]), /private|chat-api|fixture\./)
    assert.equal((await dispatch({ action: 'end' })).status, 200)
    assert.equal((await dispatch({})).status, 403)
    const started = Promise.withResolvers(), finish = Promise.withResolvers()
    delay = () => { started.resolve(); return finish.promise }
    const inFlight = redeem(ui, scope)
    await started.promise
    await pool.dispose(ui)
    finish.resolve()
    assert.equal((await inFlight).status, 403)
    assert.equal((await redeem(ui, scope)).status, 401)
    const env = process.env
    const saved = { ...env }
    try {
      env.MOVO_DSH_PLUGIN_CHILD = '1'
      env.MOVO_EXECUTION_ADMISSION_URL = `http://sandbox-gateway:8101/v1/sandbox-relay/${ui}/admission`
      env.MOVO_EXECUTION_ADMISSION_TOKEN = ui
      const childAuth = login => createEnterpriseMcpAuth(login, { isolationKey, profile })
      assert.ok(childAuth(children.get(ui).mcpLogin))
      assert.throws(() => childAuth(credential(isolationKey)))
      assert.throws(() => childAuth({ ...children.get(ui).mcpLogin, grant: chat }))
    } finally {
      for (const key of ['MOVO_DSH_PLUGIN_CHILD', 'MOVO_EXECUTION_ADMISSION_URL', 'MOVO_EXECUTION_ADMISSION_TOKEN']) {
        if (saved[key] === undefined) delete env[key]
        else env[key] = saved[key]
      }
    }
  } finally { await pool.disposeAll() }
})
