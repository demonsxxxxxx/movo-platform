// Run only against the companion loopback fixture, using a local Connector checkout.
import assert from 'node:assert/strict'
import { mkdtemp, rm } from 'node:fs/promises'
import { join, resolve } from 'node:path'
import { pathToFileURL } from 'node:url'

import { createEnterpriseMcpAuth } from '../src/enterprise-mcp-login.mjs'
import { OfficialDshHostComposition } from '../src/official-host/composition.mjs'

const connector = resolve(process.argv[2])
const load = name => import(pathToFileURL(join(connector, 'lib', name)).href)
const { createEnterpriseCredentialRuntime } = await load('enterprise-auth-token.js')
const { fetchEnterpriseCatalog } = await load('enterprise-gateway.js')
const url = 'http://127.0.0.1:18827'
const scratch = await mkdtemp(join(resolve(process.argv[3]), 'mcp-login-'))
const hosts = []

async function request(path, { method = 'GET', token } = {}) {
  const result = await fetch(url + path, { method, headers: token ? { authorization: `Bearer ${token}` } : {} })
  assert.ok(result.ok, `${path} returned ${result.status}`)
  return result.json()
}

async function signIn(employee) {
  const { access_token: companyToken } = await request(`/fixture/company-login/${employee}`)
  const login = await request('/auth/enterprise/login/user', { method: 'POST', token: companyToken })
  assert.ok(!JSON.stringify(login).includes(companyToken), 'sign-in must not return the company token')
  const token = login.data.token
  const scope = await request('/fixture/start-runtime', { method: 'POST', token })
  const enterpriseAuth = createEnterpriseMcpAuth(scope.handoff, scope)
  const storageRoot = join(scratch, `runtime-${hosts.length}`)
  const host = new OfficialDshHostComposition({ storageRoot, durableStorageRoot: storageRoot, enterpriseAuth })
  hosts.push(host)
  const ctx = await host.start()
  const injected = ctx.get('enterpriseAuth')
  assert.ok(injected === enterpriseAuth, 'the official Host must provide enterpriseAuth')
  const credentials = createEnterpriseCredentialRuntime({ enterpriseAuth: injected, requireEnterpriseLogin: true })
  return { token, credentials, isolation: scope.isolationKey }
}

async function catalog({ credentials }) {
  const { items } = await fetchEnterpriseCatalog({ gatewayUrl: url, credentials, timeoutMs: 3000 })
  assert.equal(credentials.publicStatus().source, 'enterprise-auth')
  return items.flatMap(item => item.tools.map(tool => tool.name))
}

try {
  const a = await signIn('demo-a')
  const b = await signIn('demo-b')
  assert.notEqual(a.isolation, b.isolation)
  const results = await Promise.all([catalog(a), catalog(b)])
  assert.deepEqual(results, [['inventory.lookup'], ['quality.lookup']])
  console.log('PASS: demo-a -> inventory.lookup; demo-b -> quality.lookup')
  await request('/auth/logout', { method: 'POST', token: a.token })
  await assert.rejects(() => fetchEnterpriseCatalog({ gatewayUrl: url, credentials: a.credentials }), /未配置/)
  assert.deepEqual(await catalog(b), ['quality.lookup'])
  const aAgain = await signIn('demo-a')
  assert.notEqual(aAgain.isolation, a.isolation)
  assert.deepEqual(await catalog(aAgain), ['inventory.lookup'])
  console.log('PASS: old demo-a cannot redeem after logout; demo-b unchanged; demo-a re-login gets a new scope')
} finally {
  await Promise.all(hosts.map(host => host.dispose()))
  await rm(scratch, { recursive: true, force: true })
}
