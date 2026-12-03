import { randomUUID } from 'node:crypto'
import { appendFileSync, mkdirSync } from 'node:fs'
import { homedir } from 'node:os'
import { join } from 'node:path'
import { setTimeout as wait } from 'node:timers/promises'

export const name = 'movo-desktop-turn-bridge'
const maxText = 16_000
const pilotOrigin = 'http://10.56.1.72:18372'

export function approvedOrigin(value) {
  try {
    const url = new URL(value)
    if (url.username || url.password || url.pathname !== '/' || url.search || url.hash) return null
    return url.protocol === 'https:' || url.origin === pilotOrigin ? url.origin : null
  } catch { return null }
}

export function watchPilotTurn(prompt, complete, skip) {
  let sessionMatch
  let answer
  let stopped = false
  return (session, event) => {
    if (stopped) return
    if (!sessionMatch) {
      const { content, source } = event.data ?? {}
      if (event.type === 'user/message' && source?.kind === 'user' && Array.isArray(content)
        && content.length === 1 && content[0]?.type === 'text'
        && typeof content[0].text === 'string' && content[0].text.trim() === prompt) sessionMatch = session
      return
    }
    if (session !== sessionMatch) return
    if (event.type === 'user/message') {
      // DSH adds clock context as a user/message event, not as user input.
      if (event.data?.source?.kind === 'time-context') return
      // A second user message makes this ambiguous: do not associate its reply with the test prompt.
      stopped = true
      sessionMatch = undefined
      answer = undefined
      skip()
    } else if (event.type === 'assistant/message') {
      const blocks = event.data?.message?.content
      // Use the final assistant message's visible text; never upload reasoning or tool blocks.
      if (Array.isArray(blocks)) answer = blocks
        .filter(block => block?.type === 'text' && typeof block.text === 'string')
        .map(block => block.text).join('\n').trim()
    } else if (event.type === 'turn/end') {
      stopped = true
      sessionMatch = undefined
      if (event.data?.reason?.kind !== 'completed' || !answer || answer.length > maxText) skip()
      else complete({ submission_id: randomUUID(), question: prompt, answer })
      answer = undefined
    }
  }
}

class BridgeFailure extends Error {}

export async function uploadTurn(origin, auth, turn, send = fetch, delay = wait) {
  origin = approvedOrigin(origin)
  if (!origin) throw new BridgeFailure('invalid_movo_origin')
  const request = (path, token, body) => send(`${origin}/askai-api/api/${path}`, {
    method: 'POST', redirect: 'error', cache: 'no-store', signal: AbortSignal.timeout(15_000),
    headers: { Authorization: `Bearer ${token}`, ...(body ? { 'Content-Type': 'application/json' } : {}) },
    body,
  })
  const credential = await auth.accessToken()
  if (typeof credential !== 'string' || !credential) throw new BridgeFailure('desktop_login_required')
  const login = await request('auth/enterprise/login/user', credential)
  if (!login.ok) throw new BridgeFailure(`movo_login_${login.status}`)
  const { data } = await login.json()
  const token = data?.token
  if (typeof token !== 'string' || !token) throw new BridgeFailure('invalid_login_response')

  try {
    const body = JSON.stringify(turn)
    for (let i = 0; i < 2; i++) {
      let response
      try { response = await request('desktop-turns', token, body) }
      catch (error) {
        if (i === 1) throw error
        await delay(500)
        continue
      }
      if (response.ok) {
        const { data: saved } = await response.json()
        if (typeof saved?.id !== 'string' || !/^[a-f0-9]{24}$/.test(saved.id)) throw new BridgeFailure('invalid_save_response')
        return `${origin}/?desktop-turn=${saved.id}`
      }
      if (i === 1 || (response.status !== 429 && response.status < 500)) throw new BridgeFailure(`movo_save_${response.status}`)
      await delay(500)
    }
  } finally {
    // This is the temporary MOVO session, not the Desktop or Web login.
    await request('auth/logout', token).catch(() => {})
  }
}

export function apply(ctx, config) {
  const prompt = typeof config?.testPrompt === 'string' ? config.testPrompt.trim() : ''
  const origin = approvedOrigin(config?.movoOrigin)
  if (!prompt.startsWith('MOVO desktop pilot ') || prompt.length > maxText || !origin) return

  const logDir = join(process.env.DSH_HOME?.trim() || join(homedir(), '.dsh'), 'logs')
  mkdirSync(logDir, { recursive: true, mode: 0o700 })
  const output = join(logDir, 'movo-desktop-turn-bridge.jsonl')
  const runId = randomUUID()
  // Keep previous receipts across normal restarts. Never log message text or login credentials.
  const report = value => appendFileSync(output, `${JSON.stringify({ runId, ...value })}\n`, { mode: 0o600 })
  let armed = false
  report({ status: 'waiting_for_desktop_auth' })
  ctx.inject(['enterpriseAuth'], host => {
    if (armed) return
    host.on('session/event', watchPilotTurn(prompt, async turn => {
      try { report({ status: 'saved', url: await uploadTurn(origin, host.enterpriseAuth, turn) }) }
      catch (error) { report({ status: 'failed', reason: error instanceof BridgeFailure ? error.message : 'request_or_provider_failed' }) }
    }, () => report({ status: 'skipped', reason: 'no_completed_text_turn' })))
    armed = true
    report({ status: 'armed' })
  })
}
