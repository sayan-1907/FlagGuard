import type {
  ProposalSchema,
  PolicySchema,
  PolicyUpdateRequest,
  HealthSchema,
  AuditLogSchema,
  AnalyzePRRequest,
  AnalyzePRResponse,
  ApproveRequest,
  RollbackRequest,
} from '../types'

const BASE = import.meta.env.VITE_API_BASE_URL ?? ''

async function req<T>(
  path: string,
  options?: RequestInit,
): Promise<T> {
  const token = import.meta.env.VITE_FLAGGUARD_TOKEN
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    ...(options?.headers as Record<string, string> ?? {}),
  }
  if (token) {
    headers['X-FlagGuard-Token'] = token
  }

  const res = await fetch(`${BASE}${path}`, { ...options, headers })
  if (!res.ok) {
    let detail = `HTTP ${res.status}`
    try {
      const body = await res.json()
      detail = body.detail ?? body.message ?? detail
    } catch {
      // ignore
    }
    throw new ApiError(res.status, detail)
  }
  if (res.status === 204) return undefined as T
  return res.json() as Promise<T>
}

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

// --- Health ---
export const getHealth = (deep = false) =>
  req<HealthSchema>(`/api/health${deep ? '?deep=true' : ''}`)

// --- Policy ---
export const getPolicy = () => req<PolicySchema>('/api/policy')
export const putPolicy = (data: PolicyUpdateRequest) =>
  req<PolicySchema>('/api/policy', { method: 'PUT', body: JSON.stringify(data) })

// --- Analyze ---
export const analyzePR = (payload: AnalyzePRRequest) =>
  req<AnalyzePRResponse>('/api/analyze-pr', {
    method: 'POST',
    body: JSON.stringify(payload),
  })

// --- Proposals ---
export const listProposals = () => req<ProposalSchema[]>('/api/proposals')
export const getProposal = (id: string) => req<ProposalSchema>(`/api/proposals/${id}`)

// --- Approval gate & actions ---
export const approveProposal = (id: string, payload: ApproveRequest) =>
  req<ProposalSchema>(`/api/proposals/${id}/approve`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const rejectProposal = (id: string, reason?: string) =>
  req<ProposalSchema>(`/api/proposals/${id}/reject`, {
    method: 'POST',
    body: JSON.stringify(reason ? { reason } : {}),
  })

export const retryProposal = (id: string) =>
  req<ProposalSchema>(`/api/proposals/${id}/retry`, { method: 'POST', body: '{}' })

export const compensateProposal = (id: string) =>
  req<ProposalSchema>(`/api/proposals/${id}/compensate`, { method: 'POST', body: '{}' })

export const postLowRiskComment = (id: string) =>
  req<ProposalSchema>(`/api/proposals/${id}/low-risk-comment`, { method: 'POST', body: '{}' })

// --- Audit log ---
export const getAuditLog = () => req<AuditLogSchema[]>('/api/audit-log')

export const rollbackAuditEntry = (id: string, payload: RollbackRequest) =>
  req<{ status: string } & Record<string, unknown>>(`/api/audit-log/${id}/rollback`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })

// --- SSE trace stream ---
export function openTraceStream(proposalId: string): EventSource {
  const url = `${BASE}/api/proposals/${proposalId}/events`
  return new EventSource(url)
}
