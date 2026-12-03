import type { DiscoveryRunRequest } from '@/api/types'

export type DiscoverySource = NonNullable<DiscoveryRunRequest['source']>

export const SOURCE_LABELS: Record<DiscoverySource, string> = {
  greenhouse: 'Greenhouse',
  lever: 'Lever',
  ashby: 'Ashby',
  all: 'All configured sources',
}

export const BUILT_IN_BOSTON_URL = 'https://builtin.com/jobs/boston'

/** A source's display name (unknown sources are shown as the server named them). */
export function sourceLabel(source: string | null | undefined): string | null {
  if (!source) return null
  if (source === 'builtin') return 'Built In'
  return SOURCE_LABELS[source as DiscoverySource] ?? source
}

/**
 * A quick check of a pasted Built In job address, for immediate feedback only (the server decides): https, builtin.com,
 * and a /job/... path. Returns the problem, or null.
 */
export function builtInUrlProblem(value: string): string | null {
  const text = value.trim()
  if (!text) return 'Paste the Built In job posting address.'
  let url: URL
  try {
    url = new URL(text)
  } catch {
    return 'That is not a valid web address.'
  }
  if (url.protocol !== 'https:') return 'The address must start with https://.'
  if (url.username || url.password || (url.port && url.port !== '443') || !['builtin.com', 'www.builtin.com'].includes(url.hostname)) {
    return 'Only builtin.com job posting addresses can be imported here.'
  }
  const segments = url.pathname.split('/').filter(Boolean)
  if (segments.length < 2 || segments[0].toLowerCase() !== 'job') {
    return 'That is not a job posting address. Open the job on Built In and copy its address (builtin.com/job/...).'
  }
  return null
}

export interface DiscoveryChoices {
  source: DiscoverySource
  /** Optional single Greenhouse board token or Ashby job board; blank means "all configured boards". */
  board: string
  /** Optional single Lever site name; blank means "all configured sites". */
  site: string
  dryRun: boolean
  /** The user's explicit "yes, save jobs" for a real run. */
  confirmedSave: boolean
}

/**
 * Builds the request. A real (saving) run needs *both* dry-run switched off and an
 * explicit confirmation; anything less is sent as a dry run, so a UI bug can't
 * save by accident. A board or site only goes with the source it belongs to (a board: Greenhouse or
 * Ashby; a site: Lever).
 */
export function buildDiscoveryRequest({
  source,
  board,
  site,
  dryRun,
  confirmedSave,
}: DiscoveryChoices): DiscoveryRunRequest {
  return {
    dry_run: dryRun || !confirmedSave,
    source,
    board: source === 'greenhouse' || source === 'ashby' ? board.trim() || null : null,
    site: source === 'lever' ? site.trim() || null : null,
  }
}
