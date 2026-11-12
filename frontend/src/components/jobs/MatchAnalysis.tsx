import { CircleCheck, CircleHelp, CircleMinus, CircleX } from 'lucide-react'
import type { LucideIcon } from 'lucide-react'
import type { ReactNode } from 'react'
import type { MatchResult, QualificationAssessment, QualificationKind, QualificationStatus } from '@/api/types'
import { ScoreBadge } from '@/components/common/ScoreBadge'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { QUALIFICATION_STATUS_META, TONE_CLASSES } from '@/lib/domain'
import { formatDateTime } from '@/lib/format'
import { cn } from '@/lib/utils'

const STATUS_ICONS: Record<QualificationStatus, LucideIcon> = {
  met: CircleCheck,
  partial: CircleMinus,
  missing: CircleX,
  not_stated: CircleHelp,
}

function QualificationStatusBadge({ status }: { status: QualificationStatus }) {
  const { label, tone } = QUALIFICATION_STATUS_META[status]
  const Icon = STATUS_ICONS[status]
  return (
    <Badge variant="outline" className={cn('shrink-0', TONE_CLASSES[tone])}>
      <Icon aria-hidden />
      {label}
    </Badge>
  )
}

function QualificationGroup({
  title,
  kind,
  items,
}: {
  title: string
  kind: QualificationKind
  items: QualificationAssessment[]
}) {
  const group = items.filter((item) => item.kind === kind)
  const met = group.filter((item) => item.status === 'met').length
  return (
    <section aria-label={title}>
      <div className="mb-3 flex items-baseline justify-between gap-3">
        <h3 className="text-sm font-medium">{title}</h3>
        {group.length > 0 && (
          <span className="text-xs text-muted-foreground">
            {met} of {group.length} met
          </span>
        )}
      </div>
      {group.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          {items.length === 0
            ? 'This result has no qualification breakdown.'
            : 'None identified in this posting.'}
        </p>
      ) : (
        <ul className="divide-y rounded-lg border">
          {group.map((item, index) => (
            <li key={`${item.qualification}-${index}`} className="space-y-1.5 p-3">
              <div className="flex flex-wrap items-start justify-between gap-2">
                <p className="min-w-0 flex-1 text-sm">{item.qualification}</p>
                <QualificationStatusBadge status={item.status} />
              </div>
              <p className="text-xs text-muted-foreground">
                {item.evidence ? (
                  <>
                    <span className="font-medium">Profile evidence:</span> {item.evidence}
                  </>
                ) : (
                  'No profile evidence stated.'
                )}
              </p>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

function TextList({ title, items, empty }: { title: string; items: string[]; empty?: string }) {
  if (items.length === 0 && !empty) return null
  return (
    <section aria-label={title}>
      <h3 className="mb-2 text-sm font-medium">{title}</h3>
      {items.length === 0 ? (
        <p className="text-sm text-muted-foreground">{empty}</p>
      ) : (
        <ul className="list-disc space-y-1.5 pl-5 text-sm marker:text-muted-foreground">
          {items.map((item, index) => (
            <li key={`${item}-${index}`}>{item}</li>
          ))}
        </ul>
      )}
    </section>
  )
}

function Chips({ items, tone }: { items: string[]; tone: 'success' | 'serious' }) {
  return (
    <ul className="flex flex-wrap gap-2">
      {items.map((item, index) => (
        <li key={`${item}-${index}`}>
          <Badge variant="outline" className={TONE_CLASSES[tone]}>
            {item}
          </Badge>
        </li>
      ))}
    </ul>
  )
}

function Block({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section aria-label={title}>
      <h3 className="mb-2 text-sm font-medium">{title}</h3>
      {children}
    </section>
  )
}

/**
 * Renders one stored match result using only the fields the API returns:
 * score and recommendation, explanation, per-qualification assessments (required
 * and preferred), matching skills, missing qualifications, strengths, relevant
 * experience, concerns, and profile evidence.
 */
export function MatchAnalysis({ match }: { match: MatchResult }) {
  return (
    <>
      <Card>
        <CardHeader>
          <CardTitle>AI match analysis</CardTitle>
          <CardDescription>
            Scored {formatDateTime(match.scored_at)} with {match.model}. AI output can be incomplete
            or wrong; check it against the posting and your profile.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="flex flex-wrap items-center gap-3">
            <ScoreBadge
              score={match.compatibility_score}
              recommendation={match.recommendation}
              className="px-3 py-1 text-sm"
            />
          </div>
          <p className="text-sm leading-relaxed text-muted-foreground">{match.scoring_explanation}</p>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Qualification analysis</CardTitle>
          <CardDescription>How your profile lines up with each qualification in the posting.</CardDescription>
        </CardHeader>
        <CardContent className="space-y-6">
          <QualificationGroup title="Required qualifications" kind="required" items={match.qualifications} />
          <QualificationGroup title="Preferred qualifications" kind="preferred" items={match.qualifications} />
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Skills and findings</CardTitle>
        </CardHeader>
        <CardContent className="space-y-6">
          <Block title="Matching skills">
            {match.matching_skills.length === 0 ? (
              <p className="text-sm text-muted-foreground">No matching skills were listed.</p>
            ) : (
              <Chips items={match.matching_skills} tone="success" />
            )}
          </Block>
          <Block title="Missing qualifications">
            {match.missing_qualifications.length === 0 ? (
              <p className="text-sm text-muted-foreground">None were listed as missing.</p>
            ) : (
              <Chips items={match.missing_qualifications} tone="serious" />
            )}
          </Block>
          <TextList title="Strengths" items={match.strengths} />
          <TextList title="Relevant experience" items={match.relevant_experience} />
          <TextList title="Potential concerns" items={match.potential_concerns} />
          <TextList title="Profile evidence" items={match.evidence} />
        </CardContent>
      </Card>
    </>
  )
}
