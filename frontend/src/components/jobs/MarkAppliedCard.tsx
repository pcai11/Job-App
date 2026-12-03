import { useState } from 'react'
import { useMarkApplied } from '@/api/queries'
import type { JobDetail } from '@/api/types'
import { ConfirmDialog } from '@/components/common/ConfirmDialog'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { TONE_CLASSES } from '@/lib/domain'
import { formatCalendarDate } from '@/lib/format'
import { hasApplied } from '@/lib/jobs'

/** The user's own statement. Only ticking it (and confirming) records the job as applied. */
export const CONFIRMATION_STATEMENT =
  "I confirm that I personally submitted this application on the employer's website."

interface MarkAppliedCardProps {
  jobId: number
  job: Pick<JobDetail, 'status' | 'application_date'>
  /** The dialog is controlled by the page, so choosing "Applied" in the status picker opens it too. */
  open: boolean
  onOpenChange: (open: boolean) => void
  className?: string
}

/**
 * Records that the user submitted the application themselves. This app never submits anything and cannot see
 * whether the employer received an application, so nothing it detects (a final review page, a passed check, a
 * filled form, an uploaded resume) counts: only the user's explicit confirmation here does. It writes the job's
 * status and date only, never touches the browser, and an already-applied job cannot be recorded again.
 */
export function MarkAppliedCard({ jobId, job, open, onOpenChange, className }: MarkAppliedCardProps) {
  const mark = useMarkApplied(jobId)
  const [confirmed, setConfirmed] = useState(false)
  const applied = hasApplied(job)

  const close = (next: boolean) => {
    onOpenChange(next)
    if (!next) {
      setConfirmed(false)
      mark.reset()
    }
  }

  return (
    <Card className={className} data-testid="mark-applied-card">
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2">
          Record your submission
          {applied && (
            <Badge variant="outline" className={TONE_CLASSES.success} data-testid="mark-applied-badge">
              Applied
            </Badge>
          )}
        </CardTitle>
        <CardDescription>
          This app never submits an application. You submit it yourself on the employer’s website, then record
          it here.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        {applied ? (
          <>
            <p className="text-sm" role="status" data-testid="mark-applied-status">
              {job.application_date
                ? `Applied on ${formatCalendarDate(job.application_date)}.`
                : 'This job is already marked as applied (no date was recorded).'}{' '}
              This is already recorded, so it cannot be recorded again.
            </p>
            <p className="text-sm text-muted-foreground">
              The date is your own confirmation. The app cannot see whether the employer received or accepted
              the application.
            </p>
            <Button disabled>Already marked as applied</Button>
          </>
        ) : (
          <>
            <p className="text-sm text-muted-foreground">
              Reaching a final review page, passing the readiness check or filling every field does not count
              as submitting. Only your confirmation records it.
            </p>
            <Button onClick={() => onOpenChange(true)}>Mark as Applied</Button>
          </>
        )}
      </CardContent>

      <ConfirmDialog
        open={open && !applied}
        onOpenChange={close}
        title="Mark as Applied?"
        description={
          <>
            <span className="block">
              This only records your own confirmation in your job list (status “Applied” and today’s date). It
              does not submit anything, contact the employer or touch the application page.
            </span>
            <label className="mt-3 flex items-start gap-2 text-foreground">
              <input
                type="checkbox"
                className="mt-1"
                checked={confirmed}
                onChange={(event) => setConfirmed(event.target.checked)}
              />
              <span>{CONFIRMATION_STATEMENT}</span>
            </label>
          </>
        }
        confirmLabel="Mark as Applied"
        confirmVariant="default"
        confirmDisabled={!confirmed}
        pending={mark.isPending}
        error={mark.isError ? mark.error.message : null}
        onConfirm={() => mark.mutate(undefined, { onSuccess: () => close(false) })}
      />
    </Card>
  )
}
