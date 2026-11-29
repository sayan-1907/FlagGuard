// Mirrors backend schemas.py and models.py — keep in sync

export type ProposalStatus =
  | 'ANALYZING'
  | 'SAFE_NO_ACTION'
  | 'PENDING_APPROVAL'
  | 'FAILED_ANALYSIS'
  | 'EXECUTING'
  | 'EXECUTED'
  | 'PARTIAL_FAILURE'
  | 'REJECTED'
  | 'STALE'
  | 'ROLLED_BACK'

export type RiskTier = 'LOW' | 'MEDIUM' | 'HIGH'

export type SignalCategory =
  | 'auth'
  | 'payment_pricing'
  | 'db_query'
  | 'db_migration'
  | 'api_contract'
  | 'critical_ui'
  | 'config_secrets'
  | 'other'

export type RolloutMode = 'dark_launch' | 'kill_switch'

export type ActionMode = 'full' | 'flag_only' | 'review_only'

export type ExecutionStepStatus =
  | 'PENDING'
  | 'SUCCESS'
  | 'FAILED'
  | 'SKIPPED'
  | 'ROLLED_BACK'

export interface SignalSchema {
  file: string
  line_start: number
  line_end: number
  category: SignalCategory
  severity: number  // 1-5
  confidence: number  // 0-1
  evidence: string
}

export interface RemediationSchema {
  target_file: string
  start_line: number
  end_line: number
  original_code: string
  wrapped_code: string
  language: string
  framework: string
  flag_name: string
  flag_description: string
  rollout_mode: RolloutMode
  imports_needed: string[]
  conflict_has_collision: boolean
  conflict_suggested_name?: string | null
  conflict_reuse_existing: boolean
  validation_warnings: string[]
}

export interface RiskReportSchema {
  signals: SignalSchema[]
  reasoning: string[]
  score: number
  tier: RiskTier
  requires_flag: boolean
  truncated_files: string[]
  pr_title: string
  pr_author: string
  pr_url: string
  total_files_examined: number
  skipped_files: number
  sdk_missing_warning?: string | null
}

export interface ExecutionStepSchema {
  id: string
  step_name: string
  status: ExecutionStepStatus
  result?: unknown
  error?: string | null
  attempt: number
  started_at: string
  finished_at?: string | null
}

export interface TraceEventSchema {
  id: string
  tool_name: string
  payload_summary?: string | null
  latency_ms?: number | null
  status: 'ok' | 'error' | 'warn' | string
  error?: string | null
  created_at: string | null
}

export interface AuditLogSchema {
  id: string
  proposal_id: string
  action: string
  pr_url: string
  actor: string
  flagsmith_feature_id?: number | null
  flagsmith_feature_name?: string | null
  github_review_id?: number | null
  github_comment_id?: number | null
  github_review_url?: string | null
  github_comment_url?: string | null
  is_rolled_back: boolean
  rolled_back_at?: string | null
  rollback_mode?: string | null
  created_at: string
}

export interface ProposalSchema {
  id: string
  pr_url: string
  repo_full_name: string
  pr_number: number
  head_sha: string
  status: ProposalStatus
  risk_score?: number | null
  risk_tier?: RiskTier | null
  requires_flag: boolean
  report?: RiskReportSchema | null
  remediation?: RemediationSchema | null
  error_detail?: string | null
  payload_hash?: string | null
  flagsmith_feature_id?: number | null
  flagsmith_feature_name?: string | null
  github_review_id?: number | null
  github_comment_id?: number | null
  github_review_url?: string | null
  github_comment_url?: string | null
  created_at: string
  updated_at: string
  execution_steps: ExecutionStepSchema[]
  audit_entries: AuditLogSchema[]
}

export interface PolicySchema {
  id: number
  production_lock: boolean  // always true; server-enforced
  min_score: number
  low_threshold: number
  high_threshold: number
  category_weights: Record<SignalCategory, number>
  updated_at: string
}

export interface PolicyUpdateRequest {
  production_lock?: boolean
  min_score?: number
  low_threshold?: number
  high_threshold?: number
  category_weights?: Partial<Record<SignalCategory, number>>
}

export interface HealthSchema {
  status: 'ok' | 'degraded' | 'error' | string
  version: string
  llm_provider: string
  llm_model: string
  flagsmith_project_id: number
  environments: string[]
  deep?: {
    github?: { ok: boolean; rate_remaining?: number; rate_limit?: number; error?: string }
    flagsmith?: {
      ok: boolean
      feature_count?: number
      environments?: Array<{ name: string; use_v2_feature_versioning: boolean }>
      error?: string
      versioning_error?: string
    }
    llm?: {
      ok: boolean
      provider?: string
      model?: string
      accessible_models?: number
      error?: string
    }
  } | null
}

// --- Request payloads ---

export interface AnalyzePRRequest {
  pr_url: string
}

export interface AnalyzePRResponse {
  proposal_id: string
  status: ProposalStatus
  message: string
}

export interface ApproveRequest {
  proposal_hash: string
  flag_name?: string
  enable_in_dev?: boolean
  enable_in_prod?: boolean
  confirm_production?: boolean
  rollout_mode?: RolloutMode
  action_mode?: ActionMode
}

export interface RollbackRequest {
  mode: 'soft' | 'hard'
  confirm_hard?: boolean
}
