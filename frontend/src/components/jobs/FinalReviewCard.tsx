import { ChevronDown, ChevronRight, ClipboardCheck, ExternalLink, FileText, LoaderCircle, ScanSearch, SquareArrowOutUpRight } from 'lucide-react'
import { useState } from 'react'
import { useApplicationWorkflow, useLatestReadiness, useUploadPlan, useValidateApplication } from '@/api/queries'
import type { FieldValidation, ReadinessReport } from '@/api/types'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { TONE_CLASSES } from '@/lib/domain'
import {
  CHECKLIST_ITEMS,
  actionFor,
  documentItems,
  groupFields,
  manualReviewItems,
  resumeName,
  reviewHeadline,
  validationFreshness,
  workflowReview,
} from '@/lib/finalReview'
import { formatDateTime, safeHttpUrl } from '@/lib/format'
import { FIELD_STATUS_META, NOT_SUBMITTED_NOTICE, countEntries } from '@/lib/readiness'
import { SUBMITTED_NOTICE } from '@/lib/workflow'

function StatusBadge({ status }: { status: FieldValidation['status'] }) {
  return (
    <Badge variant="outline" className={TONE_CLASSES[FIELD_STATUS_META[status].tone]}>
      {FIELD_STATUS_META[status].label}
    </Badge>
  )
}

function FieldRow({ field }: { field: FieldValidation }) {
  const action = actionFor(field)
  return (
    <li className="space-y-1 py-2 first:pt-0 last:pb-0" data-testid="final-review-field">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium break-words">{field.label}</span>
        {field.required && <span className="text-xs text-muted-foreground">Required</span>}
        <StatusBadge status={field.status} />
      </div>
      <p className="text-sm break-words text-muted-foreground">{field.explanation}</p>
      <p
        className={action.level === 'none' ? 'text-sm text-muted-foreground' : 'text-sm font-medium text-warning'}
        data-testid="final-review-action"
      >
        {action.level === 'none' ? action.text : `Action needed: ${action.text}`}
      </p>
    </li>
  )
}

function FieldSections({ report }: { report: ReadinessReport }) {
  const groups = groupFields(report.fields)
  // Sections that need something start open; sections that are all fine start collapsed. The user can toggle both.
  const [toggled, setToggled] = useState<Record<string, boolean>>({})
  return (
    <div className="space-y-2" data-testid="final-review-sections">
      {groups.map((group) => {
        const open = toggled[group.id] ?? group.attention > 0
        return (
          <section key={group.id} className="rounded-md border" data-testid={`final-review-section-${group.id}`}>
            <button
              type="button"
              className="flex w-full items-center gap-2 p-3 text-left"
              aria-expanded={open}
              onClick={() => setToggled((prev) => ({ ...prev, [group.id]: !open }))}
            >
              {open ? <ChevronDown className="size-4" aria-hidden /> : <ChevronRight className="size-4" aria-hidden />}
              <span className="font-medium">{group.title}</span>
              <span className="text-sm text-muted-foreground">
                {group.fields.length} {group.fields.length === 1 ? 'field' : 'fields'}
              </span>
              {group.attention > 0 ? (
                <Badge variant="outline" className={TONE_CLASSES.warning}>
                  {group.attention} to review
                </Badge>
              ) : (
                <Badge variant="outline" className={TONE_CLASSES.success}>
                  Nothing to do
                </Badge>
              )}
            </button>
            {open && (
              <ul className="divide-y border-t px-3 py-3">
                {group.fields.map((field) => (
                  <FieldRow key={field.field_key} field={field} />
                ))}
              </ul>
            )}
          </section>
        )
      })}
    </div>
  )
}

interface FinalReviewCardProps {
  jobId: number
  company: string
  title: string
  url: string | null
  /** The job has an application address that can be opened. */
  enabled: boolean
  inspecting: boolean
  opening: boolean
  /** Inspect (or inspect again) the current page of the open application. */
  onInspect: () => void
  /** The existing Open Application action: opens the application page in the job-agent browser. Clicks nothing. */
  onOpen: () => void
  className?: string
}

/**
 * The final review of an application before the user submits it themselves. It only combines what the app already
 * knows: the latest Step 10.1 readiness check (never inferred from an earlier fill), the workflow state and the
 * resume's file name. It never submits, clicks or opens anything by itself, and it never shows what is in a field.
 */
