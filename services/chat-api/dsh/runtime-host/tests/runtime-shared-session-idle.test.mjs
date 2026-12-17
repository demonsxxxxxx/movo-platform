import assert from 'node:assert/strict'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'

import { RuntimeHttpServer } from '../src/runtime-http-server.mjs'

const TOKEN = 'runtime-shared-session-test-token'

async function request(base, path, init = {}) {
  const response = await fetch(`${base}${path}`, {
    ...init,
    headers: {
      authorization: `Bearer ${TOKEN}`,
      'content-type': 'application/json',
      ...init.headers,
    },
  })
  return { status: response.status, body: await response.json() }
}

test('idle retirement releases ownership so another Host can resume shared Session storage', async () => {
  const root = await mkdtemp(join(tmpdir(), 'askai-runtime-shared-idle-'))
  const previousIdle = process.env.MOVO_DSH_SESSION_IDLE_SECONDS
  process.env.MOVO_DSH_SESSION_IDLE_SECONDS = '1'
  const first = new RuntimeHttpServer({ storageRoot: root, authToken: TOKEN })
  const second = new RuntimeHttpServer({ storageRoot: root, authToken: TOKEN })
  try {
    const firstAddress = await first.start()
    const secondAddress = await second.start()
    const firstBase = `http://${firstAddress.host}:${firstAddress.port}`
    const secondBase = `http://${secondAddress.host}:${secondAddress.port}`
    const runtimeBody = JSON.stringify({ isolationKey: 'shared-session-idle-e2e', profileVersion: 'rp-test' })
    const firstRuntime = await request(firstBase, '/v1/runtimes', { method: 'POST', body: runtimeBody })
    const secondRuntime = await request(secondBase, '/v1/runtimes', { method: 'POST', body: runtimeBody })
    assert.equal(firstRuntime.status, 201)
    assert.equal(secondRuntime.status, 201)

    const firstRuntimePath = `/v1/runtimes/${firstRuntime.body.runtimeId}`
    const created = await request(firstBase, `${firstRuntimePath}/sessions`, {
      method: 'POST',
      body: JSON.stringify({ sessionId: 'shared-session-idle' }),
    })
    assert.equal(created.status, 201)

    const secondRuntimePath = `/v1/runtimes/${secondRuntime.body.runtimeId}`
    const deadline = Date.now() + 10_000
    let resumed
    do {
      resumed = await request(secondBase, `${secondRuntimePath}/sessions/shared-session-idle/resume`, {
        method: 'POST',
        body: JSON.stringify({ cursorFloor: 0 }),
      })
      if (resumed.status === 200) break
      await new Promise(resolvePromise => setTimeout(resolvePromise, 200))
    } while (Date.now() < deadline)

    assert.equal(resumed.status, 200, JSON.stringify(resumed.body))
    assert.equal(resumed.body.sessionId, 'shared-session-idle')
    assert.equal(resumed.body.status, 'idle')
  } finally {
    if (previousIdle === undefined) delete process.env.MOVO_DSH_SESSION_IDLE_SECONDS
    else process.env.MOVO_DSH_SESSION_IDLE_SECONDS = previousIdle
    await second.stop()
    await first.stop()
    await rm(root, { recursive: true, force: true })
  }
})
