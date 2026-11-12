import { ClipboardCheck, Search, X } from 'lucide-react'
import type { ApplicationStatus } from '@/api/types'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { RECOMMENDATION_META, RECOMMENDATION_ORDER, STATUS_META, STATUS_ORDER } from '@/lib/domain'
import { SORT_KEYS, SORT_LABELS, defaultDirection, hasActiveFilters } from '@/lib/jobs'
import type { JobSort, JobViewFilters, SortKey } from '@/lib/jobs'

const ALL = 'all'

interface JobsToolbarProps {
  filters: JobViewFilters
  sort: JobSort
  onSearchChange: (value: string) => void
  onStatusChange: (status: ApplicationStatus | null) => void
  onRecommendationChange: (value: JobViewFilters['recommendation']) => void
  onNeedsReviewChange: (on: boolean) => void
  /** How many jobs are waiting for review (across the whole list, not just this view). */
  needsReviewCount: number
  onSortChange: (sort: JobSort) => void
  onClear: () => void
}

/** Every sort key in both directions, as `key:direction` select values. */
const SORT_OPTIONS = SORT_KEYS.flatMap((key) => [
  { value: `${key}:${defaultDirection(key)}`, key, direction: defaultDirection(key) },
  {
    value: `${key}:${defaultDirection(key) === 'asc' ? 'desc' : 'asc'}`,
    key,
    direction: defaultDirection(key) === 'asc' ? ('desc' as const) : ('asc' as const),
  },
])

function sortOptionLabel(key: SortKey, direction: 'asc' | 'desc'): string {
  if (key === 'created') return direction === 'desc' ? 'Newest first' : 'Oldest first'
  if (key === 'score') return direction === 'desc' ? 'Score: high to low' : 'Score: low to high'
  return `${SORT_LABELS[key]}: ${direction === 'asc' ? 'A to Z' : 'Z to A'}`
}

export function JobsToolbar({
  filters,
  sort,
  onSearchChange,
  onStatusChange,
  onRecommendationChange,
  onNeedsReviewChange,
  needsReviewCount,
  onSortChange,
  onClear,
}: JobsToolbarProps) {
  return (
    <div className="flex flex-col gap-3 sm:flex-row sm:flex-wrap sm:items-center">
      <div className="relative min-w-0 flex-1 sm:min-w-64">
        <Search
          className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground"
          aria-hidden
        />
        <Input
          type="search"
          value={filters.search}
          onChange={(event) => onSearchChange(event.target.value)}
          placeholder="Search company or title…"
          aria-label="Search jobs by company or title"
          className="pl-8"
        />
      </div>

      <Select
        value={filters.status ?? ALL}
        onValueChange={(value) => onStatusChange(value === ALL ? null : (value as ApplicationStatus))}
      >
        <SelectTrigger className="w-full sm:w-44" aria-label="Filter by application status">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value={ALL}>All statuses</SelectItem>
          {STATUS_ORDER.map((status) => (
            <SelectItem key={status} value={status}>
              {STATUS_META[status].label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>

      <Select
        value={filters.recommendation ?? ALL}
        onValueChange={(value) =>
          onRecommendationChange(value === ALL ? null : (value as JobViewFilters['recommendation']))
        }
      >
        <SelectTrigger className="w-full sm:w-48" aria-label="Filter by match recommendation">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value={ALL}>All recommendations</SelectItem>
          {RECOMMENDATION_ORDER.map((category) => (
            <SelectItem key={category} value={category}>
              {RECOMMENDATION_META[category].label}
            </SelectItem>
          ))}
          <SelectItem value="unscored">Not scored</SelectItem>
        </SelectContent>
      </Select>

      <Button
        variant={filters.needsReview ? 'default' : 'outline'}
        aria-pressed={filters.needsReview}
        onClick={() => onNeedsReviewChange(!filters.needsReview)}
        title="Discovered jobs you haven’t shortlisted or dismissed yet"
      >
        <ClipboardCheck data-icon="inline-start" />
        Needs review
        <span className="tabular-nums opacity-80">({needsReviewCount})</span>
      </Button>

      {/* Column headers sort on wide screens; this select covers the card layout. */}
      <div className="md:hidden">
        <Select
          value={`${sort.key}:${sort.direction}`}
          onValueChange={(value) => {
            const option = SORT_OPTIONS.find((candidate) => candidate.value === value)
            if (option) onSortChange({ key: option.key, direction: option.direction })
          }}
        >
          <SelectTrigger className="w-full" aria-label="Sort jobs">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {SORT_OPTIONS.map((option) => (
              <SelectItem key={option.value} value={option.value}>
                {sortOptionLabel(option.key, option.direction)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      {hasActiveFilters(filters) && (
        <Button variant="ghost" onClick={onClear}>
          <X data-icon="inline-start" />
          Clear filters
        </Button>
      )}
    </div>
  )
}
