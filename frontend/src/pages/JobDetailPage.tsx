import {
  ArrowLeft,
  Compass,
  ExternalLink,
  LoaderCircle,
  Pencil,
  Play,
  RefreshCw,
  ScanSearch,
  Trash2,
} from 'lucide-react'
import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { ApiError } from '@/api/client'
import {
  useDeleteJob,
  useHealth,
  useJob,
  useJobMatches,
  queryKeys,
  useInspectApplication,
  useOpenApplication,
  useRunMatch,
  useUpdateStatus,
} from '@/api/queries'
import type { ApplicationInspection, JobDetail as JobDetailData } from '@/api/types'
import { ConfirmDialog } from '@/components/common/ConfirmDialog'
import { EmptyState } from '@/components/common/EmptyState'
import { ErrorState } from '@/components/common/ErrorState'
import { LoadingState } from '@/components/common/LoadingState'
import { PageHeader } from '@/components/common/PageHeader'
import { ApplicationAnswersCard } from '@/components/jobs/ApplicationAnswersCard'
import { ApplicationInspectionCard } from '@/components/jobs/ApplicationInspectionCard'
import { AutofillCard } from '@/components/jobs/AutofillCard'
import { FinalReviewCard } from '@/components/jobs/FinalReviewCard'
import { MarkAppliedCard } from '@/components/jobs/MarkAppliedCard'
import { ReadinessCard } from '@/components/jobs/ReadinessCard'
import { UploadCard } from '@/components/jobs/UploadCard'
import { WorkflowCard } from '@/components/jobs/WorkflowCard'
import { JobFormDialog } from '@/components/jobs/JobFormDialog'
import { MatchAnalysis } from '@/components/jobs/MatchAnalysis'
import { MatchHistory } from '@/components/jobs/MatchHistory'
import { StatusSelect } from '@/components/jobs/StatusSelect'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { formatCalendarDate, formatDateTime, safeHttpUrl } from '@/lib/format'
import { hasApplied } from '@/lib/jobs'

function BackLink() {
  return (
    <Button variant="ghost" size="sm" asChild className="-ml-2 self-start">
      <Link to="/jobs">
        <ArrowLeft data-icon="inline-start" />
        All jobs
      </Link>
    </Button>
  )
}

function JobNotFound() {
  return (
    <EmptyState
      icon={Compass}
      title="Job not found"
      description="This job doesn’t exist. It may have been deleted."
      action={
        <Button asChild>
          <Link to="/jobs">Back to jobs</Link>
        </Button>
      }
    />
  )
}

function DetailRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-3 gap-2 text-sm">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="col-span-2 min-w-0 break-words">{children}</dd>
    </div>
  )
}

function JobDetails({ job }: { job: JobDetailData }) {
  const link = safeHttpUrl(job.url)
  return (
    <Card>
      <CardHeader>
        <CardTitle>Details</CardTitle>
      </CardHeader>
      <CardContent>
        <dl className="space-y-3">
          <DetailRow label="Company">{job.company}</DetailRow>
          {job.location && <DetailRow label="Location">{job.location}</DetailRow>}
          {job.salary_text && <DetailRow label="Salary">{job.salary_text}</DetailRow>}
          {job.url && (
            <DetailRow label="Posting">
              {link ? (
                <a
                  href={link}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex max-w-full items-center gap-1 text-primary hover:underline"
                >
                  <span className="truncate">{job.url}</span>
                  <ExternalLink className="size-3.5 shrink-0" aria-hidden />
                  <span className="sr-only">(opens in a new tab)</span>
                </a>
              ) : (
                job.url
              )}
            </DetailRow>
          )}
          {job.application_date && (
            <DetailRow label="Applied on">{formatCalendarDate(job.application_date)}</DetailRow>
          )}
          <DetailRow label="Added">{formatDateTime(job.created_at)}</DetailRow>
          <DetailRow label="Updated">{formatDateTime(job.updated_at)}</DetailRow>
          {job.notes && (
            <DetailRow label="Notes">
              <span className="whitespace-pre-wrap">{job.notes}</span>
            </DetailRow>
          )}
        </dl>
      </CardContent>
    </Card>
  )
}

