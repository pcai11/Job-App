import { ArrowRight, ExternalLink, LoaderCircle, ScanSearch, ShieldAlert } from 'lucide-react'
import { useState } from 'react'
import { useAdvanceApplication, useApplicationWorkflow } from '@/api/queries'
import type { ApplicationInspection, WorkflowStatus, WorkflowStep } from '@/api/types'
import { ConfirmDialog } from '@/components/common/ConfirmDialog'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { TONE_CLASSES } from '@/lib/domain'
import { formatDateTime, safeHttpUrl } from '@/lib/format'
import {
  SUBMITTED_NOTICE,
  advanceAvailability,
  inspectionStatus,
  needsSkipConfirmation,
  resumeLabel,
  stepNeedsAttention,
  stepState,
  summarizeSteps,
  workflowHeadline,
} from '@/lib/workflow'

function StepRow({ step }: { step: WorkflowStep }) {
  const state = stepState(step)
  const handled = step.answers_filled + step.answers_skipped
  return (
    <li className="space-y-1 py-3 first:pt-0 last:pb-0" data-testid="workflow-step">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium break-words">
          Step {step.index}: {step.label}
        </span>
        <Badge variant="outline" className={TONE_CLASSES[state.tone]}>
          {state.label}
        </Badge>
        {stepNeedsAttention(step) && (
          <Badge variant="outline" className={TONE_CLASSES.warning}>
            Needs attention
          </Badge>
        )}
        {step.entered === 'manual' && (
          <Badge variant="outline">Entered outside this app</Badge>
        )}
      </div>
      <p className="text-sm text-muted-foreground">
        {handled === 0
          ? 'No approved answers were filled.'
          : `${step.answers_filled} approved ${step.answers_filled === 1 ? 'answer' : 'answers'} filled, ${step.answers_skipped} skipped.`}{' '}
        {resumeLabel(step.resume)}.
      </p>
      {step.attention.length > 0 && (
        <ul className="list-disc space-y-0.5 pl-5 text-sm break-words text-warning">
          {step.attention.map((item) => (
            <li key={item}>{item}</li>
          ))}
        </ul>
      )}
    </li>
  )
}

function FinalReviewNotice({ workflow }: { workflow: WorkflowStatus }) {
  const review = workflow.final_review
  const link = safeHttpUrl(workflow.current_url)
  const summary = summarizeSteps(workflow.steps)
  return (
    <Alert data-testid="workflow-final-review">
      <AlertTitle className="flex flex-wrap items-center gap-2">
        Ready for your review
        <Badge variant="outline" className={TONE_CLASSES.warning}>
          NOT submitted
        </Badge>
      </AlertTitle>
      <AlertDescription className="space-y-2">
        <p>
          {review?.confidence === 'likely'
            ? 'This looks like the final review page of the application.'
            : 'This may be the final review page of the application, so the app stopped here.'}{' '}
          The app will not click anything more. <strong>It has NOT submitted your application</strong>{' '}
          and never will: review the page in the job-agent browser window, and submit it yourself if
          you want to.
        </p>
        {link && (
          <p className="break-all">
            Current application page:{' '}
            <a
              href={link}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1 text-primary hover:underline"
            >
              {workflow.current_url}
              <ExternalLink className="size-3.5 shrink-0" aria-hidden />
              <span className="sr-only">(opens in a new tab)</span>
            </a>
          </p>
        )}
        <p>
          {summary.completed} {summary.completed === 1 ? 'step' : 'steps'} completed, {summary.skipped}{' '}
          skipped, {summary.needsAttention} {summary.needsAttention === 1 ? 'needs' : 'need'}{' '}
          attention.
        </p>
        {review && review.signals.length > 0 && (
          <ul className="list-disc space-y-0.5 pl-5 text-muted-foreground">
            {review.signals.map((signal) => (
              <li key={signal}>{signal}</li>
            ))}
          </ul>
        )}
      </AlertDescription>
    </Alert>
  )
}

interface WorkflowCardProps {
  jobId: number
  /** The job has an application address that can be opened. */
  enabled: boolean
  /** An inspection is running (started from this card or from the page header). */
  inspecting: boolean
  /** Inspect (or inspect again) the current page of the open application. */
  onInspect: () => void
  /** The application moved on: the new page's inspection, so its answers can be prepared. */
  onAdvanced: (inspection: ApplicationInspection | null) => void
  className?: string
}

