import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import test from 'node:test'
import { createRenderer, ref } from 'vue'

;(globalThis as { require?: unknown }).require = createRequire(import.meta.url)
const axios = (await import('axios')).default
let quota = 0
let pluginOffline = false
let skillsOffline = false
let hold: Promise<void> | undefined
axios.defaults.adapter = async config => {
  const url = config.url
  let data: unknown
  if (url === '/quota/me') {
    if (quota < 0) throw new Error('quota unavailable')
    data = { remainingPoints: quota, spaceType: 'enterprise' }
  } else if (url === '/skills/selectable') {
    if (skillsOffline) throw new Error('skills unavailable')
    await hold
    const scope = config.params.scope
    data = { items: [{ id: scope, name: scope, sourceScope: scope }] }
  } else if (url?.endsWith('/selectable-skills')) {
    if (pluginOffline) throw new Error('plugin unavailable')
    data = { items: [] }
  } else {
    throw new Error('Unexpected request ' + url)
  }
  return { status: 200, statusText: 'OK', headers: {}, config, data: { code: 0, data } }
}

const { useChatRuntimeStore } = await import('../src/composables/useChatRuntimeStore')
const { useComposerSkillPicker } = await import('../src/components/chat/useComposerSkillPicker')
const { SKILL_MENU_ID } = await import('../src/components/chat/compactionCommand')

test('preflight restores the draft once and ignores a cancelled upload', async () => {
  const runtime = useChatRuntimeStore()
  let restores = 0
  const input = {
    userId: 'user', mainId: 'org', authToken: 'test', text: 'please review',
    locale: 'en' as const, timezone: 'UTC', viewerAuthor: null, selectedSkillId: 'review',
    images: [], documents: [], knowledgeQaEnabled: false, onRejected: () => { restores++ },
  }
  for (quota of [-1, 0]) {
    const pane = runtime.startLocalSession()
    const before = restores
    await runtime.sendMessage(pane.key, input)
    assert.equal(restores, before + 1)
    assert.equal(pane.running, false)
    assert.equal(pane.messages.some(item => item.role === 'user'), false)
  }
  quota = 100
  for (const cancel of [false, true]) {
    const pane = runtime.startLocalSession()
    const before = restores
    const upload = Promise.withResolvers<never>()
    const started = Promise.withResolvers<void>()
    const draft = {
      kind: 'pdf' as const, file: new File(['test'], 'draft.pdf'),
      get uploadPromise() { started.resolve(); return upload.promise },
    }
    const sending = runtime.sendMessage(pane.key, { ...input, documents: [draft] })
    await started.promise
    if (cancel) await runtime.stopGeneration(pane.key)
    upload.reject(new Error('upload failed'))
    await sending
    assert.equal(restores, before + (cancel ? 0 : 1))
    assert.equal(pane.messages.length, cancel ? 0 : 1)
    assert.equal(pane.running, false)
  }
  runtime.reset()
})

test('changing skill scope hides stale options, failures keep valid results and retry clears errors', async () => {
  const renderer = createRenderer<object, object>({
    patchProp() {}, insert() {}, remove() {}, setText() {}, setElementText() {},
    createElement: () => ({}), createText: () => ({}), createComment: () => ({}),
    parentNode: () => null, nextSibling: () => null,
  })
  let picker!: ReturnType<typeof useComposerSkillPicker>
  const app = renderer.createApp({ setup() {
    picker = useComposerSkillPicker({
      userId: () => 'user', mainId: () => 'org', running: () => false,
      allowSkills: () => true, allowPluginEntries: () => true,
      input: ref('/'), inputElement: ref(null), pickerElement: () => null,
      closeAttachmentMenu() {}, resizeInput() {},
    })
    return () => null
  } })
  app.mount({})
  try {
    picker.openPicker()
    picker.select(picker.items.value.find(item => item.id === SKILL_MENU_ID)!)
    picker.setScope('user')
    await picker.load(true)
    assert.equal(picker.items.value[0].id, 'user')
    const slow = Promise.withResolvers<void>()
    hold = slow.promise
    picker.setScope('organization')
    assert.equal(picker.items.value.length, 0)
    picker.selectActive()
    assert.equal(picker.selectedSkill.value, null)
    slow.resolve()
    pluginOffline = true
    await picker.load(true)
    assert.equal(picker.items.value[0].id, 'organization')
    assert.equal(picker.loadFailed.value, true)
    skillsOffline = true
    await picker.load(true)
    assert.equal(picker.loadFailed.value, true)
    assert.equal(picker.items.value.length, 0)
    skillsOffline = pluginOffline = false
    await picker.load(true)
    assert.equal(picker.loadFailed.value, false)
    picker.selectActive()
    assert.equal(picker.selectedSkill.value?.id, 'organization')
  } finally {
    app.unmount()
  }
})
