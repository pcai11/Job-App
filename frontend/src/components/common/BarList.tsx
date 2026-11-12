import { formatCount } from '@/lib/format'

export interface BarListItem {
  key: string
  label: string
  value: number
}

interface BarListProps {
  items: BarListItem[]
  /** Describes the list for screen readers. */
  label: string
}

/**
 * Horizontal bars for one series: every row is directly labelled with its count,
 * so no legend or colour key is needed. One hue, thin marks, rounded data ends.
 */
export function BarList({ items, label }: BarListProps) {
  const max = Math.max(...items.map((item) => item.value), 0)
  const total = items.reduce((sum, item) => sum + item.value, 0)
  return (
    <ul aria-label={label} className="space-y-3">
      {items.map((item) => {
        const width = max > 0 && item.value > 0 ? Math.max((item.value / max) * 100, 2) : 0
        const share = total > 0 ? Math.round((item.value / total) * 100) : 0
        return (
          <li key={item.key} title={`${item.label}: ${formatCount(item.value)} (${share}%)`}>
            <div className="flex items-baseline justify-between gap-3 text-sm">
              <span className={item.value === 0 ? 'text-muted-foreground' : undefined}>
                {item.label}
              </span>
              <span className="tabular-nums text-muted-foreground">
                {formatCount(item.value)}
              </span>
            </div>
            <div className="mt-1.5 h-1.5 rounded-full bg-muted" aria-hidden>
              <div className="h-full rounded-full bg-info" style={{ width: `${width}%` }} />
            </div>
          </li>
        )
      })}
    </ul>
  )
}
