import assert from 'node:assert/strict'
import test from 'node:test'

import { apply } from '../src/official-host/web-startup-compat.mjs'

test('legacy plugin webRuntime is available without adding any trusted hosts', () => {
  const services = new Map()
  apply({ provide: (name, value) => services.set(name, value) })
  assert.equal(services.get('webStartup').host, '127.0.0.1')
  assert.equal(services.get('webStartup').openBrowser, false)
  assert.deepEqual(services.get('webRuntime')?.trustedHosts, [])
})
