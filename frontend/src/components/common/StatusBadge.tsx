import { Badge } from '@/components/ui/badge'
import type { ApplicationStatus } from '@/api/types'
import { STATUS_META, TONE_CLASSES } from '@/lib/domain'
import { cn } from '@/lib/utils'

export function StatusBadge({ status, className }: { status: ApplicationStatus; className?: string }) {
  const { label, tone } = STATUS_META[status]
  return (
    <Badge variant="outline" className={cn(TONE_CLASSES[tone], className)}>
      {label}
    </Badge>
  )
}
