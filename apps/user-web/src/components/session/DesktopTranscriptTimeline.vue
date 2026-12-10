<script setup lang="ts">
import { computed } from 'vue'
import type { DesktopHistoryDetail } from '../../api/sessionSnapshots'
import { t, type Locale } from '../../composables/i18n'
import { createDesktopTranscriptExecution } from '../../features/execution-v3/stores/desktopTranscriptExecution'
import AssistantMessageBody from '../chat/AssistantMessageBody.vue'
import type { ChatMessage } from '../chat/chatMessage'

const props = defineProps<{ entry: DesktopHistoryDetail['messages'][number]; locale: Locale }>()
const transcript = computed(() => props.entry.transcript?.version === 1 ? props.entry.transcript : undefined)
const message = computed<ChatMessage>(() => ({
  role: 'assistant',
  content: props.entry.content,
  created_at: props.entry.created_at,
  _execV3: transcript.value ? createDesktopTranscriptExecution(transcript.value) : undefined,
}))
</script>

<template>
  <AssistantMessageBody :message="message" :locale="locale" :live="false" :evidence-visible="false" evidence-label="" read-only-snapshot />
  <p v-if="transcript?.status === 'interrupted'" role="status" class="mt-2 text-sm text-amber-700">
    {{ t('desktopHistory.turnStatus') }}{{ t('desktopHistory.interrupted') }}
  </p>
  <p v-if="transcript?.truncated" class="mt-2 text-xs text-slate-600">{{ t('desktopHistory.transcriptTruncated') }}</p>
</template>
