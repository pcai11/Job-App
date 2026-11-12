import type {
  ApplicationStatus,
  QualificationStatus,
  ReviewFlag,
  RecommendationCategory,
} from '@/api/types'

export type Tone = 'neutral' | 'info' | 'success' | 'warning' | 'serious'

/** Tailwind classes per tone. Colours come from the theme tokens in index.css. */
export const TONE_CLASSES: Record<Tone, string> = {
  neutral: 'border-transparent bg-muted text-muted-foreground',
  info: 'border-info/30 bg-info/15 text-info',
  success: 'border-success/30 bg-success/15 text-success',
  warning: 'border-warning/30 bg-warning/15 text-warning',
  serious: 'border-serious/30 bg-serious/15 text-serious',
}

// `Record<ApplicationStatus, …>` makes the compiler fail if the backend adds or
// renames a status and this table is not updated (after `npm run gen:api`).
export const STATUS_META: Record<ApplicationStatus, { label: string; tone: Tone }> = {
  DISCOVERED: { label: 'Discovered', tone: 'neutral' },
  SHORTLISTED: { label: 'Shortlisted', tone: 'info' },
  PREPARING: { label: 'Preparing', tone: 'info' },
  READY_TO_APPLY: { label: 'Ready to apply', tone: 'info' },
  APPLIED: { label: 'Applied', tone: 'warning' },
  OA: { label: 'Online assessment', tone: 'warning' },
  INTERVIEW: { label: 'Interview', tone: 'warning' },
  OFFER: { label: 'Offer', tone: 'success' },
  REJECTED: { label: 'Rejected', tone: 'serious' },
  WITHDRAWN: { label: 'Withdrawn', tone: 'neutral' },
}

/** Pipeline order, from first discovery to the terminal outcomes. */
export const STATUS_ORDER: readonly ApplicationStatus[] = [
  'DISCOVERED',
  'SHORTLISTED',
  'PREPARING',
  'READY_TO_APPLY',
  'APPLIED',
  'OA',
  'INTERVIEW',
  'OFFER',
  'REJECTED',
  'WITHDRAWN',
]

/** Statuses meaning an application is live with an employer. */
export const ACTIVE_APPLICATION_STATUSES: readonly ApplicationStatus[] = [
  'APPLIED',
  'OA',
  'INTERVIEW',
]

export const RECOMMENDATION_META: Record<
  RecommendationCategory,
  { label: string; tone: Tone }
> = {
  STRONG_MATCH: { label: 'Strong match', tone: 'success' },
  MATCH: { label: 'Match', tone: 'info' },
  MAYBE: { label: 'Maybe', tone: 'warning' },
  POOR_MATCH: { label: 'Poor match', tone: 'serious' },
}

export const RECOMMENDATION_ORDER: readonly RecommendationCategory[] = [
  'STRONG_MATCH',
  'MATCH',
  'MAYBE',
  'POOR_MATCH',
]

export const QUALIFICATION_STATUS_META: Record<
  QualificationStatus,
  { label: string; tone: Tone }
> = {
  met: { label: 'Met', tone: 'success' },
  partial: { label: 'Partially met', tone: 'warning' },
  missing: { label: 'Missing', tone: 'serious' },
  not_stated: { label: 'Not stated', tone: 'neutral' },
}

/** What each discovery review flag means. `Record` makes new backend flags a compile error here. */
export const REVIEW_FLAG_LABELS: Record<ReviewFlag, string> = {
  location_unconfirmed: 'Location unconfirmed',
}
