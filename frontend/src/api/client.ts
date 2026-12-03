import type {
  AdvanceRequest,
  AdvanceResponse,
  AnswerUpdate,
  ApplicationAnswer,
  ApplicationInspection,
  ApplicationReview,
  AutofillRequest,
  AutofillResult,
  ApplicationStatus,
  CandidateProfile,
  DiscoveryRunRequest,
  DiscoveryRunResponse,
  Health,
  JobCreate,
  JobDetail,
  JobPreferences,
  JobSummary,
  JobUpdate,
  MatchResult,
  OpenApplicationResponse,
  BuiltInCheck,
  BuiltInImport,
  DiscoveryHealthResponse,
  Overview,
  ReadinessReport,
  MarkAppliedRequest,
  StatusUpdate,
  UploadPlan,
  UploadRequest,
  UploadResult,
  WorkflowStatus,
} from './types'

/** An error response from the API (or a failure to reach it, status 0). */
export class ApiError extends Error {
  readonly status: number

  constructor(message: string, status: number) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

interface ValidationIssue {
  loc?: unknown[]
  msg?: string
}

/** Turn FastAPI's `detail` (a string, or a list of validation issues) into text. */
function formatDetail(detail: unknown): string {
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    return (detail as ValidationIssue[])
      .map((issue) => {
        const field = (issue.loc ?? []).slice(1).join('.')
        return field ? `${field}: ${issue.msg}` : String(issue.msg)
      })
      .join('; ')
  }
  return 'The API rejected the request.'
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response: Response
  try {
    response = await fetch(`/api${path}`, {
      ...init,
      headers: {
        Accept: 'application/json',
        ...(init.body ? { 'Content-Type': 'application/json' } : {}),
        ...init.headers,
      },
    })
  } catch {
    throw new ApiError('Cannot reach the API. Is the backend running?', 0)
  }

  if (response.status === 204) return undefined as T

  const text = await response.text()
  let body: unknown = null
  if (text) {
    try {
      body = JSON.parse(text)
    } catch {
      // Non-JSON body (e.g. a dev-proxy error page); handled below.
    }
  }

  if (!response.ok) {
    const detail = (body as { detail?: unknown } | null)?.detail
    if (detail !== undefined) throw new ApiError(formatDetail(detail), response.status)
    throw new ApiError(
      response.status >= 500
        ? `The API did not respond (HTTP ${response.status}). Is the backend running? Start it with: python -m src.api`
        : `Request failed (HTTP ${response.status}).`,
      response.status,
    )
  }
  return body as T
}

const json = (method: string, body: unknown): RequestInit => ({
  method,
  body: JSON.stringify(body),
})

export interface JobFilters {
  status?: ApplicationStatus
  search?: string
}

