import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import test from 'node:test'

import { RuntimeIdleReaper } from '../src/runtime-idle-reaper.mjs'

test('only the final plugin page disconnect starts the idle countdown', async t => {
  const removed = []
  const entry = {}
  const reaper = new RuntimeIdleReaper({ idleMs: 900_000, onIdle: item => removed.push(item) })
  t.after(() => reaper.stop())
  t.mock.timers.enable({ apis: ['Date'], now: 1_000 })
  reaper.add(entry)
  const first = new EventEmitter()
  const second = new EventEmitter()
  reaper.trackPluginPage(entry, first)
  reaper.trackPluginPage(entry, second)
  t.mock.timers.tick(910_000)
  first.emit('close')
  t.mock.timers.tick(910_000)
  await reaper.sweep()
  assert.equal(await reaper.reclaimOne(), false)
  assert.deepEqual(removed, [])
  second.emit('close')
  t.mock.timers.tick(899_999)
  await reaper.sweep()
  assert.deepEqual(removed, [])
  t.mock.timers.tick(1)
  await reaper.sweep()
  assert.deepEqual(removed, [entry])
  assert.equal(reaper.trackPluginPage(entry, new EventEmitter()), false)
})

test('reaps idle leases and preserves an active request', async () => {
  const removed = []
  const reaper = new RuntimeIdleReaper({
    idleMs: 1000, intervalMs: 60_000,
    onIdle: async entry => { removed.push(entry.id); reaper.delete(entry) },
  })
  try {
    const idle = { id: 'idle' }
    const active = { id: 'active' }
    reaper.add(idle)
    reaper.add(active)
    let release
    const task = reaper.use(active, () => new Promise(resolve => { release = resolve }))
    await reaper.sweep(Date.now() + 2000)
    assert.deepEqual(removed, ['idle'])
    release()
    await task
    await reaper.sweep(Date.now() + 2000)
    assert.deepEqual(removed, ['idle', 'active'])
  } finally { reaper.stop() }
})

test('capacity pressure reclaims only an old idle runtime, never an active request', async () => {
  const removed=[]
  const reaper=new RuntimeIdleReaper({idleMs:900000,onIdle:async e=>{removed.push(e.id);reaper.delete(e)}})
  const old={id:'old'},busy={id:'busy'}
  reaper.add(old); reaper.add(busy)
  let release
  const work=reaper.use(busy,()=>new Promise(resolve=>{release=resolve}))
  try {
    assert.equal(await reaper.reclaimOne(Date.now()+61000),true)
    assert.deepEqual(removed,['old'])
    assert.equal(await reaper.reclaimOne(Date.now()+61000),false)
  } finally {release();await work;reaper.stop()}
})

test('live policy can disable both idle and capacity-pressure reclaim and enable them again', async () => {
  let configured = 0
  const removed = []
  const reaper = new RuntimeIdleReaper({
    idleMs: 900_000, readIdleMs: async () => configured,
    onIdle: async entry => { removed.push(entry.id); reaper.delete(entry) },
  })
  reaper.add({ id: 'resident' })
  try {
    const later = Date.now() + 1_000_000
    await reaper.sweep(later)
    assert.equal(await reaper.reclaimOne(later), false)
    assert.deepEqual(removed, [])
    configured = 900_000
    await reaper.sweep(later)
    assert.deepEqual(removed, ['resident'])
  } finally { reaper.stop() }
})

test('reads do not renew leases, busy agents and concurrent writes block reclamation', async () => {
  const removed = []
  const entry = {}
  let probe = async () => false
  const reaper = new RuntimeIdleReaper({ idleMs: 5, canRetire: () => probe(), onIdle: e => removed.push(e) })
  try {
    reaper.add(entry)
    entry.lastUsedAt = 1
    await reaper.use(entry, async () => {}, false)
    assert.equal(entry.lastUsedAt, 1)
    assert.equal(await reaper.reclaimOne(), false)
    probe = async () => { await reaper.use(entry, async () => {}); return true }
    await reaper.sweep()
    assert.equal(removed.length, 0)
    probe = async () => true
    await reaper.sweep(Date.now() + 100)
    assert.deepEqual(removed, [entry])
  } finally { reaper.stop() }
})

test('an idle event stream does not reserve a container', async () => {
  let release
  const entry = {}
  const reaper = new RuntimeIdleReaper({ idleMs: 100, onIdle: async () => {} })
  reaper.add(entry)
  const pending = reaper.forward(entry, { method: 'GET', url: '/sessions/1/event-stream?after=2' },
    () => new Promise(resolve => { release = resolve }))
  try {
    await reaper.sweep(Date.now() + 101)
    assert.equal(entry.retiring, true)
  } finally {
    release()
    await pending
    reaper.stop()
  }
})
