import type { Tone } from '@/lib/domain'

export type RunStatus = 'success' | 'partial_success' | 'failed' | 'skipped'

const STATUSES: Record<RunStatus, { label: string; tone: Tone }> = {
  success: { label: 'Success', tone: 'success' },
  partial_success: { label: 'Partial success', tone: 'warning' },
  failed: { label: 'Failed', tone: 'serious' },
  skipped: { label: 'Skipped', tone: 'neutral' },
}

/** A run status for display; an unknown status is shown as the server named it. */
export function statusMeta(status: string | null | undefined): { label: string; tone: Tone } | null {
  if (!status) return null
  return STATUSES[status as RunStatus] ?? { label: status, tone: 'neutral' }
}

/** "n postings", or "none returned" for a run that succeeded with zero (different from one that failed). */
export function postingCount(count: number | null | undefined): string {
  if (count === null || count === undefined) return 'no postings retrieved'
  return count === 0 ? '0 postings (the source answered with none)' : `${count} ${count === 1 ? 'posting' : 'postings'}`
}
