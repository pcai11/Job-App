import { useCallback } from 'react'
import { skipToken, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from './client'
import type {
  AdvanceRequest,
  AnswerUpdate,
  ApplicationAnswer,
  ApplicationInspection,
  ApplicationReview,
  BuiltInImport,
  AutofillRequest,
  DiscoveryRunRequest,
  JobCreate,
  JobUpdate,
  ReadinessReport,
  StatusUpdate,
  UploadRequest,
} from './types'

/** Central query keys; every key below `jobs` shares the `['jobs']` prefix. */
export const queryKeys = {
  health: ['health'] as const,
  overview: ['overview'] as const,
  jobs: ['jobs'] as const,
  jobList: ['jobs', 'list'] as const,
  job: (id: number) => ['jobs', 'detail', id] as const,
  matches: (id: number) => ['jobs', 'matches', id] as const,
  answers: (id: number) => ['jobs', 'answers', id] as const,
  uploadPlan: (id: number) => ['jobs', 'uploads', id] as const,
  workflow: (id: number) => ['jobs', 'workflow', id] as const,
  discoveryHealth: ['discovery', 'health'] as const,
  readiness: (id: number) => ['jobs', 'readiness', id] as const,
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

/** The user's confirmation that they submitted this application themselves. Refreshes the job lists. */
export function useMarkApplied(id: number) {
  const invalidate = useInvalidateJobData()
  return useMutation({
    mutationFn: () => api.markApplied(id),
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
      queryClient.removeQueries({ queryKey: queryKeys.answers(id), type: 'inactive' })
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
 * Reads a job's application form (fields and questions) without changing anything. It also updates the
 * server's multi-step workflow for the job, so that is refreshed afterwards.
 */
export function useInspectApplication() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (id: number) => api.inspectApplication(id),
    onSuccess: (_data, id) => queryClient.invalidateQueries({ queryKey: queryKeys.workflow(id) }),
  })
}

/**
 * Checks the open application page against the approved answers and resume. Read-only on the server. The result
 * is kept in the query cache (`useLatestReadiness`) so every card shows the same latest check; it belongs to the
 * moment it was run, and callers clear it when the page is inspected again.
 */
export function useValidateApplication(id: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: () => api.validateApplication(id),
    onSuccess: (report) => queryClient.setQueryData(queryKeys.readiness(id), report),
  })
}

/** The latest readiness check of this job's application, or undefined when none was run (or it was cleared). */
export function useLatestReadiness(id: number) {
  return useQuery<ReadinessReport | null>({
    queryKey: queryKeys.readiness(id),
    queryFn: skipToken, // never fetched: it only holds what the last Run validation returned
    staleTime: Infinity,
  })
}

/** Forgets the latest readiness check (the page was inspected again, so it no longer describes it). */
export function useClearReadiness(id: number) {
  const queryClient = useQueryClient()
  return useCallback(() => queryClient.setQueryData(queryKeys.readiness(id), null), [queryClient, id])
}

/** Where a job's multi-step application is. Reads server memory only; never touches the browser. */
export function useApplicationWorkflow(id: number, enabled = true) {
  return useQuery({
    queryKey: queryKeys.workflow(id),
    queryFn: () => api.getApplicationWorkflow(id),
    enabled,
    retry: false,
  })
}

/**
 * Moves the open application to its next step after the user confirmed it. The response carries the new
 * workflow state (cached here) and the new page's inspection (the caller decides what to do with it).
 * Nothing is ever submitted.
 */
export function useAdvanceApplication(jobId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (body: AdvanceRequest) => api.advanceApplication(jobId, body),
    onSuccess: (response) => queryClient.setQueryData(queryKeys.workflow(jobId), response.workflow),
    // A refused or failed move can still have changed what the server knows (a stopped workflow).
    onError: () => queryClient.invalidateQueries({ queryKey: queryKeys.workflow(jobId) }),
  })
}

/** The saved answers for a job's application form. Reads the database only, never the browser. */
export function useApplicationAnswers(id: number) {
  return useQuery({
    queryKey: queryKeys.answers(id),
    queryFn: () => api.getApplicationAnswers(id),
    retry: false,
  })
}

