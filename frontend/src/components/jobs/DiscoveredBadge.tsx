import { Radar } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { TONE_CLASSES } from '@/lib/domain'
import { sourceLabel } from '@/lib/discovery'
import { cn } from '@/lib/utils'

/** Marks a job that was found by automated discovery rather than added by hand, and by which source. */
export function DiscoveredBadge({ className, source }: { className?: string; source?: string | null }) {
  const from = sourceLabel(source)
  if (source === 'builtin') {
    return (
      <Badge variant="outline" className={cn('shrink-0', TONE_CLASSES.neutral, className)} title="Imported by hand from Built In">
        Imported · {from}
      </Badge>
    )
  }
  return (
    <Badge
      variant="outline"
      className={cn('shrink-0', TONE_CLASSES.info, className)}
      title={from ? `Found by automated job discovery (${from})` : 'Found by automated job discovery'}
    >
      <Radar aria-hidden />
      Discovered
      {from && <span aria-hidden> · {from}</span>}
      <span className="sr-only"> by automated discovery{from ? ` (${from})` : ''}</span>
    </Badge>
  )
}
