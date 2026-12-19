<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue';
import { NButton, NDropdown, useMessage } from 'naive-ui';
import axios from 'axios';
import { apiClient } from '@/api/client';
import { t } from '@/composables/i18n';
import { previewPending } from './documentPolling';

const props = defineProps<{ documentId: string; fileExt: string; previewStatus: string; inline?: boolean }>();
const emit = defineEmits<{ queued: [] }>();
const message = useMessage();
const submitting = ref(false);
const busy = computed(() => submitting.value || previewPending(props.previewStatus));
const supported = computed(() => ['doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx'].includes(props.fileExt.toLowerCase()));
const options = computed(() => [{ key: 'regenerate', label: t('preview.regenerate') }]);
let disposed = false;
onBeforeUnmount(() => { disposed = true; });

async function regenerate() {
  if (busy.value) return;
  submitting.value = true;
  try {
    await apiClient.post('/api/knowledge/documents/' + encodeURIComponent(props.documentId) + '/retry-preview', undefined, { timeout: 60000 });
    if (disposed) return;
    message.info(t('preview.queued'));
    emit('queued');
  } catch (error) {
    if (disposed) return;
    if (axios.isAxiosError(error) && error.response?.status === 409) emit('queued');
    else message.error(t('preview.failed'));
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <n-button v-if="supported && inline" type="primary" secondary :loading="busy" :disabled="busy" @click="regenerate">
    {{ t(busy ? 'preview.regenerating' : 'preview.regenerate') }}
  </n-button>
  <n-dropdown v-else-if="supported" trigger="click" :options="options" @select="regenerate">
    <n-button size="small" secondary :loading="busy" :disabled="busy" :title="t('preview.more')" :aria-label="t('preview.more')">
      <template #icon>
        <svg viewBox="0 0 24 24" width="18" height="18" fill="currentColor" aria-hidden="true">
          <circle cx="5" cy="12" r="1.7" /><circle cx="12" cy="12" r="1.7" /><circle cx="19" cy="12" r="1.7" />
        </svg>
      </template>
      <span v-if="busy">{{ t('preview.regenerating') }}</span>
    </n-button>
  </n-dropdown>
</template>
