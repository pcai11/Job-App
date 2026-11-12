import { useCallback, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import type { ApplicationStatus } from '@/api/types'
import { RECOMMENDATION_ORDER, STATUS_ORDER } from '@/lib/domain'
import { DEFAULT_SORT, SORT_KEYS, defaultDirection } from '@/lib/jobs'
import type { JobSort, JobViewFilters, SortKey } from '@/lib/jobs'

const isStatus = (value: string | null): value is ApplicationStatus =>
  STATUS_ORDER.includes(value as ApplicationStatus)

const isRecommendation = (value: string | null): value is NonNullable<JobViewFilters['recommendation']> =>
  value === 'unscored' || RECOMMENDATION_ORDER.includes(value as never)

const isSortKey = (value: string | null): value is SortKey => SORT_KEYS.includes(value as SortKey)

/**
 * Jobs list view state. Status, recommendation, "needs review" and sort live in the URL
 * (`?status=APPLIED&rec=MATCH&review=1&sort=score&dir=desc`) so they survive reloads and
 * the back button. Search text is local so typing never waits on the router.
 */
export function useJobsView() {
  const [params, setParams] = useSearchParams()
  const [search, setSearch] = useState('')

  const statusParam = params.get('status')
  const recParam = params.get('rec')
  const sortParam = params.get('sort')
  const dirParam = params.get('dir')

  const filters: JobViewFilters = {
    search,
    status: isStatus(statusParam) ? statusParam : null,
    recommendation: isRecommendation(recParam) ? recParam : null,
    needsReview: params.get('review') === '1',
  }
  const key = isSortKey(sortParam) ? sortParam : DEFAULT_SORT.key
  const sort: JobSort = {
    key,
    direction:
      dirParam === 'asc' || dirParam === 'desc'
        ? dirParam
        : isSortKey(sortParam)
          ? defaultDirection(key)
          : DEFAULT_SORT.direction,
  }

  const writeParams = useCallback(
    (changes: Record<string, string | null>) => {
      setParams(
        (current) => {
          const next = new URLSearchParams(current)
          for (const [name, value] of Object.entries(changes)) {
            if (value) next.set(name, value)
            else next.delete(name)
          }
          return next
        },
        { replace: true },
      )
    },
    [setParams],
  )

  return {
    filters,
    sort,
    setSearch,
    setStatus: (status: ApplicationStatus | null) => writeParams({ status }),
    setRecommendation: (rec: JobViewFilters['recommendation']) => writeParams({ rec }),
    setNeedsReview: (on: boolean) => writeParams({ review: on ? '1' : null }),
    setSort: (next: JobSort) =>
      writeParams(
        next.key === DEFAULT_SORT.key && next.direction === DEFAULT_SORT.direction
          ? { sort: null, dir: null }
          : { sort: next.key, dir: next.direction },
      ),
    clearFilters: () => {
      setSearch('')
      writeParams({ status: null, rec: null, review: null })
    },
  }
}
