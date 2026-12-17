import assert from 'node:assert/strict'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'

import { KernelRuntime } from '../src/kernel-runtime.mjs'

function runtime(root, runtimeId, isolationKey = 'tenant:runtime-idle-release') {
  return new KernelRuntime({
    runtimeId,
    isolationKey,
    profileVersion: 'runtime-idle-release-v1',
    storageRoot: root,
  })
}

test('keeps a connector turn target live between tool calls', async () => {
  const root = await mkdtemp(join(tmpdir(), 'askai-runtime-mcp-turn-'))
  const target = runtime(
    root,
    'runtime-mcp-turn-target',
    'mcp-turn:turn-00000000-0000-0000-0000-000000000000:0',
  )
  try {
    await target.start()
    await target.createSession({ sessionId: 'mcp-turn-session' })
    assert.equal(await target.releaseIdleSession('mcp-turn-session'), false)
    assert.deepEqual(target.sessionIds(), ['mcp-turn-session'])
  } finally {
    await target.dispose()
    await rm(root, { recursive: true, force: true })
  }
})

test('releases an idle handle and lets another Runtime resume the persisted Session', async () => {
  const root = await mkdtemp(join(tmpdir(), 'askai-runtime-idle-release-'))
  const first = runtime(root, 'runtime-idle-release-first')
  const second = runtime(root, 'runtime-idle-release-second')
  try {
    await first.start()
    await first.createSession({ sessionId: 'idle-release' })
    assert.deepEqual(first.sessionIds(), ['idle-release'])

    assert.equal(await first.releaseIdleSession('idle-release'), true)
    assert.deepEqual(first.sessionIds(), [])

    await second.start()
    const resumed = await second.resumeSession('idle-release')
    assert.equal(resumed.status, 'idle')
    assert.deepEqual(second.sessionIds(), ['idle-release'])
  } finally {
    await second.dispose()
    await first.dispose()
    await rm(root, { recursive: true, force: true })
  }
})
