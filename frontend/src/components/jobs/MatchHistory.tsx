import { History } from 'lucide-react'
import type { MatchResult } from '@/api/types'
import { ErrorState } from '@/components/common/ErrorState'
import { LoadingState } from '@/components/common/LoadingState'
import { ScoreBadge } from '@/components/common/ScoreBadge'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { formatDateTime } from '@/lib/format'
import { cn } from '@/lib/utils'

interface MatchHistoryProps {
  /** Newest first, as returned by the API. */
  matches: MatchResult[] | undefined
  isPending: boolean
  error: unknown
  onRetry: () => void
  selectedIndex: number
  onSelect: (index: number) => void
}

/** Every saved match for the job; choosing one shows it in the analysis panel. */
export function MatchHistory({
  matches,
  isPending,
  error,
  onRetry,
  selectedIndex,
  onSelect,
}: MatchHistoryProps) {
  let body
  if (isPending) {
    body = <LoadingState label="Loading match history" rows={3} />
  } else if (error) {
    body = <ErrorState title="Couldn’t load match history" error={error} onRetry={onRetry} className="py-8" />
  } else if (!matches || matches.length === 0) {
    body = (
      <div className="flex items-center gap-3 text-sm text-muted-foreground">
        <History className="size-4 shrink-0" aria-hidden />
        No matches have been run for this job yet.
      </div>
    )
  } else {
    body = (
      <ul className="space-y-2" aria-label="Match history">
        {matches.map((match, index) => {
          const selected = index === selectedIndex
          return (
            <li key={`${match.scored_at}-${index}`}>
              <button
                type="button"
                onClick={() => onSelect(index)}
                aria-pressed={selected}
                className={cn(
                  'w-full space-y-1.5 rounded-lg border p-3 text-left transition-colors',
                  'outline-none focus-visible:ring-2 focus-visible:ring-ring',
                  selected ? 'border-primary/50 bg-primary/10' : 'hover:bg-muted/50',
                )}
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <ScoreBadge score={match.compatibility_score} recommendation={match.recommendation} />
                  {index === 0 && <span className="text-xs text-muted-foreground">Latest</span>}
                </div>
                <p className="text-xs text-muted-foreground">
                  {formatDateTime(match.scored_at)} · {match.model}
                </p>
              </button>
            </li>
          )
        })}
      </ul>
    )
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Match history</CardTitle>
        <CardDescription>Each run is saved; scores can differ between runs.</CardDescription>
      </CardHeader>
      <CardContent>{body}</CardContent>
    </Card>
  )
}
