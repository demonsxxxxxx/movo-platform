import assert from 'node:assert/strict'
import test from 'node:test'

import { createEnterpriseMcpAuth } from '../src/enterprise-mcp-login.mjs'

const isolationKey = `mcp-login:${'a'.repeat(64)}`
const plugin = { name: 'directory', source_scope: 'organization', installation_id: 'connector', version: '1.0.4' }
const profile = { subjectUserId: 'employee-a', plugins: [plugin] }
const handoff = {
  url: 'http://chat-api:8000/internal/dsh/mcp-login-credential',
  grant: 'fixture-grant', pluginBinding: JSON.stringify(['connector', 'directory', '1.0.4', '', '']),
}

test('the Host requests a fresh credential, without letting redirects or revocation reuse one', async () => {
  let calls = 0
  const auth = createEnterpriseMcpAuth(handoff, { isolationKey, profile }, async (url, request) => {
    assert.equal(String(url), handoff.url)
    assert.equal(request.redirect, 'error')
    assert.equal(request.cache, 'no-store')
    assert.equal(request.headers.authorization, 'Bearer fixture-grant')
    assert.deepEqual(JSON.parse(request.body), { runtime: isolationKey })
    if (++calls === 1) return Response.json({ access_token: 'fixture-token' })
    return new Response(null, { status: 401 })
  })
  assert.equal(await auth.accessToken(), 'fixture-token')
  assert.equal(await auth.accessToken(), undefined)
  assert.equal(calls, 2)
})

test('only a single organization plugin user Runtime can receive an enterprise auth provider', () => {
  assert.equal(createEnterpriseMcpAuth(undefined, {}), undefined)
  for (const wrong of [
    { ...profile, plugins: [{ ...plugin, source_scope: 'personal' }] },
    { ...profile, plugins: [] }, { ...profile, plugins: [{ ...plugin, version: 'other' }] },
    { ...profile, plugins: [plugin, { name: 'other' }] }, { ...profile, subjectUserId: '' },
  ]) {
    assert.throws(() => createEnterpriseMcpAuth(handoff, { isolationKey, profile: wrong }), /Invalid plugin login handoff/)
  }
  assert.throws(() => createEnterpriseMcpAuth({ ...handoff, url: 'http://chat-api:8000/account' },
    { isolationKey, profile }), /Invalid plugin login handoff/)
})
