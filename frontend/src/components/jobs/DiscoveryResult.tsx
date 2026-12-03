import { CircleCheck, FlaskConical } from 'lucide-react'
import { Link } from 'react-router-dom'
import type { DiscoveryRunResponse } from '@/api/types'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { REVIEW_FLAG_LABELS, TONE_CLASSES } from '@/lib/domain'
import { sourceLabel } from '@/lib/discovery'
import { postingCount, statusMeta } from '@/lib/discoveryHealth'
import { formatCount, formatDateTime } from '@/lib/format'
import { cn } from '@/lib/utils'

const MAX_JOBS_SHOWN = 15

/** Sources in their usual order (an unknown source goes last). */
const sourceRank = (source: string) => {
  const index = ['greenhouse', 'lever', 'ashby'].indexOf(source)
  return index === -1 ? 99 : index
}

function Stat({ label, value }: { label: string; value: number }) {
  return (
    <div className="rounded-lg border px-3 py-2">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="text-lg font-semibold tabular-nums">{formatCount(value)}</dd>
    </div>
  )
}

function Messages({
  title,
  items,
  variant,
}: {
  title: string
  items: string[]
  variant: 'default' | 'destructive'
}) {
  if (items.length === 0) return null
  return (
    <Alert variant={variant}>
      <AlertTitle>
        {title} ({items.length})
      </AlertTitle>
      <AlertDescription>
        <ul className="mt-1 list-disc space-y-1 pl-4 break-words">
          {items.map((item, index) => (
            <li key={`${index}-${item}`}>{item}</li>
          ))}
        </ul>
      </AlertDescription>
    </Alert>
  )
}

interface DiscoveryResultProps {
  result: DiscoveryRunResponse
  /** Called when the user follows a link to a saved job (so the dialog can close). */
  onNavigate: () => void
}

