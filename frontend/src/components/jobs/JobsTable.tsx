import { ArrowDown, ArrowUp, ArrowUpDown, Pencil, Trash2 } from 'lucide-react'
import type { MouseEvent } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import type { JobSummary } from '@/api/types'
import { ScoreBadge } from '@/components/common/ScoreBadge'
import { StatusBadge } from '@/components/common/StatusBadge'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { formatDate } from '@/lib/format'
import { defaultDirection, isDiscovered, isImported } from '@/lib/jobs'
import type { JobSort, SortKey } from '@/lib/jobs'
import { cn } from '@/lib/utils'
import { DiscoveredBadge } from './DiscoveredBadge'

interface JobsTableProps {
  jobs: JobSummary[]
  sort: JobSort
  onSortChange: (sort: JobSort) => void
  onEdit: (job: JobSummary) => void
  onDelete: (job: JobSummary) => void
}

function RowActions({
  job,
  onEdit,
  onDelete,
}: Pick<JobsTableProps, 'onEdit' | 'onDelete'> & { job: JobSummary }) {
  // Row clicks navigate, so the buttons must not bubble up to the row.
  const run = (action: (job: JobSummary) => void) => (event: MouseEvent) => {
    event.stopPropagation()
    action(job)
  }
  return (
    <div className="flex items-center justify-end gap-1">
      <Button
        variant="ghost"
        size="icon-sm"
        aria-label={`Edit ${job.title} at ${job.company}`}
        onClick={run(onEdit)}
      >
        <Pencil />
      </Button>
      <Button
        variant="ghost"
        size="icon-sm"
        aria-label={`Delete ${job.title} at ${job.company}`}
        className="text-muted-foreground hover:text-destructive"
        onClick={run(onDelete)}
      >
        <Trash2 />
      </Button>
    </div>
  )
}

function SortableHead({
  label,
  sortKey,
  sort,
  onSortChange,
  className,
}: {
  label: string
  sortKey: SortKey
  sort: JobSort
  onSortChange: (sort: JobSort) => void
  className?: string
}) {
  const active = sort.key === sortKey
  const Icon = !active ? ArrowUpDown : sort.direction === 'asc' ? ArrowUp : ArrowDown
  const toggle = () =>
    onSortChange({
      key: sortKey,
      direction: active ? (sort.direction === 'asc' ? 'desc' : 'asc') : defaultDirection(sortKey),
    })
  return (
    <TableHead
      className={className}
      aria-sort={active ? (sort.direction === 'asc' ? 'ascending' : 'descending') : 'none'}
    >
      <button
        type="button"
        onClick={toggle}
        className={cn(
          '-ml-2 inline-flex items-center gap-1.5 rounded-md px-2 py-1 transition-colors hover:text-foreground',
          'outline-none focus-visible:ring-2 focus-visible:ring-ring',
          active ? 'text-foreground' : 'text-muted-foreground',
        )}
      >
        {label}
        <Icon className="size-3.5" aria-hidden />
      </button>
    </TableHead>
  )
}

/** Table on medium+ screens, stacked cards below. Rows link to the detail page. */
export function JobsTable({ jobs, sort, onSortChange, onEdit, onDelete }: JobsTableProps) {
  const navigate = useNavigate()
  const sortProps = { sort, onSortChange }

  return (
    <>
      <Card className="hidden gap-0 overflow-hidden p-0 md:block">
        <Table>
          <TableHeader>
            <TableRow>
              <SortableHead label="Company" sortKey="company" {...sortProps} />
              <SortableHead label="Title" sortKey="title" {...sortProps} />
              <SortableHead label="Status" sortKey="status" {...sortProps} />
              <SortableHead label="Match" sortKey="score" {...sortProps} />
              <SortableHead label="Added" sortKey="created" {...sortProps} />
              <TableHead className="w-24">
                <span className="sr-only">Actions</span>
              </TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {jobs.map((job) => (
              <TableRow
                key={job.id}
                onClick={() => navigate(`/jobs/${job.id}`)}
                className="cursor-pointer"
              >
                <TableCell className="max-w-40 truncate font-medium" title={job.company}>
                  {job.company}
                </TableCell>
                <TableCell className="max-w-80" title={job.title}>
                  <div className="flex items-center gap-2">
                    <Link
                      to={`/jobs/${job.id}`}
                      onClick={(event) => event.stopPropagation()}
                      className="truncate rounded-sm outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring"
                    >
                      {job.title}
                    </Link>
                    {(isDiscovered(job) || isImported(job)) && <DiscoveredBadge source={job.source} />}
                  </div>
                </TableCell>
                <TableCell>
                  <StatusBadge status={job.status} />
                </TableCell>
                <TableCell>
                  <ScoreBadge score={job.latest_score} recommendation={job.latest_recommendation} />
                </TableCell>
                <TableCell className="whitespace-nowrap text-muted-foreground">
                  {formatDate(job.created_at)}
                </TableCell>
                <TableCell>
                  <RowActions job={job} onEdit={onEdit} onDelete={onDelete} />
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </Card>

      <ul className="space-y-3 md:hidden" aria-label="Jobs">
        {jobs.map((job) => (
          <li key={job.id}>
            <Card className="gap-3 p-4">
              <div className="min-w-0">
                <Link
                  to={`/jobs/${job.id}`}
                  className="block truncate font-medium hover:underline"
                  title={job.title}
                >
                  {job.title}
                </Link>
                <p className="truncate text-sm text-muted-foreground">{job.company}</p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <StatusBadge status={job.status} />
                <ScoreBadge score={job.latest_score} recommendation={job.latest_recommendation} />
                {(isDiscovered(job) || isImported(job)) && <DiscoveredBadge source={job.source} />}
              </div>
              <div className="flex items-center justify-between">
                <span className="text-xs text-muted-foreground">Added {formatDate(job.created_at)}</span>
                <RowActions job={job} onEdit={onEdit} onDelete={onDelete} />
              </div>
            </Card>
          </li>
        ))}
      </ul>
    </>
  )
}
