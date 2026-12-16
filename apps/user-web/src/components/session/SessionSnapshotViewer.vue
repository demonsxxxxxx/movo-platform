<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { NButton, NSpin } from 'naive-ui'
import { readSessionSnapshot, type SessionSnapshot } from '../../api/sessionSnapshots'
import { t } from '../../composables/i18n'
import SessionSnapshotConversation from './SessionSnapshotConversation.vue'

const props = defineProps<{ token: string }>()
const emit = defineEmits<{ close: [] }>()
const snapshot = ref<SessionSnapshot | null>(null)
const loading = ref(true)
const error = ref(false)

onMounted(async () => {
  try {
    snapshot.value = await readSessionSnapshot(props.token)
  }
  catch { error.value = true }
  finally { loading.value = false }
})
</script>

<template>
  <div class="fixed inset-0 z-[100] overflow-y-auto bg-white text-slate-900">
    <header class="sticky top-0 z-10 border-b border-slate-200 bg-white/95 px-5 py-3 backdrop-blur">
      <div class="mx-auto flex max-w-5xl items-center justify-between gap-4">
        <span class="max-w-[36%] truncate text-sm font-semibold tracking-tight text-slate-600">innovatex-harness</span>
        <div class="min-w-0 text-center"><h1 class="block truncate text-sm font-semibold">{{ snapshot?.title || t('session.snapshot.title') }}</h1><p class="text-xs text-slate-500">{{ t('session.snapshot.readOnly') }}</p></div>
        <n-button class="max-w-[40%] shrink-0" round @click="emit('close')">{{ t('ui.close') }}</n-button>
      </div>
    </header>
    <main class="mx-auto max-w-4xl px-5">
      <n-spin v-if="loading" />
      <p v-else-if="error" role="status">{{ t('session.snapshot.unavailable') }}</p>
      <SessionSnapshotConversation v-else :messages="snapshot?.messages || []" />
    </main>
  </div>
</template>
