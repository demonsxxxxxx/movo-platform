import assert from 'node:assert/strict'
import test from 'node:test'

import { SessionIdleController } from '../src/session-idle-controller.mjs'

test('reaps an idle session once and removes its entry', async () => {
  const retired = []
  const controller = new SessionIdleController({
    idleMs: 1000,
    retire: async (runtimeId, sessionId) => { retired.push([runtimeId, sessionId]); return true },
  })
  controller.observe('runtime', 'session', 0)
  await controller.sweep(999)
  assert.deepEqual(retired, [])
  await controller.sweep(1000)
  await controller.sweep(2000)
  assert.deepEqual(retired, [['runtime', 'session']])
})

test('keeps an active request alive and waits for retirement before the next request', async () => {
  let release
  const retiring = new Promise(resolve => { release = resolve })
  const retired = []
  const controller = new SessionIdleController({
    idleMs: 1000,
    retire: async (runtimeId, sessionId) => { retired.push([runtimeId, sessionId]); await retiring; return true },
  })
  const lease = await controller.enter('runtime', 'session', { now: 0 })
  await controller.sweep(2000)
  assert.deepEqual(retired, [])
  lease.release()

  const sweep = controller.sweep(2000)
  await Promise.resolve()
  assert.deepEqual(retired, [['runtime', 'session']])

  let entered = false
  const next = controller.enter('runtime', 'session', { now: 2100 }).then(entry => { entered = true; return entry })
  await Promise.resolve()
  assert.equal(entered, false)
  release()
  await sweep
  const nextLease = await next
  assert.equal(entered, true)
  nextLease.release()
})

test('a read-only probe does not renew idle time and retireNow respects its floor', async () => {
  const retired = []
  const controller = new SessionIdleController({
    idleMs: 1000,
    retire: async () => { retired.push(true); return true },
  })
  controller.observe('runtime', 'session', 5000)
  const probe = await controller.enter('runtime', 'session', { touch: false, now: 5000 })
  probe.release()
  assert.equal(await controller.retireNow('runtime', 'session', { minIdleMs: 1000, now: 5500 }), false)
  assert.equal(await controller.retireNow('runtime', 'session', { minIdleMs: 1000, now: 7000 }), true)
  assert.equal(retired.length, 1)

  const active = await controller.enter('runtime', 'other', { now: 9000 })
  assert.equal(await controller.retireNow('runtime', 'other', { now: 9000 }), false)
  active.release()
  await controller.sweep(9500)
  assert.equal(retired.length, 1)
})
