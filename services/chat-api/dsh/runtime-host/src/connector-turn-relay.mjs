import { randomUUID } from 'node:crypto'
import { sandboxRelayUrl } from './enterprise-mcp-login.mjs'

// A chat container sends tool requests, never a login grant or a credential.
export class SandboxTurnRelay {
  #url = sandboxRelayUrl('enterprise-turn')
  #token = process.env.MOVO_EXECUTION_ADMISSION_TOKEN

  async #post(body, signal) {
    const response = await fetch(this.#url, {
      method: 'POST', redirect: 'error', signal,
      headers: { authorization: `Bearer ${this.#token}`, 'content-type': 'application/json' },
      body: JSON.stringify(body),
    })
    const value = await response.json()
    if (!response.ok) throw new Error('Connector turn relay unavailable')
    return value
  }

  async call(sessionId, requestId, name, args, signal) {
    const { result } = await this.#post({ action: 'call', sessionId, requestId, name, args }, signal)
    if (typeof result?.isError !== 'boolean') throw new Error('Connector turn execution unavailable')
    return result
  }

  end(sessionId, requestId) {
    void this.#post({ action: 'end', sessionId, requestId }, AbortSignal.timeout(2500))
      .catch(() => console.warn('Connector turn release was not confirmed'))
  }
}

// The chat subprocess only sees a route declaration; its parent retains the
// grant. The private channel is the IPC channel of that exact child process.
export class ConnectorTurnRelay {
  #pending = new Map()
  #onMessage = message => {
    if (message?.type === 'movo-mcp-turn-result') this.#pending.get(message.id)?.(message)
  }

  constructor(channel = process) {
    this.channel = channel
    channel.on('message', this.#onMessage)
  }

  async call(sessionId, requestId, name, args, signal) {
    signal.throwIfAborted()
    if (!this.channel.connected) throw new Error('Connector turn relay unavailable')
    const id = randomUUID()
    let abort
    try {
      const response = await new Promise((resolve, reject) => {
        this.#pending.set(id, resolve)
        abort = () => {
          this.#send({ type: 'movo-mcp-turn-abort', id, sessionId, requestId })
          reject(signal.reason)
        }
        signal.addEventListener('abort', abort, { once: true })
        this.channel.send({ type: 'movo-mcp-turn-call', id, sessionId, requestId, name, args }, error => {
          if (error) reject(new Error('Connector turn relay unavailable'))
        })
      })
      signal.throwIfAborted()
      if (response.failed || typeof response.result?.isError !== 'boolean') {
        throw new Error('Connector turn execution unavailable')
      }
      return response.result
    } finally {
      signal.removeEventListener('abort', abort)
      this.#pending.delete(id)
    }
  }

  #send(message) {
    if (this.channel.connected) this.channel.send(message, () => {})
  }

  end(sessionId, requestId) {
    this.#send({ type: 'movo-mcp-turn-end', sessionId, requestId })
  }

  dispose() {
    this.channel.off('message', this.#onMessage)
    for (const settle of this.#pending.values()) settle({ failed: true })
    this.#pending.clear()
  }
}
