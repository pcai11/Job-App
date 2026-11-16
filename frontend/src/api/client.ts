import type {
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
  Overview,
  StatusUpdate,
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
  deleteJob: (id: number) => request<void>(`/jobs/${id}`, { method: 'DELETE' }),

  listMatches: (id: number) => request<MatchResult[]>(`/jobs/${id}/matches`),
  runMatch: (id: number) => request<MatchResult>(`/jobs/${id}/match`, { method: 'POST' }),

  /** Opens the job's page in the server-side browser window. Changes nothing in the job. */
  openApplication: (id: number) =>
    request<OpenApplicationResponse>(`/jobs/${id}/open-application`, { method: 'POST' }),

  /** Always send `dry_run` explicitly; never rely on the server's default. */
  runDiscovery: (run: DiscoveryRunRequest) =>
    request<DiscoveryRunResponse>('/discovery/run', json('POST', run)),

  getProfile: () => request<CandidateProfile>('/profile'),
  putProfile: (profile: CandidateProfile) =>
    request<CandidateProfile>('/profile', json('PUT', profile)),
  getPreferences: () => request<JobPreferences>('/preferences'),
  putPreferences: (preferences: JobPreferences) =>
    request<JobPreferences>('/preferences', json('PUT', preferences)),
}