function JobDetail({ id }: { id: number }) {
  const navigate = useNavigate()
  const jobQuery = useJob(id)
  const matchesQuery = useJobMatches(id)
  const health = useHealth()
  const updateStatus = useUpdateStatus()
  const runMatch = useRunMatch()
  const openApplication = useOpenApplication()
  const inspectApplication = useInspectApplication()
  const deleteJob = useDeleteJob()

  const queryClient = useQueryClient()

  const [editOpen, setEditOpen] = useState(false)
  const [deleteOpen, setDeleteOpen] = useState(false)
  const [markAppliedOpen, setMarkAppliedOpen] = useState(false)
  const [selectedIndex, setSelectedIndex] = useState(0)
  // The latest reading of the application page: from the Inspect button, or from moving to the next step.
  const [inspection, setInspection] = useState<ApplicationInspection | undefined>()

  // After a delete, drop this job's cached queries only once the page has
  // unmounted; removing them while mounted would make them refetch and 404.
  const deletedRef = useRef(false)
  useEffect(
    () => () => {
      if (!deletedRef.current) return
      queryClient.removeQueries({ queryKey: queryKeys.job(id) })
      queryClient.removeQueries({ queryKey: queryKeys.matches(id) })
      queryClient.removeQueries({ queryKey: queryKeys.answers(id) })
    },
    [queryClient, id],
  )

  if (jobQuery.isPending) {
    return (
      <>
        <BackLink />
        <LoadingState label="Loading job" rows={6} />
      </>
    )
  }

  if (jobQuery.isError) {
    const notFound = jobQuery.error instanceof ApiError && jobQuery.error.status === 404
    return (
      <>
        <BackLink />
        {notFound ? (
          <JobNotFound />
        ) : (
          <ErrorState
            title="Couldn’t load this job"
            error={jobQuery.error}
            onRetry={() => void jobQuery.refetch()}
          />
        )}
      </>
    )
  }

  const job = jobQuery.data
  // Prefer the chosen history entry; fall back to the match embedded in the job.
  const match = matchesQuery.data?.[selectedIndex] ?? job.latest_match ?? null
  const hasMatch = match !== null
  // The server re-checks the address; this only avoids a pointless click.
  const canOpenApplication = safeHttpUrl(job.url) !== null
  const noApplicationUrlReason = job.url?.trim()
    ? 'This job’s URL isn’t a web address that can be opened. Edit the job to fix it.'
    : 'This job has no application URL. Edit the job to add one.'

  const handleInspect = () => {
    setInspection(undefined)
    inspectApplication.mutate(id, { onSuccess: setInspection })
  }

  const handleRunMatch = () =>
    runMatch.mutate(id, { onSuccess: () => setSelectedIndex(0) })

  const handleDelete = () =>
    deleteJob.mutate(id, {
      onSuccess: () => {
        deletedRef.current = true
        navigate('/jobs', { replace: true })
      },
    })

  return (
    <>
      <BackLink />
      <PageHeader
        title={job.title}
        description={[job.company, job.location].filter(Boolean).join(' · ')}
        actions={
          <>
            <StatusSelect
              value={job.status}
              onChange={(status) =>
                // Choosing "Applied" is the same claim as Mark as Applied, so it asks for the same confirmation.
                status === 'APPLIED' && !hasApplied(job)
                  ? setMarkAppliedOpen(true)
                  : updateStatus.mutate({ id, update: { status } })
              }
              disabled={updateStatus.isPending}
              className="w-full sm:w-48"
            />
            <Button onClick={handleRunMatch} disabled={runMatch.isPending}>
              {runMatch.isPending ? (
                <LoaderCircle className="animate-spin" data-icon="inline-start" />
              ) : hasMatch ? (
                <RefreshCw data-icon="inline-start" />
              ) : (
                <Play data-icon="inline-start" />
              )}
              {runMatch.isPending ? 'Running match…' : hasMatch ? 'Re-run match' : 'Run match'}
            </Button>
            <Button
              variant="outline"
              onClick={() => openApplication.mutate(id)}
              disabled={!canOpenApplication || openApplication.isPending}
              title={canOpenApplication ? undefined : noApplicationUrlReason}
            >
              {openApplication.isPending ? (
                <LoaderCircle className="animate-spin" data-icon="inline-start" />
              ) : (
                <ExternalLink data-icon="inline-start" />
              )}
              {openApplication.isPending ? 'Opening…' : 'Open Application'}
            </Button>
            <Button
              variant="outline"
              onClick={handleInspect}
              disabled={!canOpenApplication || inspectApplication.isPending}
              title={
                canOpenApplication
                  ? 'Read the application form’s fields and questions (read-only)'
                  : noApplicationUrlReason
              }
            >
              {inspectApplication.isPending ? (
                <LoaderCircle className="animate-spin" data-icon="inline-start" />
              ) : (
                <ScanSearch data-icon="inline-start" />
              )}
              {inspectApplication.isPending ? 'Inspecting…' : 'Inspect Application'}
            </Button>
            <Button variant="outline" onClick={() => setEditOpen(true)}>
              <Pencil data-icon="inline-start" />
              Edit
            </Button>
            <Button
              variant="outline"
              className="text-destructive hover:text-destructive"
              onClick={() => {
                deleteJob.reset()
                setDeleteOpen(true)
              }}
            >
              <Trash2 data-icon="inline-start" />
              Delete
            </Button>
          </>
        }
      />

      {updateStatus.isError && (
        <Alert variant="destructive">
          <AlertTitle>Couldn’t update the status</AlertTitle>
          <AlertDescription>{updateStatus.error.message}</AlertDescription>
        </Alert>
      )}
      {runMatch.isError && (
        <Alert variant="destructive">
          <AlertTitle>The match didn’t run</AlertTitle>
          <AlertDescription>{runMatch.error.message}</AlertDescription>
        </Alert>
      )}
      {runMatch.isPending && (
        <p role="status" className="text-sm text-muted-foreground">
          Asking the AI to compare this posting with your profile. This can take several seconds.
        </p>
      )}
      {!canOpenApplication && (
        <p className="text-sm text-muted-foreground">{noApplicationUrlReason}</p>
      )}
      {openApplication.isError && (
        <Alert variant="destructive">
          <AlertTitle>Couldn’t open the application</AlertTitle>
          <AlertDescription>{openApplication.error.message}</AlertDescription>
        </Alert>
      )}
      {openApplication.isSuccess && openApplication.data.warning && (
        <Alert>
          <AlertTitle>The browser opened, but the page didn’t load</AlertTitle>
          <AlertDescription>{openApplication.data.warning}</AlertDescription>
        </Alert>
      )}
      {openApplication.isSuccess && !openApplication.data.warning && (
        <p role="status" className="text-sm text-muted-foreground">
          Opened in the job-agent browser window. If you can’t see it, look for the Chromium window
          behind your other windows.
        </p>
      )}
      {health.data && !health.data.openai_configured && !hasMatch && (
        <p className="text-sm text-muted-foreground">
          The server has no OpenAI API key (<code>OPENAI_API_KEY</code>), so matching will fail
          until one is set.
        </p>
      )}

      <div className="grid gap-6 lg:grid-cols-3 lg:grid-rows-[auto_1fr]">
        <div className="lg:col-start-3 lg:row-start-1">
          <JobDetails job={job} />
        </div>

        <div className="space-y-6 lg:col-span-2 lg:col-start-1 lg:row-span-2 lg:row-start-1">
          <WorkflowCard
            jobId={id}
            enabled={canOpenApplication}
            inspecting={inspectApplication.isPending}
            onInspect={handleInspect}
            onAdvanced={(next) => setInspection(next ?? undefined)}
          />
          {(inspection || !inspectApplication.isIdle) && (
            <ApplicationInspectionCard
              isPending={inspectApplication.isPending}
              error={inspectApplication.error}
              data={inspection}
            />
          )}
          <ApplicationAnswersCard jobId={id} inspection={inspection} />
          <AutofillCard jobId={id} inspection={inspection} />
          <UploadCard jobId={id} inspection={inspection} />
          <ReadinessCard
            jobId={id}
            enabled={canOpenApplication}
            inspection={inspection}
            inspecting={inspectApplication.isPending}
            onInspect={handleInspect}
          />
          <FinalReviewCard
            jobId={id}
            company={job.company}
            title={job.title}
            url={job.url ?? null}
            enabled={canOpenApplication}
            inspecting={inspectApplication.isPending}
            opening={openApplication.isPending}
            onInspect={handleInspect}
            onOpen={() => openApplication.mutate(id)}
          />
          <MarkAppliedCard jobId={id} job={job} open={markAppliedOpen} onOpenChange={setMarkAppliedOpen} />
          {match ? (
            <MatchAnalysis match={match} />
          ) : (
            <Card>
              <CardHeader>
                <CardTitle>AI match analysis</CardTitle>
                <CardDescription>
                  Compares this posting with your profile and preferences.
                </CardDescription>
              </CardHeader>
              <CardContent>
                <EmptyState
                  className="py-8"
                  title="This job hasn’t been scored yet"
                  description="Run a match to see the score, qualification analysis, and skills comparison."
                />
              </CardContent>
            </Card>
          )}

          <Card>
            <CardHeader>
              <CardTitle>Job description</CardTitle>
            </CardHeader>
            <CardContent>
              <p className="text-sm leading-relaxed break-words whitespace-pre-wrap">
                {job.description}
              </p>
            </CardContent>
          </Card>
        </div>

        <div className="lg:col-start-3 lg:row-start-2">
          <MatchHistory
            matches={matchesQuery.data}
            isPending={matchesQuery.isPending}
            error={matchesQuery.error}
            onRetry={() => void matchesQuery.refetch()}
            selectedIndex={selectedIndex}
            onSelect={setSelectedIndex}
          />
        </div>
      </div>

      <JobFormDialog open={editOpen} onOpenChange={setEditOpen} job={job} />
      <ConfirmDialog
        open={deleteOpen}
        onOpenChange={setDeleteOpen}
        title="Delete this job?"
        description={
          <>
            <strong className="text-foreground">{job.title}</strong> at {job.company} and its match
            history will be permanently deleted. This can’t be undone.
          </>
        }
        confirmLabel="Delete job"
        onConfirm={handleDelete}
        pending={deleteJob.isPending}
        error={deleteJob.error?.message}
      />
    </>
  )
}

export default function JobDetailPage() {
  const { id: param } = useParams()
  const id = param && /^\d+$/.test(param) ? Number(param) : null

  if (id === null) {
    return (
      <>
        <BackLink />
        <JobNotFound />
      </>
    )
  }
  // Keyed by id so selection and mutation state reset when navigating between jobs.
  return <JobDetail key={id} id={id} />
}
