import { randomUUID } from 'node:crypto'
import { request as httpRequest } from 'node:http'

import { validBearerToken } from './host-auth.mjs'
import { readJson, sendJson } from './http-utils.mjs'
import { RuntimeIdleReaper } from './runtime-idle-reaper.mjs'
import { preparePluginCredentialRefresh, rewritePluginProfile } from './plugin-credential-relay.mjs'
import { personalSpaceKey } from './personal-space.mjs'
import { sandboxCredential } from './enterprise-credential-relay.mjs'
import { forwardConnectorTurn, MCP_TURN_PREFIX } from './enterprise-mcp-turn.mjs'

export { rewritePluginProfile } from './plugin-credential-relay.mjs'

async function managerRequest(baseUrl, token, method, path, body, timeoutMs = 45_000) {
  const response = await fetch(`${baseUrl.replace(/\/$/, '')}${path}`, {
    method,
    headers: { authorization: `Bearer ${token}`, 'content-type': 'application/json' },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    signal: AbortSignal.timeout(timeoutMs),
  })
  const value = await response.json().catch(() => ({}))
  if (!response.ok) throw new Error(value.detail || `Sandbox manager returned HTTP ${response.status}`)
  return value
}

function requestJson(entry, method, path, body, signal) {
  return new Promise((resolveRequest, rejectRequest) => {
    const request = httpRequest({
      hostname: entry.host, port: entry.port, path, method,
      headers: { authorization: `Bearer ${entry.token}`, 'content-type': 'application/json' },
      timeout: 120_000,
      signal,
    }, response => {
      let text = ''
      response.on('data', chunk => { text += String(chunk) })
      response.on('end', () => {
        let result
        try { result = JSON.parse(text) } catch { rejectRequest(new Error('Plugin Runtime returned invalid JSON')); return }
        if (response.statusCode >= 400) rejectRequest(new Error(result?.error?.message || 'Plugin Runtime request failed'))
        else resolveRequest(result)
      })
    })
    request.once('timeout', () => request.destroy(new Error('Plugin Runtime request timed out')))
    request.once('error', error => { entry.unavailable?.(error); rejectRequest(error) })
    request.end(body === undefined ? undefined : JSON.stringify(body))
  })
}

async function waitForReady(entry) {
  const deadline = Date.now() + 45_000
  while (Date.now() < deadline) {
    try {
      const health = await requestJson(entry, 'GET', '/health')
      if (health.ok === true && health.kernel === 'dsh') return
    } catch { /* Startup may still be in progress. */ }
    await new Promise(resolve => setTimeout(resolve, 250))
  }
  throw new Error('Container plugin Runtime did not become healthy')
}

function relayTarget(profile, kind, suffix) {
  const base = kind === 'model' ? profile?.gatewayUrl
    : kind === 'tools' ? profile?.toolProfile?.gatewayUrl
      : kind === 'skill-bundles' ? profile?.bundleGatewayUrl
        : kind === 'plugin-archives' ? profile?.pluginGatewayUrl : undefined
  if (!base) return undefined
  if (kind === 'model' && suffix) return undefined
  const url = new URL(`${base.replace(/\/$/, '')}${suffix}`)
  if (url.protocol !== 'http:' || url.hostname !== 'chat-api') return undefined
  return { url, token: kind === 'tools' ? profile.toolProfile.accessToken : profile.accessToken }
}

export class ContainerPluginRuntimePool {
  #byRuntime = new Map()
  #byIsolation = new Map()
  #byLease = new Map()
  #pending = new Map()
  #toolQueues = new Map()
  #reaper