/** One typed function per backend endpoint. */
export const api = {
  health: () => request<Health>('/health'),
  overview: () => request<Overview>('/overview'),

  listJobs: (filters: JobFilters = {}) => {
    const query = new URLSearchParams()
    if (filters.status) query.set('status', filters.status)
    if (filters.search?.trim()) query.set('search', filters.search.trim())
    const suffix = query.size ? `?${query}` : ''
    return request<JobSummary[]>(`/jobs${suffix}`)
  },
  getJob: (id: number) => request<JobDetail>(`/jobs/${id}`),
  createJob: (job: JobCreate) => request<JobDetail>('/jobs', json('POST', job)),
  updateJob: (id: number, update: JobUpdate) =>
    request<JobDetail>(`/jobs/${id}`, json('PATCH', update)),
  updateStatus: (id: number, update: StatusUpdate) =>
    request<JobDetail>(`/jobs/${id}/status`, json('PUT', update)),
  /**
   * Records that the user personally submitted the application: status APPLIED and today's date. Only the
   * user's explicit confirmation does this; it writes the job record and never touches the browser.
   */
  markApplied: (id: number) =>
    request<JobDetail>(`/jobs/${id}/mark-applied`, json('POST', { confirm: true } satisfies MarkAppliedRequest)),
  deleteJob: (id: number) => request<void>(`/jobs/${id}`, { method: 'DELETE' }),

  listMatches: (id: number) => request<MatchResult[]>(`/jobs/${id}/matches`),
  runMatch: (id: number) => request<MatchResult>(`/jobs/${id}/match`, { method: 'POST' }),

  /** Opens the job's page in the server-side browser window. Changes nothing in the job. */
  openApplication: (id: number) =>
    request<OpenApplicationResponse>(`/jobs/${id}/open-application`, { method: 'POST' }),

  /** Reads the application form from the server-side browser tab. Strictly read-only. */
  inspectApplication: (id: number) =>
    request<ApplicationInspection>(`/jobs/${id}/inspect-application`, { method: 'POST' }),

  /**
   * Reads the open application tab again and reports whether it looks ready for the user's own review. Strictly
   * read-only: it fills, selects, uploads, clicks and submits nothing, and the report holds no answers.
   */
  validateApplication: (id: number) =>
    request<ReadinessReport>(`/jobs/${id}/validate-application`, { method: 'POST' }),

  /** Saved answers for a job's application form (no browser involved). */
  getApplicationAnswers: (id: number) =>
    request<ApplicationReview>(`/jobs/${id}/application-answers`),
  /** Matches an inspection's fields to the profile and saves the proposals. Approves nothing. */
  prepareApplicationAnswers: (id: number, inspection: ApplicationInspection) =>
    request<ApplicationReview>(`/jobs/${id}/application-answers/prepare`, json('POST', { inspection })),
  /** Edit an answer and/or approve, reject or revoke it. Fills nothing in. */
  updateApplicationAnswer: (id: number, answerId: number, update: AnswerUpdate) =>
    request<ApplicationAnswer>(`/jobs/${id}/application-answers/${answerId}`, json('PATCH', update)),
  /** Asks the AI to draft an answer; stored unapproved. */
  generateApplicationAnswer: (id: number, answerId: number) =>
    request<ApplicationAnswer>(`/jobs/${id}/application-answers/${answerId}/generate`, {
      method: 'POST',
    }),
  clearApplicationAnswers: (id: number) =>
    request<void>(`/jobs/${id}/application-answers`, { method: 'DELETE' }),

  /**
   * Types the job's approved answers into the open application form (text fields only), then
   * stops. Never submits. `confirm` must be true: the dashboard asks the user first.
   */
  autofillApplication: (id: number, body: AutofillRequest) =>
    request<AutofillResult>(`/jobs/${id}/autofill-application`, json('POST', body)),

  /**
   * The resume that could be uploaded (name, size, type: never a path) and the inspected form's file
   * fields with whether each can receive it. Reads files on the server; opens nothing in the browser.
   */
  uploadPlan: (id: number) => request<UploadPlan>(`/jobs/${id}/upload-plan`),

  /**
   * Attaches the resume to ONE file field of the open application tab, then stops. Never submits.
   * `confirm` must be true and the body names the file the user reviewed; the dashboard asks first.
   */
  uploadResume: (id: number, body: UploadRequest) =>
    request<UploadResult>(`/jobs/${id}/upload-resume`, json('POST', body)),

  /**
   * Where a multi-step application is: the current step, the steps before it, whether it looks like the
   * final review page, and whether moving on is possible. Reads server memory only; opens nothing.
   */
  getApplicationWorkflow: (id: number) =>
    request<WorkflowStatus>(`/jobs/${id}/application-workflow`),

  /**
   * Clicks the ONE verified Next/Continue button of the open application, then inspects the new page.
   * `confirm` must be true and `step_fingerprint` names the step the user confirmed leaving. It stops at
   * a final review page and never submits.
   */
  advanceApplication: (id: number, body: AdvanceRequest) =>
    request<AdvanceResponse>(`/jobs/${id}/application-workflow/advance`, json('POST', body)),

  /** Always send `dry_run` explicitly; never rely on the server's default. */
  runDiscovery: (run: DiscoveryRunRequest) =>
    request<DiscoveryRunResponse>('/discovery/run', json('POST', run)),

  /** Each discovery source's configuration and last real run. Fetches nothing from the providers. */
  discoveryHealth: () => request<DiscoveryHealthResponse>('/discovery/health'),

  /** Validates a pasted Built In job address and finds an already saved job for it. Nothing is fetched from Built In. */
  checkBuiltIn: (url: string) => request<BuiltInCheck>('/import/builtin/check', json('POST', { url })),

  /** Saves a Built In job from what the user entered (source "builtin"). Nothing is fetched from Built In. */
  importBuiltIn: (job: BuiltInImport) => request<JobDetail>('/import/builtin', json('POST', job)),

  getProfile: () => request<CandidateProfile>('/profile'),
  putProfile: (profile: CandidateProfile) =>
    request<CandidateProfile>('/profile', json('PUT', profile)),
  getPreferences: () => request<JobPreferences>('/preferences'),
  putPreferences: (preferences: JobPreferences) =>
    request<JobPreferences>('/preferences', json('PUT', preferences)),
}
