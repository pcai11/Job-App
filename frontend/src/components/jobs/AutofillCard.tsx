import { ClipboardPaste, LoaderCircle, ShieldAlert } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useApplicationAnswers, useAutofillApplication } from '@/api/queries'
import type { ApplicationInspection, AutofillFieldResult, AutofillResult } from '@/api/types'
import { ConfirmDialog } from '@/components/common/ConfirmDialog'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import {
  approvedAnswers,
  autofillAvailability,
  choiceKindLabel,
  isChoiceField,
  keptLabel,
  needsManualAction,
  mergeReplacement,
} from '@/lib/autofill'
import { TONE_CLASSES } from '@/lib/domain'

const CLOCK_TICK_MS = 30_000

function ResultRow({
  field,
  onReplace,
  busy,
}: {
  field: AutofillFieldResult
  onReplace: (field: AutofillFieldResult) => void
  busy: boolean
}) {
  const kind = choiceKindLabel(field)
  const kept = keptLabel(field)
  return (
    <li className="space-y-1 py-2 first:pt-0 last:pb-0" data-testid="autofill-row">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium break-words">{field.label}</span>
        {kind && <Badge variant="outline">{kind}</Badge>}
        {kept && (
          <Badge variant="outline" className={TONE_CLASSES.info}>
            {kept}
          </Badge>
        )}
        {needsManualAction(field) && (
          <Badge variant="outline" className={TONE_CLASSES.warning} data-testid="manual-action">
            Do this yourself
          </Badge>
        )}
        {field.sensitive && (
          <Badge variant="outline" className={TONE_CLASSES.serious}>
            Legal / work authorization
          </Badge>
        )}
        {field.can_replace && (
          <Button size="xs" variant="outline" disabled={busy} onClick={() => onReplace(field)}>
            Replace with approved answer
          </Button>
        )}
      </div>
      {field.reason && (
        <p className="text-sm break-words text-muted-foreground">{field.reason}</p>
      )}
    </li>
  )
}

interface AutofillCardProps {
  jobId: number
  /** The latest inspection of this job's application page from this visit, if any. */
  inspection: ApplicationInspection | undefined
  className?: string
}

/**
 * The explicit "Fill Approved Answers" step. It enters the answers the user approved into the
 * open application (text fields, standard dropdowns and radio-button groups), shows what was and
 * was not filled, and stops: nothing is submitted or uploaded, and the user reviews the form
 * themselves.
 */