export function FinalReviewCard({ jobId, company, title, url, enabled, inspecting, opening, onInspect, onOpen, className }: FinalReviewCardProps) {
  const report = useLatestReadiness(jobId).data ?? null
  const workflowQuery = useApplicationWorkflow(jobId, enabled)
  const validate = useValidateApplication(jobId)
  const workflow = workflowQuery.data ?? null
  const freshness = validationFreshness(report, workflow)
  const current = freshness.state === 'current' && report ? report : null
  const planQuery = useUploadPlan(jobId, current !== null && current.fields.some((f) => f.field_type === 'file'))
  const [checked, setChecked] = useState<Record<string, boolean>>({}) // the user's own ticks: this session only

  if (!enabled) return null

  const headline = reviewHeadline(report, freshness)
  const flow = workflowReview(workflow)
  const link = safeHttpUrl(url)
  const manual = current ? manualReviewItems(current) : []
  const documents = current ? documentItems(current) : []
  const name = resumeName(planQuery.data)
  const confirmed = CHECKLIST_ITEMS.filter((item) => checked[item.id]).length

  return (
    <Card className={className} id="final-review" aria-live="polite" data-testid="final-review-card">
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2">
          Final review
          <Badge variant="outline" className={TONE_CLASSES.warning}>
            You submit: this app never does
          </Badge>
        </CardTitle>
        <CardDescription>
          Everything this app could check about the application, in one place. It is a review aid, not a
          submission: read the employer’s page yourself, and submit it yourself if you want to.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-6">
        {/* A. which application, where it stands */}
        <section aria-label="Application" className="space-y-3" data-testid="final-review-header">
          <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
            <dt className="text-muted-foreground">Company</dt>
            <dd className="break-words">{company}</dd>
            <dt className="text-muted-foreground">Job title</dt>
            <dd className="break-words">{title}</dd>
            <dt className="text-muted-foreground">Application URL</dt>
            <dd className="break-all">
              {link ? (
                <a href={link} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-primary hover:underline">
                  {url}
                  <ExternalLink className="size-3.5 shrink-0" aria-hidden />
                  <span className="sr-only">(opens in a new tab)</span>
                </a>
              ) : (
                (url ?? 'None')
              )}
            </dd>
            <dt className="text-muted-foreground">Current step</dt>
            <dd data-testid="final-review-step">{flow.currentLabel ?? 'Not inspected yet'}</dd>
            <dt className="text-muted-foreground">Last validation</dt>
            <dd data-testid="final-review-validated">
              {report?.validated_at ? formatDateTime(report.validated_at) : 'Never'}
              {freshness.state === 'stale' && ' (out of date)'}
            </dd>
            <dt className="text-muted-foreground">Status</dt>
            <dd>
              <Badge variant="outline" className={TONE_CLASSES[headline.tone]} data-testid="final-review-headline">
                {headline.label}
              </Badge>
            </dd>
          </dl>
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="outline" onClick={onOpen} disabled={opening}>
              {opening ? <LoaderCircle className="animate-spin" data-icon="inline-start" /> : <SquareArrowOutUpRight data-icon="inline-start" />}
              {opening ? 'Opening…' : 'Open application for final review'}
            </Button>
            <Button onClick={() => validate.mutate()} disabled={validate.isPending || inspecting}>
              {validate.isPending ? <LoaderCircle className="animate-spin" data-icon="inline-start" /> : <ClipboardCheck data-icon="inline-start" />}
              {validate.isPending ? 'Checking…' : report ? 'Run validation again' : 'Run validation'}
            </Button>
          </div>
          <p className="text-sm text-muted-foreground">
            Opening uses the same action as <strong>Open Application</strong>: it opens the page in the job-agent browser
            window and clicks nothing. A page opened again has to be inspected again before it can be checked.
          </p>
          {validate.isError && (
            <Alert variant="destructive">
              <AlertTitle>The check could not be run</AlertTitle>
              <AlertDescription>{validate.error.message}</AlertDescription>
            </Alert>
          )}
        </section>

        {/* the check itself: missing or out of date is said plainly, and nothing old is shown as current */}
        {freshness.state !== 'current' && (
          <Alert data-testid="final-review-freshness">
            <AlertTitle>{freshness.state === 'missing' ? 'Not validated yet' : 'The last check is out of date'}</AlertTitle>
            <AlertDescription className="space-y-2">
              <p>
                {freshness.reason} Nothing is shown as verified until the page is checked again.
              </p>
              <Button variant="outline" size="sm" onClick={onInspect} disabled={inspecting}>
                {inspecting ? <LoaderCircle className="animate-spin" data-icon="inline-start" /> : <ScanSearch data-icon="inline-start" />}
                {inspecting ? 'Inspecting…' : 'Inspect current step'}
              </Button>
            </AlertDescription>
          </Alert>
        )}

        {current && (
          <>
            {/* B. counts, never a percentage */}
            <section aria-label="Readiness summary" className="space-y-2" data-testid="final-review-summary">
              <p className="text-sm break-words">{current.message}</p>
              <ul className="flex flex-wrap gap-2" aria-label="Counts by status">
                {countEntries(current.counts).map(({ status, label, count }) => (
                  <li key={status}>
                    <Badge variant="outline" className={TONE_CLASSES[FIELD_STATUS_META[status].tone]}>
                      {label}: {count}
                    </Badge>
                  </li>
                ))}
              </ul>
              {current.required_unverified > 0 && (
                <p className="text-sm text-warning" data-testid="final-review-required-unverified">
                  {current.required_unverified} required {current.required_unverified === 1 ? 'field is' : 'fields are'} not
                  verified by this app: check {current.required_unverified === 1 ? 'it' : 'them'} yourself.
                </p>
              )}
              {current.page_errors > 0 && (
                <p className="text-sm text-warning">
                  The page is showing {current.page_errors} error {current.page_errors === 1 ? 'message' : 'messages'} inside its form.
                </p>
              )}
            </section>

            {manual.length > 0 && (
              <section aria-label="Needs your manual check" className="space-y-2" data-testid="final-review-manual">
                <h3 className="text-sm font-semibold">Only you can confirm these ({manual.length})</h3>
                <ul className="divide-y rounded-md border p-3">
                  {manual.map((field) => (
                    <FieldRow key={field.field_key} field={field} />
                  ))}
                </ul>
              </section>
            )}

            {/* C. field by field */}
            <section aria-label="Fields" className="space-y-2">
              <h3 className="text-sm font-semibold">Field by field</h3>
              <FieldSections report={current} />
            </section>

            {/* D. documents */}
            <section aria-label="Documents" className="space-y-2" data-testid="final-review-documents">
              <h3 className="flex items-center gap-2 text-sm font-semibold">
                <FileText className="size-4" aria-hidden /> Documents
              </h3>
              {name && (
                <p className="text-sm text-muted-foreground" data-testid="final-review-resume-name">
                  Your profile’s resume: <span className="font-medium text-foreground break-all">{name}</span>. The check compares its name
                  and size only.
                </p>
              )}
              {planQuery.data?.resume_problem && (
                <p className="text-sm text-warning">{planQuery.data.resume_problem.message}</p>
              )}
              {documents.length === 0 ? (
                <p className="text-sm text-muted-foreground">No file upload fields were found on this step.</p>
              ) : (
                <ul className="divide-y rounded-md border p-3">
                  {documents.map(({ field, isResume, summary }) => (
                    <li key={field.field_key} className="space-y-1 py-2 first:pt-0 last:pb-0" data-testid="final-review-document">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-medium break-words">{field.label}</span>
                        {isResume && <span className="text-xs text-muted-foreground">Resume</span>}
                        {field.required && <span className="text-xs text-muted-foreground">Required</span>}
                        <StatusBadge status={field.status} />
                      </div>
                      <p className="text-sm break-words text-muted-foreground">{summary}</p>
                    </li>
                  ))}
                </ul>
              )}
              <p className="text-sm text-muted-foreground">
                A document attached to the form in the browser has not been submitted: that only happens when you submit the application.
              </p>
            </section>
          </>
        )}

        {/* E. workflow */}
        <section aria-label="Application steps" className="space-y-2" data-testid="final-review-workflow">
          <h3 className="text-sm font-semibold">Application steps</h3>
          <ul className="list-disc space-y-0.5 pl-5 text-sm">
            <li>
              {flow.completed} {flow.completed === 1 ? 'step' : 'steps'} completed, {flow.skipped} skipped.
            </li>
            <li>Current: {flow.currentLabel ?? 'not inspected yet'}.</li>
            <li data-testid="final-review-detected">
              {flow.finalReviewDetected
                ? 'A final review page was detected. That is not a submission: the app stopped there and did not click anything.'
                : 'No final review page has been detected yet.'}
            </li>
            {flow.moreStepsMayRemain && <li>More steps may follow: a final review page has not been reached.</li>}
            {flow.needsReinspection && <li className="text-warning">The page needs to be inspected again before this is current.</li>}
          </ul>
          <p className="text-sm font-medium" data-testid="final-review-submitted">
            {SUBMITTED_NOTICE}
          </p>
        </section>

        {/* F. the user's own checklist */}
        <section aria-label="Manual review checklist" className="space-y-2" data-testid="final-review-checklist">
          <h3 className="text-sm font-semibold">Your final manual check</h3>
          <p className="text-sm text-muted-foreground">
            This checklist is your own confirmation. The app has not verified any of it, ticking an item changes nothing in the
            application, and the boxes are not saved: they start empty each time this page is opened.
          </p>
          <ul className="space-y-1">
            {CHECKLIST_ITEMS.map((item) => (
              <li key={item.id}>
                <label className="flex items-start gap-2 text-sm">
                  <input
                    type="checkbox"
                    className="mt-1"
                    checked={checked[item.id] ?? false}
                    onChange={(event) => setChecked((prev) => ({ ...prev, [item.id]: event.target.checked }))}
                  />
                  <span>{item.label}</span>
                </label>
              </li>
            ))}
          </ul>
          <div className="flex flex-wrap items-center gap-3">
            <span className="text-sm text-muted-foreground" data-testid="final-review-confirmed">
              You have confirmed {confirmed} of {CHECKLIST_ITEMS.length}.
            </span>
            {confirmed > 0 && (
              <Button variant="ghost" size="sm" onClick={() => setChecked({})}>
                Clear my ticks
              </Button>
            )}
          </div>
        </section>

        <p className="text-sm font-medium">{NOT_SUBMITTED_NOTICE}</p>
      </CardContent>
    </Card>
  )
}
