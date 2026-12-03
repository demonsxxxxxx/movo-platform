import assert from 'node:assert/strict'
import { existsSync, mkdtempSync, readFileSync, rmdirSync, unlinkSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { apply, approvedOrigin, uploadTurn, watchPilotTurn } from './index.js'

const prompt = 'MOVO desktop pilot reply with OK'
const session = {}
const origin = 'http://10.56.1.72:18372'
const user = (text, kind = 'user') => ({ type: 'user/message', data: { source: { kind }, content: [{ type: 'text', text }] } })
const assistant = text => ({ type: 'assistant/message', data: { message: { content: [
  { type: 'reasoning', text: 'not visible' }, { type: 'text', text }, { type: 'tool-call', text: 'not visible' },
] } } })
const end = kind => ({ type: 'turn/end', data: { reason: { kind } } })

test('only publishes the selected completed round and only visible text', () => {
  const turns = []
  const emit = watchPilotTurn(prompt, turn => turns.push(turn), () => assert.fail('unexpected skip'))
  emit(session, user('unrelated'))
  emit(session, end('completed'))
  emit(session, user(prompt))
  emit({}, assistant('Other session'))
  emit(session, assistant('OK'))
  assert.equal(turns.length, 0)
  emit(session, end('completed'))
  emit(session, user(prompt))
  emit(session, assistant('Second round'))
  emit(session, end('completed'))
  assert.equal(turns.length, 1)
  const { submission_id, ...content } = turns[0]
  assert.match(submission_id, /^[0-9a-f-]{36}$/)
  assert.deepEqual(content, { question: prompt, answer: 'OK' })
})

test('ignores DSH time-context messages between the pilot prompt and its reply', () => {
  const turns = []
  const emit = watchPilotTurn(prompt, turn => turns.push(turn), () => assert.fail('pilot turn was skipped'))
  emit(session, user(prompt, 'time-context'))
  emit(session, assistant('Not a pilot reply'))
  emit(session, end('completed'))
  assert.equal(turns.length, 0)
  emit(session, user(prompt))
  emit(session, user('Automatic time context', 'time-context'))
  emit(session, assistant('OK'))
  emit(session, end('completed'))
  assert.equal(turns.length, 1)
  assert.equal(turns[0].question, prompt)
  assert.equal(turns[0].answer, 'OK')
})

for (const [label, events] of [
  ['cancelled', [assistant('partial'), end('canceled')]],
  ['empty', [end('completed')]],
  ['ambiguous', [user('other'), assistant('unrelated'), end('completed')]],
  ['unrecognized user-message source', [user('other', 'unknown'), assistant('unrelated'), end('completed')]],
]) {
  test(`does not upload a ${label} turn`, () => {
    let skips = 0
    const emit = watchPilotTurn(prompt, () => assert.fail('unexpected upload'), () => skips++)
    emit(session, user(prompt))
    events.forEach(event => emit(session, event))
    assert.equal(skips, 1)
  })
}

test('sends company credential to login only, retries the same submission, and revokes the MOVO session', async () => {
  const requests = []
  const id = '1'.repeat(24)
  const replies = [Response.json({ data: { token: 'movo-test' } }), new Response(null, { status: 503 }),
    Response.json({ data: { id } }), new Response(null, { status: 200 })]
  const result = await uploadTurn(origin, { accessToken: async () => 'company-test' }, { submission_id: 'test-turn' },
    async (url, options) => { requests.push({ url, ...options }); return replies.shift() }, async () => {})
  assert.equal(result, `${origin}/?desktop-turn=${id}`)
  assert.deepEqual(requests.map(({ url, headers, redirect }) => [new URL(url).pathname, headers.Authorization, redirect]), [
    ['/askai-api/api/auth/enterprise/login/user', 'Bearer company-test', 'error'],
    ['/askai-api/api/desktop-turns', 'Bearer movo-test', 'error'],
    ['/askai-api/api/desktop-turns', 'Bearer movo-test', 'error'],
    ['/askai-api/api/auth/logout', 'Bearer movo-test', 'error'],
  ])
  assert.equal(requests[1].body, requests[2].body)
})

test('only the existing pilot can be configured as a plaintext origin', () => {
  assert.equal(approvedOrigin(origin), origin)
  assert.equal(approvedOrigin('http://example.test'), null)
  assert.equal(approvedOrigin(`${origin}/wrong`), null)
  assert.equal(approvedOrigin('https://username@example.test'), null)
})

test('starts from DSH package config and appends separate receipts without launch variables', t => {
  const root = mkdtempSync(join(tmpdir(), 'desktop-turn-bridge-test-'))
  const logs = join(root, 'logs')
  const receipt = join(logs, 'movo-desktop-turn-bridge.jsonl')
  const previous = process.env.DSH_HOME
  process.env.DSH_HOME = root
  t.after(() => {
    if (previous === undefined) delete process.env.DSH_HOME
    else process.env.DSH_HOME = previous
    if (existsSync(receipt)) unlinkSync(receipt)
    if (existsSync(logs)) rmdirSync(logs)
    rmdirSync(root)
  })
  const config = { movoOrigin: origin, testPrompt: prompt }
  let registered = 0
  const ctx = {
    inject(deps, activate) {
      assert.deepEqual(deps, ['enterpriseAuth'])
      activate({ on(event) { assert.equal(event, 'session/event'); registered++ } })
    },
  }
  apply(ctx)
  assert.equal(registered, 0)
  apply(ctx, config)
  apply(ctx, config)
  const receipts = readFileSync(receipt, 'utf8').trim().split('\n').map(JSON.parse)
  assert.deepEqual(receipts.map(row => row.status), ['waiting_for_desktop_auth', 'armed', 'waiting_for_desktop_auth', 'armed'])
  assert.equal(registered, 2)
  assert.equal(receipts[0].runId, receipts[1].runId)
  assert.notEqual(receipts[0].runId, receipts[2].runId)
  assert.equal(receipts[2].runId, receipts[3].runId)
})
