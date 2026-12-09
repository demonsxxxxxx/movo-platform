import assert from 'node:assert/strict'
import { setLocale } from '../src/composables/i18n'
import { collapseRepeatedToolCalls } from '../src/features/execution-v3/domain/repeatedToolCalls'
import { createDesktopTranscriptExecution, desktopToolSummary } from '../src/features/execution-v3/stores/desktopTranscriptExecution'

setLocale('en')
const store = createDesktopTranscriptExecution({
  version: 1,
  status: 'completed',
  truncated: true,
  events: [
    { kind: 'assistant_text', text: 'Checking' },
    { kind: 'tool_call', tool_id: 1, name: 'lookup', argument_count: 0 },
    { kind: 'tool_call', tool_id: 2, name: 'search' },
    { kind: 'tool_result', tool_id: 2, status: 'completed', result_block_count: 1 },
    { kind: 'tool_approval', tool_id: 1, status: 'rejected' },
    { kind: 'tool_result', tool_id: 1, status: 'failed' },
    { kind: 'tool_call', tool_id: 3, name: 'read' },
    { kind: 'final_answer' },
  ],
})
const items = store.visibleItems.value
assert.deepEqual(items.map(item => [item.kind, item.status]), [
  ['commentary', 'completed'], ['tool', 'failed'], ['tool', 'completed'],
  ['approval', 'completed'], ['tool', 'abandoned'],
])
assert.equal(items[3].payload.tool_name, 'lookup')
assert.equal(items[3].payload.decision, 'rejected')
assert.equal(desktopToolSummary(items[1]), 'Failed · Input parameters: 0')
assert.equal(desktopToolSummary(items[2]), 'Completed · Output blocks: 1')
assert.equal(desktopToolSummary(items[4]), 'Result not synced')
assert.deepEqual(collapseRepeatedToolCalls(items).map(entry => entry.type), ['item', 'tool-group', 'item', 'item'])
assert.equal(store.state.finalAnswerComplete, true)
assert.equal(store.state.runStartedAt, null)
assert.equal(store.state.runEndedAt, null)
assert.deepEqual(store.state.rawEvents, [])
assert.deepEqual(store.state.artifacts, [])
assert.deepEqual(store.state.evidenceBundles, [])

for (const status of ['failed', 'cancelled'] as const) {
  const terminal = createDesktopTranscriptExecution({ version: 1, status, truncated: false, events: [] })
  assert.equal(terminal.state.runStatus, status)
  assert.equal(terminal.state.finalAnswerComplete, true)
  assert.deepEqual(terminal.visibleItems.value, [])
}
console.log('Desktop transcript presentation assertions passed')
