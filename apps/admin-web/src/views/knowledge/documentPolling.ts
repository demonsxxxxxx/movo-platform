import type { KnowledgeDocumentItem } from '@/api/knowledge-documents';

export function previewPending(status?: string) {
  return ['pending', 'queued', 'running'].includes(status || '');
}

export function shouldPollDocument(doc: KnowledgeDocumentItem) {
  const learningPending = !['indexed', 'failed'].includes(doc.status)
    && [doc.parseStatus, doc.chunkStatus, doc.indexStatus].some(
      (status) => ['queued', 'running'].includes(status),
    );
  return previewPending(doc.previewStatus) || learningPending;
}
