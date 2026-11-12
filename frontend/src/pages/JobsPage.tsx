import { Briefcase, Plus, Radar, SearchX } from 'lucide-react'
import { useMemo, useState } from 'react'
import { useDeleteJob, useJobs } from '@/api/queries'
import type { JobSummary } from '@/api/types'
import { ConfirmDialog } from '@/components/common/ConfirmDialog'
import { EmptyState } from '@/components/common/EmptyState'
import { ErrorState } from '@/components/common/ErrorState'
import { LoadingState } from '@/components/common/LoadingState'
import { PageHeader } from '@/components/common/PageHeader'
import { DiscoverJobsDialog } from '@/components/jobs/DiscoverJobsDialog'
import { JobFormDialog } from '@/components/jobs/JobFormDialog'
import { JobsTable } from '@/components/jobs/JobsTable'
import { JobsToolbar } from '@/components/jobs/JobsToolbar'
import { useJobsView } from '@/components/jobs/useJobsView'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { filterJobs, hasActiveFilters, needsReview, sortJobs } from '@/lib/jobs'

export default function JobsPage() {
  const { data: jobs, isPending, isError, error, refetch } = useJobs()
  const view = useJobsView()
  const deleteJob = useDeleteJob()

  // Dialog targets are kept after closing (only the open flags reset) so the
  // dialog content doesn't change while it animates out.
  const [adding, setAdding] = useState(false)
  const [discovering, setDiscovering] = useState(false)
  const [editTarget, setEditTarget] = useState<JobSummary | null>(null)
  const [editOpen, setEditOpen] = useState(false)
  const [deleteTarget, setDeleteTarget] = useState<JobSummary | null>(null)
  const [deleteOpen, setDeleteOpen] = useState(false)

  const visibleJobs = useMemo(
    () => (jobs ? sortJobs(filterJobs(jobs, view.filters), view.sort) : []),
    [jobs, view.filters, view.sort],
  )

  const addButton = (
    <Button onClick={() => setAdding(true)}>
      <Plus data-icon="inline-start" />
      Add job
    </Button>
  )

  const discoverButton = (
    <Button variant="outline" onClick={() => setDiscovering(true)}>
      <Radar data-icon="inline-start" />
      Discover Jobs
    </Button>
  )

  const requestEdit = (job: JobSummary) => {
    setEditTarget(job)
    setEditOpen(true)
  }

  const requestDelete = (job: JobSummary) => {
    deleteJob.reset() // clear any error left by a previous attempt
    setDeleteTarget(job)
    setDeleteOpen(true)
  }

  const confirmDelete = () => {
    if (!deleteTarget) return
    deleteJob.mutate(deleteTarget.id, { onSuccess: () => setDeleteOpen(false) })
  }

  let content
  if (isPending) {
    content = (
      <Card className="p-4">
        <LoadingState label="Loading jobs" rows={6} />
      </Card>
    )
  } else if (isError) {
    content = (
      <ErrorState title="Couldn’t load jobs" error={error} onRetry={() => void refetch()} />
    )
  } else if (jobs.length === 0) {
    content = (
      <EmptyState
        icon={Briefcase}
        title="No jobs saved yet"
        description="Paste a job description to save your first job. Once it’s saved you can run an AI match against your profile."
        action={addButton}
      />
    )
  } else {
    content = (
      <>
        <JobsToolbar
          filters={view.filters}
          sort={view.sort}
          onSearchChange={view.setSearch}
          onStatusChange={view.setStatus}
          onRecommendationChange={view.setRecommendation}
          onNeedsReviewChange={view.setNeedsReview}
          needsReviewCount={jobs.filter(needsReview).length}
          onSortChange={view.setSort}
          onClear={view.clearFilters}
        />
        <p className="text-sm text-muted-foreground" aria-live="polite">
          Showing {visibleJobs.length} of {jobs.length} {jobs.length === 1 ? 'job' : 'jobs'}
        </p>
        {visibleJobs.length === 0 ? (
          <EmptyState
            icon={SearchX}
            title="No jobs match your filters"
            description="Try a different search or clear the filters."
            action={
              hasActiveFilters(view.filters) ? (
                <Button variant="outline" onClick={view.clearFilters}>
                  Clear filters
                </Button>
              ) : undefined
            }
          />
        ) : (
          <JobsTable
            jobs={visibleJobs}
            sort={view.sort}
            onSortChange={view.setSort}
            onEdit={requestEdit}
            onDelete={requestDelete}
          />
        )}
      </>
    )
  }

  return (
    <>
      <PageHeader
        title="Jobs"
        description="Search, filter, and manage the jobs you’ve saved."
        actions={
          <>
            {discoverButton}
            {jobs && jobs.length > 0 ? addButton : null}
          </>
        }
      />
      {content}

      <DiscoverJobsDialog open={discovering} onOpenChange={setDiscovering} />
      <JobFormDialog open={adding} onOpenChange={setAdding} />
      <JobFormDialog open={editOpen} onOpenChange={setEditOpen} job={editTarget} />
      <ConfirmDialog
        open={deleteOpen}
        onOpenChange={setDeleteOpen}
        title="Delete this job?"
        description={
          deleteTarget && (
            <>
              <strong className="text-foreground">{deleteTarget.title}</strong> at{' '}
              {deleteTarget.company} and its match history will be permanently deleted. This can’t be
              undone.
            </>
          )
        }
        confirmLabel="Delete job"
        onConfirm={confirmDelete}
        pending={deleteJob.isPending}
        error={deleteJob.error?.message}
      />
    </>
  )
}