/** The outcome of a run. Every counter the API returns is shown. */
export function DiscoveryResult({ result, onNavigate }: DiscoveryResultProps) {
  const saved = !result.dry_run
  const reasons = Object.entries(result.prefilter_reasons)
  const failedBoards = (result.per_board ?? []).filter((board) => board.status !== 'success')
  const runStatus = statusMeta(result.status)
  const perSource = Object.entries(result.per_source ?? {}).sort(([a], [b]) => sourceRank(a) - sourceRank(b))
  const shown = result.added.slice(0, MAX_JOBS_SHOWN)

  return (
    <div className="space-y-4">
      {saved ? (
        <Alert className={cn(TONE_CLASSES.success)}>
          <CircleCheck aria-hidden />
          <AlertTitle>
            {result.jobs_added === 0
              ? 'Run complete: no new jobs were saved'
              : `Run complete: ${formatCount(result.jobs_added)} ${result.jobs_added === 1 ? 'job' : 'jobs'} saved`}
          </AlertTitle>
          <AlertDescription className="text-current/80">
            New jobs are in your list with the status Discovered.
          </AlertDescription>
        </Alert>
      ) : (
        <Alert className={cn(TONE_CLASSES.info)}>
          <FlaskConical aria-hidden />
          <AlertTitle>Dry run complete: nothing was saved</AlertTitle>
          <AlertDescription className="text-current/80">
            This is a preview. Run again with the dry run switched off to save these jobs.
          </AlertDescription>
        </Alert>
      )}

      {runStatus && (
        <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm" data-testid="run-summary">
          <Badge variant="outline" className={TONE_CLASSES[runStatus.tone]}>
            Run: {runStatus.label}
          </Badge>
          <span>{result.dry_run ? 'Dry run (nothing saved or recorded)' : 'Real run'}</span>
          {result.started_at && (
            <span className="text-xs text-muted-foreground">
              Started {formatDateTime(result.started_at)}
              {result.finished_at ? `, finished ${formatDateTime(result.finished_at)}` : ''}
            </span>
          )}
        </p>
      )}

      <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3">
        <Stat label="Boards attempted" value={result.boards_attempted} />
        <Stat label="Boards succeeded" value={result.boards_succeeded} />
        <Stat label="Jobs listed" value={result.jobs_listed} />
        <Stat label="Pre-filtered out" value={result.prefiltered_out} />
        <Stat label="Duplicates skipped" value={result.duplicates_skipped} />
        <Stat label="Details fetched" value={result.details_fetched} />
        <Stat label="Detail failures" value={result.detail_failures} />
        <Stat label="Filtered after details" value={result.filtered_after_details} />
        <Stat label="Filtered by salary" value={result.salary_filtered} />
        <Stat label={saved ? 'Jobs added' : 'Jobs that would be added'} value={result.jobs_added} />
        {result.malformed_listings > 0 && (
          <Stat label="Malformed listings" value={result.malformed_listings} />
        )}
        {result.skipped_no_description > 0 && (
          <Stat label="Skipped (no description)" value={result.skipped_no_description} />
        )}
      </dl>

      {(perSource.length > 1 || perSource.some(([, part]) => (part.status ?? 'success') !== 'success')) && (
        <section aria-label="By source">
          <h3 className="mb-2 text-sm font-medium">By source</h3>
          <div className="overflow-x-auto rounded-lg border">
            <table className="w-full text-left text-sm">
              <thead className="text-xs text-muted-foreground">
                <tr>
                  <th className="px-3 py-1.5 font-medium">Source</th>
                  <th className="px-3 py-1.5 font-medium">Status</th>
                  <th className="px-3 py-1.5 font-medium">Retrieved</th>
                  <th className="px-3 py-1.5 font-medium">Valid</th>
                  <th className="px-3 py-1.5 font-medium">Malformed</th>
                  <th className="px-3 py-1.5 font-medium">Filtered out</th>
                  <th className="px-3 py-1.5 font-medium">Duplicates</th>
                  <th className="px-3 py-1.5 font-medium">{saved ? 'Added' : 'Would add'}</th>
                </tr>
              </thead>
              <tbody className="divide-y tabular-nums">
                {perSource.map(([name, part]) => {
                  const status = statusMeta(part.configured === false ? 'skipped' : part.status)
                  return (
                    <tr key={name} data-testid="source-row">
                      <th scope="row" className="px-3 py-1.5 font-medium">
                        {sourceLabel(name)}
                      </th>
                      <td className="px-3 py-1.5">
                        <Badge variant="outline" className={TONE_CLASSES[status?.tone ?? 'neutral']}>
                          {part.configured === false ? 'Not configured' : status?.label}
                        </Badge>
                      </td>
                      {part.configured === false ? (
                        <td className="px-3 py-1.5 text-muted-foreground" colSpan={6}>
                          Nothing listed in config/discovery.json
                        </td>
                      ) : (
                        <>
                          <td className="px-3 py-1.5">{formatCount(part.retrieved ?? part.jobs_listed)}</td>
                          <td className="px-3 py-1.5">{formatCount(part.valid ?? part.jobs_listed)}</td>
                          <td className="px-3 py-1.5">{formatCount(part.malformed ?? 0)}</td>
                          <td className="px-3 py-1.5">{formatCount(part.filtered_out)}</td>
                          <td className="px-3 py-1.5">{formatCount(part.duplicates_skipped)}</td>
                          <td className="px-3 py-1.5">{formatCount(part.jobs_added)}</td>
                        </>
                      )}
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {failedBoards.length > 0 && (
        <Alert variant="destructive" data-testid="board-problems">
          <AlertTitle>Boards that did not complete ({failedBoards.length})</AlertTitle>
          <AlertDescription>
            <ul className="mt-1 list-disc space-y-1 pl-4 break-words">
              {failedBoards.map((board) => (
                <li key={`${board.source}/${board.board}`}>
                  {sourceLabel(board.source)} / {board.board}: {statusMeta(board.status)?.label}
                  {board.error_summary ? ` – ${board.error_summary}` : ''} ({postingCount(board.status === 'failed' ? null : board.retrieved)})
                </li>
              ))}
            </ul>
          </AlertDescription>
        </Alert>
      )}

      {reasons.length > 0 && (
        <p className="text-xs text-muted-foreground">
          Pre-filtered because:{' '}
          {reasons
            .sort(([a], [b]) => a.localeCompare(b))
            .map(([reason, count]) => `${reason.replace(/_/g, ' ')} ${count}`)
            .join(', ')}
        </p>
      )}

      {shown.length > 0 && (
        <section aria-label={saved ? 'Added jobs' : 'Jobs that would be added'}>
          <h3 className="mb-2 text-sm font-medium">
            {saved ? 'Added for review' : 'Would be added'}
          </h3>
          <ul className="divide-y rounded-lg border">
            {shown.map((job, index) => (
              <li
                key={`${job.job_id ?? 'preview'}-${index}`}
                className="flex flex-wrap items-center justify-between gap-2 px-3 py-2"
              >
                <div className="min-w-0">
                  {saved && job.job_id !== null ? (
                    <Link
                      to={`/jobs/${job.job_id}`}
                      onClick={onNavigate}
                      className="block truncate text-sm font-medium hover:underline"
                      title={job.title}
                    >
                      {job.title}
                    </Link>
                  ) : (
                    <p className="truncate text-sm font-medium" title={job.title}>
                      {job.title}
                    </p>
                  )}
                  <p className="truncate text-xs text-muted-foreground">
                    {job.company}
                    {job.source ? ` · ${sourceLabel(job.source)}` : ''}
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  {job.review_flags.map((flag) => (
                    <Badge key={flag} variant="outline" className={TONE_CLASSES.warning}>
                      {REVIEW_FLAG_LABELS[flag]}
                    </Badge>
                  ))}
                </div>
              </li>
            ))}
          </ul>
          {result.added.length > shown.length && (
            <p className="mt-2 text-xs text-muted-foreground">
              …and {result.added.length - shown.length} more
              {saved ? ' (see the Jobs list)' : ''}.
            </p>
          )}
        </section>
      )}

      <Messages title="Errors" items={result.errors} variant="destructive" />
      <Messages title="Warnings" items={result.warnings} variant="default" />
      <p className="text-xs text-muted-foreground">
        Listings aren’t verified as currently open; check each posting before applying.
      </p>
    </div>
  )
}
