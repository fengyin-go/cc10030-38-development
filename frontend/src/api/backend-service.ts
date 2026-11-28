import { request } from './client'
import { moduleMeta } from '@/data/modules'
import type { ActionResult, EntryRow, OverviewResult, PageResult } from '@/data/types'

export { moduleMeta }

export async function listEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<PageResult> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}?${query}`)
  if (!response.ok) throw new Error('业务数据读取失败')
  return await response.json()
}

export async function createEntry(
  key: string,
  values: Record<string, string>,
): Promise<ActionResult> {
  const response = await request(`/api/${key}`, {
    method: 'POST',
    body: JSON.stringify({ values }),
  })
  return await response.json()
}

export async function runAction(
  key: string,
  id: number,
  action: string,
): Promise<ActionResult> {
  const response = await request(`/api/${key}/${id}/actions`, {
    method: 'POST',
    body: JSON.stringify({ action }),
  })
  return await response.json()
}

export async function downloadEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<void> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}/export?${query}`)
  if (!response.ok) throw new Error('业务数据导出失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${key}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}

export async function loadOverview(): Promise<OverviewResult> {
  const response = await request('/api/overview')
  if (!response.ok) throw new Error('运营概览读取失败')
  return await response.json()
}

export type HandoverCandidate = {
  crew: string
  cert: string
  certs?: string[]
  cert_position: string
  cert_result: string
  expiry: string
  covers: string[]
  scope: string
  reason: string
  pending_shifts?: { shift: string; reason: string }[]
  applications?: number[]
  reserved_for?: string
  reservation_voucher?: string
  voucher?: string
  application_id?: number | null
}

export type HandoverShift = {
  id: number | null
  position: string
  shift_type: string
  start: string
  end: string
  original: string
  voyage: string
  original_eligible: boolean
  original_status: string
  substitute: string
  application_id: number | null
  application_status: string
  voucher: string
}

export type HandoverPosition = {
  position: string
  shifts: HandoverShift[]
  eligible: HandoverCandidate[]
  pending: HandoverCandidate[]
}

export type HandoverApplication = {
  id: number
  source: string
  shift_type: string
  crew: string
  position: string
  start: string
  end: string
  original: string
  voucher: string
  cert: string
  cert_result: string
  priority: number
  status: string
  status_note: string
  confirmed_at: string
  handovered_at: string
  withdrawn_at: string
  shift_id: number | null
  original_eligible: boolean
  date: string
}

export type HandoverView = {
  date: string
  positions: HandoverPosition[]
  applications: HandoverApplication[]
  summary: {
    positions: number
    eligible: number
    pending: number
    applications: number
    confirmed: number
    handed: number
    withdrawn: number
  }
}

export type HandoverVoucher = Record<string, string | number | boolean>

export type HandoverAudit = {
  crew: string
  date: string
  resolution: string
  reservation: HandoverApplication | null
  confirmed: HandoverApplication | null
  evidence: {
    application_id: number
    shift_type: string
    position: string
    start: string
    end: string
    original: string
    cert: string
    cert_result: string
    cert_coverage: string
    voucher: string
    status: string
    original_eligible: boolean
  }[]
  timeline: {
    id: number
    shift_type: string
    status: string
    confirmed_at: string
    handovered_at: string
    withdrawn_at: string
  }[]
}

async function postAction(path: string, body?: unknown): Promise<ActionResult & { entry?: unknown }> {
  const response = await request(path, {
    method: 'POST',
    body: JSON.stringify(body ?? {}),
  })
  if (!response.ok) throw new Error(`换班操作失败：接口返回 ${response.status}`)
  return await response.json()
}

export async function loadHandoverView(date = '2026-11-20'): Promise<HandoverView> {
  const response = await request(`/api/crew_handover/view?date=${encodeURIComponent(date)}`)
  if (!response.ok) throw new Error('换班名单读取失败')
  return await response.json()
}

export async function loadHandoverAudit(crew: string, date = '2026-11-20'): Promise<HandoverAudit> {
  const query = new URLSearchParams({ crew, date }).toString()
  const response = await request(`/api/crew_handover/audit?${query}`)
  if (!response.ok) throw new Error('换班追溯读取失败')
  return await response.json()
}

export async function loadHandoverVouchers(): Promise<{ items: HandoverVoucher[] }> {
  const response = await request('/api/crew_handover/vouchers')
  if (!response.ok) throw new Error('替班办理凭证读取失败')
  return await response.json()
}

export async function applyWithVoucher(values: Record<string, string>): Promise<ActionResult & { entry?: { id: number } }> {
  const response = await request('/api/crew_handover/apply', {
    method: 'POST',
    body: JSON.stringify({ values }),
  })
  if (!response.ok) throw new Error(`换班申请提交失败：接口返回 ${response.status}`)
  return await response.json()
}

export function certifyHandover(id: number) {
  return postAction(`/api/crew_handover/${id}/certify`)
}

export function confirmHandover(id: number) {
  return postAction(`/api/crew_handover/${id}/confirm`)
}

export function withdrawHandover(id: number) {
  return postAction(`/api/crew_handover/${id}/withdraw`)
}

export function completeHandover(id: number, voucher?: string) {
  return postAction(`/api/crew_handover/${id}/handover`, { voucher: voucher ?? null })
}

export function reportHandover(voucher: string, crew?: string) {
  return postAction('/api/crew_handover/report', { voucher, crew: crew ?? null })
}
