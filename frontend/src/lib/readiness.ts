import type { FieldValidation, ReadinessCounts, ReadinessReport } from '@/api/types'
import type { Tone } from '@/lib/domain'

/** Never "ready to submit": even when every check passes, the user reads the application and submits it. */
export const READY_TITLE = 'Ready for your review'

export const NOT_SUBMITTED_NOTICE =
  'Nothing was filled, changed or submitted by this check. You review the application and submit it yourself in the browser window.'

type FieldStatus = FieldValidation['status']

/** Problems first, so what needs fixing is at the top of the list. */
export const FIELD_STATUS_ORDER: FieldStatus[] = [
  'missing',
  'mismatch',
  'invalid',
  'needs_review',
  'unsupported',
  'skipped',
  'verified',
]

// `Record<FieldStatus, …>` makes the compiler fail if the backend adds a status and this table is not updated.
export const FIELD_STATUS_META: Record<FieldStatus, { label: string; tone: Tone }> = {
  verified: { label: 'Verified', tone: 'success' },
  missing: { label: 'Missing', tone: 'serious' },
  mismatch: { label: 'Mismatch', tone: 'serious' },
  skipped: { label: 'Skipped', tone: 'neutral' },
  unsupported: { label: 'Unsupported', tone: 'warning' },
  needs_review: { label: 'Needs review', tone: 'warning' },
  invalid: { label: 'Invalid', tone: 'serious' },
}

/** The overall result, for the headline badge. */
export function readinessHeadline(report: ReadinessReport): { label: string; tone: Tone } {
  switch (report.status) {
    case 'ready_for_review':
      return { label: READY_TITLE, tone: 'success' }
    case 'needs_attention':
      return { label: 'Needs attention', tone: 'warning' }
    case 'cannot_validate':
      return { label: 'Cannot validate', tone: 'serious' }
  }
}

/** One entry per status, in display order (all of them, so a zero is visible too). */
export function countEntries(counts: ReadinessCounts): { status: FieldStatus; label: string; count: number }[] {
  return FIELD_STATUS_ORDER.map((status) => ({
    status,
    label: FIELD_STATUS_META[status].label,
    count: counts[status],
  }))
}

export function sortedFields(fields: FieldValidation[]): FieldValidation[] {
  const rank = (status: FieldStatus) => FIELD_STATUS_ORDER.indexOf(status)
  return [...fields].sort((a, b) => rank(a.status) - rank(b.status))
}
