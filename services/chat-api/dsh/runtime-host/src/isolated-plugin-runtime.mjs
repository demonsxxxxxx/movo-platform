import { withDesktopArtifacts } from './desktop-plugin-artifacts.mjs'
import { randomBytes, randomUUID } from 'node:crypto'
import { spawn } from 'node:child_process'
import { request as httpRequest } from 'node:http'
import { dirname, resolve } from 'node:path'
import { mkdir } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'

import { pluginUserHome } from './plugin-user-home.mjs'
import { RuntimeIdleReaper } from './runtime-idle-reaper.mjs'
import { SharedOperation } from './shared-operation.mjs'
import { turnTargets } from './enterprise-mcp-turn.mjs'
import { readJson, sendJson } from './http-utils.mjs'

const HOST_ENTRY = resolve(dirname(fileURLToPath(import.meta.url)), 'host.mjs')
const READY_EVENT = 'askai-dsh-runtime-ready'

export function pluginChildEnvironment(token, home) {
  const names = [
    'PATH', 'HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'SYSTEMROOT',
    'TEMP', 'TMP', 'TMPDIR', 'NODE_ENV', 'DSH_TELEMETRY_DISABLED',
    'MOVO_DSH_SESSION_IDLE_SECONDS',
    'MOVO_RUNTIME_EXTENSION_MODULE',
  ]
  const env = Object.fromEntries(names.filter(name => process.env[name] !== undefined)
    .map(name => [name, process.env[name]]))
  env.DSH_RUNTIME_HOST_TOKEN = token
  env.MOVO_DSH_PLUGIN_CHILD = '1'
  env.HOME = home
  env.USERPROFILE = home
  env.APPDATA = resolve(home, 'AppData', 'Roaming')
  env.LOCALAPPDATA = resolve(home, 'AppData', 'Local')
  if (process.versions.electron) env.ELECTRON_RUN_AS_NODE = '1'
  return env
}

function waitForReady(child) {
  return new Promise((resolveReady, rejectReady) => {
    let output = ''
    let errorOutput = ''
    const timeout = setTimeout(() => rejectReady(new Error('isolated plugin Runtime did not start')), 30000)
    const cleanup = () => {
      clearTimeout(timeout)
      child.stdout.off('data', onData)
      child.stderr.off('data', onError)
      child.off('exit', onExit)
      child.off('error', onSpawnError)
    }
    const onSpawnError = error => { cleanup(); rejectReady(error) }
    const onExit = code => { cleanup(); rejectReady(new Error(`isolated plugin Runtime exited (${code}): ${errorOutput.slice(-800)}`)) }
    const onError = chunk => { errorOutput = (errorOutput + String(chunk)).slice(-1600) }
    const onData = chunk => {
      output += String(chunk)
      let lineEnd
      while ((lineEnd = output.indexOf('\n')) >= 0) {
        const line = output.slice(0, lineEnd)
        output = output.slice(lineEnd + 1)
        try {
          const event = JSON.parse(line)
          if (event.type === READY_EVENT && Number.isInteger(event.port)) {
            cleanup()
            resolveReady(event.port)
            return
          }
        } catch { /* DSH may write ordinary startup diagnostics. */ }
      }
    }
    child.on('exit', onExit)
    child.on('error', onSpawnError)
    child.stdout.on('data', onData)
    child.stderr.on('data', onError)
  })
}

function requestJson(port, token, method, path, body, signal) {
  return new Promise((resolveRequest, rejectRequest) => {
    const request = httpRequest({
      hostname: '127.0.0.1', port, path, method, signal,
      headers: { authorization: `Bearer ${token}`, 'content-type': 'application/json' },
    }, response => {
      let text = ''
      response.on('error', rejectRequest)
      response.on('data', chunk => { text += String(chunk) })
      response.on('end', () => {
        let result
        try { result = JSON.parse(text) } catch { rejectRequest(new Error('isolated plugin Runtime returned invalid JSON')); return }
        if (response.statusCode >= 400) rejectRequest(new Error(result?.error?.message || 'isolated plugin Runtime failed'))
        else resolveRequest(result)
      })
    })
    request.on('error', rejectRequest)
    request.end(body === undefined ? undefined : JSON.stringify(body))
  })
}

