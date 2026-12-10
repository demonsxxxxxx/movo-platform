<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { readPrivateDesktopTurn, type DesktopHistoryDetail } from '../../api/sessionSnapshots'
import { t, useLocale } from '../../composables/i18n'
import { useStatusPolling } from '../../composables/useStatusPolling'
import UserMessageContent from '../chat/UserMessageContent.vue'
import DesktopTranscriptTimeline from './DesktopTranscriptTimeline.vue'

const props = defineProps<{ turnId: string | null }>()
const emit = defineEmits<{ resolve: [id: string] }>()
const { locale } = useLocale()
const messages = ref<DesktopHistoryDetail['messages']>([])
const earlier = ref<number | null>(null)
const conversationId = ref<string | null>(null)
const loading = ref(Boolean(props.turnId))
const failed = ref(false)
const loadingEarlier = ref(false)
const earlierFailed = ref(false)
const heading = ref<HTMLElement | null>(null)
const scroller = ref<HTMLElement | null>(null)
const controller = new AbortController()
const title = computed(() => messages.value.find(message => message.role === 'user')?.content || t('desktopHistory.title'))
let busy = false

onMounted(async () => {
  heading.value?.focus({ preventScroll: true })
  await load()
})
onBeforeUnmount(() => controller.abort())

function messageKey(item: DesktopHistoryDetail['messages'][number]) {
  return `${item.turn_index ?? 'legacy'}:${item.role}`
}

async function load(mode: 'initial' | 'refresh' | 'earlier' = 'initial') {
  const id = conversationId.value ?? props.turnId
  if (!id || busy) return
  const before = mode === 'earlier' ? earlier.value : null
  if (mode === 'earlier' && before === null) return
  const pane = scroller.value
  busy = true
  loadingEarlier.value = mode === 'earlier'
  if (mode === 'earlier') earlierFailed.value = false
  try {
    const result = await readPrivateDesktopTurn(id, controller.signal, before ?? undefined)
    if (controller.signal.aborted) return
    if (result.conversation_id) {
      conversationId.value = result.conversation_id
      emit('resolve', result.conversation_id)
    }
    const height = pane?.scrollHeight ?? 0
    const top = pane?.scrollTop ?? 0
    const atBottom = pane && height - top - pane.clientHeight < 32
    if (mode === 'earlier') {
      messages.value = [...result.messages, ...messages.value]
      earlier.value = result.before_turn ?? null
    } else if (mode === 'refresh' && result.messages.some(item => item.turn_index === messages.value.at(-1)?.turn_index)) {
      const seen = new Set(messages.value.map(messageKey))
      const incoming = result.messages.filter(item => !seen.has(messageKey(item)))
      if (incoming.length) messages.value = [...messages.value, ...incoming].sort((a, b) => a.turn_index! - b.turn_index!)
    } else {
      messages.value = result.messages
      earlier.value = result.before_turn ?? null
    }
    failed.value = false
    await nextTick()
    if (pane && mode === 'earlier') pane.scrollTop = top + pane.scrollHeight - height
    else if (pane && mode === 'refresh' && atBottom && pane.scrollHeight !== height) pane.scrollTop = pane.scrollHeight
  } catch {
    if (!controller.signal.aborted && mode === 'initial') failed.value = true
    if (!controller.signal.aborted && mode === 'earlier') earlierFailed.value = true
  } finally {
    busy = false
    loading.value = false
    loadingEarlier.value = false
  }
}

useStatusPolling({ enabled: computed(() => Boolean(conversationId.value)), refresh: () => load('refresh'), intervalMs: 5_000 })
</script>

<template>
  <div class="flex min-h-0 min-w-0 flex-1 flex-col bg-white" data-desktop-turn-pane>
    <header class="flex h-12 shrink-0 items-center justify-between gap-3 border-b border-gray-200 bg-white px-4">
      <h1 ref="heading" tabindex="-1" class="min-w-0 flex-1 truncate text-[13px] font-semibold text-slate-700 focus:outline-none" :title="title">{{ title }}</h1>
      <span v-if="turnId" class="shrink-0 rounded-full bg-slate-100 px-2.5 py-1 text-[11px] text-slate-600">{{ t('desktopHistory.readOnly') }}</span>
    </header>
    <div ref="scroller" class="custom-scrollbar min-h-0 flex-1 overflow-y-auto">
      <div class="mx-auto flex w-full max-w-4xl flex-col space-y-6 p-4 pb-6 ps-12 text-sm md:p-6 md:text-base">
        <p v-if="loading" role="status" class="text-sm text-slate-500">{{ t('ui.loading') }}</p>
        <p v-else-if="failed" role="status" class="text-sm text-slate-600">{{ t('session.desktopTurn.unavailable') }}</p>
        <p v-else-if="!turnId" class="text-sm text-slate-500">{{ t('desktopHistory.description') }}</p>
        <div v-if="earlier !== null" class="text-center">
          <button type="button" class="rounded-lg border border-slate-200 px-3 py-2 text-sm text-slate-600 hover:bg-slate-50 focus-visible:outline focus-visible:outline-blue-600" :aria-disabled="loadingEarlier" @click="load('earlier')">
            {{ t(loadingEarlier ? 'ui.loading' : 'desktopHistory.loadEarlier') }}
          </button>
          <p v-if="earlierFailed" role="status" class="mt-2 text-sm text-slate-600">{{ t('desktopHistory.loadFailed') }}</p>
        </div>
        <div v-for="item in messages" :key="messageKey(item)" class="group/user-message flex w-full" :class="item.role === 'user' ? 'justify-end' : 'justify-start'">
          <div v-if="item.role === 'user'" class="relative min-w-0 max-w-[85%] rounded-2xl p-4 text-slate-800" :aria-label="t('session.snapshot.user')">
            <UserMessageContent
              :message="item" :locale="locale" :shared="false" own
              :display-name="null" :avatar-url="null" author-label="" read-only-snapshot
            />
          </div>
          <div v-else class="min-w-0 max-w-[85%] py-4 text-gray-900" :aria-label="t('session.snapshot.assistant')">
            <DesktopTranscriptTimeline :entry="item" :locale="locale" />
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
