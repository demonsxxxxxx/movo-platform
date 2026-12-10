import { createApiClient } from './client'
import { installAuthExpiryInterceptor } from './authExpiry'

const api = createApiClient({ baseURL: '/askai-api/api', timeout: 120000 })
installAuthExpiryInterceptor(api)

export interface SessionSnapshot {
  title: string
  created_at: string
  expires_at: string
  messages: Array<{ role: 'user' | 'assistant'; content: string; created_at?: string; author_name?: string }>
}

export interface DesktopTurnSummary {
  id: string
  question_preview: string
  created_at: string
}

export async function listPrivateDesktopTurns(cursor: string | undefined, signal: AbortSignal): Promise<{
  items: DesktopTurnSummary[]
  next_cursor: string | null
} | null> {
  const response = await api.get('/desktop-turns', {
    params: { cursor },
    signal,
    validateStatus: status => status === 200 || status === 404,
  })
  return response.status === 404 ? null : response.data.data
}

export async function createSessionSnapshot(sessionId: string, expiresInDays: number): Promise<{ id: string; url: string; expires_at: string }> {
  const response = await api.post(`/sessions/${sessionId}/snapshot-share`, { expiresInDays })
  return response.data.data
}

export async function readSessionSnapshot(token: string): Promise<SessionSnapshot> {
  const response = await api.get(`/session-snapshots/${encodeURIComponent(token)}`)
  return response.data.data
}

export type DesktopTranscriptEvent =
  | { kind: 'assistant_text'; text: string }
  | { kind: 'final_answer' }
  | { kind: 'tool_call'; tool_id: number; name: string; argument_count?: number }
  | { kind: 'tool_result'; tool_id: number; status: 'completed' | 'failed'; result_block_count?: number }
  | { kind: 'tool_approval'; tool_id: number; status: 'allowed' | 'rejected' | 'cancelled' }

export interface DesktopTranscript {
  version: 1
  status: 'completed' | 'failed' | 'cancelled' | 'interrupted'
  truncated: boolean
  events: DesktopTranscriptEvent[]
}

export interface DesktopHistoryDetail {
  conversation_id?: string
  before_turn?: number | null
  messages: Array<SessionSnapshot['messages'][number] & { turn_index?: number; transcript?: DesktopTranscript }>
}

export async function readPrivateDesktopTurn(id: string, signal: AbortSignal, beforeTurn?: number): Promise<DesktopHistoryDetail> {
  const response = await api.get(`/desktop-turns/${encodeURIComponent(id)}`, { params: { before_turn: beforeTurn }, signal })
  return response.data.data
}

export async function revokeSessionSnapshot(id: string): Promise<void> {
  await api.delete(`/session-snapshots/${id}`)
}
