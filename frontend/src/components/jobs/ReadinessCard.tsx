import { ClipboardCheck, LoaderCircle, ScanSearch } from 'lucide-react'
import { useEffect } from 'react'
import { useClearReadiness, useLatestReadiness, useValidateApplication } from '@/api/queries'
import type { ApplicationInspection } from '@/api/types'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { TONE_CLASSES } from '@/lib/domain'
import { formatDateTime } from '@/lib/format'
import {
  FIELD_STATUS_META,
  NOT_SUBMITTED_NOTICE,
  countEntries,
  readinessHeadline,
  sortedFields,
} from '@/lib/readiness'

interface ReadinessCardProps {
  jobId: number
  /** The job has an application address that can be opened. */
  enabled: boolean
  /** The latest inspection: a new one makes an earlier result out of date, so it is cleared. */
  inspection?: ApplicationInspection
  /** An inspection is running. */
  inspecting: boolean
  /** Inspect (or inspect again) the current page of the open application. */
  onInspect: () => void
  className?: string
}

/**
 * The readiness check. It reads the open application page again and shows, field by field, whether the page
 * confirms the approved answers and the resume. It is read-only: it fills, selects, uploads, clicks and submits
 * nothing, and it shows labels and explanations, never what is in a field. Even when every check passes it says
 * "Ready for your review", because the user reads the application and submits it themselves.
 */
export function ReadinessCard({ jobId, enabled, inspection, inspecting, onInspect, className }: ReadinessCardProps) {
  const validate = useValidateApplication(jobId)
  const { reset } = validate
  const clearReadiness = useClearReadiness(jobId)
  // A new inspection (or moving to the next step) means the earlier check no longer describes the page.
  useEffect(() => {
    reset()
    clearReadiness()
  }, [inspection, reset, clearReadiness])
  const report = useLatestReadiness(jobId).data ?? undefined

  if (!enabled) return null

  const headline = report ? readinessHeadline(report) : null

  return (
    <Card className={className} aria-live="polite" data-testid="readiness-card">
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2">
          Readiness check
          <Badge variant="outline" className={TONE_CLASSES.info}>
            <ClipboardCheck aria-hidden />
            Read-only
          </Badge>
        </CardTitle>
        <CardDescription>
          Reads the open application page again and checks it against your approved answers and resume.
          It changes nothing: it never fills, selects, uploads, clicks or submits. Run it after filling,
          and again after you fix something in the browser window.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="flex flex-wrap items-center gap-2">
          <Button onClick={() => validate.mutate()} disabled={validate.isPending || inspecting}>
            {validate.isPending ? (
              <LoaderCircle className="animate-spin" data-icon="inline-start" />
            ) : (
              <ClipboardCheck data-icon="inline-start" />
            )}
            {validate.isPending ? 'Checking…' : report ? 'Run validation again' : 'Run validation'}
          </Button>
        </div>

        {validate.isError && (
          <Alert variant="destructive">
            <AlertTitle>The check could not be run</AlertTitle>
            <AlertDescription>{validate.error.message}</AlertDescription>
          </Alert>
        )}

        {report && headline && (
          <div className="space-y-3" role="status" data-testid="readiness-result">
            <div className="flex flex-wrap items-center gap-2">
              <Badge variant="outline" className={TONE_CLASSES[headline.tone]} data-testid="readiness-headline">
                {headline.label}
              </Badge>
              {report.validated_at && (
                <span className="text-sm text-muted-foreground">
                  Checked {formatDateTime(report.validated_at)}
                  {report.step_label ? ` · step ${report.step_index}: ${report.step_label}` : ''}
                </span>
              )}
            </div>
            <p className="text-sm break-words" data-testid="readiness-message">
              {report.message}
            </p>

            {report.reinspection_required && (
              <Alert data-testid="readiness-reinspect">
                <AlertTitle>Inspect the application again</AlertTitle>
                <AlertDescription className="space-y-2">
                  <p>
                    The page can only be checked after a fresh inspection (it may have moved on, changed or
                    been closed). Nothing was checked, and nothing was changed.
                  </p>
                  <Button variant="outline" size="sm" onClick={onInspect} disabled={inspecting}>
                    {inspecting ? (
                      <LoaderCircle className="animate-spin" data-icon="inline-start" />
                    ) : (
                      <ScanSearch data-icon="inline-start" />
                    )}
                    {inspecting ? 'Inspecting…' : 'Inspect current step'}
                  </Button>
                </AlertDescription>
              </Alert>
            )}

            {!report.reinspection_required && (
              <>
                <ul className="flex flex-wrap gap-2" aria-label="Counts by status" data-testid="readiness-counts">
                  {countEntries(report.counts).map(({ status, label, count }) => (
                    <li key={status}>
                      <Badge variant="outline" className={TONE_CLASSES[FIELD_STATUS_META[status].tone]}>
                        {label}: {count}
                      </Badge>
                    </li>
                  ))}
                </ul>
                {report.page_errors > 0 && (
                  <p className="text-sm text-warning" data-testid="readiness-page-errors">
                    The page is showing {report.page_errors} error{' '}
                    {report.page_errors === 1 ? 'message' : 'messages'} inside its form. Check the browser
                    window.
                  </p>
                )}
                <ul className="divide-y" aria-label="Fields" data-testid="readiness-fields">
                  {sortedFields(report.fields).map((field) => (
                    <li key={field.field_key} className="space-y-1 py-2 first:pt-0 last:pb-0" data-testid="readiness-field">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-medium break-words">{field.label}</span>
                        {field.required && <span className="text-xs text-muted-foreground">Required</span>}
                        <Badge variant="outline" className={TONE_CLASSES[FIELD_STATUS_META[field.status].tone]}>
                          {FIELD_STATUS_META[field.status].label}
                        </Badge>
                      </div>
                      <p className="text-sm break-words text-muted-foreground">{field.explanation}</p>
                    </li>
                  ))}
                </ul>
              </>
            )}

            {report.notes.length > 0 && (
              <ul className="list-disc space-y-0.5 pl-5 text-sm text-muted-foreground">
                {report.notes.map((note) => (
                  <li key={note}>{note}</li>
                ))}
              </ul>
            )}
            <p className="text-sm font-medium" data-testid="readiness-notice">
              {NOT_SUBMITTED_NOTICE}
            </p>
          </div>
        )}
      </CardContent>
    </Card>
  )
}
