import assert from 'node:assert/strict'
import { createRenderer, nextTick } from 'vue'
import { useComposerAttachments } from '../src/components/chat/useComposerAttachments'

const renderer = createRenderer<object, object>({
  patchProp() {}, insert() {}, remove() {}, setText() {}, setElementText() {},
  createElement: () => ({}), createText: () => ({}), createComment: () => ({}),
  parentNode: () => null, nextSibling: () => null,
})
let disabled = false
let focused = false
const unsupported: string[] = []
let attachments!: ReturnType<typeof useComposerAttachments>
const app = renderer.createApp({
  setup() {
    attachments = useComposerAttachments({
      disabled: () => disabled,
      onUnsupportedFiles: names => unsupported.push(...names),
      onFilesTransferred() {},
      focusInput: () => { focused = true },
    })
    return () => null
  },
})

function transfer(files: File[]) {
  return {
    types: files.length ? ['Files'] : ['text/plain'],
    files,
    items: files.map(file => ({ kind: 'file', type: file.type, getAsFile: () => file })),
    dropEffect: 'none',
  } as unknown as DataTransfer
}

app.mount({})
try {
  const word = new File(['doc'], 'report.DOCX')
  const image = new File(['img'], 'screenshot.png', { type: 'image/png' })
  const paste = Object.assign(new Event('paste', { cancelable: true }), {
    clipboardData: transfer([word, image]),
  }) as ClipboardEvent
  attachments.onComposerPaste(paste)
  await nextTick()
  assert.equal(paste.defaultPrevented, true)
  assert.equal(focused, true)
  assert.deepEqual(attachments.pendingDocuments.value.map(item => item.kind), ['docx'])
  assert.deepEqual(attachments.pendingImages.value.map(item => item.file), [image])

  const data = transfer([new File([], 'sheet.xlsx'), new File([], 'note.pdf'), new File([], 'bad.exe')])
  const drag = Object.assign(new Event('dragover', { cancelable: true }), { dataTransfer: data }) as DragEvent
  attachments.onComposerDragOver(drag)
  assert.equal(drag.defaultPrevented, true)
  assert.equal(data.dropEffect, 'copy')
  const drop = Object.assign(new Event('drop', { cancelable: true }), { dataTransfer: data }) as DragEvent
  attachments.onComposerDrop(drop)
  assert.equal(drop.defaultPrevented, true)
  assert.deepEqual(attachments.pendingDocuments.value.map(item => item.kind), ['docx', 'xlsx', 'pdf'])
  assert.deepEqual(unsupported, ['bad.exe'])

  const text = transfer([])
  const plainPaste = Object.assign(new Event('paste', { cancelable: true }), { clipboardData: text }) as ClipboardEvent
  const plainDrop = Object.assign(new Event('drop', { cancelable: true }), { dataTransfer: text }) as DragEvent
  attachments.onComposerPaste(plainPaste)
  attachments.onComposerDrop(plainDrop)
  assert.equal(plainPaste.defaultPrevented, false)
  assert.equal(plainDrop.defaultPrevented, false)

  disabled = true
  attachments.onComposerDragOver(drag)
  assert.equal(data.dropEffect, 'none')
  attachments.onComposerDrop(drop)
  attachments.onComposerPaste(paste)
  assert.equal(attachments.pendingDocuments.value.length, 3)
  assert.equal(attachments.pendingImages.value.length, 1)
} finally {
  app.unmount()
}