/** Replace one answer inside the cached review, so the other rows (and their drafts) are untouched. */
function useReplaceAnswerInCache(jobId: number) {
  const queryClient = useQueryClient()
  return (updated: ApplicationAnswer) =>
    queryClient.setQueryData<ApplicationReview>(queryKeys.answers(jobId), (old) =>
      old
        ? { ...old, answers: old.answers.map((a) => (a.id === updated.id ? updated : a)) }
        : old,
    )
}

/** Matches the inspected fields to the profile and saves the proposals (approves nothing). */
export function usePrepareApplicationAnswers(jobId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (inspection: ApplicationInspection) =>
      api.prepareApplicationAnswers(jobId, inspection),
    onSuccess: (review) => queryClient.setQueryData(queryKeys.answers(jobId), review),
  })
}

/** Edit and/or approve, reject or revoke one answer. Nothing is filled into the application. */
export function useUpdateApplicationAnswer(jobId: number) {
  const replace = useReplaceAnswerInCache(jobId)
  return useMutation({
    mutationFn: ({ answerId, update }: { answerId: number; update: AnswerUpdate }) =>
      api.updateApplicationAnswer(jobId, answerId, update),
    onSuccess: replace,
  })
}

/** Ask the AI for a draft answer. The draft is stored unapproved. */
export function useGenerateApplicationAnswer(jobId: number) {
  const replace = useReplaceAnswerInCache(jobId)
  return useMutation({
    mutationFn: (answerId: number) => api.generateApplicationAnswer(jobId, answerId),
    onSuccess: replace,
  })
}

export function useClearApplicationAnswers(jobId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: () => api.clearApplicationAnswers(jobId),
    onSuccess: () =>
      queryClient.setQueryData<ApplicationReview>(queryKeys.answers(jobId), {
        job_id: jobId,
        answers: [],
      }),
  })
}

/**
 * Types the approved answers into the open application. It changes nothing in the database, so
 * no query is refreshed. The caller decides what to do with the result.
 */
export function useAutofillApplication(jobId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (body: AutofillRequest) => api.autofillApplication(jobId, body),
    // The workflow counts what was filled on each step.
    onSettled: () => queryClient.invalidateQueries({ queryKey: queryKeys.workflow(jobId) }),
  })
}

/**
 * The resume and the file fields an upload could use. Read-only on the server (it reads the resume
 * file but opens nothing in the browser). `enabled` lets the caller wait until it is relevant.
 */
export function useUploadPlan(jobId: number, enabled = true) {
  return useQuery({
    queryKey: queryKeys.uploadPlan(jobId),
    queryFn: () => api.uploadPlan(jobId),
    enabled,
    retry: false,
  })
}

/**
 * Uploads the resume to one field of the open application. It changes nothing in the database, so no
 * query is refreshed. The caller decides what to do with the result.
 */
export function useUploadResume(jobId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (body: UploadRequest) => api.uploadResume(jobId, body),
    // The workflow remembers that the resume was attached (it is never attached twice unasked).
    onSettled: () => queryClient.invalidateQueries({ queryKey: queryKeys.workflow(jobId) }),
  })
}

/**
 * Runs job discovery. A dry run saves nothing, so only a real run refreshes the
 * job list and dashboard (the new jobs show up without a manual reload).
 */
export function useRunDiscovery() {
  const invalidate = useInvalidateJobData()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (run: DiscoveryRunRequest) => api.runDiscovery(run),
    onSuccess: async (result) => {
      if (!result.dry_run) {
        // only a real run is remembered, so only a real run changes the source health
        await Promise.all([invalidate(), queryClient.invalidateQueries({ queryKey: queryKeys.discoveryHealth })])
      }
    },
  })
}

/** Validates a pasted Built In job address and reports a job already saved for it. Saves nothing. */
export function useCheckBuiltIn() {
  return useMutation({ mutationFn: (url: string) => api.checkBuiltIn(url) })
}

/** Saves a manually entered Built In job and refreshes the job lists. */
export function useImportBuiltIn() {
  const invalidate = useInvalidateJobData()
  return useMutation({
    mutationFn: (job: BuiltInImport) => api.importBuiltIn(job),
    onSuccess: invalidate,
  })
}

/** Each source's configuration and last real run (dry runs are not recorded). Reads the server only. */
export function useDiscoveryHealth(enabled = true) {
  return useQuery({
    queryKey: queryKeys.discoveryHealth,
    queryFn: api.discoveryHealth,
    enabled,
    retry: false,
  })
}
