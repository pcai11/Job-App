import type { DiscoveryRunRequest } from '@/api/types'

export interface DiscoveryChoices {
  /** Optional single board token; blank means "all configured boards". */
  board: string
  dryRun: boolean
  /** The user's explicit "yes, save jobs" for a real run. */
  confirmedSave: boolean
}

/**
 * Builds the request. A real (saving) run needs *both* dry-run switched off and an
 * explicit confirmation; anything less is sent as a dry run, so a UI bug can't
 * save by accident.
 */
export function buildDiscoveryRequest({
  board,
  dryRun,
  confirmedSave,
}: DiscoveryChoices): DiscoveryRunRequest {
  const token = board.trim()
  return {
    dry_run: dryRun || !confirmedSave,
    board: token || null,
  }
}