export function AutofillCard({ jobId, inspection, className }: AutofillCardProps) {
  const review = useApplicationAnswers(jobId)
  const autofill = useAutofillApplication(jobId)
  const [confirmOpen, setConfirmOpen] = useState(false)
  const [replacing, setReplacing] = useState<AutofillFieldResult | null>(null)
  const [result, setResult] = useState<AutofillResult | null>(null)
  const [now, setNow] = useState(() => Date.now())

  // The inspection ages while the page stays open, so the button's state follows the clock.
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), CLOCK_TICK_MS)
    return () => clearInterval(timer)
  }, [])

  const answers = review.data?.answers ?? []
  const approved = approvedAnswers(answers)
  if (answers.length === 0 && !result) return null

  const availability = autofillAvailability(answers, inspection, now)
  const busy = autofill.isPending

  const start = () => {
    autofill.mutate(
      { confirm: true, overwrite_keys: [] },
      {
        onSuccess: (next) => {
          setResult(next)
          setConfirmOpen(false)
        },
      },
    )
  }

  const replace = () => {
    if (!replacing) return
    const key = replacing.field_key
    autofill.mutate(
      { confirm: true, only_keys: [key], overwrite_keys: [key] },
      {
        onSuccess: (next) => {
          setResult((previous) => (previous ? mergeReplacement(previous, next) : next))
          setReplacing(null)
        },
      },
    )
  }

  const replacingChoice = replacing !== null && isChoiceField(replacing)
  const filled = result?.fields.filter((field) => field.status === 'filled') ?? []
  const skipped = result?.fields.filter((field) => field.status === 'skipped') ?? []

  return (
    <Card className={className} aria-live="polite">
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2">
          Fill approved answers
          <Badge variant="outline" className={TONE_CLASSES.warning}>
            <ShieldAlert aria-hidden />
            Never submits
          </Badge>
        </CardTitle>
        <CardDescription>
          Enters the answers you approved into the application open in the job-agent browser window,
          then stops so you can review the form yourself. Text, email, phone, URL and long-text
          fields, standard dropdowns and radio-button groups are filled; a dropdown or radio choice
          is picked only when your answer is exactly one of its choices. Checkboxes are ticked only
          for the options you approved by name (never unticked); legal, consent and demographic
          checkboxes are never touched. A few custom dropdowns (an explicit combobox or listbox) are opened and the one approved option is clicked and checked, never replacing an existing selection. Nothing is submitted and no files are uploaded.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="space-y-2">
          <Button
            disabled={!availability.enabled || busy}
            onClick={() => {
              autofill.reset()
              setConfirmOpen(true)
            }}
          >
            {busy && !replacing ? (
              <LoaderCircle className="animate-spin" data-icon="inline-start" />
            ) : (
              <ClipboardPaste data-icon="inline-start" />
            )}
            {busy && !replacing ? 'Filling…' : 'Fill Approved Answers'}
          </Button>
          {availability.reason && (
            <p className="text-sm text-muted-foreground" data-testid="autofill-disabled-reason">
              {availability.reason}
            </p>
          )}
        </div>

        {autofill.isError && !confirmOpen && !replacing && (
          <Alert variant="destructive">
            <AlertTitle>Nothing was filled</AlertTitle>
            <AlertDescription>{autofill.error.message}</AlertDescription>
          </Alert>
        )}

        {result && (
          <div className="space-y-4" data-testid="autofill-result">
            <Alert>
              <AlertTitle>The application has NOT been submitted</AlertTitle>
              <AlertDescription>
                Check the form in the browser window yourself, correct anything that is wrong, and
                submit it yourself when you are ready.
              </AlertDescription>
            </Alert>
            <p className="text-sm">
              Considered {result.considered} approved{' '}
              {result.considered === 1 ? 'answer' : 'answers'}:{' '}
              <span className="font-medium">{result.filled} filled</span>,{' '}
              <span className="font-medium">{result.skipped} skipped</span>.
            </p>
            {filled.length > 0 && (
              <section aria-label="Filled fields">
                <h3 className="mb-2 text-sm font-medium">Filled</h3>
                <ul className="divide-y">
                  {filled.map((field) => (
                    <ResultRow key={field.field_key} field={field} onReplace={setReplacing} busy={busy} />
                  ))}
                </ul>
              </section>
            )}
            {skipped.length > 0 && (
              <section aria-label="Skipped fields">
                <h3 className="mb-2 text-sm font-medium">Skipped</h3>
                <ul className="divide-y">
                  {skipped.map((field) => (
                    <ResultRow key={field.field_key} field={field} onReplace={setReplacing} busy={busy} />
                  ))}
                </ul>
              </section>
            )}
          </div>
        )}
      </CardContent>

      <ConfirmDialog
        open={confirmOpen}
        onOpenChange={setConfirmOpen}
        title="Fill approved answers into the open application?"
        description={
          <>
            {approved.length} approved {approved.length === 1 ? 'answer' : 'answers'} will be
            entered into the application page open in the job-agent browser window. Fields that
            already contain text or a selected choice are left alone, dropdown and radio answers
            that are not exactly one of the available choices are skipped, self-identification
            questions, legal / consent / certification checkboxes and dropdowns (do those yourself) and
            unsupported field types are skipped, a custom dropdown is only opened to pick one exactly matching option, nothing is ever unticked, and nothing is submitted
            or uploaded. You review and submit the form yourself.
          </>
        }
        confirmLabel="Fill approved answers"
        confirmVariant="default"
        onConfirm={start}
        pending={busy && !replacing}
        error={autofill.isError && !replacing ? autofill.error.message : null}
      />
      <ConfirmDialog
        open={replacing !== null}
        onOpenChange={(open) => !open && setReplacing(null)}
        title={replacingChoice ? 'Replace the existing selection?' : 'Replace the existing text?'}
        description={
          replacingChoice ? (
            <>
              “{replacing?.label}” already has a choice selected. Replace it with your approved
              answer? The current selection will be lost.
            </>
          ) : (
            <>
              “{replacing?.label}” already contains text. Replace it with your approved answer? The
              text that is there now will be lost.
            </>
          )
        }
        confirmLabel={replacingChoice ? 'Replace selection' : 'Replace text'}
        confirmVariant="default"
        onConfirm={replace}
        pending={busy && replacing !== null}
        error={autofill.isError && replacing ? autofill.error.message : null}
      />
    </Card>
  )
}
