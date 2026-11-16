import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from './client'
import type { DiscoveryRunRequest, JobCreate, JobUpdate, StatusUpdate } from './types'

/** Central query keys; every key below `jobs` shares the `['jobs']` prefix. */
export const queryKeys = {
  health: ['health'] as const,
  overview: ['overview'] as const,
  jobs: ['jobs'] as const,
  jobList: ['jobs', 'list'] as const,
  job: (id: number) => ['jobs', 'detail', id] as const,
  matches: (id: number) => ['jobs', 'matches', id] as const,
}

export function useOverview() {
  return useQuery({
    queryKey: queryKeys.overview,
    queryFn: api.overview,
    retry: false,
  })
}

export function useHealth() {
  return useQuery({
    queryKey: queryKeys.health,
    queryFn: api.health,
    refetchInterval: 30_000,
    retry: false,
  })
}

/** All saved jobs; filtering and sorting happen client-side (see lib/jobs.ts). */
export function useJobs() {
  return useQuery({ queryKey: queryKeys.jobList, queryFn: () => api.listJobs(), retry: false })
}

export function useJob(id: number) {
  return useQuery({ queryKey: queryKeys.job(id), queryFn: () => api.getJob(id), retry: false })
}

export function useJobMatches(id: number) {
  return useQuery({
    queryKey: queryKeys.matches(id),
    queryFn: () => api.listMatches(id),
    retry: false,
  })
}

/**
 * Anything that changes a job or its matches can change the list, the detail
 * views, and the dashboard numbers, so mutations refresh all of them.
 */
function useInvalidateJobData() {
  const queryClient = useQueryClient()
  return () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: queryKeys.jobs }),
      queryClient.invalidateQueries({ queryKey: queryKeys.overview }),
    ])
}

export function useCreateJob() {
  const invalidate = useInvalidateJobData()
  return useMutation({
    mutationFn: (job: JobCreate) => api.createJob(job),
    onSuccess: invalidate,
  })
}

export function useUpdateJob() {
  const invalidate = useInvalidateJobData()
  return useMutation({
    mutationFn: ({ id, update }: { id: number; update: JobUpdate }) => api.updateJob(id, update),
    onSuccess: invalidate,
  })
}

export function useUpdateStatus() {
  const invalidate = useInvalidateJobData()
  return useMutation({
    mutationFn: ({ id, update }: { id: number; update: StatusUpdate }) =>
      api.updateStatus(id, update),
    onSuccess: invalidate,
  })
}

export function useDeleteJob() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (id: number) => api.deleteJob(id),
    onSuccess: async (_data, id) => {
      // Forget the deleted job's cached queries, but only inactive ones: the job's
      // own page may still be mounted and would refetch (and 404) if they were
      // removed or invalidated now. That page clears them itself once it unmounts.
      queryClient.removeQueries({ queryKey: queryKeys.job(id), type: 'inactive' })
      queryClient.removeQueries({ queryKey: queryKeys.matches(id), type: 'inactive' })
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: queryKeys.jobList }),
        queryClient.invalidateQueries({ queryKey: queryKeys.overview }),
      ])
    },
  })
}

export function useRunMatch() {
  const invalidate = useInvalidateJobData()
  return useMutation({
    mutationFn: (id: number) => api.runMatch(id),
    onSuccess: invalidate,
  })
}

/** Opens a job's application page in the browser window. The job itself is unchanged. */
export function useOpenApplication() {
  return useMutation({ mutationFn: (id: number) => api.openApplication(id) })
}

/**
 * Runs job discovery. A dry run saves nothing, so only a real run refreshes the
 * job list and dashboard (the new jobs show up without a manual reload).
 */
export function useRunDiscovery() {
  const invalidate = useInvalidateJobData()
  return useMutation({
    mutationFn: (run: DiscoveryRunRequest) => api.runDiscovery(run),
    onSuccess: async (result) => {
      if (!result.dry_run) await invalidate()
    },
  })
}
