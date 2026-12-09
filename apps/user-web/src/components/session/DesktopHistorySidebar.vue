<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { listPrivateDesktopTurns, type DesktopTurnSummary } from '../../api/sessionSnapshots'
import { t, useLocale } from '../../composables/i18n'
import { desktopTurnHref } from '../../composables/useAppNavigation'
import { useSessionActivityClock } from '../../composables/useSessionActivityClock'
import { useStatusPolling } from '../../composables/useStatusPolling'
import { formatFullConversationTime, formatSessionActivity } from '../../utils/conversationTime'

defineProps<{ selectedId?: string | null }>()
const emit = defineEmits<{ select: [id: string] }>()
const expanded = defineModel<boolean>('expanded', { required: true })
const { locale } = useLocale()
const now = useSessionActivityClock()
const items = ref<DesktopTurnSummary[]>([])
const cursor = ref<string | null>(null)
const loading = ref(true)
const failed = ref(false)
const disabled = ref(false)
let active: AbortController | undefined
let initialized = false
let paged = false

async function load(next?: string, background = false) {
  if (active) return
  const request = new AbortController()
  active = request
  if (!background) {
    failed.value = false
    loading.value = true
  }
  try {
    const page = await listPrivateDesktopTurns(next, request.signal)
    if (request.signal.aborted) return
    initialized = true
    disabled.value = page === null
    const currentIds = background ? new Set(items.value.map(item => item.id)) : null
    if (page && currentIds && paged && page.next_cursor && page.items.some(item => currentIds.has(item.id))) {
      // Existing conversations can move to the front when another turn arrives.
      const firstPageIds = new Set(page.items.map(item => item.id))
      items.value = [...page.items, ...items.value.filter(item => !firstPageIds.has(item.id))]
      failed.value = false
    } else {
      const seen = new Set(items.value.map(item => item.id))
      items.value = page ? (next ? [...items.value, ...page.items.filter(item => !seen.has(item.id))] : page.items) : []
      cursor.value = page?.next_cursor ?? null
      paged = Boolean(next && page)
      failed.value = false
    }
  } catch {
    if (!background && !request.signal.aborted) failed.value = true
  } finally {
    active = undefined
    loading.value = false
  }
}

useStatusPolling({
  enabled: computed(() => expanded.value && !disabled.value),
  refresh: () => load(undefined, true),
  intervalMs: 5_000,
})

watch(expanded, open => {
  if (open) void load(undefined, initialized)
}, { immediate: true })
onBeforeUnmount(() => active?.abort())
</script>

<template>
  <details id="desktop-turns-sidebar" class="group pt-3" :open="expanded" @toggle="expanded = ($event.currentTarget as HTMLDetailsElement).open">
    <summary class="flex min-h-7 cursor-pointer list-none items-center gap-1 rounded-md px-2 text-left text-[10px] font-bold tracking-[0.1em] text-gray-500 hover:text-gray-800 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-600">
      {{ t('desktopHistory.section') }}
      <svg class="h-3.5 w-3.5 group-open:rotate-90" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="m5 3 5 5-5 5" /></svg>
    </summary>
    <p v-if="!items.length && loading" class="px-2 py-2 text-xs text-slate-500">{{ t('ui.loading') }}</p>
    <p v-else-if="disabled || (!items.length && !failed)" role="status" class="px-2 py-2 text-xs text-slate-500">{{ t(disabled ? 'desktopHistory.disabled' : 'desktopHistory.empty') }}</p>
    <ul v-if="items.length" role="list" class="space-y-1">
      <li v-for="item in items" :key="item.id">
        <a :href="desktopTurnHref(item.id)" :aria-current="item.id === selectedId ? 'page' : undefined"
          class="flex min-h-8 min-w-0 items-center gap-2 rounded-lg border border-transparent px-2.5 py-1.5 text-[13px] transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-600"
          :class="item.id === selectedId ? 'border-gray-200 bg-white font-semibold text-blue-700 shadow-sm' : 'text-gray-600 hover:bg-gray-200/50 hover:text-gray-900'"
          @click.exact.left.prevent="emit('select', item.id)">
          <span class="min-w-0 flex-1 truncate" :title="item.question_preview">{{ item.question_preview }}</span>
          <time class="shrink-0 text-[10px] font-normal text-gray-400" :datetime="item.created_at" :title="formatFullConversationTime(item.created_at, locale)">{{ formatSessionActivity({ created_at: item.created_at, updated_at: item.created_at }, locale, now) }}</time>
        </a>
      </li>
    </ul>
    <p v-if="failed" role="status" class="px-2 py-2 text-xs text-red-700">{{ t('desktopHistory.loadFailed') }}</p>
    <button
      v-if="cursor || failed"
      type="button"
      :disabled="loading"
      class="w-full rounded-md px-2.5 py-1.5 text-left text-[11px] text-slate-500 hover:text-slate-800 disabled:opacity-60"
      @click="load(cursor ?? undefined)"
    >{{ t(loading ? 'ui.loading' : failed ? 'desktopHistory.retry' : 'app.sidebar.load_more') }}</button>
  </details>
</template>

<style scoped>
summary::-webkit-details-marker { display: none; }
</style>
