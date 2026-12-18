<script setup lang="ts">
import PasswordLoginForm from './login/PasswordLoginForm.vue'
import InvitationRegistrationForm from './login/InvitationRegistrationForm.vue'
import { ref, watch } from 'vue'
import DesktopLoginServerSwitch from './desktop/DesktopLoginServerSwitch.vue'
import DesktopCompatibilityNotice from './desktop/DesktopCompatibilityNotice.vue'
import { t } from '../composables/i18n'
import type { UserProfile } from '../api/auth'
import { loadEnterpriseLogin, loginWithEnterpriseAd, shouldAutomaticallySignInWithAd, type EnterpriseLoginConfig } from '../api/enterpriseLogin'
import { capabilities } from '../platform'

const props = defineProps<{
  open: boolean
  signedIn?: boolean
  savedUsers: string[]
}>()

const emit = defineEmits<{
  (event: 'close'): void
  (event: 'login-success', payload: { token: string; username: string; profile?: UserProfile }): void
}>()
const initialCode = typeof window === 'undefined' ? '' : new URLSearchParams(window.location.search).get('invite_code') || ''
const registering = ref(Boolean(initialCode))
const registeredUsername = ref('')
const enterprise = ref<EnterpriseLoginConfig | null>()
const enterprisePending = ref(false)
const enterpriseError = ref('')
let discovery: AbortController | undefined

watch([() => props.open, () => props.signedIn], async ([open, signedIn], _, onCleanup) => {
  if (!open) return
  const controller = new AbortController()
  discovery = controller
  enterprise.value = undefined
  enterpriseError.value = ''
  enterprisePending.value = false
  onCleanup(() => controller.abort())
  try {
    const config = await loadEnterpriseLogin(controller.signal)
    if (controller.signal.aborted) return
    enterprise.value = config
    if (!signedIn && !capabilities.isDesktop && shouldAutomaticallySignInWithAd()) void signInWithAd()
  } catch {
    if (!controller.signal.aborted) enterprise.value = null
  }
}, { immediate: true })

async function signInWithAd() {
  const signal = discovery?.signal
  if (!enterprise.value?.enabled || !enterprise.value.adLoginUrl || enterprisePending.value || props.signedIn || !signal || signal.aborted) return
  enterprisePending.value = true
  enterpriseError.value = ''
  try {
    const { token, profile } = await loginWithEnterpriseAd(enterprise.value.adLoginUrl, signal)
    if (!signal.aborted && props.open && !props.signedIn && profile.username) emit('login-success', { token, username: profile.username, profile })
  } catch {
    if (!signal.aborted) enterpriseError.value = t('login.enterprise_failed')
  } finally {
    if (!signal.aborted) enterprisePending.value = false
  }
}
function completeRegistration(username: string) {
  registeredUsername.value = username
  registering.value = false
  const url = new URL(window.location.href)
  url.searchParams.delete('invite_code')
  url.searchParams.delete('register')
  window.history.replaceState({}, '', `${url.pathname}${url.search}${url.hash}`)
}
</script>

<template>
  <div v-if="open" class="login-modal-backdrop fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-4">
    <div class="login-modal-panel max-h-[calc(100vh-2rem)] w-full max-w-md overflow-y-auto rounded-3xl border border-transparent bg-white p-6 shadow-2xl">
      <div class="flex items-start justify-between gap-4">
        <div class="flex items-start gap-3">
          <img src="/innovatex-harness.png" alt="innovatex-harness" class="mt-0.5 h-10 w-12 shrink-0 object-contain" />
          <div>
            <div class="text-xl font-semibold text-slate-900">{{ registering && !enterprise?.enabled ? t('invite.title') : t('login.title') }}</div>
            <div class="mt-1 text-sm leading-5 text-slate-500">{{ enterprise?.enabled ? t('login.enterprise_desc') : registering ? t('invite.description') : t('login.password_desc') }}</div>
          </div>
        </div>
        <button
          class="rounded-full p-2 text-slate-400 transition-colors hover:bg-slate-100"
          :aria-label="t('login.close_aria')"
          @click="emit('close')"
        >
          <svg xmlns="http://www.w3.org/2000/svg" class="h-5 w-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
            <path d="M18 6 6 18" />
            <path d="m6 6 12 12" />
          </svg>
        </button>
      </div>

      <template v-if="enterprise?.enabled">
        <button v-if="enterprise.adLoginUrl" type="button" class="mt-6 min-h-[44px] w-full rounded-2xl bg-slate-900 px-4 font-semibold text-white disabled:opacity-70" :disabled="enterprisePending" @click="signInWithAd">
          {{ enterprisePending ? t('phase.verifying') : t('login.enterprise_button') }}
        </button>
        <p class="mt-2 text-sm" :class="enterprisePending ? 'text-slate-500' : 'text-rose-600'" role="status">{{ enterprisePending ? t('login.enterprise_verifying') : enterprise.adLoginUrl ? enterpriseError : t('login.enterprise_unavailable') }}</p>
      </template>
      <template v-else-if="enterprise !== undefined">
        <InvitationRegistrationForm v-if="registering" :initial-code="initialCode" @success="completeRegistration" />
        <div v-else-if="registeredUsername" class="mt-5 rounded-xl bg-green-50 px-4 py-3 text-sm text-green-800">{{ t('invite.success') }}</div>
        <PasswordLoginForm v-if="!registering"
          class="mt-6"
          :sso-enabled="enterprise?.enabled === false"
          :suggested-username="registeredUsername || savedUsers[0]"
          @login-success="emit('login-success', $event)"
        />
        <button type="button" class="mt-4 text-sm text-blue-600 hover:underline" @click="registering = !registering">{{ registering ? t('invite.back_login') : t('invite.open_registration') }}</button>
      </template>
      <DesktopLoginServerSwitch v-if="!registering" />
      <DesktopCompatibilityNotice v-if="!registering" inline />
    </div>
  </div>
</template>

<style>
html.platform-desktop.theme-dark .login-modal-backdrop {
  background: rgba(2, 6, 15, .74) !important;
  backdrop-filter: blur(3px);
}

html.platform-desktop.theme-dark .login-modal-panel {
  border-color: #3b4b62 !important;
  color: #dbe7f5;
  background: #1b2637 !important;
  box-shadow: 0 28px 80px rgba(0, 0, 0, .56), 0 0 0 1px rgba(148, 163, 184, .08) !important;
}

html.platform-desktop.theme-dark .login-modal-panel input,
html.platform-desktop.theme-dark .login-modal-panel select {
  border-color: #52627a !important;
  color: #f8fafc !important;
  background: #111b2a !important;
}

html.platform-desktop.theme-dark .login-modal-panel input::placeholder {
  color: #8fa0b7 !important;
}

html.platform-desktop.theme-dark .login-modal-panel input:focus,
html.platform-desktop.theme-dark .login-modal-panel select:focus {
  border-color: #7aa7f8 !important;
  box-shadow: 0 0 0 3px rgba(96, 165, 250, .2);
}

html.platform-desktop.theme-dark .login-modal-panel button[type='submit'] {
  color: #fff !important;
  background: #2563eb !important;
}

html.platform-desktop.theme-dark .login-modal-panel button[type='submit']:hover:not(:disabled) {
  background: #3b82f6 !important;
}

html.platform-desktop.theme-dark .login-modal-panel form > p:not([role='alert']),
html.platform-desktop.theme-dark .login-modal-panel #desktop-login-server-settings {
  border-color: #36475e !important;
  background: #152033 !important;
}
</style>
