// Release idle DSH session handles while preserving their durable JSONL.
export class SessionIdleController {
  #entries = new Map()
  #idleMs
  #retire

  constructor({ idleMs, retire }) {
    if (!Number.isFinite(idleMs) || idleMs < 0) throw new TypeError('idleMs must be nonnegative')
    if (typeof retire !== 'function') throw new TypeError('retire must be a function')
    this.#idleMs = idleMs
    this.#retire = retire
  }

  get idleMs() {
    return this.#idleMs
  }

  #key(runtimeId, sessionId) {
    return `${runtimeId}\u0000${sessionId}`
  }

  observe(runtimeId, sessionId, now = Date.now()) {
    const key = this.#key(runtimeId, sessionId)
    if (!this.#entries.has(key)) {
      this.#entries.set(key, { key, runtimeId, sessionId, active: 0, lastUsedAt: now, retiring: undefined })
    }
  }

  async enter(runtimeId, sessionId, { touch = true, now = Date.now() } = {}) {
    const key = this.#key(runtimeId, sessionId)
    for (;;) {
      let entry = this.#entries.get(key)
      if (entry === undefined) {
        entry = { key, runtimeId, sessionId, active: 0, lastUsedAt: touch ? now : 0, retiring: undefined }
        this.#entries.set(key, entry)
      }
      if (entry.retiring !== undefined) {
        await entry.retiring
        continue
      }
      entry.active += 1
      if (touch) entry.lastUsedAt = now
      let released = false
      return {
        touch: (at = Date.now()) => { entry.lastUsedAt = at },
        release: () => {
          if (released) return
          released = true
          entry.active -= 1
        },
      }
    }
  }

  async retireNow(runtimeId, sessionId, { minIdleMs = 0, now = Date.now() } = {}) {
    const entry = this.#entries.get(this.#key(runtimeId, sessionId))
    if (entry === undefined || entry.active > 0) return false
    if (entry.retiring !== undefined) return await entry.retiring
    if (now - entry.lastUsedAt < minIdleMs) return false
    return await this.#startRetire(entry)
  }

  async sweep(now = Date.now()) {
    if (this.#idleMs === 0) return
    const pending = []
    for (const entry of this.#entries.values()) {
      if (entry.active > 0 || entry.retiring !== undefined) continue
      if (now - entry.lastUsedAt < this.#idleMs) continue
      pending.push(this.#startRetire(entry))
    }
    await Promise.allSettled(pending)
  }

  async stop() {
    await Promise.allSettled(
      [...this.#entries.values()].map(entry => entry.retiring).filter(Boolean),
    )
  }

  #startRetire(entry) {
    if (entry.retiring !== undefined) return entry.retiring
    entry.retiring = (async () => {
      try {
        const retired = await this.#retire(entry.runtimeId, entry.sessionId)
        if (retired) {
          if (entry.active === 0 && this.#entries.get(entry.key) === entry) this.#entries.delete(entry.key)
          return true
        }
        entry.lastUsedAt = Date.now()
        return false
      } catch {
        entry.lastUsedAt = Date.now()
        return false
      } finally {
        if (this.#entries.get(entry.key) === entry) entry.retiring = undefined
      }
    })()
    return entry.retiring
  }
}