export class IsolatedPluginRuntimePool {
  #creation = new SharedOperation()
  #reaper = new RuntimeIdleReaper({
    idleMs: 900_000,
    canRetire: async entry => entry.turns.size === 0 && (await requestJson(entry.port, entry.token, 'GET',
      `/v1/runtimes/${entry.runtime.runtimeId}/idle`, undefined, AbortSignal.timeout(2500))).idle === true,
    onIdle: entry => this.dispose(entry.runtime.runtimeId),
  })
  #byRuntime = new Map()
  #byIsolation = new Map()

  constructor(storageRoot) { this.storageRoot = storageRoot }

  async create(body) {
    return this.#creation.run(body.isolationKey, () => withDesktopArtifacts(this.storageRoot, body, () => this.#create(body)))
  }

  async #create(body) {
    if (this.#byIsolation.has(body.isolationKey)) throw new Error('isolation key already has a Runtime')
    const token = randomBytes(32).toString('hex')
    const home = pluginUserHome(this.storageRoot, body)
    await mkdir(home, { recursive: true })
    const child = spawn(process.execPath, [HOST_ENTRY, '--host', '127.0.0.1', '--port', '0', '--storage-root', this.storageRoot], {
      env: pluginChildEnvironment(token, home), stdio: ['ignore', 'pipe', 'pipe', 'ipc'], windowsHide: true,
    })
    let port
    try {
      port = await waitForReady(child)
      const created = await requestJson(port, token, 'POST', '/v1/runtimes', body)
      const runtime = await requestJson(port, token, 'GET', `/v1/runtimes/${created.runtimeId}`)
      const entry = { child, port, token, runtime, profile: body.modelProfile, tenantId: body.tenantId, turns: new Map() }
      child.on('message', message => this.#onConnectorMessage(entry, message))
      child.stdout.on('data', () => {})
      child.stderr.on('data', () => {})
      this.#byRuntime.set(runtime.runtimeId, entry)
      this.#byIsolation.set(body.isolationKey, entry)
      const expiry = Number(body.mcpLogin?.expiresAt) * 1000
      if (Number.isFinite(expiry)) {
        entry.expiry = setTimeout(() => {
          void this.dispose(runtime.runtimeId).catch(() => {})
        }, Math.max(0, expiry - Date.now()))
        entry.expiry.unref()
      }
      this.#reaper.add(entry)
      child.once('exit', () => {
        this.#reaper.delete(entry)
        clearTimeout(entry.expiry)
        for (const turn of entry.turns.values()) this.#closeTurn(turn)
        this.#byRuntime.delete(runtime.runtimeId)
        if (this.#byIsolation.get(body.isolationKey) === entry) this.#byIsolation.delete(body.isolationKey)
      })
      return runtime
    } catch (error) {
      child.kill('SIGTERM')
      throw error
    }
  }

  get(runtimeId) { return this.#byRuntime.get(runtimeId) }
  upgradeTarget(entry, path) {
    return { url: `ws://127.0.0.1:${entry.port}${path}`,
      headers: { authorization: `Bearer ${entry.token}` } }
  }
  findByIsolation(isolationKey) { return this.#byIsolation.get(isolationKey)?.runtime }
  inventory() { return [...this.#byRuntime.values()].map(entry => entry.runtime) }

  async exportCompletedSeed(runtimeId, sessionId, side) {
    const entry = this.get(runtimeId)
    if (!entry) throw new Error(`runtime not found: ${runtimeId}`)
    const result = await this.#reaper.use(entry, () => requestJson(entry.port, entry.token, 'POST',
      `/v1/runtimes/${runtimeId}/seed-export`, { sessionId, side }))
    return result.seed
  }

  async createSession(entry, body) {
    return await this.#reaper.use(entry, () => requestJson(entry.port, entry.token, 'POST',
      `/v1/runtimes/${entry.runtime.runtimeId}/trusted-session`, body))
  }

  async forwardTurn(entry, sessionId, request, response) {
    const path = `/v1/runtimes/${entry.runtime.runtimeId}/sessions/${encodeURIComponent(sessionId)}/send`
    const { mcpTurn, mcpTurnRoute: _unused, ...body } = await readJson(request)
    const send = payload => this.#reaper.use(entry, () => requestJson(entry.port, entry.token, 'POST', path, payload))
    if (!mcpTurn) return sendJson(response, 202, await send(body))
    if (mcpTurn.parentRuntimeId !== entry.runtime.runtimeId || mcpTurn.parentSessionId !== sessionId) {
      throw new Error('Connector turn does not match the chat Runtime and Session')
    }
    const targets = turnTargets(mcpTurn.targets, body.requestId, entry.profile)
    if (entry.turns.has(sessionId)) throw new Error('A Connector turn is already active in this Session')
    const turn = { targets, requestId: body.requestId, stop: new AbortController(), calls: new Map(), tail: Promise.resolve() }
    entry.turns.set(sessionId, turn)
    turn.expiry = setTimeout(() => this.releaseTurn(entry, sessionId, turn.requestId),
      Math.max(0, mcpTurn.targets[0].expiresAt * 1000 - Date.now()))
    turn.expiry.unref()
    try {
      sendJson(response, 202, await send({
        ...body, mcpTurnRoute: [...targets.keys()],
      }))
    } catch (error) {
      this.releaseTurn(entry, sessionId, turn.requestId)
      throw error
    }
  }

  releaseTurn(entry, sessionId, requestId) {
    const turn = entry.turns.get(sessionId)
    if (turn && (!requestId || turn.requestId === requestId)) {
      entry.turns.delete(sessionId)
      this.#closeTurn(turn)
    }
  }

  #closeTurn(turn) {
    clearTimeout(turn.expiry)
    turn.stop.abort()
    void turn.tail.finally(async () => {
      for (const target of new Set(turn.targets.values())) {
        if (target.runtime) await this.dispose(target.runtime.runtimeId, { purge: true }).catch(() => {})
      }
    })
  }

  #onConnectorMessage(entry, message) {
    if (message?.type === 'movo-mcp-turn-end' && typeof message.requestId === 'string') {
      this.releaseTurn(entry, message.sessionId, message.requestId)
      return
    }
    const turn = entry.turns.get(message?.sessionId)
    if (message?.type === 'movo-mcp-turn-abort' && turn && turn.requestId === message.requestId) {
      turn.calls.get(message.id)?.abort()
      return
    }
    if (message?.type !== 'movo-mcp-turn-call' || typeof message.id !== 'string') return
    const reply = result => {
      if (entry.child.connected) entry.child.send({ type: 'movo-mcp-turn-result', id: message.id, ...result }, () => {})
    }
    const target = turn?.targets.get(message.name)
    if (!target || turn.requestId !== message.requestId ||
        turn.calls.has(message.id) || turn.calls.size >= 16) {
      reply({ failed: true })
      return
    }
    const cancel = new AbortController()
    turn.calls.set(message.id, cancel)
    const signal = AbortSignal.any([cancel.signal, turn.stop.signal])
    turn.tail = turn.tail.then(async () => {
      signal.throwIfAborted()
      if (!target.runtime) {
        const { runtimePlacement, deferredPlugins, skillProfile, toolProfile, ...profile } = entry.profile
        target.runtime = await this.create({ tenantId: entry.tenantId, isolationKey: target.handoff.isolationKey,
          profileVersion: profile.profileVersion, modelProfile: { ...profile, plugins: [target.plugin] },
          mcpTurn: target.handoff })
        const child = this.get(target.runtime.runtimeId)
        target.sessionId = randomUUID()
        await this.createSession(child, { sessionId: target.sessionId })
      }
      signal.throwIfAborted()
      const child = this.get(target.runtime.runtimeId)
      const result = await this.#reaper.use(child, () => requestJson(child.port, child.token, 'POST',
        `/v1/runtimes/${child.runtime.runtimeId}/sessions/${target.sessionId}/connector-tool`,
        { name: message.name, args: message.args }, signal))
      signal.throwIfAborted()
      reply({ result: result.value })
    }).catch(() => reply({ failed: true })).finally(() => turn.calls.delete(message.id))
  }

  async forward(entry, request, response) {
    const target = new URL(request.url, `http://127.0.0.1:${entry.port}`)
    await this.#reaper.forward(entry, request, () => new Promise((resolveForward, rejectForward) => {
      let finished = false
      const finish = error => {
        if (finished) return
        finished = true
        if (error) rejectForward(error)
        else resolveForward()
      }
      const upstream = httpRequest(target, {
        method: request.method,
        headers: { ...request.headers, host: `127.0.0.1:${entry.port}`, authorization: `Bearer ${entry.token}` },
      }, result => {
        response.writeHead(result.statusCode ?? 502, result.headers)
        result.pipe(response)
        result.once('end', () => finish())
        result.once('error', finish)
      })
      upstream.once('error', finish)
      response.once('close', () => { upstream.destroy(); finish() })
      request.pipe(upstream)
    }))
  }

  async dispose(runtimeId, { purge = false } = {}) {
    const entry = this.#byRuntime.get(runtimeId)
    if (!entry) throw new Error(`runtime not found: ${runtimeId}`)
    this.#reaper.delete(entry)
    this.#byRuntime.delete(runtimeId)
    this.#byIsolation.delete(entry.runtime.isolationKey)
    clearTimeout(entry.expiry)
    for (const [sessionId] of entry.turns) this.releaseTurn(entry, sessionId)
    try { await requestJson(entry.port, entry.token, 'DELETE', `/v1/runtimes/${runtimeId}${purge ? '?purge=1' : ''}`) }
    finally { entry.child.kill('SIGTERM') }
  }

  async disposeAll() {
    this.#reaper.stop()
    await this.#creation.drain()
    await Promise.allSettled([...this.#byRuntime.keys()].map(runtimeId => this.dispose(runtimeId)))
  }
}
