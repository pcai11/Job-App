import type { ApplicationStatus, JobSummary, RecommendationCategory } from '@/api/types'
import { STATUS_ORDER } from './domain'

/** Statuses that mean the application was already sent (the server refuses to record these again). */
const APPLIED_OR_LATER: readonly ApplicationStatus[] = ['APPLIED', 'OA', 'INTERVIEW', 'OFFER']

/** True when the job is already applied to (or further along) or has an application date. */
export function hasApplied(job: { status: ApplicationStatus; application_date?: string | null }): boolean {
  return Boolean(job.application_date) || APPLIED_OR_LATER.includes(job.status)
}

export type SortKey = 'created' | 'company' | 'title' | 'status' | 'score'
export type SortDirection = 'asc' | 'desc'

export interface JobViewFilters {
  search: string
  status: ApplicationStatus | null
  /** `'unscored'` selects jobs that have no match result yet. */
  recommendation: RecommendationCategory | 'unscored' | null
  /** Only discovered jobs that are still waiting to be triaged. */
  needsReview: boolean
}

export interface JobSort {
  key: SortKey
  direction: SortDirection
}

export const DEFAULT_SORT: JobSort = { key: 'created', direction: 'desc' }

export const SORT_KEYS: readonly SortKey[] = ['created', 'company', 'title', 'status', 'score']

export const SORT_LABELS: Record<SortKey, string> = {
  created: 'Date added',
  company: 'Company',
  title: 'Title',
  status: 'Status',
  score: 'Match score',
}

/** Direction a column starts in when first chosen (text A–Z, everything else high/new first). */
export function defaultDirection(key: SortKey): SortDirection {
  return key === 'company' || key === 'title' || key === 'status' ? 'asc' : 'desc'
}

/** Found by automated discovery (manually added jobs have no source). */
export function isDiscovered(job: Pick<JobSummary, 'source'>): boolean {
  return Boolean(job.source) && job.source !== 'builtin'
}

/** Entered by hand from a Built In posting: not an automated discovery result. */
export function isImported(job: Pick<JobSummary, 'source'>): boolean {
  return job.source === 'builtin'
}

/**
 * A discovered job nobody has triaged yet. Discovery saves jobs as DISCOVERED;
 * shortlisting (or dismissing) one moves it out of that status.
 */
export function needsReview(job: Pick<JobSummary, 'source' | 'status'>): boolean {
  return isDiscovered(job) && job.status === 'DISCOVERED'
}

export function hasActiveFilters(filters: JobViewFilters): boolean {
  return Boolean(
    filters.search.trim() || filters.status || filters.recommendation || filters.needsReview,
  )
}

/** Case-insensitive match on company and title (every search word must appear). */
export function filterJobs(jobs: JobSummary[], filters: JobViewFilters): JobSummary[] {
  const words = filters.search.trim().toLowerCase().split(/\s+/).filter(Boolean)
  return jobs.filter((job) => {
    if (filters.needsReview && !needsReview(job)) return false
    if (filters.status && job.status !== filters.status) return false
    if (filters.recommendation === 'unscored') {
      if (job.latest_recommendation) return false
    } else if (filters.recommendation && job.latest_recommendation !== filters.recommendation) {
      return false
    }
    if (words.length === 0) return true
    const haystack = `${job.company} ${job.title}`.toLowerCase()
    return words.every((word) => haystack.includes(word))
  })
}

const STATUS_RANK = new Map<ApplicationStatus, number>(
  STATUS_ORDER.map((status, index) => [status, index]),
)

/** Returns a new array; unscored jobs always sort last when sorting by score. */
export function sortJobs(jobs: JobSummary[], { key, direction }: JobSort): JobSummary[] {
  const sign = direction === 'asc' ? 1 : -1
  const compare = (a: JobSummary, b: JobSummary): number => {
    switch (key) {
      case 'company':
        return sign * a.company.localeCompare(b.company, undefined, { sensitivity: 'base' })
      case 'title':
        return sign * a.title.localeCompare(b.title, undefined, { sensitivity: 'base' })
      case 'status':
        return sign * ((STATUS_RANK.get(a.status) ?? 0) - (STATUS_RANK.get(b.status) ?? 0))
      case 'score': {
        const scoreA = a.latest_score
        const scoreB = b.latest_score
        if (scoreA == null && scoreB == null) return 0
        if (scoreA == null) return 1
        if (scoreB == null) return -1
        return sign * (scoreA - scoreB)
      }
      case 'created':
        return sign * a.created_at.localeCompare(b.created_at)
    }
  }
  // Ties fall back to newest first so the order is stable and predictable.
  return [...jobs].sort((a, b) => compare(a, b) || b.id - a.id)
}
