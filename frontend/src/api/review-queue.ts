/** 复核领取队列接口封装：队列筛选/定位、原子领取、凭据办结、领取联台账。 */
import { request } from './client'
import type { EntryRow } from '@/data/types'

export type QueueTicketSummary = {
  id: number
  ticket_no: string
  status: string
  prediction_id: number
  prediction_ref: string
  model_version?: string
  confidence?: string | number | null
  confidence_value?: number | null
  claimant?: string
  claimant_id?: string
  claimed_at?: string
  completed_at?: string | null
  released_at?: string | null
  final_category?: string | null
  opinion?: string | null
  token?: string
  review_id?: number | null
}

export type QueueItem = EntryRow & {
  confidence_value: number | null
  confidence_percent: number | null
  queue_state: string
  claimable: boolean
  active_ticket: QueueTicketSummary | null
}

export type QueueLocate = {
  found: boolean
  reason?: string | null
  locate?: string
  prediction_id?: number
  prediction_ref?: string
  index?: number
  page?: number
  position_in_page?: number
  model_version?: string
  confidence?: number | null
  claimable?: boolean
  filter?: Record<string, string | number | null>
}

export type QueueModelOption = { value: string; count: number; low_count: number }

export type QueueResponse = {
  items: QueueItem[]
  total: number
  page: number
  size: number
  filters: { model: string; conf_min: number | null; conf_max: number | null }
  locate: QueueLocate | null
  models: Array<string | QueueModelOption>
  counts: { claimable: number; claimed: number }
}

export type BizResult<T extends Record<string, unknown> = Record<string, unknown>> = {
  ok: boolean
  code?: string
  message: string
  ticket?: QueueTicketSummary
  claim?: QueueTicketSummary
  queue_item?: QueueItem
  review?: Record<string, unknown>
  prediction?: QueueItem
  items?: QueueTicketSummary[]
  total?: number
  [key: string]: unknown
}

async function getJson<T>(path: string): Promise<T> {
  const response = await request(path)
  if (!response.ok) throw new Error(`接口返回 ${response.status}，数据未更新`)
  return (await response.json()) as T
}

async function postJson<T>(path: string, body: Record<string, unknown>): Promise<T> {
  const response = await request(path, { method: 'POST', body: JSON.stringify(body) })
  if (!response.ok) throw new Error(`接口返回 ${response.status}，操作未完成`)
  return (await response.json()) as T
}

export type QueueParams = {
  model?: string
  conf_min?: number | string
  conf_max?: number | string
  page?: number
  size?: number
  locate?: string
  available_only?: boolean
}

export function fetchQueue(params: QueueParams): Promise<QueueResponse> {
  const query = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === '') continue
    query.set(key, String(value))
  }
  return getJson<QueueResponse>(`/api/review-queue?${query.toString()}`)
}

export function claimPrediction(body: Record<string, unknown>): Promise<BizResult> {
  return postJson<BizResult>('/api/review-queue/claims', body)
}

export function completeClaim(body: Record<string, unknown>): Promise<BizResult> {
  return postJson<BizResult>('/api/review-claims/complete', body)
}

export function listClaims(claimant: string): Promise<{ items: QueueTicketSummary[]; total: number }> {
  const query = new URLSearchParams({ claimant })
  return getJson<{ items: QueueTicketSummary[]; total: number }>(`/api/review-claims?${query.toString()}`)
}

export function releaseClaim(ticketRef: string, body: Record<string, unknown> = {}): Promise<BizResult> {
  return postJson<BizResult>(`/api/review-claims/${encodeURIComponent(ticketRef)}/release`, body)
}

export function modelValue(option: string | QueueModelOption): string {
  return typeof option === 'string' ? option : option.value
}