/**
 * The multi-step application workflow. It shows which step the application is on and what happened on
 * the steps before, and lets the user move to the next step after an explicit confirmation. The app
 * stops at a final review page. It never submits: "submitted" is not a state this card can show.
 */
export function WorkflowCard({ jobId, enabled, inspecting, onInspect, onAdvanced, className }: WorkflowCardProps) {
  const query = useApplicationWorkflow(jobId, enabled)
  const advance = useAdvanceApplication(jobId)
  const [confirmOpen, setConfirmOpen] = useState(false)
  const [skip, setSkip] = useState(false)
  const [lastMessage, setLastMessage] = useState<string | null>(null)

  if (!enabled) return null

  const workflow = query.data
  const headline = workflow ? workflowHeadline(workflow) : null
  const availability = advanceAvailability(workflow)
  const step = workflow?.current_step ?? null
  const skipNeeded = workflow ? needsSkipConfirmation(workflow) : false
  const summary = workflow ? summarizeSteps(workflow.steps) : null
  const busy = advance.isPending

  const confirm = () => {
    if (!step) return
    advance.mutate(
      { confirm: true, step_fingerprint: step.fingerprint, skip_unprocessed: skipNeeded && skip },
      {
        onSuccess: (response) => {
          setConfirmOpen(false)
          setSkip(false)
          setLastMessage(response.message)
          onAdvanced(response.inspection ?? null)
        },
      },
    )
  }

  return (
    <Card className={className} aria-live="polite" data-testid="workflow-card">
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2">
          Application steps
          <Badge variant="outline" className={TONE_CLASSES.warning}>
            <ShieldAlert aria-hidden />
            Never submits
          </Badge>
        </CardTitle>
        <CardDescription>
          Follow a multi-step application one step at a time. Each step is inspected, filled and given
          the resume with the cards below. Moving to the next step needs your confirmation every time,
          and only a single, verified Next or Continue button of the application form is ever clicked.
          At a final review page the app stops. Nothing is ever submitted.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {query.isPending && <p className="text-sm text-muted-foreground">Checking the application…</p>}
        {query.isError && (
          <Alert variant="destructive">
            <AlertTitle>The application’s progress could not be loaded</AlertTitle>
            <AlertDescription>{query.error.message}</AlertDescription>
          </Alert>
        )}

        {workflow && headline && (
          <div className="space-y-2" role="status" data-testid="workflow-status">
            <div className="flex flex-wrap items-center gap-2">
              <Badge variant="outline" className={TONE_CLASSES[headline.tone]} data-testid="workflow-headline">
                {headline.label}
              </Badge>
              <span className="text-sm text-muted-foreground">{inspectionStatus(workflow)}</span>
            </div>
            <p className="text-sm break-words">{workflow.message}</p>
            <p className="text-sm font-medium" data-testid="workflow-submitted">
              {SUBMITTED_NOTICE}
            </p>
          </div>
        )}

        {workflow?.status === 'awaiting_review' && <FinalReviewNotice workflow={workflow} />}

        {workflow?.status === 'manual_intervention' && (
          <Alert variant="destructive" data-testid="workflow-manual">
            <AlertTitle>Manual intervention required</AlertTitle>
            <AlertDescription>
              The app stopped and did not click anything. {workflow.message} Handle it in the
              job-agent browser window, then inspect the current step again.
            </AlertDescription>
          </Alert>
        )}

        {workflow && workflow.notes.length > 0 && (
          <ul className="list-disc space-y-0.5 pl-5 text-sm text-muted-foreground">
            {workflow.notes.map((note) => (
              <li key={note}>{note}</li>
            ))}
          </ul>
        )}

        {workflow && step && (
          <div className="rounded-md border p-3 text-sm" data-testid="workflow-current">
            <p className="font-medium break-words">
              Current step {step.index}: {step.label}
            </p>
            <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
              <dt className="text-muted-foreground">Inspection</dt>
              <dd>
                {workflow.current_inspected
                  ? `Read ${workflow.inspected_at ? formatDateTime(workflow.inspected_at) : 'just now'}; ${step.field_count} fields`
                  : 'Needs inspecting again'}
              </dd>
              <dt className="text-muted-foreground">Approved answers</dt>
              <dd>
                {step.answers_filled} filled, {step.answers_skipped} skipped
                {workflow.pending_answers.length > 0 &&
                  `, ${workflow.pending_answers.length} still waiting`}
              </dd>
              <dt className="text-muted-foreground">Resume</dt>
              <dd>
                {resumeLabel(step.resume)}
                {workflow.pending_uploads.length > 0 && ` (${workflow.pending_uploads.length} upload still waiting)`}
              </dd>
            </dl>
          </div>
        )}

        {workflow && workflow.steps.length > 0 && (
          <section aria-label="Steps so far">
            {summary && (
              <p className="mb-2 text-sm text-muted-foreground" data-testid="workflow-summary">
                {summary.completed} completed · {summary.skipped} skipped · {summary.needsAttention}{' '}
                {summary.needsAttention === 1 ? 'needs' : 'need'} attention
              </p>
            )}
            <ol className="divide-y">
              {workflow.steps.map((item) => (
                <StepRow key={item.fingerprint} step={item} />
              ))}
            </ol>
          </section>
        )}

        <div className="flex flex-wrap items-center gap-2">
          <Button variant="outline" onClick={onInspect} disabled={inspecting}>
            {inspecting ? (
              <LoaderCircle className="animate-spin" data-icon="inline-start" />
            ) : (
              <ScanSearch data-icon="inline-start" />
            )}
            {inspecting
              ? 'Inspecting…'
              : workflow?.current_inspected
                ? 'Reinspect current step'
                : 'Inspect current step'}
          </Button>
          <Button
            onClick={() => {
              advance.reset()
              setSkip(false)
              setConfirmOpen(true)
            }}
            disabled={!availability.enabled || busy || inspecting}
          >
            {busy ? (
              <LoaderCircle className="animate-spin" data-icon="inline-start" />
            ) : (
              <ArrowRight data-icon="inline-start" />
            )}
            {busy ? 'Moving on…' : 'Go to next step…'}
          </Button>
        </div>
        {availability.reason && (
          <p className="text-sm text-muted-foreground" data-testid="workflow-advance-reason">
            {availability.reason}
          </p>
        )}

        {advance.isError && !confirmOpen && (
          <Alert variant="destructive">
            <AlertTitle>The application was not moved to the next step</AlertTitle>
            <AlertDescription>{advance.error.message}</AlertDescription>
          </Alert>
        )}
        {lastMessage && !advance.isError && (
          <p className="text-sm" role="status" data-testid="workflow-last-message">
            {lastMessage}
          </p>
        )}
      </CardContent>

      <ConfirmDialog
        open={confirmOpen}
        onOpenChange={(open) => {
          setConfirmOpen(open)
          if (!open) setSkip(false)
        }}
        title="Go to the next step?"
        description={
          workflow && step ? (
            <>
              <span className="block">
                The app will click the Next button of step {step.index} (“{step.label}”) in the
                job-agent browser window, then inspect the new page. It will not submit anything, and
                it stops at a final review page.
              </span>
              <span className="mt-2 block">
                This step: {step.answers_filled} approved{' '}
                {step.answers_filled === 1 ? 'answer' : 'answers'} filled, {step.answers_skipped}{' '}
                skipped; {resumeLabel(step.resume).toLowerCase()}.
              </span>
              {workflow.pending_answers.length > 0 && (
                <span className="mt-2 block" data-testid="workflow-pending-answers">
                  Approved answers not filled yet: {workflow.pending_answers.join(', ')}.
                </span>
              )}
              {workflow.pending_uploads.length > 0 && (
                <span className="mt-2 block" data-testid="workflow-pending-uploads">
                  Resume upload not done yet: {workflow.pending_uploads.join(', ')}.
                </span>
              )}
              {skipNeeded && (
                <label className="mt-3 flex items-start gap-2 text-foreground">
                  <input
                    type="checkbox"
                    className="mt-1"
                    checked={skip}
                    onChange={(event) => setSkip(event.target.checked)}
                  />
                  <span>
                    Move on without filling or uploading what is left on this step (it will be marked as
                    skipped).
                  </span>
                </label>
              )}
            </>
          ) : null
        }
        confirmLabel="Go to next step"
        confirmVariant="default"
        onConfirm={confirm}
        confirmDisabled={skipNeeded && !skip}
        pending={busy}
        error={advance.isError ? advance.error.message : null}
      />
    </Card>
  )
}
