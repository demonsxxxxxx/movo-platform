import { nextTick, onBeforeUnmount, ref } from 'vue'
import type { ChatDocumentKind, PendingDocument } from './types'

export interface PendingImage {
  file: File
  previewUrl: string
}

interface Options {
  disabled: () => boolean
  onUnsupportedFiles: (names: string[]) => void
  onFilesTransferred: () => void
  focusInput: () => void
}

export function useComposerAttachments(options: Options) {
  const pendingImages = ref<PendingImage[]>([])
  const pendingDocuments = ref<PendingDocument[]>([])
  const imageInputRef = ref<HTMLInputElement | null>(null)
  const documentInputRef = ref<HTMLInputElement | null>(null)

  function revokePendingImage(url: string) {
    try { URL.revokeObjectURL(url) } catch { /* Already released by the browser. */ }
  }
  function removePendingImage(index: number) {
    const item = pendingImages.value[index]
    if (!item) return
    revokePendingImage(item.previewUrl)
    pendingImages.value.splice(index, 1)
  }
  function removePendingDocument(index: number) {
    pendingDocuments.value.splice(index, 1)
  }
  function detectDocumentType(file: File): ChatDocumentKind | null {
    const name = String(file.name || '').toLowerCase()
    if (name.endsWith('.pdf')) return 'pdf'
    if (name.endsWith('.docx') || name.endsWith('.doc')) return 'docx'
    if (name.endsWith('.pptx') || name.endsWith('.ppt')) return 'pptx'
    // The backend reads the original extension; text uses the Markdown path.
    if (name.endsWith('.md') || name.endsWith('.txt')) return 'md'
    if (name.endsWith('.html') || name.endsWith('.htm')) return 'html'
    if (name.endsWith('.xlsx') || name.endsWith('.xlsm') || name.endsWith('.xls')) return 'xlsx'
    if (name.endsWith('.csv') || name.endsWith('.tsv')) return 'xlsx'
    return null
  }
  function isImage(file: File) {
    return file.type.startsWith('image/')
  }
  function addImage(file: File) {
    pendingImages.value.push({ file, previewUrl: URL.createObjectURL(file) })
  }
  function onImageSelected(event: Event) {
    const input = event.target as HTMLInputElement
    if (!input.files?.length) return
    Array.from(input.files).filter(isImage).forEach(addImage)
    input.value = ''
  }
  function addDocumentFiles(files: File[]) {
    const unsupportedNames: string[] = []
    for (const file of files) {
      const kind = detectDocumentType(file)
      if (kind) pendingDocuments.value.push({ file, kind })
      else unsupportedNames.push(file.name)
    }
    if (unsupportedNames.length) options.onUnsupportedFiles(unsupportedNames)
  }
  function onDocumentSelected(event: Event) {
    const input = event.target as HTMLInputElement
    if (!input.files?.length) return
    addDocumentFiles(Array.from(input.files))
    input.value = ''
  }
  function addTransferredFiles(files: File[]) {
    if (options.disabled()) return
    const documents: File[] = []
    for (const file of files) {
      if (isImage(file)) addImage(file)
      else documents.push(file)
    }
    addDocumentFiles(documents)
    options.onFilesTransferred()
    nextTick(options.focusInput)
  }
  function onComposerPaste(event: ClipboardEvent) {
    const data = event.clipboardData
    if (!data) return
    const files = data.files?.length ? Array.from(data.files) : Array.from(data.items || [])
      .filter(item => item.kind === 'file')
      .map(item => item.getAsFile())
      .filter((file): file is File => file !== null)
    if (!files.length) return
    event.preventDefault()
    addTransferredFiles(files)
  }
  function onComposerDragOver(event: DragEvent) {
    const data = event.dataTransfer
    if (!data?.types.includes('Files')) return
    event.preventDefault()
    data.dropEffect = options.disabled() ? 'none' : 'copy'
  }
  function onComposerDrop(event: DragEvent) {
    const data = event.dataTransfer
    if (!data?.files.length) return
    event.preventDefault()
    addTransferredFiles(Array.from(data.files))
  }

  onBeforeUnmount(() => {
    for (const item of pendingImages.value) revokePendingImage(item.previewUrl)
    pendingDocuments.value = []
  })

  return {
    pendingImages, pendingDocuments, imageInputRef, documentInputRef,
    revokePendingImage, removePendingImage, removePendingDocument,
    onImageSelected, onDocumentSelected, onComposerPaste, onComposerDragOver, onComposerDrop,
  }
}
