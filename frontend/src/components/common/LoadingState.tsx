import { Skeleton } from '@/components/ui/skeleton'
import { cn } from '@/lib/utils'

interface LoadingStateProps {
  /** Accessible description of what is loading. */
  label?: string
  rows?: number
  className?: string
}

/** Placeholder rows shown while a query is loading. */
export function LoadingState({ label = 'Loading', rows = 4, className }: LoadingStateProps) {
  return (
    <div role="status" aria-live="polite" className={cn('space-y-3', className)}>
      <span className="sr-only">{label}…</span>
      {Array.from({ length: rows }, (_, index) => (
        <Skeleton key={index} className="h-9 w-full" />
      ))}
    </div>
  )
}
