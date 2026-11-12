import { Radar } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { TONE_CLASSES } from '@/lib/domain'
import { cn } from '@/lib/utils'

/** Marks a job that was found by automated discovery rather than added by hand. */
export function DiscoveredBadge({ className }: { className?: string }) {
  return (
    <Badge
      variant="outline"
      className={cn('shrink-0', TONE_CLASSES.info, className)}
      title="Found by automated job discovery"
    >
      <Radar aria-hidden />
      Discovered
      <span className="sr-only"> by automated discovery</span>
    </Badge>
  )
}
