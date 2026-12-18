import assert from 'node:assert/strict'
import { createRequire } from 'node:module'

;(globalThis as { require?: unknown }).require = createRequire(import.meta.url)
const { default: axios } = await import('axios')
const requests: string[] = []
axios.defaults.adapter = async config => {
  requests.push(config.url!)
  return { config, status: 200, statusText: 'OK', headers: {}, data: { code: 0, data: { token: 'test-session' } } }
}
const { useSsoLanding } = await import('../src/composables/useSsoLanding')
let enterprise = true
const callback = new URL('https://example.test/?code=test-code&state=test-state&desktop-turn=one')
Object.assign(globalThis, {
  window: { location: callback, history: { replaceState: (_: unknown, __: string, url: string) => {
    assert.equal(url, '/?desktop-turn=one')
  } } },
  fetch: async (url: string) => {
    requests.push(url)
    return Response.json({ enabled: enterprise, adLoginUrl: null })
  },
})
const landing = useSsoLanding({
  onLoginSuccess: () => requests.push('login'),
  selectSession: async () => assert.fail('Unexpected session selection'),
  showError: message => assert.fail(message),
})
const config = '/askai-api/api/auth/enterprise/config'
assert.equal(await landing.processSsoStartup(false), 'none')
assert.deepEqual(requests.splice(0), [config], 'AD deployments never probe upstream SSO connectors')
landing.captureSsoUrlParams()
assert.equal(await landing.processSsoStartup(true), 'none')
assert.deepEqual(requests.splice(0), [config], 'An SSO callback cannot replace the AD session')
enterprise = false
assert.equal(await landing.processSsoStartup(false), 'authenticated')
assert.deepEqual(requests, [config, '/auth/sso/exchange', 'login'])
console.log('Enterprise login and connector startup checks passed')