  constructor({ managerUrl, managerToken }) {
    if (!managerUrl || !managerToken) throw new Error('Container plugin Runtime needs manager URL and token')
    this.managerUrl = managerUrl
    this.managerToken = managerToken
    const idleSeconds = Number(process.env.MOVO_SANDBOX_PLUGIN_IDLE_SECONDS ?? 900)
    this.#reaper = new RuntimeIdleReaper({
      idleMs: idleSeconds * 1000,
      readIdleMs: async () => {
        const policy = await managerRequest(this.managerUrl, this.managerToken, 'GET', '/v1/settings', undefined, 2000)
        return policy.plugin_idle_seconds * 1000
      },
      canRetire: async entry => !entry.turns.size && (await requestJson(entry, 'GET',
        `/v1/runtimes/${entry.runtime.runtimeId}/idle`, undefined, AbortSignal.timeout(2500))).idle === true,
      onIdle: entry => this.dispose(entry.runtime.runtimeId),
    })
  }

  async create(body, parent) {
    const credential = sandboxCredential(body, parent)
    const pending = this.#pending.get(body.isolationKey)
    if (pending) return await pending
    const operation = this.#createFresh(body, credential)
    this.#pending.set(body.isolationKey, operation)
    try { return await operation }
    finally { this.#pending.delete(body.isolationKey) }
  }

  async #createFresh(body, credential) {
    if (this.#byIsolation.has(body.isolationKey)) throw new Error('isolation key already has a Runtime')
    const createLease = () => managerRequest(this.managerUrl, this.managerToken, 'POST', '/v1/plugin-runtimes', {
      isolation_key: body.isolationKey,
      personal_space_key: personalSpaceKey(body.tenantId, body.modelProfile?.subjectUserId),
      startup_guard: true,
    })
    let lease
    try { lease = await createLease() }
    catch (error) {
      if (!/resident capacity/i.test(String(error.message)) || !await this.#reaper.reclaimOne()) throw error
      lease = await createLease()
    }
    const entry = { ...lease, profile: body.modelProfile, runtime: undefined, inFlight: 0, retiring: false,
      tenantId: body.tenantId, turns: new Map(), credential }
    const startupHeartbeat = lease.startup_token ? setInterval(() => {
      managerRequest(this.managerUrl, this.managerToken, 'POST', '/v1/execution-permits/heartbeat', {
        owner: lease.lease_id, token: lease.startup_token,
      }).catch(() => {})
    }, 10_000) : undefined
    startupHeartbeat?.unref?.()
    entry.unavailable = error => {
      if (!['ECONNREFUSED', 'ENOTFOUND'].includes(error?.code)) return
      // Health probes may fail before the child begins listening. The caller
      // retries startup and owns cleanup until a runtime is fully registered.
      if (!entry.runtime) return
      this.#forget(entry)
    }
    this.#byLease.set(lease.lease_id, entry)
    try {
      await waitForReady(entry)
      const { mcpLogin, mcpTurn: _privateTurn, ...childBody } = body
      const created = await requestJson(entry, 'POST', '/v1/runtimes', {
        ...childBody, ...credential?.forChild(lease), modelProfile: rewritePluginProfile(body.modelProfile, lease),
      })
      entry.runtime = await requestJson(entry, 'GET', `/v1/runtimes/${created.runtimeId}`)
      if (credential && (entry.runtime.isolationKey !== body.isolationKey || entry.runtime.runtimeId !== created.runtimeId ||
          this.#byRuntime.has(created.runtimeId) || Date.now() >= credential.expires)) throw new Error('Invalid credential Runtime')
      if (mcpLogin) {
        entry.expiry = setTimeout(() => this.dispose(created.runtimeId).catch(() => {}), credential.expires - Date.now())
        entry.expiry.unref()
      }
      this.#byRuntime.set(entry.runtime.runtimeId, entry)
      this.#byIsolation.set(body.isolationKey, entry)
      this.#reaper.add(entry)
      return entry.runtime
    } catch (error) {
      credential?.stop.abort()
      this.#byLease.delete(lease.lease_id)
      await managerRequest(this.managerUrl, this.managerToken, 'DELETE', `/v1/plugin-runtimes/${lease.lease_id}`).catch(() => {})
      throw error
    } finally {
      clearInterval(startupHeartbeat)
      if (lease.startup_token) await managerRequest(this.managerUrl, this.managerToken,
        'POST', '/v1/execution-permits/release', { owner: lease.lease_id, token: lease.startup_token }).catch(() => {})
    }
  }

  get idleMs() { return this.#reaper.idleMs }

  get(runtimeId) {
    return this.#byRuntime.get(runtimeId)
  }
  upgradeTarget(entry, path, socket) {
    if (!this.#reaper.trackPluginPage(entry, socket)) return
    return { url: `ws://${entry.host}:${entry.port}${path}`,
      headers: { authorization: `Bearer ${entry.token}` } }
  }
  findByIsolation(isolationKey) {
    const entry = this.#byIsolation.get(isolationKey)
    return entry?.runtime
  }
  inventory() { return [...this.#byRuntime.values()].map(entry => entry.runtime) }

  async exportCompletedSeed(runtimeId, sessionId, side) {
    const entry = this.get(runtimeId)
    if (!entry) throw new Error(`runtime not found: ${runtimeId}`)
    const result = await this.#reaper.use(entry, () => requestJson(entry, 'POST', `/v1/runtimes/${runtimeId}/seed-export`, { sessionId, side }))
    return result.seed
  }

  async createSession(entry, body) {
    return await this.#reaper.use(entry, () => requestJson(entry, 'POST', `/v1/runtimes/${entry.runtime.runtimeId}/trusted-session`, body))
  }

  async callDeferredTool(runtimeId, body, signal) {
    const entry = this.get(runtimeId)
    if (!entry) throw new Error('Deferred plugin Runtime is unavailable')
    const root = `/v1/runtimes/${runtimeId}`
    const sessionId = randomUUID()
    return await this.#reaper.use(entry, async () => {
      await requestJson(entry, 'POST', `${root}/trusted-session`, {
        sessionId, ...body.context,
      })
      try {
        const result = await requestJson(entry, 'POST', `${root}/sessions/${sessionId}/deferred-tool`, body, signal)
        return result.value
      } finally {
        await requestJson(entry, 'DELETE', `${root}/sessions/${sessionId}`).catch(() => {})
      }
    })
  }

  async forward(entry, request, response) {
    const credential = request.method === 'PUT'
      ? /^\/v1\/runtimes\/[^/]+\/(model|tool)-credential$/.exec(new URL(request.url, 'http://runtime-host.local').pathname)
      : null
    if (credential) {
      const refresh = preparePluginCredentialRefresh(entry, credential[1], await readJson(request))
      const result = await this.#reaper.use(entry, () => requestJson(
        entry, 'PUT', request.url, refresh.forwarded,
      ))
      entry.profile = refresh.profile
      sendJson(response, 200, result)
      return
    }
    await this.#forwardRequest(entry, request, response)
  }

  async forwardJson(entry, request, response, body) {
    await this.#forwardRequest(entry, request, response, Buffer.from(JSON.stringify(body)))
  }

  async forwardTurn(entry, sessionId, request, response) {
    const { mcpTurn, mcpTurnRoute: _unused, ...body } = await readJson(request)
    if (!mcpTurn) return this.forwardJson(entry, request, response, body)
    const path = `/v1/runtimes/${entry.runtime.runtimeId}/sessions/${encodeURIComponent(sessionId)}/send`
    const send = payload => this.#reaper.use(entry, () => requestJson(entry, 'POST', path, payload))
    sendJson(response, 202, await forwardConnectorTurn(this, entry, sessionId, mcpTurn, body, send))
  }

  releaseTurn(entry, sessionId, requestId) {
    const turn = entry.turns.get(sessionId)
    if (turn && (requestId === undefined || requestId === turn.requestId)) {
      entry.turns.delete(sessionId)
      clearTimeout(turn.expiry)
      turn.stop.abort()
    }
  }

  // One active invocation per dedicated plugin child. Never reuse a general
  // plugin container (including a previous call with the same tool name).
  async callEnterpriseTool(body, { handoff, parent }, call, signal) {
    const key = handoff.isolationKey
    const previous = this.#toolQueues.get(key) ?? Promise.resolve()
    const task = previous.then(async () => {
      signal.throwIfAborted()
      const { skillProfile, toolProfile, ...modelProfile } = body.modelProfile
      const { runtimeId } = await this.create({ tenantId: body.tenantId, profileVersion: body.profileVersion,
        modelProfile, isolationKey: key, mcpTurn: handoff }, parent)
      const entry = this.get(runtimeId)
      const sessionId = randomUUID()
      try {
        signal.throwIfAborted()
        await this.createSession(entry, { ...call.context, sessionId,
          ...(call.context ? { personalConversationKey: entry.credential.conversationKey } : {}) })
        signal.throwIfAborted()
        entry.invocation = { name: call.name, signal }
        const result = await this.#reaper.use(entry, () => requestJson(entry, 'POST',
          `/v1/runtimes/${runtimeId}/sessions/${sessionId}/connector-tool`, {
            name: call.name, args: call.args, deferred: Boolean(call.context), governancePermitId: call.governancePermitId,
          }, signal))
        signal.throwIfAborted()
        return result.value
      } finally {
        entry.invocation = undefined
        if (this.get(runtimeId)) await this.dispose(runtimeId)
      }
    })
    const tail = task.then(() => {}, () => {})
    this.#toolQueues.set(key, tail)
    try { return await task }
    finally { if (this.#toolQueues.get(key) === tail) this.#toolQueues.delete(key) }
  }

  async #relayTurn(entry, body, response) {
    const { sessionId, requestId, name, args, action } = body
    const turn = entry.turns.get(sessionId)
    if (!turn || turn.requestId !== requestId) return sendJson(response, 403, { error: { code: 'inactive_turn' } })
    if (action === 'end') {
      this.releaseTurn(entry, sessionId, requestId)
      return sendJson(response, 200, { ended: true })
    }
    const target = turn.targets.get(name)
    if (action !== 'call' || !target) return sendJson(response, 403, { error: { code: 'unknown_tool' } })
    const closed = new AbortController()
    response.once('close', () => closed.abort())
    const signal = AbortSignal.any([closed.signal, turn.stop.signal, AbortSignal.timeout(150_000)])
    const result = await this.callEnterpriseTool({ tenantId: entry.tenantId, profileVersion: entry.runtime.profileVersion,
      modelProfile: { ...entry.profile, plugins: [target.plugin] } }, target, { name, args }, signal)
    return sendJson(response, 200, { result })
  }

  async #forwardRequest(entry, request, response, body) {
    const headers = { ...request.headers, host: `${entry.host}:${entry.port}`, authorization: `Bearer ${entry.token}` }
    if (body !== undefined) {
      delete headers['transfer-encoding']
      headers['content-type'] = 'application/json; charset=utf-8'
      headers['content-length'] = String(body.length)
    }
    await this.#reaper.forward(entry, request, () => new Promise((resolveForward, rejectForward) => {
      const upstream = httpRequest({
        hostname: entry.host, port: entry.port, path: request.url, method: request.method,
        headers,
      }, result => {
        response.writeHead(result.statusCode ?? 502, result.headers)
        result.pipe(response)
        result.once('end', resolveForward)
        result.once('error', rejectForward)
      })
      upstream.once('error', error => { entry.unavailable?.(error); rejectForward(error) })
      response.once('close', () => { upstream.destroy(); resolveForward() })
      if (body === undefined) request.pipe(upstream)
      else upstream.end(body)
    }))
  }

  async relay(request, response) {
    const url = new URL(request.url, 'http://sandbox-gateway.local')
    const parts = url.pathname.split('/').filter(Boolean)
    const entry = this.#byLease.get(parts[2])
    if (parts[0] !== 'v1' || parts[1] !== 'sandbox-relay' || !entry?.token ||
        !validBearerToken(request.headers.authorization, entry.token)) {
      sendJson(response, 401, { error: { code: 'unauthorized' } })
      return
    }
    const kind = parts[3]
    // The Connector polls even with no browser attached. The page socket
    // or the active tool owns the lease, never the credential exchange.
    if (kind !== 'enterprise-credential') this.#reaper.touch(entry)
    if (kind === 'enterprise-credential' || kind === 'enterprise-turn') {
      response.setHeader('cache-control', 'no-store')
      if (request.method !== 'POST' || request.url !== `/v1/sandbox-relay/${entry.lease_id}/${kind}`) {
        return sendJson(response, 404, { error: { code: 'not_found' } })
      }
      try {
        const payload = await readJson(request)
        if (kind === 'enterprise-turn') return await this.#relayTurn(entry, payload, response)
        const token = await entry.credential?.redeem(payload, entry.invocation)
        if (token) return sendJson(response, 200, { access_token: token })
      } catch {
        return sendJson(response, 502, { error: { code: 'enterprise_relay_failed' } })
      }
      return sendJson(response, 403, { error: { code: 'credential_unavailable' } })
    }
    if (kind === 'admission') {
      const operation = parts[4]
      if (request.method !== 'POST' || !['acquire', 'heartbeat', 'release', 'cancel'].includes(operation) || parts.length !== 5) {
        sendJson(response, 404, { error: { code: 'not_found' } }); return
      }
      const payload = await readJson(request)
      const result = await this.#reaper.use(entry, () => managerRequest(this.managerUrl, this.managerToken,
        'POST', `/v1/execution-permits/${operation}`, { ...payload, owner: entry.lease_id }))
      sendJson(response, 200, result)
      return
    }
    const method = request.method?.toUpperCase()
    if ((kind === 'model' && method !== 'POST') ||
        (kind === 'tools' && method !== 'POST') ||
        (['skill-bundles', 'plugin-archives'].includes(kind) && method !== 'GET')) {
      sendJson(response, 405, { error: { code: 'method_not_allowed' } })
      return
    }
    const segments = parts.slice(4)
    try {
      for (const segment of segments) {
        const decoded = decodeURIComponent(segment)
        if (!decoded || decoded === '.' || decoded === '..' || /[\\/\0]/.test(decoded)) {
          throw new Error('invalid relay path')
        }
      }
    } catch {
      sendJson(response, 400, { error: { code: 'invalid_path' } })
      return
    }
    const suffix = segments.length ? `/${segments.join('/')}` : ''
    const target = relayTarget(entry.profile, kind, suffix)
    if (!target) {
      sendJson(response, 404, { error: { code: 'not_found' } })
      return
    }
    target.url.search = url.search
    await this.#reaper.use(entry, () => new Promise((resolveRelay, rejectRelay) => {
      const upstream = httpRequest(target.url, {
        method: request.method,
        headers: { ...request.headers, host: target.url.host, authorization: `Bearer ${target.token}` },
      }, result => {
        response.writeHead(result.statusCode ?? 502, result.headers)
        result.pipe(response)
        result.once('end', resolveRelay)
        result.once('error', rejectRelay)
      })
      upstream.once('error', rejectRelay)
      response.once('close', () => { upstream.destroy(); resolveRelay() })
      request.pipe(upstream)
    }))
  }

  #revoke(entry) {
    clearTimeout(entry.expiry)
    entry.credential?.stop.abort()
    for (const sessionId of entry.turns.keys()) this.releaseTurn(entry, sessionId)
    this.#byLease.delete(entry.lease_id)
  }

  #forget(entry) {
    this.#revoke(entry)
    this.#byRuntime.delete(entry.runtime.runtimeId)
    if (this.#byIsolation.get(entry.runtime.isolationKey) === entry) this.#byIsolation.delete(entry.runtime.isolationKey)
    this.#reaper.delete(entry)
  }

  async dispose(runtimeId) {
    const entry = this.get(runtimeId)
    if (!entry) throw new Error(`runtime not found: ${runtimeId}`)
    this.#revoke(entry)
    if (entry.credential) {
      const purge = entry.runtime.isolationKey.startsWith(MCP_TURN_PREFIX) ? '?purge=1' : ''
      await requestJson(entry, 'DELETE', `/v1/runtimes/${runtimeId}${purge}`, undefined, AbortSignal.timeout(5000))
        .catch(() => console.warn('Sandbox credential Runtime storage cleanup was not confirmed'))
    }
    await managerRequest(this.managerUrl, this.managerToken, 'DELETE', `/v1/plugin-runtimes/${entry.lease_id}`)
    this.#forget(entry)
  }

  async disposeAll() {
    this.#reaper.stop()
    await Promise.allSettled([...this.#byRuntime.keys()].map(id => this.dispose(id)))
  }
}
