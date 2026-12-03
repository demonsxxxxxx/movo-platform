<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { listPrivateDesktopTurns, type DesktopTurnSummary } from '../../api/sessionSnapshots'
import { formatAppDateTime } from '../../composables/appTimezone'
import { t } from '../../composables/i18n'

const heading = ref<HTMLElement | null>(null)
const items = ref<DesktopTurnSummary[]>([])
const cursor = ref<string | null>(null)
const loading = ref(true)
const failed = ref(false)
const disabled = ref(false)
let active: AbortController | undefined

async function load(next?: string) {
  if (active) return
  const request = new AbortController()
  active = request
  failed.value = false
  loading.value = true
  try {
    const page = await listPrivateDesktopTurns(next, request.signal)
    if (request.signal.aborted) return
    disabled.value = page === null
    items.value = page ? (next ? [...items.value, ...page.items] : page.items) : []
    cursor.value = page?.next_cursor ?? null
  } catch {
    if (!request.signal.aborted) failed.value = true
  } finally {
    active = undefined
    loading.value = false
  }
}

onMounted(() => {
  heading.value?.focus()
  void load()
})
onBeforeUnmount(() => active?.abort())
</script>

<template>
  <div class="min-w-0 flex-1 overflow-y-auto px-5 py-8 sm:px-8">
    <div class="mx-auto max-w-3xl">
      <h1 ref="heading" tabindex="-1" class="text-xl font-semibold text-slate-900">{{ t('desktopHistory.title') }}</h1>
      <p class="mt-2 text-sm text-slate-600">{{ t('desktopHistory.description') }}</p>

      <p v-if="!items.length && loading" class="mt-8 text-sm text-slate-600">{{ t('ui.loading') }}</p>
      <p v-else-if="disabled" role="status" class="mt-8 rounded-xl bg-slate-50 p-4 text-sm text-slate-600">{{ t('desktopHistory.disabled') }}</p>
      <p v-else-if="!items.length && !failed" role="status" class="mt-8 rounded-xl bg-slate-50 p-4 text-sm text-slate-600">{{ t('desktopHistory.empty') }}</p>

      <ol v-if="items.length" class="mt-6 list-decimal pl-6 marker:text-slate-500">
        <li v-for="item in items" :key="item.id" class="border-b border-slate-200">
          <a :href="`?desktop-turn=${encodeURIComponent(item.id)}`" class="block rounded-md px-2 py-3 hover:bg-slate-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-600">
            <span class="block break-words text-sm font-medium text-slate-900">{{ item.question_preview }}</span>
            <time class="mt-1 block text-xs text-slate-600" :datetime="item.created_at">{{ formatAppDateTime(item.created_at) }}</time>
          </a>
        </li>
      </ol>

      <p v-if="failed" role="status" class="mt-5 text-sm text-red-700">{{ t('desktopHistory.loadFailed') }}</p>
      <button
        v-if="cursor || failed"
        type="button"
        :disabled="loading"
        class="mt-4 min-h-9 rounded-lg border border-slate-300 px-3 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-60"
        @click="load(cursor ?? undefined)"
      >{{ t(loading ? 'ui.loading' : failed ? 'desktopHistory.retry' : 'ui.load_more') }}</button>
    </div>
  </div>
</template>
