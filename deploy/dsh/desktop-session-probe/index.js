import { randomUUID } from 'node:crypto'
import { closeSync, openSync, writeSync } from 'node:fs'
import { isAbsolute } from 'node:path'

export const name = 'movo-desktop-session-probe'

export function apply(ctx) {
  const prompt = process.env.MOVO_DESKTOP_PROBE_PROMPT
  const path = process.env.MOVO_DESKTOP_PROBE_OUTPUT
  if (!prompt?.startsWith('MOVO desktop probe ') || !path || !isAbsolute(path)) return

  let activeSession
  let hasAssistant = false
  let done = false
  const proofId = randomUUID()
  const fd = openSync(path, 'wx', 0o600)
  const write = (record) => writeSync(fd, `${JSON.stringify(record)}\n`)
  ctx.on('dispose', () => closeSync(fd))
  write({ state: 'armed' })

  ctx.on('session/event', (session, event) => {
    if (done || !Number.isSafeInteger(event.seq) || event.seq < 0) return
    if (!activeSession) {
      if (event.type !== 'user/message' || event.data?.source?.kind !== 'user') return
      const content = event.data.content
      if (!Array.isArray(content) || content.length !== 1 || content[0]?.type !== 'text' || typeof content[0].text !== 'string' || content[0].text.trim() !== prompt) return
      activeSession = session
      write({ session: proofId, seq: event.seq, type: event.type })
      return
    }
    if (session !== activeSession) return
    if (event.type === 'assistant/message' && !hasAssistant) {
      const content = event.data?.message?.content
      hasAssistant = Array.isArray(content) && content.some((block) => block?.type === 'text' && typeof block.text === 'string' && block.text.trim())
      if (hasAssistant) write({ session: proofId, seq: event.seq, type: event.type })
    } else if (event.type === 'turn/end') {
      done = true
      activeSession = undefined
      write({ session: proofId, seq: event.seq, type: event.type, complete: hasAssistant && event.data?.reason?.kind === 'completed' })
    }
  })
}
