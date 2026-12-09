import { randomUUID } from 'node:crypto'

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
