import assert from 'node:assert/strict'
import test from 'node:test'

import { createMcpTurnAuth, turnTargets } from '../src/enterprise-mcp-turn.mjs'

const list = 'mcp_connector_server_list'
const invoke = 'mcp_connector_invoke_tool'
const isolationKey = 'mcp-turn:turn-8571b9e2-1b5f-4d94-9e9d-82c088fc044f:0'
const plugin = { name: 'dsh-mcp-connector', source_scope: 'organization', installation_id: 'approved',
  archive_id: 'a'.repeat(32), archive_digest: 'a'.repeat(64), version: '1.0.6', tool_names: [list, invoke], session_tools: [list, invoke] }
const profile = { plugins: [plugin], subjectUserId: 'speaker' }
const handoff = { isolationKey, pluginBinding: JSON.stringify(['approved', plugin.name, plugin.version, plugin.archive_id, plugin.archive_digest]),
  expiresAt: Math.floor(Date.now() / 1000) + 60, grant: 'synthetic', tools: [list, invoke],
  url: 'http://chat-api:8000/internal/dsh/mcp-login-credential' }

test('only current Connector dispatches redeem, without reusing the previous token', async () => {
  const calls = []
  const auth = createMcpTurnAuth(handoff, { isolationKey, profile }, async (_url, request) => {
    calls.push(JSON.parse(request.body))
    return calls.length === 3 ? new Response(null, { status: 401 }) : Response.json({ access_token: 'fixture' })
  })
  const { signal } = new AbortController()
  assert.equal(await auth.accessToken(), undefined)
  let background
  let finish
  await auth.execute(list, signal, async () => {
    assert.equal(await auth.accessToken(), 'fixture')
    background = new Promise(resolve => { finish = resolve }).then(() => auth.accessToken())
  })
  finish()
  assert.equal(await background, undefined)
  await auth.execute(invoke, signal, async () => {
    assert.equal(await auth.accessToken(), 'fixture')
    assert.equal(await auth.accessToken(), undefined)
  })
  await assert.rejects(auth.execute('mcp_connector_configure', signal, () => assert.fail('unauthorized dispatch')))
  assert.deepEqual(calls, [list, invoke, invoke].map(tool => ({ runtime: isolationKey, tool })))
})

test('identity handoff cannot be installed in a mixed or unapproved Runtime', () => {
  for (const plugins of [[plugin, { name: 'other' }], [{ ...plugin, archive_digest: 'b'.repeat(64) }],
    [{ ...plugin, source_scope: 'personal' }]]) {
    assert.throws(() => createMcpTurnAuth(handoff, { isolationKey, profile: { ...profile, plugins } }))
  }
})

test('each organization plugin has a distinct turn child; private and ambiguous routes are rejected', () => {
  const other = { name: 'directory', source_scope: 'organization', version: '1.0.0', spec: 'directory@1.0.0',
    installation_id: 'other', tool_names: ['people'], session_tools: ['people'] }
  const second = { ...handoff, isolationKey: isolationKey.slice(0, -1) + '1', tools: ['people'],
    pluginBinding: JSON.stringify(['other', other.name, other.version, other.spec, '']) }
  const routes = extra => turnTargets([handoff, second], isolationKey.split(':')[1], { ...profile, plugins: [plugin, other, ...extra] })
  const targets = routes([])
  assert.equal(targets.get(list), targets.get(invoke))
  assert.equal(targets.get('people').plugin, other)
  assert.notEqual(targets.get('people'), targets.get(list))
  assert.throws(() => routes([{ source_scope: 'personal' }]))
  assert.throws(() => routes([{ source_scope: 'organization', tool_names: ['people'] }]))
})
