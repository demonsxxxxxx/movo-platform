import { randomUUID } from 'node:crypto'
import { rm } from 'node:fs/promises'
import { KernelRuntime } from './kernel-runtime.mjs'
import { normalizeModelProfile } from './model-profile.mjs'
import { RuntimeIdleReaper } from './runtime-idle-reaper.mjs'
import { SharedOperation } from './shared-operation.mjs'
import { createEnterpriseMcpAuth } from './enterprise-mcp-login.mjs'
import { createMcpTurnAuth, MCP_TURN_PREFIX } from './enterprise-mcp-turn.mjs'
import { checkHostStartup } from './host-startup-check.mjs'

export class RuntimeManager {
  #runtimes = new Map()
  #creation = new SharedOperation()
  #isolationOwners = new Map()

  #leases = new Map()
  #reaper

  constructor({ storageRoot, idleMs = 900_000, readIdleMs }) {
    // Child lifetime belongs exclusively to its supervising pool.
    if (process.env.MOVO_DSH_PLUGIN_CHILD !== '1') {
      this.#reaper = new RuntimeIdleReaper({
        idleMs, readIdleMs,
        canRetire: ({ runtime }) => runtime.canRetire(),
        onIdle: ({ runtime }) => this.dispose(runtime.runtimeId),
      })
    }
    this.storageRoot = storageRoot
  }

  async probe() {
    await checkHostStartup(this.storageRoot)
  }

  async create(body, options = {}) {
    return this.#creation.run(body.isolationKey, () => this.#create(body, options))
  }

  async #create({ tenantId, isolationKey, profileVersion, modelProfile, mcpLogin, mcpTurn, desktopNative }, options = {}) {
    if (this.#isolationOwners.has(isolationKey)) {
      throw new Error(`isolation key already has a runtime: ${isolationKey}`)
    }
    const runtimeId = randomUUID()
    const profile = normalizeModelProfile(modelProfile, profileVersion)
    const runtime = new KernelRuntime({
      runtimeId,
      isolationKey,
      profileVersion,
      storageRoot: this.storageRoot,
      modelProfile: profile,
      enterpriseAuth: mcpTurn === undefined ? createEnterpriseMcpAuth(mcpLogin, { isolationKey, profile })
        : createMcpTurnAuth(mcpTurn, { isolationKey, profile }),
      desktopNative,
      invokeDeferredTool: options.invokeDeferredTool,
    })
    // Login isolation keys are opaque, unlike ordinary tenant/profile keys.
    if (mcpLogin !== undefined) runtime.loginTenantId = tenantId
    try {
      await runtime.start()
    } catch (error) {
      // A failed initialization must not leave services alive or poison retries.
      await runtime.dispose().catch(() => {})
      throw error
    }
    if (this.#reaper) {
      const lease = { runtime }
      this.#leases.set(runtimeId, lease)
      this.#reaper.add(lease)
    }
    this.#runtimes.set(runtimeId, runtime)
    this.#isolationOwners.set(isolationKey, runtimeId)
    return runtime
  }

  get(runtimeId) {
    const runtime = this.#runtimes.get(runtimeId)
    if (runtime === undefined) throw new Error(`runtime not found: ${runtimeId}`)
    return runtime
  }

  findByIsolation(isolationKey) {
    const runtimeId = this.#isolationOwners.get(isolationKey)
    return runtimeId === undefined ? undefined : this.#runtimes.get(runtimeId)
  }

  describe(runtime) {
    return {
      runtimeId: runtime.runtimeId,
      isolationKey: runtime.isolationKey,
      profileVersion: runtime.profileVersion,
      modelInstanceId: runtime.modelProfile?.modelInstanceId ?? runtime.modelInstanceId,
    }
  }

  async handle(runtimeId, request, action) {
    const runtime = this.get(runtimeId)
    const lease = this.#leases.get(runtimeId)
    if (!lease) return action(runtime)
    return this.#reaper.forward(lease, request, () => action(runtime))
  }

  async sweep(now) {
    await this.#reaper?.sweep(now)
  }

  async exportCompletedSeed(runtimeId, sessionId, side) {
    return this.handle(runtimeId, { method: 'POST' }, runtime => runtime.exportCompletedSeed(sessionId, side))
  }

  async dispose(runtimeId, { purge = false } = {}) {
    const runtime = this.get(runtimeId)
    if (purge && !runtime.isolationKey.startsWith('plugin-install-validation:') &&
        !runtime.isolationKey.startsWith(MCP_TURN_PREFIX)) {
      throw new Error('only temporary plugin runtimes may be purged')
    }
    this.#reaper?.delete(this.#leases.get(runtimeId))
    this.#leases.delete(runtimeId)
    this.#runtimes.delete(runtimeId)
    this.#isolationOwners.delete(runtime.isolationKey)
    await runtime.dispose()
    // Login-scoped history is a copy. Never purge the ordinary profile or shared plugin home.
    if (purge || runtime.loginTenantId) await rm(runtime.storageRoot, { recursive: true, force: true })
  }

  async disposeAll() {
    this.#reaper?.stop()
    await this.#creation.drain()
    for (const runtimeId of [...this.#runtimes.keys()]) await this.dispose(runtimeId)
  }

  inventory() {
    return [...this.#runtimes.values()].map(runtime => this.describe(runtime))
  }

  sessionKeys() {
    return [...this.#runtimes.values()].flatMap(runtime =>
      runtime.sessionIds().map(sessionId => ({ runtimeId: runtime.runtimeId, sessionId })))
  }
}
