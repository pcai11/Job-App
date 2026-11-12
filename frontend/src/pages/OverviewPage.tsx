import { Briefcase, CircleCheck, Gauge, Send } from 'lucide-react'
import { Link } from 'react-router-dom'
import { useOverview } from '@/api/queries'
import type { OverviewJob } from '@/api/types'
import { BarList } from '@/components/common/BarList'
import { EmptyState } from '@/components/common/EmptyState'
import { ErrorState } from '@/components/common/ErrorState'
import { LoadingState } from '@/components/common/LoadingState'
import { PageHeader } from '@/components/common/PageHeader'
import { ScoreBadge } from '@/components/common/ScoreBadge'
import { StatCard, StatCardSkeleton } from '@/components/common/StatCard'
import { StatusBadge } from '@/components/common/StatusBadge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import {
  ACTIVE_APPLICATION_STATUSES,
  RECOMMENDATION_META,
  RECOMMENDATION_ORDER,
  STATUS_META,
  STATUS_ORDER,
} from '@/lib/domain'
import { formatCount, formatScore } from '@/lib/format'

function JobRows({ jobs, showStatus }: { jobs: OverviewJob[]; showStatus?: boolean }) {
  return (
    <ul className="divide-y">
      {jobs.map((job) => (
        <li key={job.id} className="space-y-2 py-3 first:pt-0 last:pb-0">
          <div className="min-w-0">
            <Link
              to={`/jobs/${job.id}`}
              className="block truncate text-sm font-medium hover:underline"
              title={job.title}
            >
              {job.title}
            </Link>
            <p className="truncate text-xs text-muted-foreground">{job.company}</p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {showStatus && <StatusBadge status={job.status} />}
            <ScoreBadge score={job.latest_score} recommendation={job.latest_recommendation} />
          </div>
        </li>
      ))}
    </ul>
  )
}

function OverviewSkeleton() {
  return (
    <div className="space-y-6" role="status" aria-live="polite">
      <span className="sr-only">Loading overview…</span>
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        {Array.from({ length: 4 }, (_, index) => (
          <StatCardSkeleton key={index} />
        ))}
      </div>
      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardContent>
            <LoadingState rows={5} label="Loading pipeline" />
          </CardContent>
        </Card>
        <Card>
          <CardContent>
            <LoadingState rows={5} label="Loading recommendations" />
          </CardContent>
        </Card>
      </div>
    </div>
  )
}

export default function OverviewPage() {
  const { data, isPending, isError, error, refetch } = useOverview()

  const header = (
    <PageHeader title="Overview" description="Your saved jobs and match results at a glance." />
  )

  if (isPending) {
    return (
      <>
        {header}
        <OverviewSkeleton />
      </>
    )
  }

  if (isError) {
    return (
      <>
        {header}
        <ErrorState title="Couldn’t load the overview" error={error} onRetry={() => void refetch()} />
      </>
    )
  }

  if (data.total_jobs === 0) {
    return (
      <>
        {header}
        <EmptyState
          icon={Briefcase}
          title="No jobs saved yet"
          description={
            <>
              Add a job with the CLI, for example{' '}
              <code className="rounded bg-muted px-1.5 py-0.5 text-xs">
                python -m src.main add-job --company … --title … --description …
              </code>
              . You can also add jobs from the Jobs page.
            </>
          }
        />
      </>
    )
  }

  const activeApplications = ACTIVE_APPLICATION_STATUSES.reduce(
    (sum, status) => sum + (data.status_counts[status] ?? 0),
    0,
  )
  const scoredShare = Math.round((data.scored_jobs / data.total_jobs) * 100)

  return (
    <>
      {header}

      <section aria-label="Key figures" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <StatCard label="Total jobs" value={formatCount(data.total_jobs)} icon={Briefcase} hint="Saved in your database" />
        <StatCard
          label="Scored"
          value={formatCount(data.scored_jobs)}
          icon={CircleCheck}
          hint={`${scoredShare}% of saved jobs have a match score`}
        />
        <StatCard
          label="Average match score"
          value={
            data.average_score == null ? (
              '—'
            ) : (
              <>
                {formatScore(data.average_score)}
                <span className="text-base font-normal text-muted-foreground"> / 10</span>
              </>
            )
          }
          icon={Gauge}
          hint={data.average_score == null ? 'No jobs scored yet' : 'Latest score per scored job'}
        />
        <StatCard
          label="Active applications"
          value={formatCount(activeApplications)}
          icon={Send}
          hint="Applied, online assessment, or interview"
        />
      </section>

      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Pipeline by status</CardTitle>
            <CardDescription>Number of jobs at each application stage.</CardDescription>
          </CardHeader>
          <CardContent>
            <BarList
              label="Jobs by application status"
              items={STATUS_ORDER.map((status) => ({
                key: status,
                label: STATUS_META[status].label,
                value: data.status_counts[status] ?? 0,
              }))}
            />
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Match recommendations</CardTitle>
            <CardDescription>
              Based on each job’s most recent AI match. AI scores need human review.
            </CardDescription>
          </CardHeader>
          <CardContent>
            {data.scored_jobs === 0 ? (
              <EmptyState
                className="py-8"
                title="Nothing scored yet"
                description={
                  <>
                    Score a job with{' '}
                    <code className="rounded bg-muted px-1.5 py-0.5 text-xs">python -m src.main score &lt;id&gt;</code>
                    . Running matches from this dashboard is coming with the job detail page.
                  </>
                }
              />
            ) : (
              <BarList
                label="Jobs by match recommendation"
                items={RECOMMENDATION_ORDER.map((category) => ({
                  key: category,
                  label: RECOMMENDATION_META[category].label,
                  value: data.recommendation_counts[category] ?? 0,
                }))}
              />
            )}
          </CardContent>
        </Card>
      </div>

      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Top matches</CardTitle>
            <CardDescription>Highest-scoring jobs.</CardDescription>
          </CardHeader>
          <CardContent>
            {data.top_matches.length === 0 ? (
              <p className="text-sm text-muted-foreground">No scored jobs yet.</p>
            ) : (
              <JobRows jobs={data.top_matches} showStatus />
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Recently added</CardTitle>
            <CardDescription>Newest saved jobs.</CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <JobRows jobs={data.recent_jobs} showStatus />
            <Button variant="outline" size="sm" asChild>
              <Link to="/jobs">View all jobs</Link>
            </Button>
          </CardContent>
        </Card>
      </div>
    </>
  )
}
