import { useDiscoveryHealth } from '@/api/queries'
import type { DiscoverySourceHealth } from '@/api/types'
import { Badge } from '@/components/ui/badge'
import { TONE_CLASSES } from '@/lib/domain'
import { sourceLabel } from '@/lib/discovery'
import { postingCount, statusMeta } from '@/lib/discoveryHealth'
import { formatDateTime } from '@/lib/format'

function When({ label, value }: { label: string; value: string | null | undefined }) {
  return (
    <span>
      {label}: {value ? formatDateTime(value) : 'never'}
    </span>
  )
}

function SourceRow({ source }: { source: DiscoverySourceHealth }) {
  const status = statusMeta(source.last_status)
  const trouble = source.boards.filter((board) => board.last_status && board.last_status !== 'success')
  return (
    <li className="space-y-1 py-2 first:pt-0 last:pb-0" data-testid="source-health-row">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">{sourceLabel(source.source)}</span>
        <Badge variant="outline" className={source.configured ? TONE_CLASSES.info : TONE_CLASSES.neutral}>
          {source.configured ? `Configured (${source.boards.length})` : 'Not configured'}
        </Badge>
        {source.configured && (
          <Badge variant="outline" className={status ? TONE_CLASSES[status.tone] : TONE_CLASSES.neutral}>
            {status ? `Last run: ${status.label}` : 'Never run'}
          </Badge>
        )}
      </div>
      {source.configured && source.last_attempt_at && (
        <p className="flex flex-wrap gap-x-4 text-xs text-muted-foreground">
          <When label="Last attempt" value={source.last_attempt_at} />
          <When label="Last success" value={source.last_success_at} />
          <span>{postingCount(source.last_retrieved)}</span>
        </p>
      )}
      {source.last_error && <p className="text-xs break-words text-warning">{source.last_error}</p>}
      {trouble.map((board) => (
        <p key={board.board} className="text-xs break-words text-warning">
          {board.board}: {statusMeta(board.last_status)?.label}
          {board.last_error ? ` – ${board.last_error}` : ''}
        </p>
      ))}
    </li>
  )
}

/** Each source's configuration and last real run. A dry run is never recorded here. */
export function SourceHealth() {
  const query = useDiscoveryHealth()
  return (
    <section aria-label="Source health" className="space-y-2" data-testid="source-health">
      <h3 className="text-sm font-medium">Sources</h3>
      {query.isPending && <p className="text-xs text-muted-foreground">Checking source status…</p>}
      {query.isError && <p className="text-xs text-warning">Source status could not be loaded: {query.error.message}</p>}
      {query.data?.config_error && <p className="text-xs text-warning">{query.data.config_error}</p>}
      {query.data && (
        <ul className="divide-y rounded-lg border p-3">
          {query.data.sources.map((source) => (
            <SourceRow key={source.source} source={source} />
          ))}
        </ul>
      )}
      <p className="text-xs text-muted-foreground">
        Only real runs are recorded here; a dry run changes nothing. Providers do not say when a posting
        closes, so a posting that disappears from a list is never marked closed.
      </p>
    </section>
  )
}
