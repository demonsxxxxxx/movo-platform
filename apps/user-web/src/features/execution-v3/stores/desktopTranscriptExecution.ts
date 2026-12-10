import type { DesktopTranscript } from '../../../api/sessionSnapshots'
import { t } from '../../../composables/i18n'
import type { ExecutionItemV3 } from '../domain/model'
import { createExecutionStoreV3 } from './executionStore'

export function createDesktopTranscriptExecution(transcript: DesktopTranscript) {
  const store = createExecutionStoreV3()
  const { state } = store
  // Transcript summaries have no per-event timestamps or execution duration.
  state.runStatus = transcript.status === 'interrupted' ? 'idle' : transcript.status
  state.finalAnswerComplete = true
  const add = (id: string, kind: ExecutionItemV3['kind'], payload: ExecutionItemV3['payload']) => {
    const item: ExecutionItemV3 = { id, kind, payload, status: 'completed', revision: 1, startedAt: 0, updatedAt: 0 }
    state.items[id] = item
    state.order.push(id)
    return state.items[id]
  }

  for (const [index, event] of transcript.events.entries()) {
    switch (event.kind) {
      case 'assistant_text':
        add(`desktop-text:${index}`, 'commentary', { text: event.text })
        break
      case 'tool_call': {
        const item = add(`desktop-tool:${event.tool_id}`, 'tool', {
          name: event.name,
          desktopSummary: { argumentCount: event.argument_count },
        })
        // A historical call without a result is not a running or successful call.
        item.status = 'abandoned'
        break
      }
      case 'tool_result': {
        const item = state.items[`desktop-tool:${event.tool_id}`]
        if (!item) break
        item.status = event.status
        item.payload.desktopSummary.resultBlockCount = event.result_block_count
        break
      }
      case 'tool_approval':
        add(`desktop-approval:${index}`, 'approval', {
          source: 'desktop-transcript',
          decision: event.status,
          tool_name: state.items[`desktop-tool:${event.tool_id}`]?.payload.name,
        })
        break
      // The final answer is rendered by AssistantMessageBody, outside the disclosure.
      case 'final_answer':
        break
    }
  }
  return store
}

export function desktopToolSummary(item: ExecutionItemV3): string {
  const summary = item.payload.desktopSummary
  if (item.kind !== 'tool' || !summary) return ''
  const status = item.status === 'abandoned' ? 'outcomeUnavailable' : item.status === 'failed' ? 'failed' : 'finished'
  return [
    t(`desktopHistory.${status}`),
    ...(summary.argumentCount !== undefined ? [t('desktopHistory.argumentCount') + summary.argumentCount] : []),
    ...(summary.resultBlockCount !== undefined ? [t('desktopHistory.resultBlockCount') + summary.resultBlockCount] : []),
  ].join(' · ')
}
