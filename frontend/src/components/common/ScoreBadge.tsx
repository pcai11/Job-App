import { CircleAlert, CircleCheck, CircleHelp, CircleMinus } from 'lucide-react'
import type { LucideIcon } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import type { RecommendationCategory } from '@/api/types'
import { RECOMMENDATION_META, TONE_CLASSES } from '@/lib/domain'
import { formatScore } from '@/lib/format'
import { cn } from '@/lib/utils'

// Icon + label + colour: the category is never conveyed by colour alone.
const ICONS: Record<RecommendationCategory, LucideIcon> = {
  STRONG_MATCH: CircleCheck,
  MATCH: CircleCheck,
  MAYBE: CircleHelp,
  POOR_MATCH: CircleMinus,
}

interface ScoreBadgeProps {
  score?: number | null
  recommendation?: RecommendationCategory | null
  className?: string
}

/** Match score and recommendation, or a muted "Not scored" when there is none. */
export function ScoreBadge({ score, recommendation, className }: ScoreBadgeProps) {
  if (score == null || !recommendation) {
    return (
      <Badge variant="outline" className={cn(TONE_CLASSES.neutral, className)}>
        <CircleAlert aria-hidden />
        Not scored
      </Badge>
    )
  }
  const { label, tone } = RECOMMENDATION_META[recommendation]
  const Icon = ICONS[recommendation]
  return (
    <Badge variant="outline" className={cn(TONE_CLASSES[tone], className)}>
      <Icon aria-hidden />
      <span className="font-semibold">{formatScore(score)}</span>
      <span className="sr-only">out of 10,</span>
      <span>{label}</span>
    </Badge>
  )
}
