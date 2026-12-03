<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { NButton, NSpin } from 'naive-ui'
import { readPrivateDesktopTurn, readSessionSnapshot, type SessionSnapshot } from '../../api/sessionSnapshots'
import { t } from '../../composables/i18n'
import SessionSnapshotConversation from './SessionSnapshotConversation.vue'

const props = defineProps<{ token?: string; privateTurnId?: string; closeLabel?: string }>()
const emit = defineEmits<{ close: [] }>()
const snapshot = ref<(Pick<SessionSnapshot, 'messages'> & { title?: string }) | null>(null)
const loading = ref(true)
const error = ref(false)
const heading = ref<HTMLElement | null>(null)
const controller = new AbortController()
onBeforeUnmount(() => controller.abort())

onMounted(async () => {
  if (props.privateTurnId) heading.value?.focus()
  try {
    if (props.privateTurnId) snapshot.value = await readPrivateDesktopTurn(props.privateTurnId, controller.signal)
    else if (props.token) snapshot.value = await readSessionSnapshot(props.token)
  }
  catch { error.value = true }
  finally { loading.value = false }
})
</script>

<template>
  <div class="fixed inset-0 z-[100] overflow-y-auto bg-white text-slate-900">
    <header class="sticky top-0 z-10 border-b border-slate-200 bg-white/95 px-5 py-3 backdrop-blur">
      <div class="mx-auto flex max-w-5xl items-center justify-between gap-4">
        <span class="shrink-0 text-lg font-semibold tracking-wide text-slate-600">MOVO</span>
        <div class="min-w-0 text-center"><h1 ref="heading" tabindex="-1" class="block truncate text-sm font-semibold">{{ snapshot?.title || t(privateTurnId ? 'session.desktopTurn.title' : 'session.snapshot.title') }}</h1><p class="text-xs text-slate-500">{{ t('session.snapshot.readOnly') }}</p></div>
        <n-button class="max-w-[40%] shrink-0" round @click="emit('close')">{{ closeLabel || t('ui.close') }}</n-button>
      </div>
    </header>
    <main class="mx-auto max-w-4xl px-5">
      <n-spin v-if="loading" />
      <p v-else-if="error" role="status">{{ t(privateTurnId ? 'session.desktopTurn.unavailable' : 'session.snapshot.unavailable') }}</p>
      <SessionSnapshotConversation v-else :messages="snapshot?.messages || []" />
    </main>
  </div>
</template>
